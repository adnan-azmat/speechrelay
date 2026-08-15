"""Network/session/scheduler tests with no model checkpoint."""

import asyncio
import base64
import concurrent.futures
import io
import threading
from collections import OrderedDict
from collections import deque
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
import torch
from fastapi.testclient import TestClient

from dicon_serve.service.app import create_app
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import AudioWork, EchoEngine
from dicon_serve.service.errors import InvalidRequest, NotReady, Overloaded
from dicon_serve.service.metrics import Metrics
from dicon_serve.service.protocol import Mode, SessionCreate
from dicon_serve.service.real_engine import (
    RealStreamingEngine,
    _Transcript,
    _update_activity_window,
)
from dicon_serve.service.scheduler import (
    Scheduler,
    _Command,
    _Kind,
    _OutboundMailbox,
    decode_audio_b64,
)
from dicon_serve.service.session import Session, SessionState
from dicon_serve.service.speaker import SpeakerCountSelector, TargetSlotMatcher
from dicon_serve.streaming.asr_batch import RowRef
from dicon_serve.streaming.timeline import FloatAudioRing, ProbabilityRing


def test_session_lifecycle_rejects_skips_and_terminal_reuse():
    session = Session("s", "r", Mode.MT, "auto")
    with pytest.raises(ValueError, match="illegal"):
        session.transition(SessionState.STREAMING)
    for state in (SessionState.READY, SessionState.STREAMING,
                  SessionState.FLUSHING, SessionState.COMPLETED):
        session.transition(state)
    assert session.state.terminal
    with pytest.raises(ValueError, match="illegal"):
        session.transition(SessionState.CANCELLED)


def test_asr_forward_ceiling_is_separate_from_admission_budget():
    config = ServiceConfig()
    assert config.max_asr_batch_rows == 2
    assert config.max_asr_rows == 16
    with pytest.raises(ValueError, match="batch"):
        ServiceConfig(max_asr_rows=2, max_asr_batch_rows=3)


def test_speaker_count_is_downstream_stable_and_late_speaker_can_replace():
    selector = SpeakerCountSelector(2, min_evidence_frames=2, release_frames=3,
                                    replacement_margin_frames=2)
    first = np.array([[.9, .8, 0, 0], [.9, .8, 0, 0]], dtype=np.float32)
    assert selector.update(first) == (0, 1)
    # A brief third speaker does not immediately evict either identity.
    assert selector.update(np.array([[0, .8, .9, 0]], dtype=np.float32)) == (0, 1)
    late = np.array([[0, .8, .9, 0]] * 5, dtype=np.float32)
    assert selector.update(late) == (1, 2)


def test_auto_speaker_count_admits_evidence_without_four_row_floor():
    selector = SpeakerCountSelector("auto", min_evidence_frames=2)
    probs = np.array([[.9, 0, 0, 0], [.9, 0, 0, 0]], dtype=np.float32)
    assert selector.update(probs) == (0,)


def test_target_activity_does_not_accumulate_sparse_leakage_forever():
    activity = deque()
    for _ in range(20):
        assert not _update_activity_window(
            activity, np.array([True, False, False, False]), required=5)
    assert _update_activity_window(activity, np.ones(5, dtype=bool), required=5)


def test_exact_enrollment_cache_skips_repeat_model_setup():
    class Streamer:
        def __init__(self):
            self.calls = 0
            self._enroll_state = None

        def set_enrollments(self, _audio):
            assert torch.is_inference_mode_enabled()
            self.calls += 1
            self._enroll_state = ({0: np.array([self.calls])}, None, None)

    class Diarizer:
        def __init__(self):
            self.prime_calls = 0
            self.restore_calls = 0

        def prime_session_audio(self, _session_id, _audio, *, chunk_len=None):
            assert torch.is_inference_mode_enabled()
            self.prime_calls += 1
            assert chunk_len == 12
            return 2

        def snapshot_session_state(self, _session_id):
            return {"snapshot": np.array([self.prime_calls])}

        def restore_session_state(self, _session_id, snapshot):
            self.restore_calls += 1
            assert snapshot["snapshot"][0] == 1

    streamer = Streamer()
    diarizer = Diarizer()
    engine = object.__new__(RealStreamingEngine)
    engine.config = SimpleNamespace(
        enrollment_cache_entries=2, target_prefill_seconds=1,
        target_prefill_gap_seconds=1, target_prefill_chunk_frames=12)
    engine.pipeline = SimpleNamespace(
        streamer=streamer,
        model=SimpleNamespace(clear_enrollment_memory=lambda: None))
    engine.diarizer = diarizer
    engine._enroll_phase_s = {"asr_memory": 0.0, "sortformer_prefill": 0.0}
    engine._enroll_worst_s = {"asr_memory": 0.0, "sortformer_prefill": 0.0}
    engine._enrollment_cache = OrderedDict()
    engine._enrollment_cache_hits = 0
    engine._enrollment_cache_misses = 0
    audio = np.arange(16_000, dtype=np.float32)

    first = SimpleNamespace(session_id="first", enrollment_audio=None,
                            enrollment_state=None, target_slot=None)
    engine.sessions = {"first": first}
    engine.enroll(SimpleNamespace(session_id="first"), audio)
    assert streamer.calls == diarizer.prime_calls == 1
    assert engine._enrollment_cache_misses == 1

    second = SimpleNamespace(session_id="second", enrollment_audio=None,
                             enrollment_state=None, target_slot=None)
    engine.sessions = {"second": second}
    engine.enroll(SimpleNamespace(session_id="second"), audio.copy())
    assert streamer.calls == diarizer.prime_calls == 1
    assert diarizer.restore_calls == engine._enrollment_cache_hits == 1
    assert second.target_slot == 2
    assert engine._enroll_phase_s == {"asr_memory": 0.0, "sortformer_prefill": 0.0}

    # The wide cadence is accuracy-qualified only for a full target-prefill
    # window. A shorter, different enrollment must miss the exact cache and
    # retain Sortformer's ordinary live cadence (chunk_len=None).
    diarizer.prime_session_audio = lambda _sid, _audio, *, chunk_len=None: (
        setattr(diarizer, "short_chunk_len", chunk_len) or 3)
    short = SimpleNamespace(session_id="short", enrollment_audio=None,
                            enrollment_state=None, target_slot=None)
    engine.sessions = {"short": short}
    engine.enroll(SimpleNamespace(session_id="short"),
                  np.arange(8_000, dtype=np.float32))
    assert diarizer.short_chunk_len is None
    assert engine._enrollment_cache_misses == 2


