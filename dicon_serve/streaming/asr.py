"""Cache-aware streaming ASR, with all of a session's speakers in one batch.

Why batching matters
--------------------
A streaming step pushes only ~14 encoder frames through 750M parameters, so its
cost is dominated by fixed per-step work — streaming weights out of DRAM and
op-dispatch overhead — not by arithmetic:

    speakers   1      2      3      4      8
    step time  152ms  236    249    259    322      (fp32, Xeon 6238R, 16 threads)

The first speaker costs ~152 ms; each additional one costs 10-20 ms, because the
weights are already resident. Running N speakers as N sequential streamers pays
the fixed cost N times for nothing.

Speakers share the audio and differ only in per-batch side channels (the STNO
mask, the enrollment memory), both of which already have a batch dimension. So
batching is a *pure* performance change and the transcripts must match exactly —
`test_serving_real.py::test_batched_matches_per_speaker` asserts token-level and
timestamp-level equality. Batching also uses less memory: one cache set, not N.

Two classes here:

    BatchedDiCoNStreamer   N speakers, whole-utterance evaluation primitive.
    LiveDiCoNStreamer      one-speaker reference primitive retained for bounded-
                           buffer/equivalence tests. The network service uses
                           service.RealStreamingEngine instead.

Timestamp globalization
-----------------------
RNNT greedy hypotheses can carry chunk-local frame indices, so each step records
how many tokens/timestamps existed before it and offsets only the new ones. A
chunk-local index is always smaller than the number of frames emitted before the
step, which is the test used below.
"""

from __future__ import annotations

import time
from typing import List, Optional, Sequence

import numpy as np
import torch

from dicon_serve.streaming.alignment import StnoAligner
from dicon_serve.streaming.events import StreamResult, WordAssembler


def _configure_streaming(model, att_context_size: Optional[List[int]]):
    """Set the encoder's attention context and rebuild greedy decoding.

    Several serial streamers may share one model. Reconfiguring mutates shared state
    and switching `att_context_size` on a model mid-session yields garbage, so
    only reconfigure when the requested key actually changes.

    CUDA graphs are always disabled: they are a GPU-only optimization, and
    capturing them breaks any Python-level patching of the joint.
    """
    key = list(att_context_size) if att_context_size is not None else None
    if getattr(model, "_dicon_streaming_att", "unset") != key:
        if att_context_size is not None:
            model.encoder.set_default_att_context_size(list(att_context_size))
        model.encoder.setup_streaming_params()
        from omegaconf import OmegaConf, open_dict

        decoding_cfg = OmegaConf.create(OmegaConf.to_container(model.cfg.decoding))
        with open_dict(decoding_cfg):
            decoding_cfg.greedy.use_cuda_graph_decoder = False
        model.change_decoding_strategy(decoding_cfg)
        model._dicon_streaming_att = key

    strategy = str(getattr(model.cfg.decoding, "strategy", "greedy_batch"))
    if not strategy.startswith("greedy"):
        # RNNT beam search is non-functional on this checkpoint (7.93 -> 77.85
        # cpWER when it was tried) and there is no reason to reach for it.
        raise ValueError(f"streaming requires greedy decoding, got {strategy!r}")


def _as_list(x):
    return x.tolist() if torch.is_tensor(x) else list(x)


def _timestamps(hyp):
    ts = hyp.timestamp
    if isinstance(ts, dict):  # some decoders store {'timestep': [...]}
        ts = ts.get("timestep", [])
    return _as_list(ts)


def _cfg_value(value):
    """Streaming config fields are (first_chunk, steady_state) pairs."""
    return value[1] if isinstance(value, (list, tuple)) else value


