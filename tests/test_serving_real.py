"""End-to-end tests against the real checkpoint. `DICON_RUN_SLOW=1 pytest`.

Run these on any host that will serve traffic. They assert the properties every
optimization in this repo claims:

  * the STNO mask lines up with the encoder exactly, at awkward durations;
  * FDDT fusion stays within its measured fp32 tolerance;
  * batching N speakers is bit-identical to running them one at a time;
  * an all-target mask makes conditioning an identity;
  * int8 keeps the structure it is supposed to keep;
  * live push mode does not leak memory and still transcribes.

CPU only. No GPU is needed or used.
"""

import difflib
import itertools
import os

import numpy as np
import pytest
import torch

pytestmark = pytest.mark.slow


# --------------------------------------------------------------------- helpers


def all_target(aligner, n_samples: int, n_speakers: int = 1) -> np.ndarray:
    stno = np.zeros((n_speakers, 4, aligner.enc_len(n_samples)), dtype=np.float32)
    stno[:, 1] = 1.0
    return stno


def split_masks(aligner, n_samples: int) -> np.ndarray:
    """Two complementary masks: A owns the first half, B the second.

    Deliberately different per speaker, so a bug that broadcasts one mask
    across the batch changes the transcripts and is caught.
    """
    t = aligner.enc_len(n_samples)
    half = t // 2
    masks = []
    for first in (True, False):
        stno = np.zeros((4, t), dtype=np.float32)
        target = slice(0, half) if first else slice(half, t)
        other = slice(half, t) if first else slice(0, half)
        stno[1, target] = 1.0  # target speaks
        stno[2, other] = 1.0  # the other speaks
        masks.append(stno)
    return np.stack(masks, axis=0)


def word_error_rate(ref: str, hyp: str) -> float:
    r, h = ref.split(), hyp.split()
    # Levenshtein over words; small inputs, so the simple DP is fine.
    prev = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        cur = [i]
        for j, hw in enumerate(h, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rw != hw)))
        prev = cur
    return prev[-1] / max(len(r), 1)


# ------------------------------------------------------------------- alignment


def test_stno_length_matches_the_real_encoder(model):
    """Awkward durations are where an off-by-one in the subsampling formula
    shows up; an earlier reimplementation was one frame out at 15 s."""
    from dicon_serve.streaming.alignment import StnoAligner

    aligner = StnoAligner.from_model(model)
    for seconds in (1.0, 3.33, 7.5, 15.0, 15.04, 20.7):
        n = int(seconds * 16000)
        audio = torch.zeros(1, n)
        with torch.inference_mode():
            mel, mel_len = model.preprocessor(input_signal=audio, length=torch.tensor([n]))
            model.set_stno(torch.tensor(all_target(aligner, n)))
            encoded, _ = model.encoder(audio_signal=mel, length=mel_len)
        assert encoded.shape[-1] == aligner.enc_len(n), f"at {seconds}s"
        model.clear_stno()


# ------------------------------------------------------------------------ FDDT


def test_fddt_fusion_stays_within_fp32_tolerance(model):
    from dicon_serve.model.fddt_fused import verify_fusion

    report = verify_fusion(model)
    assert report["checked"] == 25, report  # 24 layers + the initial FDDT
    assert report["max_rel_err"] < 1e-5, report
    assert report["ok"], report


def test_fused_and_unfused_agree_on_the_trained_weights(model):
    """Fusion must reproduce the ORIGINAL forward on the real parameters, not
    just on a toy module. Run before `fuse_fddt` rewrites anything."""
    from dicon_serve.model.fddt_fused import _branches

    fddt = model.fddts[0]
    x = torch.randn(2, 14, model.cfg.encoder.d_model)
    mask = torch.rand(2, 4, 14)
    mask = mask / mask.sum(1, keepdim=True)  # a simplex, as real STNO is
    weights, biases = _branches(fddt)
    with torch.inference_mode():
        reference = fddt(x, mask)
        fused = x * torch.einsum("bct,cd->btd", mask, weights) + torch.einsum(
            "bct,cd->btd", mask, biases
        )
    torch.testing.assert_close(fused, reference, rtol=2e-6, atol=2e-6)