def test_model_owner_entry_points_run_in_inference_mode():
    for name in ("warmup", "open", "enroll", "process"):
        assert hasattr(getattr(RealStreamingEngine, name), "__wrapped__"), name

    engine = object.__new__(RealStreamingEngine)
    engine.config = SimpleNamespace(slot_min_evidence_frames=2)
    engine.sessions = {}
    engine._generation = 0
    engine.diarizer = SimpleNamespace(add_session=lambda _sid: (
        pytest.fail("open ran outside inference mode")
        if not torch.is_inference_mode_enabled() else None))
    session = Session("s", "r", Mode.MT, 1)
    engine.open(session)

    def no_progress(*_args):
        assert torch.is_inference_mode_enabled()
        return False

    engine._diarizer_round = no_progress
    engine._asr_round = no_progress
    engine._finish_if_ready = lambda *_args: None
    engine._trim = lambda *_args: None
    engine._process_wall_s = 0.0
    engine._audio_s = 0.0
    engine._max_audio_buffer_samples = 0
    assert engine.process([]) == {"s": []}


def test_process_reuses_diar_features_but_releases_old_asr_windows():
    engine = object.__new__(RealStreamingEngine)
    engine.sessions = {}
    engine._process_wall_s = 0.0
    engine._audio_s = 0.0
    engine._max_audio_buffer_samples = 0
    diar_caches, asr_caches = [], []

    def diar_round(_events, cache):
        diar_caches.append(cache)
        return False

    def asr_round(_events, cache):
        asr_caches.append(cache)
        return len(asr_caches) < 3

    engine._diarizer_round = diar_round
    engine._asr_round = asr_round
    engine._finish_if_ready = lambda *_args: None
    engine._trim = lambda *_args: None
    engine.process([])

    assert len(diar_caches) == len(asr_caches) == 3
    assert all(cache is diar_caches[0] for cache in diar_caches)
    assert len({id(cache) for cache in asr_caches}) == 3


def test_final_flush_stall_fails_only_the_incomplete_session():
    engine = object.__new__(RealStreamingEngine)
    audio = FloatAudioRing()
    state = SimpleNamespace(
        session_id="stalled", generation=1, audio=audio,
        diar_final=False, diar_done=False, rows={},
        enrollment_audio=None, enrollment_state=None)
    healthy = SimpleNamespace(
        session_id="healthy", generation=2, audio=FloatAudioRing(),
        diar_final=False, diar_done=True, rows={},
        enrollment_audio=None, enrollment_state=None)
    engine.sessions = {"stalled": state, "healthy": healthy}
    engine._process_wall_s = engine._audio_s = 0.0
    engine._max_audio_buffer_samples = 0
    engine._diarizer_round = lambda *_args: False
    engine._asr_round = lambda *_args: False
    removed_diar = []
    removed_asr = []
    engine.diarizer = SimpleNamespace(remove_session=removed_diar.append)
    engine.asr = SimpleNamespace(
        remove_session=lambda session_id, generation: removed_asr.append(
            (session_id, generation)))
    engine._finish_if_ready = lambda *_args: None
    trimmed = []
    engine._trim = lambda item: trimmed.append(item.session_id)

    events = engine.process([
        AudioWork("stalled", np.zeros(160, dtype=np.float32), final=True),
        AudioWork("healthy", np.zeros(160, dtype=np.float32), final=True),
    ])

    assert [(event.kind, event.payload.get("reason"))
            for event in events["stalled"]] == [("error", None), ("completed", "failed")]
    assert "stalled without progress" in events["stalled"][0].payload["message"]
    assert events["healthy"] == []
    assert engine.sessions == {"healthy": healthy}
    assert removed_diar == ["stalled"]
    assert removed_asr == [("stalled", 1)]
    assert trimmed == ["healthy"]