class BatchedDiCoNStreamer:
    """One cache-aware streaming session covering N target speakers.

    st = BatchedDiCoNStreamer(model, att_context_size=[70, 13])
    st.set_enrollments([alice_wav, None, carol_wav])   # None == no enrollment
    results = st.stream_utterance(audio, stno_stack)   # stno: (N, 4, T_enc)
    """

    def __init__(self, model, att_context_size: Optional[List[int]] = None, device: str = "cpu"):
        self.model = model.to(device).eval()
        self.device = device
        _configure_streaming(model, att_context_size)
        self.streaming_cfg = model.encoder.streaming_cfg
        self.aligner = StnoAligner.from_model(model)
        self.mel_hop_seconds = self.aligner.hop_samples / self.aligner.sample_rate
        self._enroll_state = None
        self.reset(1)

    # ------------------------------------------------------------------ state

    def reset(self, batch_size: int):
        self.batch = batch_size
        (self.cache_ch, self.cache_t, self.cache_ch_len) = (
            self.model.encoder.get_initial_cache_state(batch_size=batch_size)
        )
        self.prev_hyps = None
        self.emitted_frames = 0
        self.consumed_seconds = 0.0
        self.assemblers = [WordAssembler(self.aligner.frame_seconds) for _ in range(batch_size)]
        self.model.clear_stno()
        self.wallclock = 0.0
        self.encoder_wall = 0.0
        self.decoder_wall = 0.0
        # Per-step timings. Cache-aware streaming is supposed to cost the same
        # for step 1 and step 1000; if these drift upward the session has
        # unbounded state somewhere and long audio will degrade.
        self.step_times: List[tuple] = []

    # ------------------------------------------------------------- enrollment

    def set_enrollments(self, enrollments: Sequence[Optional[np.ndarray]]):
        """Compute every speaker's enrollment memory in one encoder pass.

        `None` (or an empty array) means "no enrollment" for that speaker; it is
        encoded as length 0, which the model's `active` mask turns into an inert
        cross-attention for that batch element.
        """
        if getattr(self.model, "enroll_blocks", None) is None:
            self._enroll_state = None
            return
        if all(e is None or len(e) == 0 for e in enrollments):
            self._enroll_state = None
            self.model.clear_enrollment_memory()
            return

        lens = [0 if e is None else len(e) for e in enrollments]
        width = max(max(lens), self.aligner.sample_rate)  # >= 1 s so the encoder is happy
        batch = torch.zeros(len(enrollments), width, dtype=torch.float32, device=self.device)
        for i, e in enumerate(enrollments):
            if e is not None and len(e):
                batch[i, : len(e)] = torch.as_tensor(e, dtype=torch.float32, device=self.device)
        lens_t = torch.tensor(lens, dtype=torch.long, device=self.device)
        self._enroll_state = self.model.compute_enrollment_memories(batch, lens_t)

    def _install_enrollment(self):
        if getattr(self.model, "enroll_blocks", None) is None:
            return
        if self._enroll_state is not None:
            self.model.set_enrollment_memories(*self._enroll_state)
        else:
            self.model.clear_enrollment_memory()

    # -------------------------------------------------------------- one step

    @torch.inference_mode()
    def _step(self, mel_chunk, mel_chunk_len, is_last: bool, audio_time_consumed: float):
        t0 = time.perf_counter()
        encoded, encoded_len, self.cache_ch, self.cache_t, self.cache_ch_len = (
            self.model.encoder.cache_aware_stream_step(
                processed_signal=mel_chunk,
                processed_signal_length=mel_chunk_len,
                cache_last_channel=self.cache_ch,
                cache_last_time=self.cache_t,
                cache_last_channel_len=self.cache_ch_len,
                keep_all_outputs=is_last,
            )
        )
        t1 = time.perf_counter()

        n_tok_prev = (
            [0] * self.batch
            if self.prev_hyps is None
            else [len(_as_list(h.y_sequence)) for h in self.prev_hyps]
        )
        n_ts_prev = (
            [0] * self.batch
            if self.prev_hyps is None
            else [len(_timestamps(h)) for h in self.prev_hyps]
        )

        # Greedy decoding both accepts and REQUIRES the partial hypotheses:
        # passing None restarts each hypothesis, which discards decoder state
        # and silently reverts timestamps from global to chunk-local. The
        # symptom is repeated tokens and timestamps running past the audio.
        best_hyps = self.model.decoding.rnnt_decoder_predictions_tensor(
            encoder_output=encoded,
            encoded_lengths=encoded_len,
            return_hypotheses=True,
            partial_hypotheses=self.prev_hyps,
        )
        self.prev_hyps = best_hyps
        t2 = time.perf_counter()
        self.encoder_wall += t1 - t0
        self.decoder_wall += t2 - t1
        self.wallclock += t2 - t0
        self.step_times.append((t1 - t0, t2 - t1))

        for b, hyp in enumerate(best_hyps):
            new_tokens = _as_list(hyp.y_sequence)[n_tok_prev[b] :]
            new_ts = _timestamps(hyp)[n_ts_prev[b] :]
            pieces = self.model.tokenizer.ids_to_tokens([int(t) for t in new_tokens])
            for piece, ts in zip(pieces, new_ts):
                g = int(ts)
                if g < self.emitted_frames:  # chunk-local index -> globalize
                    g += self.emitted_frames
                self.assemblers[b].add(piece, g, audio_time_consumed)

        self.emitted_frames += int(encoded_len[0])
        self.consumed_seconds = audio_time_consumed

    # ------------------------------------------------------- whole utterance

    @torch.inference_mode()
    def stream_utterance(self, audio: np.ndarray, stno: np.ndarray) -> List[StreamResult]:
        """audio: (Ns,) float32 @16 kHz, shared by every speaker.
        stno: (N, 4, T_enc) — one mask per target speaker.
        Returns one StreamResult per speaker, in the same order.

        The audio is preprocessed once and mel frames are sliced per chunk,
        exactly as NeMo's `CacheAwareStreamingAudioBuffer` does. This is the
        protocol NVIDIA uses to report streaming WER, and it makes streaming
        outputs encoder-equivalent to offline ones at the same att_context_size.
        """
        stno = np.asarray(stno, dtype=np.float32)
        audio = np.asarray(audio, dtype=np.float32)
        if audio.ndim != 1 or audio.size == 0:
            raise ValueError(f"audio must be a non-empty mono waveform, got {audio.shape}")
        if stno.ndim != 3 or stno.shape[0] == 0 or stno.shape[1] != 4:
            raise ValueError(f"stno must be non-empty (N,4,T), got {stno.shape}")
        n_spk = stno.shape[0]
        expected_t = self.aligner.enc_len(len(audio))
        if stno.shape[2] != expected_t:
            raise ValueError(f"stno T {stno.shape[2]} != enc_len {expected_t}")
        if not np.isfinite(audio).all() or not np.isfinite(stno).all():
            raise ValueError("audio and stno must contain only finite values")

        self.reset(batch_size=n_spk)

        sig = torch.as_tensor(audio, dtype=torch.float32, device=self.device).unsqueeze(0)
        sig_len = torch.tensor([sig.shape[1]], device=self.device)
        # Mel is identical for every speaker -> compute once, then broadcast.
        mel, mel_len = self.model.preprocessor(input_signal=sig, length=sig_len)
        total_mel = int(mel_len[0])
        mel = mel.expand(n_spk, -1, -1)

        self.model.set_stno_buffer(torch.as_tensor(stno, dtype=torch.float32, device=self.device))
        self._install_enrollment()

        cfg = self.streaming_cfg
        chunk_size = _cfg_value(cfg.chunk_size)
        shift_size = _cfg_value(cfg.shift_size)
        pre_cache = _cfg_value(cfg.pre_encode_cache_size)

        idx, first = 0, True
        while idx < total_mel:
            # pad_and_drop_preencoded convention: the first chunk gets a zero
            # pre-encode cache, so drop_extra_pre_encoded removes zero-derived
            # frames and the streaming chunk grid aligns with an offline forward
            # from global frame 0.
            if first:
                pad = mel.new_zeros(n_spk, mel.shape[1], pre_cache)
                chunk = torch.cat([pad, mel[:, :, :chunk_size]], dim=-1)
                valid = pre_cache + min(total_mel, chunk_size)
            else:
                start = idx - pre_cache
                chunk = mel[:, :, start : idx + chunk_size]
                valid = min(total_mel, idx + chunk_size) - start
            chunk = chunk.contiguous()
            chunk_len = torch.full((n_spk,), valid, dtype=torch.long, device=self.device)
            is_last = idx + shift_size >= total_mel
            audio_time = min(
                (idx + chunk_size) * self.mel_hop_seconds, len(audio) / self.aligner.sample_rate
            )
            self._step(chunk, chunk_len, is_last, audio_time)
            idx += shift_size
            first = False

        results = [StreamResult(words=a.finish(self.consumed_seconds)) for a in self.assemblers]
        self.model.clear_stno()
        return results

    # ------------------------------------------------------------------ stats

    @property
    def rtf(self) -> float:
        """Wall time over audio seconds, for ALL speakers combined."""
        return self.wallclock / max(self.consumed_seconds, 1e-9)

    def timing(self) -> dict:
        audio = max(self.consumed_seconds, 1e-9)
        return {
            "n_speakers": self.batch,
            "audio_s": round(self.consumed_seconds, 2),
            "encoder_s": round(self.encoder_wall, 2),
            "decoder_s": round(self.decoder_wall, 2),
            "total_s": round(self.wallclock, 2),
            "rtf_total": round(self.wallclock / audio, 4),
            "rtf_per_speaker": round(self.wallclock / audio / max(self.batch, 1), 4),
            "encoder_frac": round(self.encoder_wall / max(self.wallclock, 1e-9), 3),
        }