# --------------------------------------------------------------------- batching


def test_batched_matches_per_speaker(model, audio):
    """The whole case for batching is that it is a PURE performance change."""
    from dicon_serve.streaming.asr import BatchedDiCoNStreamer

    clip = audio[: 20 * 16000]
    batched_streamer = BatchedDiCoNStreamer(model, att_context_size=[70, 13])
    stno = split_masks(batched_streamer.aligner, len(clip))
    batched = batched_streamer.stream_utterance(clip, stno)

    sequential = []
    for i in range(stno.shape[0]):
        one = BatchedDiCoNStreamer(model, att_context_size=[70, 13])
        sequential.append(one.stream_utterance(clip, stno[i : i + 1])[0])

    assert len(batched) == len(sequential) == 2
    for i, (b, s) in enumerate(zip(batched, sequential, strict=False)):
        assert b.text == s.text, (
            f"speaker {i} diverged\n batched:    {b.text!r}\n sequential: {s.text!r}"
        )
        assert [w.word for w in b.words] == [w.word for w in s.words]
        for wb, ws in zip(b.words, s.words, strict=False):
            assert wb.start == pytest.approx(ws.start, abs=1e-6)
            assert wb.end == pytest.approx(ws.end, abs=1e-6)


def test_mask_length_mismatch_fails_loudly(model, audio):
    """A mask that does not line up with the encoder must raise, never be padded
    or truncated into something plausible-looking."""
    from dicon_serve.streaming.asr import BatchedDiCoNStreamer

    clip = audio[: 5 * 16000]
    streamer = BatchedDiCoNStreamer(model, att_context_size=[70, 13])
    t_enc = streamer.aligner.enc_len(len(clip))

    bad_length = np.zeros((2, 4, t_enc - 5), dtype=np.float32)
    bad_length[:, 1] = 1.0
    with pytest.raises(ValueError, match="enc_len"):
        streamer.stream_utterance(clip, bad_length)

    bad_shape = np.zeros((2, 3, t_enc), dtype=np.float32)
    with pytest.raises(ValueError, match=r"\(N,4,T\)"):
        streamer.stream_utterance(clip, bad_shape)

    nan_mask = np.zeros((1, 4, t_enc), dtype=np.float32)
    nan_mask[0, 1] = np.nan
    with pytest.raises(ValueError, match="finite"):
        streamer.stream_utterance(clip, nan_mask)


# ------------------------------------------------------------------ enrollment


def test_enrollment_prefix_capture_matches_the_full_encoder(model, audio):
    """Discarded encoder suffix layers must not affect enrollment state."""
    if model.enroll_blocks is None:
        pytest.skip("checkpoint has no enrollment blocks")

    long = np.ascontiguousarray(audio[: 4 * 16000])
    short = np.ascontiguousarray(audio[: int(2.73 * 16000)])
    batch = torch.zeros(2, len(long), dtype=torch.float32)
    batch[0, : len(long)] = torch.from_numpy(long)
    batch[1, : len(short)] = torch.from_numpy(short)
    lengths = torch.tensor([len(long), len(short)], dtype=torch.long)

    full = model.compute_enrollment_memories(batch, lengths, stop_after_capture=False)
    prefix = model.compute_enrollment_memories(batch, lengths)

    assert full is not None and prefix is not None
    full_memories, full_mask, full_active = full
    prefix_memories, prefix_mask, prefix_active = prefix
    assert full_memories.keys() == prefix_memories.keys()
    for layer in full_memories:
        torch.testing.assert_close(prefix_memories[layer], full_memories[layer], rtol=0, atol=0)
    torch.testing.assert_close(prefix_mask, full_mask, rtol=0, atol=0)
    torch.testing.assert_close(prefix_active, full_active, rtol=0, atol=0)
    model.clear_enrollment_memory()