def test_final_flush_accepts_exact_boundary_completion_without_a_forward():
    engine = object.__new__(RealStreamingEngine)
    audio = FloatAudioRing()
    state = SimpleNamespace(
        session_id="s", generation=1, audio=audio,
        diar_final=False, diar_done=False, rows={},
        enrollment_audio=None, enrollment_state=None)
    engine.sessions = {"s": state}
    engine._process_wall_s = engine._audio_s = 0.0
    engine._max_audio_buffer_samples = 0

    def finish_boundary(*_args):
        state.diar_done = True
        return False

    engine._diarizer_round = finish_boundary
    engine._asr_round = lambda *_args: False
    engine._finish_if_ready = lambda *_args: None
    engine._trim = lambda *_args: None

    assert engine.process([
        AudioWork("s", np.zeros(160, dtype=np.float32), final=True)
    ]) == {"s": []}


def test_final_flush_safety_limit_fails_the_session_without_raising():
    engine = object.__new__(RealStreamingEngine)
    audio = FloatAudioRing()
    state = SimpleNamespace(
        session_id="s", generation=1, audio=audio,
        diar_final=False, diar_done=False, rows={},
        enrollment_audio=None, enrollment_state=None)
    engine.sessions = {"s": state}
    engine._process_wall_s = engine._audio_s = 0.0
    engine._max_audio_buffer_samples = 0
    rounds = 0

    def progress(*_args):
        nonlocal rounds
        rounds += 1
        return True

    engine._diarizer_round = progress
    engine._asr_round = lambda *_args: False
    engine.diarizer = SimpleNamespace(remove_session=lambda *_args: None)
    engine.asr = SimpleNamespace(remove_session=lambda *_args: None)
    engine._finish_if_ready = lambda *_args: None
    engine._trim = lambda *_args: None

    events = engine.process([
        AudioWork("s", np.zeros(160, dtype=np.float32), final=True)
    ])
    assert [event.kind for event in events["s"]] == ["error", "completed"]
    assert "exceeded the safety limit" in events["s"][0].payload["message"]
    assert events["s"][1].payload["reason"] == "failed"
    assert rounds == 10_000


def test_process_local_diar_features_are_bit_exact_and_preprocessed_once():
    class DiarModel:
        def __init__(self):
            self.calls = 0

        def process_signal(self, *, audio_signal, audio_signal_length):
            self.calls += 1
            return audio_signal.unsqueeze(1), audio_signal_length

    model = DiarModel()
    engine = object.__new__(RealStreamingEngine)
    engine.pipeline = SimpleNamespace(
        aligner=SimpleNamespace(hop_samples=1), cfg=SimpleNamespace(device="cpu"))
    engine.diarizer = SimpleNamespace(model=model)
    states = []
    for sid, width in (("a", 7), ("b", 5)):
        audio = FloatAudioRing()
        audio.append(np.arange(width, dtype=np.float32))
        states.append(SimpleNamespace(
            session_id=sid, audio=audio, diar_mel_offset=0))

    reference = engine._diar_features(states)
    cache = {}
    first = engine._diar_features(states, cache)
    second = engine._diar_features(states, cache)

    assert model.calls == 2  # reference once, then only the first cached call
    for expected, cached, reused in zip(reference, first, second):
        torch.testing.assert_close(cached[0], expected[0], rtol=0, atol=0)
        torch.testing.assert_close(reused[0], expected[0], rtol=0, atol=0)
        assert cached[1] == reused[1] == expected[1]


def test_aligned_speaker_rows_share_bit_exact_asr_preprocessing():
    class Preprocessor:
        def __init__(self):
            self.calls = 0

        def __call__(self, *, input_signal, length):
            self.calls += 1
            # Deterministic two-bin mel with no padding-sensitive operation.
            return torch.stack((input_signal, input_signal + 1), dim=1), length

    preprocessor = Preprocessor()
    engine = object.__new__(RealStreamingEngine)
    streaming_cfg = SimpleNamespace(chunk_size=8, pre_encode_cache_size=2)
    engine.asr = SimpleNamespace(
        model=SimpleNamespace(encoder=SimpleNamespace(streaming_cfg=streaming_cfg)))
    engine.pipeline = SimpleNamespace(
        cfg=SimpleNamespace(device="cpu", diar_mask_mode="hard"),
        aligner=SimpleNamespace(hop_samples=1, n_fft=0, subsampling_factor=8),
        model=SimpleNamespace(preprocessor=preprocessor))
    audio = FloatAudioRing()
    audio.append(np.arange(8, dtype=np.float32))
    probabilities = ProbabilityRing()
    values = np.zeros((8, 4), dtype=np.float32)
    values[:, :2] = .75
    probabilities.append(values)
    state = SimpleNamespace(
        session_id="s", audio=audio, probabilities=probabilities,
        diar_done=False, diar_final=False, mode=Mode.MT)
    rows = [
        _Transcript(RowRef("s", 1, slot), mel_index=0, frame_cursor=0)
        for slot in (0, 1)
    ]

    reference = [engine._prepare_asr_work(state, row) for row in rows]
    cache = {}
    shared = [engine._prepare_asr_work(state, row, cache) for row in rows]

    assert preprocessor.calls == 3  # two old-path calls, one shared call
    for expected, actual in zip(reference, shared):
        assert expected is not None and actual is not None
        torch.testing.assert_close(actual.mel, expected.mel, rtol=0, atol=0)
        torch.testing.assert_close(actual.stno, expected.stno, rtol=0, atol=0)
        assert actual.mel_length == expected.mel_length