class LiveDiCoNStreamer(BatchedDiCoNStreamer):
    """Reference single-speaker streamer for tests, not the socket service.

        st = LiveDiCoNStreamer(model, att_context_size=[70, 13])
        st.set_enrollments([enroll_wav])
        while chunk := mic.read():
            partial = st.push(chunk, stno_chunk)     # stno_chunk: (4, k)
        final = st.finish()

    Differences from `stream_utterance`, both inherent to live operation:

    - Mel is recomputed per (pre-encode cache + chunk) window instead of once
      over the whole file, so results are exact only up to STFT edge effects at
      chunk seams (~1 mel frame).
    - Buffers are trimmed after every drain. Without that the raw-audio buffer
      grows ~230 MB per hour per session and never shrinks;
      `tests/test_serving_real.py::test_live_buffer_stays_bounded` asserts it plateaus.
    """

    def reset(self, batch_size: int = 1):
        if batch_size != 1:
            raise ValueError("LiveDiCoNStreamer handles one speaker per instance")
        super().reset(1)
        # Live mode indexes audio by ABSOLUTE sample position, but the buffer
        # only retains the still-needed tail. `_audio_offset` is how many
        # samples have been dropped off the front; `_audio_seen` is the absolute
        # total ever pushed.
        self._audio_buf = np.zeros(0, dtype=np.float32)
        self._audio_offset = 0
        self._audio_seen = 0
        self._live_mel_idx = 0
        # The STNO buffer lives on the STREAMER, not the model, so serial live
        # streamers can share one model; it is installed around each drain and
        # the consumed offset saved back. Concurrent forwards are not safe.
        self._stno_buf = None
        self._stno_off = 0

    @property
    def assembler(self) -> WordAssembler:
        return self.assemblers[0]

    def push(self, audio_chunk: np.ndarray, stno_chunk: np.ndarray) -> StreamResult:
        """Append audio (Ns,) plus its STNO frames (4, k) and run ready steps.

        `stno_chunk` must be at the encoder frame rate for the pushed span —
        12.5 Hz, i.e. one frame per 1280 samples.
        """
        audio_chunk = np.asarray(audio_chunk, dtype=np.float32)
        stno_chunk = np.asarray(stno_chunk, dtype=np.float32)
        if audio_chunk.ndim != 1:
            raise ValueError(f"audio_chunk must be one-dimensional, got {audio_chunk.shape}")
        if stno_chunk.ndim != 2 or stno_chunk.shape[0] != 4:
            raise ValueError(f"stno_chunk must be (4, T), got {stno_chunk.shape}")
        if not np.isfinite(audio_chunk).all() or not np.isfinite(stno_chunk).all():
            raise ValueError("audio_chunk and stno_chunk must contain only finite values")
        self._audio_buf = np.concatenate([self._audio_buf, audio_chunk])
        self._audio_seen += len(audio_chunk)
        chunk = torch.as_tensor(stno_chunk, dtype=torch.float32, device=self.device).unsqueeze(0)
        self._stno_buf = (
            chunk if self._stno_buf is None else torch.cat([self._stno_buf, chunk], dim=-1)
        )
        return self._drain(final=False)

    def finish(self) -> StreamResult:
        return self._drain(final=True)

    @torch.inference_mode()
    def _drain(self, final: bool) -> StreamResult:
        self.model.clear_stno()  # never inherit another stream's mask
        if self._stno_buf is not None:  # install this stream's mask state
            self.model.set_stno_buffer(self._stno_buf, self._stno_off)
        self._install_enrollment()
        cfg = self.streaming_cfg
        hop = self.aligner.hop_samples
        chunk_size = _cfg_value(cfg.chunk_size)
        shift_size = _cfg_value(cfg.shift_size)
        pre_cache = _cfg_value(cfg.pre_encode_cache_size)

        while True:
            first = self._live_mel_idx == 0
            start_mel = max(0, self._live_mel_idx - pre_cache)
            end_mel = self._live_mel_idx + chunk_size
            need_samples = end_mel * hop + self.aligner.n_fft
            have = self._audio_seen
            if need_samples > have and not final:
                break
            if self._live_mel_idx * hop >= have and final:
                break

            lo = start_mel * hop - self._audio_offset  # -> offsets into the tail
            hi = min(end_mel * hop, have) - self._audio_offset
            if lo < 0:
                raise RuntimeError(
                    f"live buffer trimmed too aggressively: need sample "
                    f"{start_mel * hop} but buffer starts at {self._audio_offset}"
                )
            seg = self._audio_buf[lo:hi]
            if len(seg) == 0:
                break
            sig = torch.as_tensor(seg, dtype=torch.float32, device=self.device).unsqueeze(0)
            sig_len = torch.tensor([sig.shape[1]], device=self.device)
            mel, mel_len = self.model.preprocessor(input_signal=sig, length=sig_len)
            mel = mel[:, :, : int(mel_len[0])]
            if first:  # pad_and_drop_preencoded convention
                mel = torch.cat([mel.new_zeros(1, mel.shape[1], pre_cache), mel], dim=-1)
                mel_len = mel_len + pre_cache
            is_last = final and (end_mel * hop >= have)
            audio_time = min(end_mel * hop, have) / self.aligner.sample_rate
            self._step(mel, mel_len, is_last, audio_time)
            self._live_mel_idx += shift_size
            if is_last:
                break

        if self._stno_buf is not None:  # save back the consumed offset
            self._stno_off = self.model._stno_offset

        # Release audio and mask state no future step can reach. The earliest
        # sample a later step reads is (live_mel_idx - pre_cache) * hop; keep one
        # n_fft of extra history so the STFT window is never clipped.
        # .copy()/.contiguous() matter: a bare slice is a view and would keep the
        # original full-length allocation alive, defeating the trim.
        keep_from = max(0, (self._live_mel_idx - pre_cache) * hop - self.aligner.n_fft)
        if keep_from > self._audio_offset:
            self._audio_buf = self._audio_buf[keep_from - self._audio_offset :].copy()
            self._audio_offset = keep_from
        if self._stno_buf is not None and self._stno_off > 0:
            self._stno_buf = self._stno_buf[..., self._stno_off :].contiguous()
            self._stno_off = 0
        self.model.clear_stno()

        words = (
            self.assembler.finish(self.consumed_seconds) if final else list(self.assembler.words)
        )
        return StreamResult(words=words, partial_tokens=self.assembler.open_pieces)