def test_enrollment_is_optional_per_speaker(model, audio):
    """One batched pass must be able to mix enrolled and un-enrolled speakers,
    and an un-enrolled row must decode as if enrollment were off entirely."""
    if model.enroll_blocks is None:
        pytest.skip("checkpoint has no enrollment blocks")
    from dicon_serve.streaming.asr import BatchedDiCoNStreamer

    clip = audio[: 12 * 16000]
    streamer = BatchedDiCoNStreamer(model, att_context_size=[70, 13])
    stno = all_target(streamer.aligner, len(clip), n_speakers=2)

    plain = streamer.stream_utterance(clip, stno)[1].text

    streamer.set_enrollments([clip[: 4 * 16000], None])
    mixed = streamer.stream_utterance(clip, stno)
    assert mixed[1].text == plain, "the un-enrolled row was affected by its neighbour"


def test_enrollment_does_not_leak_between_requests(audio):
    """A worker serves many requests through one `Pipeline`. An enrolled request
    followed by an un-enrolled one must not carry the first speaker's memories
    into the second — the streamer is reused, so it has to be reset explicitly.
    """
    from conftest import nemo_path

    from dicon_serve.pipeline import Pipeline, PipelineConfig

    path = nemo_path()
    if not os.path.exists(path):
        pytest.skip(f"checkpoint not found: {path}")
    pipeline = Pipeline(PipelineConfig(nemo_path=path, threads=min(16, os.cpu_count() or 8)))
    if pipeline.model.enroll_blocks is None:
        pytest.skip("checkpoint has no enrollment blocks")

    clip = audio[: 20 * 16000]
    enrollment = audio[: 4 * 16000]

    first_plain = pipeline.transcribe(clip)
    pipeline.transcribe(clip, enrollments=[enrollment])  # enrolled request
    second_plain = pipeline.transcribe(clip)  # must be un-enrolled again

    got = [s["text"] for s in second_plain["speakers"]]
    want = [s["text"] for s in first_plain["speakers"]]
    assert got == want, (
        "an un-enrolled request inherited the previous request's enrollment:\n"
        f" clean run: {want}\n after enrolled run: {got}"
    )


# --------------------------------------------------------------------- int8


def test_int8_keeps_the_decode_loop_in_fp32():
    """Loads its own instance: quantization mutates in place."""
    from conftest import nemo_path

    from dicon_serve.model.loading import load_dicon_model
    from dicon_serve.runtime import quantize_dynamic_int8

    path = nemo_path()
    if not os.path.exists(path):
        pytest.skip(f"checkpoint not found: {path}")
    model = load_dicon_model(path, map_location="cpu")
    report = quantize_dynamic_int8(model, per_channel=True)

    assert report["n_quantized_modules"] > 100, report
    assert report["size_mb_after"] < report["size_mb_before"] / 2, report
    assert report["per_channel"] is True
    for name, module in model.named_modules():
        if name.startswith(("decoder", "joint")) and isinstance(module, torch.nn.Linear):
            assert module.weight.dtype == torch.float32, name


# ---------------------------------------------------------------------- live