def test_fixed_count_replacement_releases_committed_row_before_admission():
    class Rows:
        def __init__(self):
            self.added = []
            self.removed = []

        def add_row(self, row, enrollment=None):
            self.added.append(row)

        def remove_row(self, row):
            self.removed.append(row)

    engine = object.__new__(RealStreamingEngine)
    engine.asr = Rows()
    engine.config = SimpleNamespace(slot_preroll_frames=25)
    engine.diarizer = SimpleNamespace(diarizer=SimpleNamespace(subsampling=8))
    old = _Transcript(
        RowRef("s", 1, 0), 0, 0,
        words=[SimpleNamespace(word="committed")],
        published_words=1, open_word="unfinished",
    )
    state = SimpleNamespace(
        session_id="s", generation=1, rows={0: old},
        selector=SimpleNamespace(expected=1),
        probabilities=SimpleNamespace(start=0, end=50),
        audio=SimpleNamespace(end=32_000),
    )
    events = []
    engine._sync_mt_rows(state, {1}, events)
    assert set(state.rows) == {1}
    assert engine.asr.removed == [old.row]
    assert [event.kind for event in events] == ["final", "speaker", "speaker"]
    assert events[0].payload["text"] == "committed"


def _partial(speaker: str, stable: int, appended: list[str], open_word: str = "",
             revision: int = 0) -> dict:
    return {"type": "transcript.partial", "speaker": speaker, "revision": revision,
            "stable_prefix_words": stable, "appended": appended,
            "open_word": open_word, "audio_end_s": 1.0}


def _fill_mailbox(mailbox: _OutboundMailbox, count: int) -> None:
    for index in range(count):
        mailbox.put({"type": "speaker.update", "speaker": f"filler_{index}"})


def test_partial_payload_does_not_grow_with_transcript_length():
    """A partial carries one step of words, not the whole session so far."""
    transcript = _Transcript(
        RowRef("s", 1, 0), 0, 0,
        words=[SimpleNamespace(word=f"w{index}") for index in range(5_000)],
        published_words=5_000)
    delta = transcript.commit([SimpleNamespace(word="hello")], "wor")
    assert delta["stable_prefix_words"] == 5_000
    assert delta["appended"] == ["hello"]
    assert delta["open_word"] == "wor"
    assert transcript.published_words == 5_001
    assert len(str(delta)) < 200
    # A step that decodes nothing new costs no event at all.
    assert transcript.commit([], "wor") is None
    # Growing the in-flight word alone is a revision with no committed words.
    assert transcript.commit([], "word")["appended"] == []


def test_coalescing_a_partial_concatenates_committed_words():
    """Deltas must merge; replacing one would silently delete committed words."""
    loop = asyncio.new_event_loop()
    try:
        mailbox = _OutboundMailbox(loop, limit=4)
        _fill_mailbox(mailbox, 3)
        assert mailbox.put(_partial("speaker_0", 0, ["alpha"], "be", revision=1)) == "accepted"
        assert mailbox.put(_partial("speaker_0", 1, ["beta"], "ga", revision=2)) == "coalesced"
        assert mailbox.put(_partial("speaker_0", 2, ["gamma"], "", revision=3)) == "coalesced"
        merged = [item for item in mailbox._items
                  if item["type"] == "transcript.partial"][0]
        assert merged["stable_prefix_words"] == 0
        assert merged["appended"] == ["alpha", "beta", "gamma"]
        assert merged["open_word"] == ""
        assert merged["revision"] == 3
    finally:
        loop.close()


def test_a_gapped_partial_is_reported_rather_than_merged_wrongly():
    loop = asyncio.new_event_loop()
    try:
        mailbox = _OutboundMailbox(loop, limit=2)
        _fill_mailbox(mailbox, 1)
        mailbox.put(_partial("speaker_0", 0, ["alpha"]))
        # stable_prefix_words 7 cannot follow a delta that ended at word 1.
        assert mailbox.put(_partial("speaker_0", 7, ["theta"])) == "dropped"
        kept = [item for item in mailbox._items
                if item["type"] == "transcript.partial"][0]
        assert kept["stable_prefix_words"] == 7
    finally:
        loop.close()


def test_reclaiming_a_partial_for_an_essential_event_merges_it_forward():
    loop = asyncio.new_event_loop()
    try:
        mailbox = _OutboundMailbox(loop, limit=3)
        mailbox.put(_partial("speaker_0", 0, ["alpha"], revision=1))
        mailbox.put(_partial("speaker_0", 1, ["beta"], revision=2))
        mailbox.put({"type": "speaker.update", "speaker": "speaker_0"})
        assert mailbox.put({"type": "transcript.final", "speaker": "speaker_0"}) == "accepted"
        partials = [item for item in mailbox._items
                    if item["type"] == "transcript.partial"]
        assert len(partials) == 1
        assert partials[0]["stable_prefix_words"] == 0
        assert partials[0]["appended"] == ["alpha", "beta"]
    finally:
        loop.close()


def test_target_match_requires_score_margin_and_hysteresis_then_rematches():
    matcher = TargetSlotMatcher(np.array([1.0, 0.0]), accept=.7, reject=.3,
                                margin=.1, lock_updates=2, rematch_updates=2)
    ambiguous = {0: np.array([1.0, 0.0]), 1: np.array([.99, .01])}
    assert not matcher.update(ambiguous).locked
    clear = {0: np.array([1.0, 0.0]), 1: np.array([0.0, 1.0])}
    assert not matcher.update(clear).locked
    assert matcher.update(clear).locked
    switched = {0: np.array([0.0, 1.0]), 1: np.array([1.0, 0.0])}
    assert matcher.update(switched).slot == 0       # first bad update: hold lock
    assert not matcher.update(switched).locked      # unlock before accepting new target


def test_metrics_are_prometheus_compatible_and_do_not_label_sessions():
    metrics = Metrics()
    metrics.inc("sessions_created")
    metrics.set("active_sessions", 2)
    metrics.observe_latency("partial_latency_seconds", .2)
    text = metrics.render()
    assert "dicon_sessions_created_total 1.0" in text
    assert 'dicon_partial_latency_seconds_bucket{le="0.25"} 1' in text
    assert "session_id" not in text


def test_scheduler_batches_staggered_sessions_and_cleans_up_cancellation():
    async def scenario():
        engine = EchoEngine()
        scheduler = Scheduler(lambda: engine, ServiceConfig(batch_wait_ms=20, max_sessions=2))
        await scheduler.start()
        try:
            a, b = await asyncio.gather(
                scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1)),
                scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1)),
            )
            await asyncio.gather(scheduler.start_stream(a.session_id),
                                 scheduler.start_stream(b.session_id))
            pcm = np.zeros(1600, dtype="<i2").tobytes()
            await asyncio.gather(scheduler.push_pcm(a.session_id, pcm),
                                 scheduler.push_pcm(b.session_id, pcm))
            assert any(set(batch) == {a.session_id, b.session_id} for batch in engine.batches)
            await scheduler.cancel(a.session_id)
            assert a.session_id in engine.cancelled
            stats = await scheduler.stats()
            assert stats["active_sessions"] == 1
        finally:
            await scheduler.shutdown()
    asyncio.run(scenario())


def test_cancel_waits_for_the_model_owner_call_to_finish():
    class BlockingEngine(EchoEngine):
        def __init__(self):
            super().__init__()
            self.entered = threading.Event()
            self.release = threading.Event()
            self.order = []

        def process(self, work):
            self.order.append("process-entered")
            self.entered.set()
            assert self.release.wait(1)
            result = super().process(work)
            self.order.append("process-finished")
            return result

        def cancel(self, session_id):
            self.order.append("cancelled")
            super().cancel(session_id)

    async def scenario():
        engine = BlockingEngine()
        scheduler = Scheduler(lambda: engine, ServiceConfig(batch_wait_ms=1))
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(
                mode=Mode.MT, expected_num_speakers=1))
            await scheduler.start_stream(accepted.session_id)
            await scheduler.next_event(accepted.session_id)
            push = asyncio.create_task(scheduler.push_pcm(
                accepted.session_id, np.zeros(1600, dtype="<i2").tobytes()))
            assert await asyncio.to_thread(engine.entered.wait, 1)
            cancel = asyncio.create_task(scheduler.cancel(accepted.session_id))
            await asyncio.sleep(.02)
            assert not cancel.done()
            engine.release.set()
            await push
            await cancel
            assert engine.order == ["process-entered", "process-finished", "cancelled"]
        finally:
            engine.release.set()
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_scheduler_delivers_residual_events_for_session_outside_current_cohort():
    class ResidualEngine(EchoEngine):
        def process(self, work):
            result = super().process(work)
            current = {item.session_id for item in work}
            for session_id, samples in self.sessions.items():
                if session_id not in current:
                    result[session_id] = [SimpleNamespace(kind="partial", payload={
                        "speaker": "speaker_0", "appended": ["residual"],
                        "open_word": "", "revision": 1,
                        "stable_prefix_words": 0, "audio_end_s": samples / 16_000,
                    })]
            return result

    async def scenario():
        scheduler = Scheduler(ResidualEngine, ServiceConfig(batch_wait_ms=1))
        await scheduler.start()
        try:
            a = await scheduler.create(SessionCreate(mode=Mode.MT))
            b = await scheduler.create(SessionCreate(mode=Mode.MT))
            await scheduler.start_stream(a.session_id)
            await scheduler.start_stream(b.session_id)
            await scheduler.next_event(a.session_id)  # streaming state
            await scheduler.next_event(b.session_id)
            await scheduler.push_pcm(a.session_id, np.zeros(1600, dtype="<i2").tobytes())
            residual = await scheduler.next_event(b.session_id, timeout=.5)
            assert residual["type"] == "transcript.partial"
            assert residual["appended"] == ["residual"]
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_batched_inference_failure_marks_worker_unready_and_fails_cohort():
    class FailingBatch(EchoEngine):
        def process(self, work):
            raise RuntimeError("injected model failure")

    async def scenario():
        engine = FailingBatch()
        scheduler = Scheduler(lambda: engine, ServiceConfig(batch_wait_ms=20))
        await scheduler.start()
        try:
            sessions = [await scheduler.create(SessionCreate(mode=Mode.MT))
                        for _ in range(2)]
            for session in sessions:
                await scheduler.start_stream(session.session_id)
                await scheduler.next_event(session.session_id)
            results = await asyncio.gather(*(
                scheduler.push_pcm(
                    session.session_id, np.zeros(1600, dtype="<i2").tobytes())
                for session in sessions), return_exceptions=True)
            assert all(isinstance(result, RuntimeError) for result in results)
            for session in sessions:
                events = [await scheduler.next_event(session.session_id, timeout=1),
                          await scheduler.next_event(session.session_id, timeout=1)]
                assert [event["type"] for event in events] == ["error", "session.completed"]
            assert not scheduler.ready
            assert {session.session_id for session in sessions} <= engine.cancelled
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_protocol_failure_preserves_overload_code_and_retryability():
    async def scenario():
        scheduler = Scheduler(EchoEngine)
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            await scheduler.fail_protocol(
                accepted.session_id, code="overload", message="busy", retryable=True)
            error = await scheduler.next_event(accepted.session_id)
            assert error["code"] == "overload" and error["retryable"] is True
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_scheduler_admission_and_backpressure_are_explicit():
    async def scenario():
        scheduler = Scheduler(EchoEngine, ServiceConfig(max_sessions=1,
                              max_queued_audio_seconds=.05, batch_wait_ms=1))
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT,
                                                               expected_num_speakers=1))
            with pytest.raises(Overloaded):
                await scheduler.create(SessionCreate(mode=Mode.MT,
                                                      expected_num_speakers=1))
            await scheduler.start_stream(accepted.session_id)
            with pytest.raises(InvalidRequest, match="queue"):
                await scheduler.push_pcm(accepted.session_id,
                                         np.zeros(1000, dtype="<i2").tobytes())
        finally:
            await scheduler.shutdown()
    asyncio.run(scenario())