def test_live_buffer_stays_bounded(model, audio):
    """Before trimming, the raw-audio buffer grew ~230 MB/hour/session forever."""
    from dicon_serve.streaming.asr import LiveDiCoNStreamer

    streamer = LiveDiCoNStreamer(model, att_context_size=[70, 13])
    sr = 16000
    long_audio = np.tile(audio, int(np.ceil(240 * sr / len(audio))))[: 240 * sr]

    sizes, pushed = [], 0
    for offset in range(0, len(long_audio), sr):
        chunk = long_audio[offset : offset + sr]
        if len(chunk) == 0:
            break
        prev = streamer.aligner.enc_len(pushed)
        pushed += len(chunk)
        n_enc = streamer.aligner.enc_len(pushed) - prev
        stno_chunk = np.zeros((4, max(n_enc, 0)), dtype=np.float32)
        stno_chunk[1] = 1.0
        streamer.push(chunk, stno_chunk)
        sizes.append(len(streamer._audio_buf))

    retained = max(sizes[len(sizes) // 2 :])  # ignore the warm-up ramp
    assert retained < 10 * sr, (
        f"retained {retained / sr:.1f}s of audio after {pushed / sr:.0f}s — not trimmed"
    )
    assert max(sizes[-10:]) <= max(sizes[10:20]) * 2, "buffer still growing"
    assert streamer._audio_offset > 0, "nothing was ever trimmed"
    assert streamer._audio_offset + len(streamer._audio_buf) == streamer._audio_seen


def test_live_diarizer_buffer_stays_bounded_and_matches_offline(model, audio):
    """The diarizer's live path must trim too — and trimming must change nothing.

    Before the trim it kept the whole session's audio AND recomputed the STFT
    over that growing prefix on every push, so a live session was quadratic in
    its own length. The buffer is the visible symptom; the wasted work is the
    real cost.
    """
    from dicon_serve.streaming.alignment import StnoAligner
    from dicon_serve.streaming.diarizer import SortformerStreamingStno

    aligner = StnoAligner.from_model(model)
    diarizer = SortformerStreamingStno(aligner, device="cpu")

    sr = 16000
    clip = np.tile(audio, int(np.ceil(180 * sr / len(audio))))[: 180 * sr]
    offline = diarizer.slot_probs_for_audio(clip)

    diarizer.reset_stream()
    sizes, emitted = [], []
    for offset in range(0, len(clip), sr):
        chunk = clip[offset : offset + sr]
        if len(chunk) == 0:
            break
        emitted.append(diarizer.push_audio(chunk))
        sizes.append(len(diarizer._audio_buf))
    emitted.append(diarizer.flush())
    live = np.concatenate([e for e in emitted if len(e)], axis=0)

    retained = max(sizes[len(sizes) // 2 :])  # ignore the warm-up ramp
    assert retained < 10 * sr, (
        f"retained {retained / sr:.1f}s of audio after {len(clip) / sr:.0f}s — not trimmed"
    )
    assert max(sizes[-10:]) <= max(sizes[10:20]) * 2, "buffer still growing"
    assert diarizer._mel_offset > 0, "nothing was ever trimmed"

    # Trimming must not perturb the probabilities. Live and offline consume the
    # same chunks in the same order, so this should be near-exact; the tolerance
    # covers STFT boundary effects only.
    n = min(len(live), len(offline))
    assert n >= int(170 * 12.5), f"live emitted only {n} frames for 180 s"
    np.testing.assert_allclose(live[:n], offline[:n], atol=2e-3)


def test_live_matches_simulated_streaming(model, audio):
    """Live mode differs only by STFT edge effects at chunk seams."""
    from dicon_serve.streaming.asr import BatchedDiCoNStreamer, LiveDiCoNStreamer

    clip = audio[: 20 * 16000]
    simulated_streamer = BatchedDiCoNStreamer(model, att_context_size=[70, 13])
    stno = all_target(simulated_streamer.aligner, len(clip))
    simulated = simulated_streamer.stream_utterance(clip, stno)[0]

    live_streamer = LiveDiCoNStreamer(model, att_context_size=[70, 13])
    pushed = 0
    for offset in range(0, len(clip), 16000):
        chunk = clip[offset : offset + 16000]
        if len(chunk) == 0:
            break
        prev = live_streamer.aligner.enc_len(pushed)
        pushed += len(chunk)
        n_enc = live_streamer.aligner.enc_len(pushed) - prev
        stno_chunk = np.zeros((4, max(n_enc, 0)), dtype=np.float32)
        stno_chunk[1] = 1.0
        live_streamer.push(chunk, stno_chunk)
    live = live_streamer.finish()

    assert word_error_rate(simulated.text, live.text) < 0.20, (
        f"\n simulated: {simulated.text!r}\n live:      {live.text!r}"
    )


# ------------------------------------------------------------------- pipeline


def test_pipeline_transcribes_and_is_faster_than_real_time(audio):
    """The headline claim, on whatever machine the test runs on."""
    from conftest import nemo_path

    from dicon_serve.pipeline import Pipeline, PipelineConfig

    path = nemo_path()
    if not os.path.exists(path):
        pytest.skip(f"checkpoint not found: {path}")
    threads = min(16, os.cpu_count() or 8)
    pipeline = Pipeline(PipelineConfig(nemo_path=path, threads=threads, quantize_asr=True))
    out = pipeline.transcribe(audio[: 30 * 16000])

    assert out["n_speakers"] >= 1
    assert any(s["text"] for s in out["speakers"]), "no speaker produced any text"
    assert out["timing"]["realtime_capable"], out["timing"]
    # Latency is set by the two lookaheads and must not drift silently.
    assert out["config"]["algorithmic_latency_s"] == pytest.approx(2.40, abs=0.05)


def test_stream_ending_mid_speech_keeps_its_last_word(audio):
    """#233: Finish pressed mid-sentence must not lose the last spoken word.

    The final chunk used to be decoded with no right context, which dropped
    one or two complete words (Slurm job 13970). The reference is the same
    audio followed by silence. The reported audio length must stay what the
    client sent, not the padded length.
    """
    from conftest import nemo_path

    from dicon_serve.pipeline import Pipeline, PipelineConfig
    from dicon_serve.service.engine import AudioWork
    from dicon_serve.service.protocol import Mode
    from dicon_serve.service.real_engine import RealEngineConfig, RealStreamingEngine
    from dicon_serve.service.session import Session

    path = nemo_path()
    if not os.path.exists(path):
        pytest.skip(f"checkpoint not found: {path}")
    pipeline = Pipeline(
        PipelineConfig(nemo_path=path, threads=min(16, os.cpu_count() or 8), quantize_asr=True)
    )

    def decode(samples):
        engine = RealStreamingEngine(
            RealEngineConfig(pipeline=pipeline.cfg, max_sortformer_sessions=1, max_asr_rows=2),
            pipeline=pipeline,
        )
        session = Session("tail", "tail", Mode.MT, 2)
        engine.open(session)
        events = []
        chunk = int(0.32 * 16000)
        for offset in range(0, len(samples), chunk):
            end = min(offset + chunk, len(samples))
            work = AudioWork("tail", samples[offset:end], final=end == len(samples))
            events.extend(engine.process([work])["tail"])
        engine.close()
        words = {}
        for event in events:
            if event.kind == "final":
                words.setdefault(event.payload["speaker"], []).extend(event.payload["_words"])
        completed = next(event for event in events if event.kind == "completed")
        return words, completed.payload["audio_seconds"]

    clip = audio[: 30 * 16000]
    reference, _ = decode(np.concatenate([clip, np.zeros(3 * 16000, dtype=np.float32)]))
    # Ends inside a word that follows another word of the same speaker at
    # once, i.e. mid-sentence. One cut can happen to lose nothing; several
    # spread over the clip make the unpadded engine fail reliably.
    cuts = sorted(
        (after.start + after.end) / 2
        for words in reference.values()
        for before, after in itertools.pairwise(words)
        if before.end >= 12 and after.start - before.end <= 0.15 and after.end - after.start >= 0.3
    )
    assert len(cuts) >= 4, cuts
    lost = {}
    for cut_s in cuts[:: max(1, len(cuts) // 6)][:6]:
        words, audio_seconds = decode(clip[: int(cut_s * 16000)])
        assert audio_seconds == pytest.approx(int(cut_s * 16000) / 16000)
        for speaker, expected in reference.items():
            # Every word the reference finished well before the cut.
            wanted = [w.word for w in expected if cut_s - 10 <= w.end <= cut_s - 0.25]
            got = [w.word for w in words.get(speaker, [])][-len(wanted) - 5 :]
            matcher = difflib.SequenceMatcher(a=wanted, b=got, autojunk=False)
            found = sum(block.size for block in matcher.get_matching_blocks())
            if found < len(wanted):
                lost[round(cut_s, 2)] = (speaker, wanted[-4:], got[-4:])
    assert not lost, lost