def test_session_and_row_budgets_recover_after_cancellation():
    async def scenario():
        scheduler = Scheduler(EchoEngine, ServiceConfig(
            max_sessions=2, max_sortformer_sessions=2, max_asr_rows=2,
            max_asr_batch_rows=2, batch_wait_ms=1))
        await scheduler.start()
        try:
            first = await scheduler.create(SessionCreate(
                mode=Mode.MT, expected_num_speakers=1))
            second = await scheduler.create(SessionCreate(
                mode=Mode.MT, expected_num_speakers=1))
            with pytest.raises(Overloaded, match="active-session"):
                await scheduler.create(SessionCreate(
                    mode=Mode.MT, expected_num_speakers=1))

            await scheduler.cancel(first.session_id)
            with pytest.raises(Overloaded, match="ASR-row"):
                await scheduler.create(SessionCreate(
                    mode=Mode.MT, expected_num_speakers=2))

            await scheduler.cancel(second.session_id)
            replacement = await scheduler.create(SessionCreate(
                mode=Mode.MT, expected_num_speakers=2))
            assert replacement.state == "ready"
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_sortformer_session_admission_limit_is_independent():
    async def scenario():
        scheduler = Scheduler(EchoEngine, ServiceConfig(
            max_sessions=2, max_sortformer_sessions=1, batch_wait_ms=1))
        await scheduler.start()
        try:
            await scheduler.create(SessionCreate(
                mode=Mode.MT, expected_num_speakers=1))
            with pytest.raises(Overloaded, match="Sortformer"):
                await scheduler.create(SessionCreate(
                    mode=Mode.MT, expected_num_speakers=1))
        finally:
            await scheduler.shutdown()
    asyncio.run(scenario())


def test_unmeasured_mixed_mt_ts_load_is_rejected_by_default():
    async def scenario():
        scheduler = Scheduler(EchoEngine, ServiceConfig(
            max_sessions=4, max_sessions_with_enrollment=1, batch_wait_ms=1))
        await scheduler.start()
        try:
            mt = await scheduler.create(SessionCreate(mode=Mode.MT))
            with pytest.raises(Overloaded, match="mixed enrolled"):
                await scheduler.create(SessionCreate(mode=Mode.TS))
            await scheduler.cancel(mt.session_id)
            ts = await scheduler.create(SessionCreate(mode=Mode.TS))
            with pytest.raises(Overloaded, match="mixed enrolled"):
                await scheduler.create(SessionCreate(mode=Mode.MT))
            await scheduler.cancel(ts.session_id)
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_session_mailbox_has_single_transport_owner_and_base64_is_bounded():
    async def scenario():
        scheduler = Scheduler(EchoEngine)
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            assert scheduler.claim(accepted.session_id)
            assert not scheduler.claim(accepted.session_id)
            scheduler.release(accepted.session_id)
            assert not scheduler.claim(accepted.session_id)
        finally:
            await scheduler.shutdown()
    asyncio.run(scenario())
    encoded = base64.b64encode(b"1234").decode()
    assert decode_audio_b64(encoded, max_bytes=4) == b"1234"
    with pytest.raises(InvalidRequest, match="larger"):
        decode_audio_b64(encoded, max_bytes=3)


def test_terminal_command_discards_same_cohort_audio_transactionally():
    future = concurrent.futures.Future()
    audio = OrderedDict({"s": [np.zeros(8, dtype=np.float32)]})
    final = {"s"}
    pending = {"s": [future]}
    Scheduler._discard_pending("s", audio, final, pending)
    assert not audio and not final and not pending
    assert future.result() is None


def test_cancelled_command_future_does_not_kill_model_owner():
    async def scenario():
        scheduler = Scheduler(EchoEngine, ServiceConfig(batch_wait_ms=1))
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            future = concurrent.futures.Future()
            future.cancel()
            scheduler._commands.put_nowait(
                _Command(_Kind.PING, accepted.session_id, None, future))
            await asyncio.sleep(.05)
            assert (await scheduler.stats())["ready"]
        finally:
            await scheduler.shutdown()
    asyncio.run(scenario())


def test_non_droppable_stop_discards_collected_audio_with_full_control_queue():
    class GatedScheduler(Scheduler):
        gate = threading.Event()
        gate.set()

        def _collect_commands(self):
            self.gate.wait()
            return super()._collect_commands()

    async def scenario():
        engine = EchoEngine()
        scheduler = GatedScheduler(lambda: engine, ServiceConfig(batch_wait_ms=100))
        await scheduler.start()
        accepted = await scheduler.create(SessionCreate(
            mode=Mode.MT, expected_num_speakers=1))
        await scheduler.start_stream(accepted.session_id)
        scheduler.gate.clear()
        await asyncio.sleep(.12)
        push = asyncio.create_task(scheduler.push_pcm(
            accepted.session_id, np.zeros(1600, dtype="<i2").tobytes()))
        scheduler.gate.set()  # owner takes AUDIO, then waits for its batch cohort
        await asyncio.sleep(.01)
        scheduler.gate.clear()
        for _ in range(scheduler._control.maxsize):
            future = concurrent.futures.Future()
            future.cancel()
            scheduler._control.put_nowait(
                _Command(_Kind.PING, accepted.session_id, None, future))
        shutdown = asyncio.create_task(scheduler.shutdown())
        await asyncio.sleep(.01)
        scheduler.gate.set()
        await shutdown
        await push
        assert not engine.sessions
        assert not engine.batches
    asyncio.run(scenario())


def test_stop_rejects_waiters_from_both_command_queues():
    scheduler = Scheduler(EchoEngine)
    futures = []
    for command_queue in (scheduler._control, scheduler._commands):
        future = concurrent.futures.Future()
        futures.append(future)
        command_queue.put_nowait(_Command(_Kind.STATS, None, None, future))
    scheduler._reject_queued_commands()
    for future in futures:
        with pytest.raises(NotReady, match="stopping"):
            future.result()


def test_cancel_refreshes_engine_gauge_before_terminal_delivery():
    async def scenario():
        scheduler = Scheduler(EchoEngine)
        await scheduler.start()
        accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
        await scheduler.cancel(accepted.session_id)
        assert scheduler.metrics.render().find("dicon_engine_sessions 0.0") >= 0
        await scheduler.shutdown()

    asyncio.run(scenario())


def test_completed_event_survives_a_saturated_mailbox():
    async def scenario():
        scheduler = Scheduler(EchoEngine, ServiceConfig(
            batch_wait_ms=1, max_pending_events=1))
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(
                mode=Mode.MT, expected_num_speakers=1))
            await scheduler.start_stream(accepted.session_id)
            for _ in range(9):
                await scheduler.ping(accepted.session_id)
            events = []
            while not events or events[-1]["type"] != "session.completed":
                events.append(await scheduler.next_event(accepted.session_id))
            assert events[-1]["reason"] == "cancelled"
        finally:
            await scheduler.shutdown()
    asyncio.run(scenario())


def test_mailbox_clears_a_stale_asyncio_wakeup():
    async def scenario():
        mailbox = _OutboundMailbox(asyncio.get_running_loop(), 2)
        mailbox.put({"type": "pong"})
        assert (await mailbox.get())["type"] == "pong"

        async def delayed_put():
            await asyncio.sleep(.01)
            mailbox.put({"type": "session.completed"})

        producer = asyncio.create_task(delayed_put())
        assert (await asyncio.wait_for(mailbox.get(), .2))["type"] == "session.completed"
        await producer
    asyncio.run(scenario())


def test_ts_requires_enrollment_before_start():
    async def scenario():
        scheduler = Scheduler(EchoEngine)
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.TS))
            with pytest.raises(InvalidRequest, match="enrollment"):
                await scheduler.start_stream(accepted.session_id)
            enrollment = np.zeros(8000, dtype="<i2").tobytes()
            await scheduler.enroll(accepted.session_id, enrollment)
            await scheduler.start_stream(accepted.session_id)
        finally:
            await scheduler.shutdown()
    asyncio.run(scenario())


def test_default_ts_budget_rejects_a_second_enrolled_session():
    async def scenario():
        scheduler = Scheduler(EchoEngine)
        await scheduler.start()
        try:
            await scheduler.create(SessionCreate(mode=Mode.TS))
            with pytest.raises(Overloaded, match="enrolled"):
                await scheduler.create(SessionCreate(mode=Mode.TS))
        finally:
            await scheduler.shutdown()
    asyncio.run(scenario())


def test_enrollment_failure_isolated_and_releases_admission():
    class FailingEnrollment(EchoEngine):
        def enroll(self, session, audio):
            raise RuntimeError("checkpoint path must not escape")

    async def scenario():
        scheduler = Scheduler(FailingEnrollment)
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.TS))
            with pytest.raises(RuntimeError, match="internal inference"):
                await scheduler.enroll(
                    accepted.session_id, np.zeros(8000, dtype="<i2").tobytes())
            events = [await scheduler.next_event(accepted.session_id),
                      await scheduler.next_event(accepted.session_id)]
            assert [event["type"] for event in events] == ["error", "session.completed"]
            assert "checkpoint" not in str(events)
            # The failed target session no longer consumes its one-row budget.
            replacement = await scheduler.create(SessionCreate(mode=Mode.TS))
            assert replacement.state == "enrolling"
        finally:
            await scheduler.shutdown()
    asyncio.run(scenario())


def test_http_health_readiness_metadata_and_websocket_protocol():
    app = create_app(EchoEngine, ServiceConfig(max_sessions=2, batch_wait_ms=1))
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/ready").json() == {"ready": True, "reason": None}
        metadata = client.get("/v1/metadata").json()
        assert metadata["protocol_version"] == "1.0"
        accepted = client.post("/v1/sessions", json={
            "mode": "mt_asr", "expected_num_speakers": 1,
        }).json()
        with client.websocket_connect(accepted["websocket_url"],
                                      subprotocols=["dicon.v1"]) as ws:
            ws.send_json({"type": "stream.start"})
            assert ws.receive_json()["state"] == "streaming"
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"
            ws.send_bytes(np.zeros(1600, dtype="<i2").tobytes())
            assert ws.receive_json()["type"] == "transcript.partial"
            ws.send_json({"type": "stream.end"})
            seen = {ws.receive_json()["type"], ws.receive_json()["type"],
                    ws.receive_json()["type"]}
            assert {"transcript.partial", "transcript.final", "session.completed"} == seen


def test_single_connection_create_and_stream_needs_no_worker_affinity():
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1))
    with TestClient(app) as client:
        with client.websocket_connect("/v1/stream", subprotocols=["dicon.v1"]) as ws:
            ws.send_json({"type": "session.create", "mode": "mt_asr",
                          "expected_num_speakers": 1})
            accepted = ws.receive_json()
            assert accepted["type"] == "session.accepted"
            assert accepted["state"] == "ready"
            ws.send_json({"type": "stream.start"})
            assert ws.receive_json()["state"] == "streaming"
            ws.send_bytes(np.zeros(1600, dtype="<i2").tobytes())
            assert ws.receive_json()["type"] == "transcript.partial"
            ws.send_json({"type": "stream.end"})
            events = []
            while not events or events[-1]["type"] != "session.completed":
                events.append(ws.receive_json())
            assert any(event["type"] == "transcript.final" for event in events)


def test_authenticated_admin_drain_removes_readiness():
    engine = EchoEngine()
    app = create_app(lambda: engine, ServiceConfig(
        auth_header="Bearer test", batch_wait_ms=1, drain_timeout_seconds=.01))
    with TestClient(app) as client:
        accepted = client.post(
            "/v1/sessions", json={"mode": "mt_asr"},
            headers={"Authorization": "Bearer test"}).json()
        response = client.post(
            "/v1/admin/drain", headers={"Authorization": "Bearer test"})
        assert response.json() == {"draining": True, "active_sessions": 0}
        assert client.get("/ready").status_code == 503
        assert accepted["session_id"] in engine.cancelled


def test_configured_auth_protects_metadata_and_metrics():
    app = create_app(EchoEngine, ServiceConfig(auth_header="Bearer test"))
    with TestClient(app) as client:
        assert client.get("/v1/metadata").status_code == 401
        assert client.get("/metrics").status_code == 401
        headers = {"Authorization": "Bearer test"}
        assert client.get("/v1/metadata", headers=headers).status_code == 200
        assert client.get("/metrics", headers=headers).status_code == 200


def test_http_rejects_invalid_expected_count_and_odd_pcm():
    app = create_app(EchoEngine)
    with TestClient(app) as client:
        response = client.post("/v1/sessions", json={
            "mode": "mt_asr", "expected_num_speakers": 5,
        })
        assert response.status_code == 422
        accepted = client.post("/v1/sessions", json={"mode": "mt_asr"}).json()
        with client.websocket_connect(accepted["websocket_url"],
                                      subprotocols=["dicon.v1"]) as ws:
            ws.send_json({"type": "stream.start"})
            ws.receive_json()
            ws.send_bytes(b"x")
            assert ws.receive_json()["code"] == "validation"


def test_whole_file_endpoint_feeds_the_live_core():
    wav = io.BytesIO()
    sf.write(wav, np.zeros(3200, dtype=np.float32), 16_000, format="WAV")
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1))
    with TestClient(app) as client:
        response = client.post(
            "/v1/transcriptions?mode=mt_asr&expected_num_speakers=1",
            content=wav.getvalue(), headers={"Content-Type": "audio/wav"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["transcripts"][0]["text"] == "audio 0.20s"
        assert payload["events"][-1]["type"] == "session.completed"
        assert all("_internal_probe" not in event for event in payload["events"])


def test_websocket_does_not_drop_rapid_enrollment_start_and_audio_frames():
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1))
    enrollment = np.zeros(8000, dtype="<i2").tobytes()
    audio = np.zeros(1600, dtype="<i2").tobytes()
    with TestClient(app) as client:
        accepted = client.post("/v1/sessions", json={
            "mode": "ts_asr", "expected_num_speakers": 1,
        }).json()
        with client.websocket_connect(accepted["websocket_url"],
                                      subprotocols=["dicon.v1"]) as ws:
            # Send without waiting for the two state events. Outbound traffic
            # must never cancel and discard an in-flight receive.
            ws.send_json({"type": "enrollment.submit", "audio_b64":
                          base64.b64encode(enrollment).decode()})
            ws.send_json({"type": "stream.start"})
            ws.send_bytes(audio)
            ws.send_json({"type": "stream.end"})
            events = []
            while not events or events[-1]["type"] != "session.completed":
                events.append(ws.receive_json())
            assert [event["state"] for event in events
                    if event["type"] == "session.state"] == ["ready", "streaming"]
            assert any(event["type"] == "transcript.final" for event in events)
