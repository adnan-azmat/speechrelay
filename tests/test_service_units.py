"""Network/session/scheduler tests with no model checkpoint."""

import asyncio
import base64
import concurrent.futures
import contextlib
import io
import json
import logging
import os
import secrets
import threading
import time
from collections import OrderedDict, deque
from types import SimpleNamespace
from unittest import mock

# The `# noqa: SIM117` markers below are deliberate. Merging those nested
# `with` statements would put a websocket connect on the same line as the
# `pytest.raises` that must wrap it, which reads as one intent when it is
# two. The rule stays enabled so new nesting is still caught.
import numpy as np
import pytest
import soundfile as sf
import torch
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from dicon_serve.service import app as app_module
from dicon_serve.service.app import create_app
from dicon_serve.service.config import ServiceConfig, resume_config_from_env
from dicon_serve.service.engine import AudioWork, EchoEngine
from dicon_serve.service.errors import (
    InvalidRequest,
    NotReady,
    Overloaded,
    Unauthorized,
)
from dicon_serve.service.keystore import FileKeyStore, _replace, _StoredKey
from dicon_serve.service.logging import JsonFormatter
from dicon_serve.service.metrics import Metrics
from dicon_serve.service.protocol import Mode, ReadyResponse, SessionCreate
from dicon_serve.service.real_engine import (
    RealStreamingEngine,
    _Transcript,
)
from dicon_serve.service.scheduler import (
    ResumeUnavailable,
    Scheduler,
    _Command,
    _Kind,
    _OutboundMailbox,
    decode_audio_b64,
)
from dicon_serve.service.server import (
    build_app_from_env,
    resolve_auth_credentials,
    resolve_bind_host,
)
from dicon_serve.service.session import Session, SessionState
from dicon_serve.service.speaker import SpeakerCountSelector, TargetSlotMatcher
from dicon_serve.service.target_evidence import update_activity_window as _update_activity_window
from dicon_serve.streaming.asr_batch import AsrEmission, RowRef
from dicon_serve.streaming.timeline import FloatAudioRing, ProbabilityRing


def test_session_lifecycle_rejects_skips_and_terminal_reuse():
    session = Session("s", "r", Mode.MT, "auto")
    with pytest.raises(ValueError, match="illegal"):
        session.transition(SessionState.STREAMING)
    for state in (
        SessionState.READY,
        SessionState.STREAMING,
        SessionState.FLUSHING,
        SessionState.COMPLETED,
    ):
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
    selector = SpeakerCountSelector(
        2, min_evidence_frames=2, release_frames=3, replacement_margin_frames=2
    )
    first = np.array([[0.9, 0.8, 0, 0], [0.9, 0.8, 0, 0]], dtype=np.float32)
    assert selector.update(first) == (0, 1)
    # A brief third speaker does not immediately evict either identity.
    assert selector.update(np.array([[0, 0.8, 0.9, 0]], dtype=np.float32)) == (0, 1)
    late = np.array([[0, 0.8, 0.9, 0]] * 5, dtype=np.float32)
    assert selector.update(late) == (1, 2)


def test_a_speaker_moved_to_a_new_slot_replaces_its_silent_old_slot():
    # #245: after a long session Sortformer moved one speaker to a new slot.
    # The new slot must take over once the old one is silent, however much the
    # old one said, and the admitted speaker who keeps talking must stay.
    selector = SpeakerCountSelector(2, release_frames=250, replacement_margin_frames=38)
    history = np.zeros((20_000, 4), dtype=np.float32)
    history[::4, 0] = 0.9  # a quieter speaker, active a quarter of the time
    history[:, 1] = 0.9
    assert selector.update(history) == (0, 1)
    moved = np.zeros((300, 4), dtype=np.float32)
    moved[::4, 0] = 0.9
    moved[:, 2] = 0.9
    assert selector.update(moved) == (0, 2)


def test_auto_speaker_count_admits_evidence_without_four_row_floor():
    selector = SpeakerCountSelector("auto", min_evidence_frames=2)
    probs = np.array([[0.9, 0, 0, 0], [0.9, 0, 0, 0]], dtype=np.float32)
    assert selector.update(probs) == (0,)


def test_target_activity_does_not_accumulate_sparse_leakage_forever():
    activity = deque()
    for _ in range(20):
        assert not _update_activity_window(
            activity, np.array([True, False, False, False]), required=5
        )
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
    engine._final_padding_samples = 0
    engine.config = SimpleNamespace(
        enrollment_cache_entries=2,
        target_prefill_seconds=1,
        target_prefill_gap_seconds=1,
        target_prefill_chunk_frames=12,
    )
    engine.pipeline = SimpleNamespace(
        streamer=streamer, model=SimpleNamespace(clear_enrollment_memory=lambda: None)
    )
    engine.diarizer = diarizer
    engine._enroll_phase_s = {"asr_memory": 0.0, "sortformer_prefill": 0.0}
    engine._enroll_worst_s = {"asr_memory": 0.0, "sortformer_prefill": 0.0}
    engine._enrollment_cache = OrderedDict()
    engine._enrollment_cache_hits = 0
    engine._enrollment_cache_misses = 0
    audio = np.arange(16_000, dtype=np.float32)

    first = SimpleNamespace(
        session_id="first", enrollment_audio=None, enrollment_state=None, target_slot=None
    )
    engine.sessions = {"first": first}
    engine.enroll(SimpleNamespace(session_id="first"), audio)
    assert streamer.calls == diarizer.prime_calls == 1
    assert engine._enrollment_cache_misses == 1

    second = SimpleNamespace(
        session_id="second", enrollment_audio=None, enrollment_state=None, target_slot=None
    )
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
        setattr(diarizer, "short_chunk_len", chunk_len) or 3
    )
    short = SimpleNamespace(
        session_id="short", enrollment_audio=None, enrollment_state=None, target_slot=None
    )
    engine.sessions = {"short": short}
    engine.enroll(SimpleNamespace(session_id="short"), np.arange(8_000, dtype=np.float32))
    assert diarizer.short_chunk_len is None
    assert engine._enrollment_cache_misses == 2


def test_model_owner_entry_points_run_in_inference_mode():
    for name in ("warmup", "open", "enroll", "process"):
        assert hasattr(getattr(RealStreamingEngine, name), "__wrapped__"), name

    engine = object.__new__(RealStreamingEngine)
    engine._final_padding_samples = 0
    engine.config = SimpleNamespace(
        slot_min_evidence_frames=2, pipeline=SimpleNamespace(max_speakers=4)
    )
    engine.pipeline = SimpleNamespace(diarizer=SimpleNamespace(n_slots=8))
    engine.sessions = {}
    engine._generation = 0
    engine.diarizer = SimpleNamespace(
        add_session=lambda _sid: (
            pytest.fail("open ran outside inference mode")
            if not torch.is_inference_mode_enabled()
            else None
        )
    )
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
    engine._final_padding_samples = 0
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
    engine._final_padding_samples = 0
    audio = FloatAudioRing()
    state = SimpleNamespace(
        session_id="stalled",
        generation=1,
        audio=audio,
        diar_final=False,
        diar_done=False,
        rows={},
        enrollment_audio=None,
        enrollment_state=None,
    )
    healthy = SimpleNamespace(
        session_id="healthy",
        generation=2,
        audio=FloatAudioRing(),
        diar_final=False,
        diar_done=True,
        rows={},
        enrollment_audio=None,
        enrollment_state=None,
    )
    engine.sessions = {"stalled": state, "healthy": healthy}
    engine._process_wall_s = engine._audio_s = 0.0
    engine._max_audio_buffer_samples = 0
    engine._diarizer_round = lambda *_args: False
    engine._asr_round = lambda *_args: False
    removed_diar = []
    removed_asr = []
    engine.diarizer = SimpleNamespace(remove_session=removed_diar.append)
    engine.asr = SimpleNamespace(
        remove_session=lambda session_id, generation: removed_asr.append((session_id, generation))
    )
    engine._finish_if_ready = lambda *_args: None
    trimmed = []
    engine._trim = lambda item: trimmed.append(item.session_id)

    events = engine.process(
        [
            AudioWork("stalled", np.zeros(160, dtype=np.float32), final=True),
            AudioWork("healthy", np.zeros(160, dtype=np.float32), final=True),
        ]
    )

    assert [(event.kind, event.payload.get("reason")) for event in events["stalled"]] == [
        ("error", None),
        ("completed", "failed"),
    ]
    assert "stalled without progress" in events["stalled"][0].payload["message"]
    assert events["healthy"] == []
    assert engine.sessions == {"healthy": healthy}
    assert removed_diar == ["stalled"]
    assert removed_asr == [("stalled", 1)]
    assert trimmed == ["healthy"]


def test_end_of_stream_is_padded_once_and_reports_only_sent_audio():
    """#233: the lookahead silence appended at the end is never reported as audio."""
    engine = object.__new__(RealStreamingEngine)
    engine._final_padding_samples = 400
    engine._process_wall_s = engine._audio_s = 0.0
    engine._max_audio_buffer_samples = 0
    engine._diarizer_round = engine._asr_round = lambda *_args: False
    engine.diarizer = SimpleNamespace(remove_session=lambda _sid: None)
    engine.asr = SimpleNamespace(remove_session=lambda _sid, _generation: None)
    engine._finish_if_ready = engine._trim = lambda *_args: None

    def session(sid):
        return SimpleNamespace(
            session_id=sid,
            generation=1,
            audio=FloatAudioRing(),
            diar_final=False,
            diar_done=False,
            rows={},
            enrollment_audio=None,
            enrollment_state=None,
        )

    spoken, empty = session("spoken"), session("empty")
    engine.sessions = {"spoken": spoken, "empty": empty}
    engine.process([AudioWork("spoken", np.ones(160, dtype=np.float32), final=False)])
    events = engine.process(
        [
            AudioWork("spoken", np.ones(160, dtype=np.float32), final=True),
            AudioWork("empty", np.zeros(0, dtype=np.float32), final=True),
        ]
    )
    # A repeated end-of-stream must not pad again.
    engine.sessions["spoken"] = spoken
    engine.process([AudioWork("spoken", np.zeros(0, dtype=np.float32), final=True)])

    assert (spoken.received, spoken.audio.end) == (320, 720)
    assert spoken.audio.slice(320, 720).tolist() == [0.0] * 400
    assert (empty.received, empty.audio.end) == (0, 0)
    completed = next(event for event in events["spoken"] if event.kind == "completed")
    assert completed.payload["audio_seconds"] == 320 / 16_000


def test_final_flush_accepts_exact_boundary_completion_without_a_forward():
    engine = object.__new__(RealStreamingEngine)
    engine._final_padding_samples = 0
    audio = FloatAudioRing()
    state = SimpleNamespace(
        session_id="s",
        generation=1,
        audio=audio,
        diar_final=False,
        diar_done=False,
        rows={},
        enrollment_audio=None,
        enrollment_state=None,
    )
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

    assert engine.process([AudioWork("s", np.zeros(160, dtype=np.float32), final=True)]) == {
        "s": []
    }


def test_final_flush_safety_limit_fails_the_session_without_raising():
    engine = object.__new__(RealStreamingEngine)
    engine._final_padding_samples = 0
    audio = FloatAudioRing()
    state = SimpleNamespace(
        session_id="s",
        generation=1,
        audio=audio,
        diar_final=False,
        diar_done=False,
        rows={},
        enrollment_audio=None,
        enrollment_state=None,
    )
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

    events = engine.process([AudioWork("s", np.zeros(160, dtype=np.float32), final=True)])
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
    engine._final_padding_samples = 0
    engine.pipeline = SimpleNamespace(
        aligner=SimpleNamespace(hop_samples=1), cfg=SimpleNamespace(device="cpu")
    )
    engine.diarizer = SimpleNamespace(model=model)
    states = []
    for sid, width in (("a", 7), ("b", 5)):
        audio = FloatAudioRing()
        audio.append(np.arange(width, dtype=np.float32))
        states.append(SimpleNamespace(session_id=sid, audio=audio, diar_mel_offset=0))

    reference = engine._diar_features(states)
    cache = {}
    first = engine._diar_features(states, cache)
    second = engine._diar_features(states, cache)

    assert model.calls == 2  # reference once, then only the first cached call
    for expected, cached, reused in zip(reference, first, second, strict=False):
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
    engine._final_padding_samples = 0
    streaming_cfg = SimpleNamespace(chunk_size=8, pre_encode_cache_size=2)
    engine.asr = SimpleNamespace(
        model=SimpleNamespace(encoder=SimpleNamespace(streaming_cfg=streaming_cfg))
    )
    engine.pipeline = SimpleNamespace(
        cfg=SimpleNamespace(device="cpu", diar_mask_mode="hard"),
        aligner=SimpleNamespace(hop_samples=1, n_fft=0, subsampling_factor=8),
        model=SimpleNamespace(preprocessor=preprocessor),
    )
    audio = FloatAudioRing()
    audio.append(np.arange(8, dtype=np.float32))
    probabilities = ProbabilityRing()
    values = np.zeros((8, 4), dtype=np.float32)
    values[:, :2] = 0.75
    probabilities.append(values)
    state = SimpleNamespace(
        session_id="s",
        audio=audio,
        probabilities=probabilities,
        diar_done=False,
        diar_final=False,
        mode=Mode.MT,
    )
    rows = [_Transcript(RowRef("s", 1, slot), mel_index=0, frame_cursor=0) for slot in (0, 1)]

    reference = [engine._prepare_asr_work(state, row) for row in rows]
    cache = {}
    shared = [engine._prepare_asr_work(state, row, cache) for row in rows]

    assert preprocessor.calls == 3  # two old-path calls, one shared call
    for expected, actual in zip(reference, shared, strict=False):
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
    engine._final_padding_samples = 0
    engine.asr = Rows()
    engine.config = SimpleNamespace(slot_preroll_frames=25)
    engine.diarizer = SimpleNamespace(diarizer=SimpleNamespace(subsampling=8))
    old = _Transcript(
        RowRef("s", 1, 0),
        0,
        0,
        words=[SimpleNamespace(word="committed")],
        published_words=1,
        open_word="unfinished",
    )
    state = SimpleNamespace(
        session_id="s",
        generation=1,
        rows={0: old},
        selector=SimpleNamespace(expected=1),
        probabilities=SimpleNamespace(start=0, end=50),
        audio=SimpleNamespace(end=32_000),
        received=32_000,
    )
    events = []
    engine._sync_mt_rows(state, {1}, events)
    assert set(state.rows) == {1}
    assert engine.asr.removed == [old.row]
    assert [event.kind for event in events] == ["final", "speaker", "speaker"]
    assert events[0].payload["text"] == "committed"


def _partial(
    speaker: str, stable: int, appended: list[str], open_word: str = "", revision: int = 0
) -> dict:
    return {
        "type": "transcript.partial",
        "speaker": speaker,
        "revision": revision,
        "stable_prefix_words": stable,
        "appended": appended,
        "open_word": open_word,
        "audio_end_s": 1.0,
    }


def _fill_mailbox(mailbox: _OutboundMailbox, count: int) -> None:
    for index in range(count):
        mailbox.put({"type": "speaker.update", "speaker": f"filler_{index}"})


def test_partial_payload_does_not_grow_with_transcript_length():
    """A partial carries one step of words, not the whole session so far."""
    transcript = _Transcript(
        RowRef("s", 1, 0),
        0,
        0,
        words=[SimpleNamespace(word=f"w{index}") for index in range(5_000)],
        published_words=5_000,
    )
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
        merged = next(item for item in mailbox._items if item["type"] == "transcript.partial")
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
        kept = next(item for item in mailbox._items if item["type"] == "transcript.partial")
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
        partials = [item for item in mailbox._items if item["type"] == "transcript.partial"]
        assert len(partials) == 1
        assert partials[0]["stable_prefix_words"] == 0
        assert partials[0]["appended"] == ["alpha", "beta"]
    finally:
        loop.close()


def test_target_match_requires_score_margin_and_hysteresis_then_rematches():
    matcher = TargetSlotMatcher(
        np.array([1.0, 0.0]), accept=0.7, reject=0.3, margin=0.1, lock_updates=2, rematch_updates=2
    )
    ambiguous = {0: np.array([1.0, 0.0]), 1: np.array([0.99, 0.01])}
    assert not matcher.update(ambiguous).locked
    clear = {0: np.array([1.0, 0.0]), 1: np.array([0.0, 1.0])}
    assert not matcher.update(clear).locked
    assert matcher.update(clear).locked
    switched = {0: np.array([0.0, 1.0]), 1: np.array([1.0, 0.0])}
    assert matcher.update(switched).slot == 0  # first bad update: hold lock
    assert not matcher.update(switched).locked  # unlock before accepting new target


def test_metrics_are_prometheus_compatible_and_do_not_label_sessions():
    metrics = Metrics()
    metrics.inc("sessions_created")
    metrics.set("active_sessions", 2)
    metrics.observe_latency("partial_latency_seconds", 0.2)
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
            await asyncio.gather(
                scheduler.start_stream(a.session_id), scheduler.start_stream(b.session_id)
            )
            pcm = np.zeros(1600, dtype="<i2").tobytes()
            await asyncio.gather(
                scheduler.push_pcm(a.session_id, pcm), scheduler.push_pcm(b.session_id, pcm)
            )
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
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
            await scheduler.start_stream(accepted.session_id)
            await scheduler.next_event(accepted.session_id)
            push = asyncio.create_task(
                scheduler.push_pcm(accepted.session_id, np.zeros(1600, dtype="<i2").tobytes())
            )
            assert await asyncio.to_thread(engine.entered.wait, 1)
            cancel = asyncio.create_task(scheduler.cancel(accepted.session_id))
            await asyncio.sleep(0.02)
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
                    result[session_id] = [
                        SimpleNamespace(
                            kind="partial",
                            payload={
                                "speaker": "speaker_0",
                                "appended": ["residual"],
                                "open_word": "",
                                "revision": 1,
                                "stable_prefix_words": 0,
                                "audio_end_s": samples / 16_000,
                            },
                        )
                    ]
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
            residual = await scheduler.next_event(b.session_id, timeout=0.5)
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
            sessions = [await scheduler.create(SessionCreate(mode=Mode.MT)) for _ in range(2)]
            for session in sessions:
                await scheduler.start_stream(session.session_id)
                await scheduler.next_event(session.session_id)
            results = await asyncio.gather(
                *(
                    scheduler.push_pcm(session.session_id, np.zeros(1600, dtype="<i2").tobytes())
                    for session in sessions
                ),
                return_exceptions=True,
            )
            assert all(isinstance(result, RuntimeError) for result in results)
            for session in sessions:
                events = [
                    await scheduler.next_event(session.session_id, timeout=1),
                    await scheduler.next_event(session.session_id, timeout=1),
                ]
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
                accepted.session_id, code="overload", message="busy", retryable=True
            )
            error = await scheduler.next_event(accepted.session_id)
            assert error["code"] == "overload" and error["retryable"] is True
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_scheduler_admission_and_backpressure_are_explicit():
    async def scenario():
        scheduler = Scheduler(
            EchoEngine,
            ServiceConfig(max_sessions=1, max_queued_audio_seconds=0.05, batch_wait_ms=1),
        )
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
            with pytest.raises(Overloaded):
                await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
            await scheduler.start_stream(accepted.session_id)
            with pytest.raises(InvalidRequest, match="queue"):
                await scheduler.push_pcm(accepted.session_id, np.zeros(1000, dtype="<i2").tobytes())
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_session_and_row_budgets_recover_after_cancellation():
    async def scenario():
        scheduler = Scheduler(
            EchoEngine,
            ServiceConfig(
                max_sessions=2,
                max_sortformer_sessions=2,
                max_asr_rows=2,
                max_asr_batch_rows=2,
                batch_wait_ms=1,
            ),
        )
        await scheduler.start()
        try:
            first = await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
            second = await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
            with pytest.raises(Overloaded, match="active-session"):
                await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))

            await scheduler.cancel(first.session_id)
            with pytest.raises(Overloaded, match="ASR-row"):
                await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=2))

            await scheduler.cancel(second.session_id)
            replacement = await scheduler.create(
                SessionCreate(mode=Mode.MT, expected_num_speakers=2)
            )
            assert replacement.state == "ready"
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_sortformer_session_admission_limit_is_independent():
    async def scenario():
        scheduler = Scheduler(
            EchoEngine, ServiceConfig(max_sessions=2, max_sortformer_sessions=1, batch_wait_ms=1)
        )
        await scheduler.start()
        try:
            await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
            with pytest.raises(Overloaded, match="Sortformer"):
                await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_unmeasured_mixed_mt_ts_load_is_rejected_by_default():
    async def scenario():
        scheduler = Scheduler(
            EchoEngine,
            ServiceConfig(max_sessions=4, max_sessions_with_enrollment=1, batch_wait_ms=1),
        )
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
            scheduler._commands.put_nowait(_Command(_Kind.PING, accepted.session_id, None, future))
            await asyncio.sleep(0.05)
            assert (await scheduler.stats())["ready"]
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_non_droppable_stop_discards_collected_audio_with_full_control_queue():
    class GatedScheduler(Scheduler):
        gate = threading.Event()
        gate.set()

        def _collect_commands(self, *args):
            self.gate.wait()
            return super()._collect_commands(*args)

    async def scenario():
        engine = EchoEngine()
        scheduler = GatedScheduler(lambda: engine, ServiceConfig(batch_wait_ms=100, max_sessions=2))
        await scheduler.start()
        accepted = await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
        await scheduler.start_stream(accepted.session_id)
        # A second, silent streaming session keeps the owner waiting for its
        # cohort after taking the first session's audio (#259 ends the wait
        # early only once every streaming session has supplied audio).
        silent = await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
        await scheduler.start_stream(silent.session_id)
        scheduler.gate.clear()
        await asyncio.sleep(0.12)
        push = asyncio.create_task(
            scheduler.push_pcm(accepted.session_id, np.zeros(1600, dtype="<i2").tobytes())
        )
        scheduler.gate.set()  # owner takes AUDIO, then waits for its batch cohort
        await asyncio.sleep(0.01)
        scheduler.gate.clear()
        for _ in range(scheduler._control.maxsize):
            future = concurrent.futures.Future()
            future.cancel()
            scheduler._control.put_nowait(_Command(_Kind.PING, accepted.session_id, None, future))
        shutdown = asyncio.create_task(scheduler.shutdown())
        await asyncio.sleep(0.01)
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
        scheduler = Scheduler(EchoEngine, ServiceConfig(batch_wait_ms=1, max_pending_events=1))
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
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
            await asyncio.sleep(0.01)
            mailbox.put({"type": "session.completed"})

        producer = asyncio.create_task(delayed_put())
        assert (await asyncio.wait_for(mailbox.get(), 0.2))["type"] == "session.completed"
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
                await scheduler.enroll(accepted.session_id, np.zeros(8000, dtype="<i2").tobytes())
            events = [
                await scheduler.next_event(accepted.session_id),
                await scheduler.next_event(accepted.session_id),
            ]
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
        assert client.get("/ready").json() == {
            "ready": True,
            "reason": None,
            "ApplicationHealthState": "Healthy",
        }
        metadata = client.get("/v1/metadata").json()
        assert metadata["protocol_version"] == "1.0"
        accepted = client.post(
            "/v1/sessions",
            json={
                "mode": "mt_asr",
                "expected_num_speakers": 1,
            },
        ).json()
        with client.websocket_connect(accepted["websocket_url"], subprotocols=["dicon.v1"]) as ws:
            ws.send_json({"type": "stream.start"})
            assert ws.receive_json()["state"] == "streaming"
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"
            ws.send_bytes(np.zeros(1600, dtype="<i2").tobytes())
            assert ws.receive_json()["type"] == "transcript.partial"
            ws.send_json({"type": "stream.end"})
            seen = {ws.receive_json()["type"], ws.receive_json()["type"], ws.receive_json()["type"]}
            assert {"transcript.partial", "transcript.final", "session.completed"} == seen


def test_ready_probe_emits_azure_healthy_state():
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1))
    with TestClient(app) as client:
        response = client.get("/ready")
    body = response.json()
    assert response.status_code == 200
    assert body["ApplicationHealthState"] == "Healthy"
    assert body["ready"] is True


def test_not_ready_probe_emits_azure_unhealthy_state_and_reason():
    app = create_app(
        EchoEngine,
        ServiceConfig(auth_header=_CREDENTIAL, batch_wait_ms=1, drain_timeout_seconds=0.01),
    )
    with TestClient(app) as client:
        client.post("/v1/admin/drain", headers={"Authorization": _CREDENTIAL})
        response = client.get("/ready")
    body = response.json()
    assert response.status_code == 503
    assert body["ApplicationHealthState"] == "Unhealthy"
    assert body["ready"] is False
    assert body["reason"] == "draining_or_loading"


def test_ready_probe_uses_exact_azure_wire_key():
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1))
    with TestClient(app) as client:
        body = client.get("/ready").json()
    assert "ApplicationHealthState" in body


def test_ready_response_health_state_is_derived_from_ready():
    assert (
        ReadyResponse(ready=True).model_dump(by_alias=True)["ApplicationHealthState"] == "Healthy"
    )
    assert (
        ReadyResponse(ready=False).model_dump(by_alias=True)["ApplicationHealthState"]
        == "Unhealthy"
    )
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ReadyResponse(ready=True, ApplicationHealthState="Unhealthy")


def test_single_connection_create_and_stream_needs_no_worker_affinity():
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1))
    with (
        TestClient(app) as client,
        client.websocket_connect("/v1/stream", subprotocols=["dicon.v1"]) as ws,
    ):
        ws.send_json({"type": "session.create", "mode": "mt_asr", "expected_num_speakers": 1})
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


def test_quota_refuses_keys_but_never_static_principals(tmp_path):
    async def prepare():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        issued = await store.issue(label="trial")
        stored = await store._get(issued.record.key_id)
        await store._mutate(
            lambda keys: keys.__setitem__(
                stored.record.key_id,
                _StoredKey(
                    _replace(stored.record, quota_audio_seconds=1.0, consumed_audio_seconds=1.0),
                    stored.salt,
                    stored.digest,
                ),
            )
        )
        return store, issued

    store, issued = asyncio.run(prepare())
    app = create_app(EchoEngine, ServiceConfig(auth_header=_CREDENTIAL, batch_wait_ms=1), store)
    with TestClient(app) as client:
        key_headers = {"Authorization": "Bearer " + issued.token}
        refused = client.post("/v1/sessions", json={"mode": "mt_asr"}, headers=key_headers)
        assert refused.status_code == 402
        assert refused.json()["error"]["code"] == "quota_exhausted"
        # The fleet credential is operational rather than a customer balance.
        assert (
            client.post(
                "/v1/sessions", json={"mode": "mt_asr"}, headers={"Authorization": _CREDENTIAL}
            ).status_code
            == 200
        )
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/v1/stream", subprotocols=["dicon.v1"], headers=key_headers),
        ):
            pass
        assert denied.value.status_code == 402
        assert denied.value.json()["error"]["code"] == "quota_exhausted"


def test_scoped_tokens_limit_routes_and_unrestricted_keys_remain_compatible(tmp_path):
    async def prepare():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        asr = await store.issue(label="asr", scopes=("asr",))
        admin = await store.issue(label="admin", scopes=("admin",))
        unrestricted = await store.issue(label="legacy")
        return store, asr, admin, unrestricted

    store, asr, admin, unrestricted = asyncio.run(prepare())
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1), store)
    with TestClient(app) as client:
        asr_headers = {"Authorization": "Bearer " + asr.token}
        admin_headers = {"Authorization": "Bearer " + admin.token}
        unrestricted_headers = {"Authorization": "Bearer " + unrestricted.token}
        assert (
            client.post("/v1/sessions", json={"mode": "mt_asr"}, headers=asr_headers).status_code
            == 200
        )
        assert client.get("/v1/metadata", headers=asr_headers).status_code == 403
        assert (
            client.post("/v1/sessions", json={"mode": "mt_asr"}, headers=admin_headers).status_code
            == 403
        )
        assert (
            client.post(
                "/v1/sessions", json={"mode": "mt_asr"}, headers=unrestricted_headers
            ).status_code
            == 200
        )
        assert client.get("/v1/metadata", headers=unrestricted_headers).status_code == 200


def test_expired_token_fails_authentication_before_scope(tmp_path):
    async def prepare():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        issued = await store.issue(label="expired", scopes=("asr",), ttl_seconds=1)
        stored = await store._get(issued.record.key_id)
        await store._mutate(
            lambda keys: keys.__setitem__(
                stored.record.key_id,
                _StoredKey(
                    _replace(stored.record, expires_at=stored.record.created_at),
                    stored.salt,
                    stored.digest,
                ),
            )
        )
        return store, issued

    store, issued = asyncio.run(prepare())
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1), store)
    with TestClient(app) as client:
        response = client.post(
            "/v1/sessions",
            json={"mode": "mt_asr"},
            headers={"Authorization": "Bearer " + issued.token},
        )
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "unauthorized"


# The secret is 16 characters because ServiceConfig enforces that floor; it is
# not a real credential and appears nowhere outside this file.
_CREDENTIAL = "Bearer F4c1A8d0E2b6947c"
_SECRET = _CREDENTIAL.split(" ", 1)[1]


def test_authenticated_admin_drain_removes_readiness():
    engine = EchoEngine()
    app = create_app(
        lambda: engine,
        ServiceConfig(auth_header=_CREDENTIAL, batch_wait_ms=1, drain_timeout_seconds=0.01),
    )
    with TestClient(app) as client:
        accepted = client.post(
            "/v1/sessions", json={"mode": "mt_asr"}, headers={"Authorization": _CREDENTIAL}
        ).json()
        response = client.post("/v1/admin/drain", headers={"Authorization": _CREDENTIAL})
        assert response.json() == {"draining": True, "active_sessions": 0}
        assert client.get("/ready").status_code == 503
        assert accepted["session_id"] in engine.cancelled


def test_configured_auth_protects_metadata_and_metrics():
    app = create_app(EchoEngine, ServiceConfig(auth_header=_CREDENTIAL))
    with TestClient(app) as client:
        assert client.get("/v1/metadata").status_code == 401
        assert client.get("/metrics").status_code == 401
        headers = {"Authorization": _CREDENTIAL}
        assert client.get("/v1/metadata", headers=headers).status_code == 200
        assert client.get("/metrics", headers=headers).status_code == 200


def test_http_rejects_invalid_expected_count_and_odd_pcm():
    app = create_app(EchoEngine)
    with TestClient(app) as client:
        response = client.post(
            "/v1/sessions",
            json={
                "mode": "mt_asr",
                "expected_num_speakers": 5,
            },
        )
        assert response.status_code == 422
        accepted = client.post("/v1/sessions", json={"mode": "mt_asr"}).json()
        with client.websocket_connect(accepted["websocket_url"], subprotocols=["dicon.v1"]) as ws:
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
            content=wav.getvalue(),
            headers={"Content-Type": "audio/wav"},
        )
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
        accepted = client.post(
            "/v1/sessions",
            json={
                "mode": "ts_asr",
                "expected_num_speakers": 1,
            },
        ).json()
        with client.websocket_connect(accepted["websocket_url"], subprotocols=["dicon.v1"]) as ws:
            # Send without waiting for the two state events. Outbound traffic
            # must never cancel and discard an in-flight receive.
            ws.send_json(
                {"type": "enrollment.submit", "audio_b64": base64.b64encode(enrollment).decode()}
            )
            ws.send_json({"type": "stream.start"})
            ws.send_bytes(audio)
            ws.send_json({"type": "stream.end"})
            events = []
            while not events or events[-1]["type"] != "session.completed":
                events.append(ws.receive_json())
            assert [event["state"] for event in events if event["type"] == "session.state"] == [
                "ready",
                "streaming",
            ]
            assert any(event["type"] == "transcript.final" for event in events)


# --- SR-020: authentication enforcement -------------------------------------
#
# The WebSocket assertions below deliberately check an HTTP denial response and
# not a 4401 close code. Closing before accept() is not a WebSocket close:
# uvicorn (both implementations) turns it into an HTTP handshake rejection and
# discards the code and reason, so 4401 was only ever visible to this TestClient.
# `WebSocketDenialResponse` is raised exactly when the app answers the handshake
# with a real HTTP response, which is what a real client reads off the wire.

_AUTH = ServiceConfig(auth_header=_CREDENTIAL, batch_wait_ms=1)
_WS_ROUTES = ("/v1/stream", "/v1/sessions/whatever/stream")
_BAD_CREDENTIALS = (
    None,  # no header at all
    "",  # empty header
    "Bearer wrong-but-the-right-length",  # wrong value
    _CREDENTIAL + "-and-more",  # correct prefix, wrong suffix
    _CREDENTIAL[:-1],  # prefix of the credential
    _CREDENTIAL.lower(),  # case differs
)


class _RejectingKeyStore:
    """Records real authorization reaches without hashing or storage I/O."""

    def __init__(self):
        self.verifications = []

    async def verify(self, authorization):
        self.verifications.append(authorization)
        return

    async def add_consumption(self, *_args):
        pass

    def set_metrics(self, _metrics):
        pass

    async def aclose(self):
        pass


def _throttle_test_app(config):
    store = _RejectingKeyStore()
    app = create_app(EchoEngine, config, store)
    # The production policy stays unchanged; a one-token test bucket makes the
    # distinct authorization paths observable with only a few requests.
    app.state.auth_throttle.burst = 1
    return app, store


def test_failed_authorization_logs_the_resolved_throttle_source(caplog):
    source = "203.0.113.7"
    throttle = app_module._FailedAuthThrottle(burst=2, clock=lambda: 0.0)
    with (
        caplog.at_level(logging.WARNING, logger="dicon_serve.auth"),
        pytest.raises(Unauthorized),
    ):
        asyncio.run(
            app_module._authorize(_AUTH, "Bearer invalid", _RejectingKeyStore(), throttle, source)
        )
    records = [record for record in caplog.records if record.getMessage() == "auth.failed"]
    assert len(records) == 1
    fields = records[0].fields
    assert fields["throttle_source"] == source
    assert fields["throttle_exhausted"] is False
    assert fields["budget_available"] is True


def test_exhausted_failed_authorization_logs_exhausted_bucket(caplog):
    source = "203.0.113.8"
    throttle = app_module._FailedAuthThrottle(burst=1, clock=lambda: 0.0)
    with pytest.raises(Unauthorized):
        asyncio.run(
            app_module._authorize(_AUTH, "Bearer invalid", _RejectingKeyStore(), throttle, source)
        )
    caplog.clear()
    with (
        caplog.at_level(logging.WARNING, logger="dicon_serve.auth"),
        pytest.raises(Unauthorized),
    ):
        asyncio.run(
            app_module._authorize(_AUTH, "Bearer invalid", _RejectingKeyStore(), throttle, source)
        )
    records = [record for record in caplog.records if record.getMessage() == "auth.failed"]
    assert len(records) == 1
    fields = records[0].fields
    assert fields["throttle_source"] == source
    assert fields["throttle_exhausted"] is True
    assert "budget_available" not in fields


def test_failed_authorization_logs_never_contain_the_credential(caplog):
    credential = "Bearer srk_leakcanary_value"
    throttle = app_module._FailedAuthThrottle(burst=2, clock=lambda: 0.0)
    with caplog.at_level(logging.DEBUG), pytest.raises(Unauthorized):
        asyncio.run(
            app_module._authorize(_AUTH, credential, _RejectingKeyStore(), throttle, "203.0.113.9")
        )
    for record in caplog.records:
        assert "leakcanary" not in record.getMessage()
        for value in getattr(record, "fields", {}).values():
            assert "leakcanary" not in str(value)


def test_successful_authorization_does_not_log_failed_auth(caplog):
    throttle = app_module._FailedAuthThrottle(burst=2, clock=lambda: 0.0)
    with caplog.at_level(logging.WARNING, logger="dicon_serve.auth"):
        principal = asyncio.run(
            app_module._authorize(
                _AUTH, _CREDENTIAL, _RejectingKeyStore(), throttle, "203.0.113.10"
            )
        )
    assert principal.kind == "static"
    assert not [record for record in caplog.records if record.getMessage() == "auth.failed"]


def test_throttle_forwarded_header_is_off_by_default():
    app, store = _throttle_test_app(ServiceConfig(batch_wait_ms=1))
    with TestClient(app, client=("10.0.0.5", 4242)) as client:
        for forwarded in ("203.0.113.7", "203.0.113.8"):
            response = client.post(
                "/v1/sessions",
                json={"mode": "mt_asr"},
                headers={"Authorization": "Bearer invalid", "CF-Connecting-IP": forwarded},
            )
            assert response.status_code == 401
    assert len(store.verifications) == 1


def test_throttle_honours_forwarded_header_from_a_trusted_peer():
    app, store = _throttle_test_app(
        ServiceConfig(
            batch_wait_ms=1,
            throttle_trusted_peers="10.0.0.0/8",
            throttle_client_header="cf-connecting-ip",
        )
    )
    with TestClient(app, client=("10.0.0.5", 4242)) as client:
        for forwarded in ("203.0.113.7", "203.0.113.7", "203.0.113.8"):
            response = client.post(
                "/v1/sessions",
                json={"mode": "mt_asr"},
                headers={"Authorization": "Bearer invalid", "CF-Connecting-IP": forwarded},
            )
            assert response.status_code == 401
    assert len(store.verifications) == 2


def test_throttle_ignores_forwarded_header_from_an_untrusted_peer():
    app, store = _throttle_test_app(
        ServiceConfig(
            batch_wait_ms=1,
            throttle_trusted_peers="10.0.0.0/8",
            throttle_client_header="CF-Connecting-IP",
        )
    )
    with TestClient(app, client=("192.0.2.5", 4242)) as client:
        for forwarded in ("203.0.113.7", "203.0.113.8"):
            response = client.post(
                "/v1/sessions",
                json={"mode": "mt_asr"},
                headers={"Authorization": "Bearer invalid", "CF-Connecting-IP": forwarded},
            )
            assert response.status_code == 401
    assert len(store.verifications) == 1


def test_throttle_garbage_forwarded_header_falls_back_to_the_peer():
    app, store = _throttle_test_app(
        ServiceConfig(
            batch_wait_ms=1,
            throttle_trusted_peers="10.0.0.0/8",
            throttle_client_header="CF-Connecting-IP",
        )
    )
    with TestClient(app, client=("10.0.0.5", 4242)) as client:
        for forwarded in ("not-an-ip", "still-not-an-ip"):
            response = client.post(
                "/v1/sessions",
                json={"mode": "mt_asr"},
                headers={"Authorization": "Bearer invalid", "CF-Connecting-IP": forwarded},
            )
            assert response.status_code == 401
    assert len(store.verifications) == 1


def test_websocket_throttle_honours_forwarded_header_from_a_trusted_peer():
    app, store = _throttle_test_app(
        ServiceConfig(
            batch_wait_ms=1,
            throttle_trusted_peers="10.0.0.0/8",
            throttle_client_header="CF-Connecting-IP",
        )
    )
    with TestClient(app, client=("10.0.0.5", 4242)) as client:
        for forwarded in ("203.0.113.7", "203.0.113.7", "203.0.113.8"):
            with pytest.raises(WebSocketDenialResponse) as excinfo:  # noqa: SIM117
                with client.websocket_connect(
                    "/v1/stream", subprotocols=["dicon.v1"], headers={"CF-Connecting-IP": forwarded}
                ):
                    pass
            assert excinfo.value.status_code == 401
    assert len(store.verifications) == 2


def test_throttle_trusted_peer_misconfiguration_is_refused(monkeypatch):
    monkeypatch.setenv("DICON_ASR_ENGINE", "dicon")
    monkeypatch.setenv("DICON_PREQUANT_ARTIFACT", "/not-used-by-app-construction")
    monkeypatch.setenv("DICON_THROTTLE_TRUSTED_PEERS", "10.0.0.0/8,junk")
    with pytest.raises(ValueError, match="junk"):
        build_app_from_env()


def test_drain_keeps_its_real_peer_when_throttle_headers_are_enabled():
    app = create_app(
        EchoEngine,
        ServiceConfig(
            batch_wait_ms=1,
            throttle_trusted_peers="10.0.0.0/8",
            throttle_client_header="CF-Connecting-IP",
        ),
    )
    with TestClient(app, client=("10.0.0.5", 4242)) as client:
        response = client.post("/v1/admin/drain", headers={"CF-Connecting-IP": "127.0.0.1"})
        assert response.status_code == 401
        assert client.get("/ready").status_code == 200


@pytest.mark.parametrize("route", _WS_ROUTES)
@pytest.mark.parametrize("credential", _BAD_CREDENTIALS)
def test_websocket_auth_failure_is_a_real_http_401_handshake(route, credential):
    app = create_app(EchoEngine, _AUTH)
    headers = {} if credential is None else {"Authorization": credential}
    with TestClient(app) as client:
        with pytest.raises(WebSocketDenialResponse) as excinfo:  # noqa: SIM117
            with client.websocket_connect(route, subprotocols=["dicon.v1"], headers=headers):
                pass
        assert excinfo.value.status_code == 401
        assert excinfo.value.json()["error"]["code"] == "unauthorized"
        assert _SECRET not in excinfo.value.text  # never echo the credential


@pytest.mark.parametrize("route", _WS_ROUTES)
def test_websocket_accepts_the_configured_credential(route):
    app = create_app(EchoEngine, _AUTH)
    with TestClient(app) as client:
        headers = {"Authorization": _CREDENTIAL}
        if route == "/v1/stream":
            with client.websocket_connect(route, subprotocols=["dicon.v1"], headers=headers) as ws:
                ws.send_json({"type": "session.create", "mode": "mt_asr"})
                assert ws.receive_json()["type"] == "session.accepted"
        else:
            # An authorized but unknown session is a 4409, not an auth failure.
            with pytest.raises(WebSocketDisconnect) as excinfo:  # noqa: SIM117
                with client.websocket_connect(route, subprotocols=["dicon.v1"], headers=headers):
                    pass
            assert not isinstance(excinfo.value, WebSocketDenialResponse)
            assert excinfo.value.code == 4409


def test_websocket_accepts_keystore_token_as_bearer_subprotocol(tmp_path):
    async def prepare():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        return store, await store.issue(label="playground", scopes=("asr",))

    store, issued = asyncio.run(prepare())
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1), store)
    with (
        TestClient(app) as client,
        client.websocket_connect(
            "/v1/stream", subprotocols=["dicon.v1", "BeArEr." + issued.token]
        ) as ws,
    ):
        # Only the application protocol may be selected in the response.
        assert ws.accepted_subprotocol == "dicon.v1"
        ws.send_json({"type": "session.create", "mode": "mt_asr"})
        assert ws.receive_json()["type"] == "session.accepted"


def test_websocket_authorization_header_still_works_and_wins_over_subprotocol():
    app = create_app(EchoEngine, _AUTH)
    with (
        TestClient(app) as client,
        client.websocket_connect(
            "/v1/stream",
            subprotocols=["dicon.v1", "bearer.not-a-valid-token"],
            headers={"Authorization": _CREDENTIAL},
        ) as ws,
    ):
        assert ws.accepted_subprotocol == "dicon.v1"
        ws.send_json({"type": "session.create", "mode": "mt_asr"})
        assert ws.receive_json()["type"] == "session.accepted"


@pytest.mark.parametrize(
    "subprotocols",
    [
        ["dicon.v1", "bearer."],
        ["dicon.v1", "bearer.not-a-valid-token"],
    ],
)
def test_websocket_refuses_malformed_or_unknown_bearer_subprotocol(subprotocols):
    app = create_app(EchoEngine, _AUTH)
    with TestClient(app) as client:
        with pytest.raises(WebSocketDenialResponse) as excinfo:  # noqa: SIM117
            with client.websocket_connect("/v1/stream", subprotocols=subprotocols):
                pass
        assert excinfo.value.status_code == 401
        assert excinfo.value.json()["error"]["code"] == "unauthorized"


def test_websocket_bearer_subprotocol_enforces_expiry_and_asr_scope(tmp_path):
    async def prepare():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        expired = await store.issue(label="expired", scopes=("asr",), ttl_seconds=1)
        stored = await store._get(expired.record.key_id)
        await store._mutate(
            lambda keys: keys.__setitem__(
                stored.record.key_id,
                _StoredKey(
                    _replace(stored.record, expires_at=stored.record.created_at),
                    stored.salt,
                    stored.digest,
                ),
            )
        )
        admin_only = await store.issue(label="admin", scopes=("admin",))
        return store, expired, admin_only

    store, expired, admin_only = asyncio.run(prepare())
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1), store)
    with TestClient(app) as client:
        for token, status in ((expired.token, 401), (admin_only.token, 403)):
            with pytest.raises(WebSocketDenialResponse) as excinfo:  # noqa: SIM117
                with client.websocket_connect(
                    "/v1/stream", subprotocols=["dicon.v1", "bearer." + token]
                ):
                    pass
            assert excinfo.value.status_code == status


def test_websocket_dicon_protocol_alone_is_unauthorized_when_configured():
    app = create_app(EchoEngine, _AUTH)
    with TestClient(app) as client:
        with pytest.raises(WebSocketDenialResponse) as excinfo:  # noqa: SIM117
            with client.websocket_connect("/v1/stream", subprotocols=["dicon.v1"]):
                pass
        assert excinfo.value.status_code == 401


def test_configured_auth_protects_sessions_and_transcriptions():
    app = create_app(EchoEngine, _AUTH)
    with TestClient(app) as client:
        assert client.post("/v1/sessions", json={"mode": "mt_asr"}).status_code == 401
        assert client.post("/v1/transcriptions", content=b"not-a-wav").status_code == 401
        # 401 precedes body parsing, so an unauthorized caller cannot probe the
        # audio decoder either.
        response = client.post(
            "/v1/sessions", json={"mode": "mt_asr"}, headers={"Authorization": _CREDENTIAL}
        )
        assert response.status_code == 200


def test_probes_stay_reachable_when_auth_is_configured():
    """Nobody may break the platform liveness/readiness probes with a token."""
    app = create_app(EchoEngine, _AUTH)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/ready").status_code in (200, 503)
        client.post("/v1/admin/drain", headers={"Authorization": _CREDENTIAL})
        assert client.get("/ready").status_code == 503


@pytest.mark.parametrize("config", [ServiceConfig(), _AUTH])
@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"])
def test_interactive_docs_routes_are_not_served(config, path):
    """They are unauthenticated by construction and publish /v1/admin/drain."""
    app = create_app(EchoEngine, config)
    with TestClient(app) as client:
        assert client.get(path).status_code == 404


def test_remote_drain_is_rejected_without_a_presented_credential():
    for config in (ServiceConfig(batch_wait_ms=1), _AUTH):
        app = create_app(EchoEngine, config)
        with TestClient(app, client=("203.0.113.7", 4242)) as client:
            response = client.post("/v1/admin/drain")
            assert response.status_code == 401
            assert client.get("/ready").status_code == 200


def test_configured_credential_is_required_even_from_loopback():
    """A same-host reverse proxy makes every caller's peer address 127.0.0.1."""
    app = create_app(EchoEngine, _AUTH)
    with TestClient(app, client=("127.0.0.1", 4242)) as client:
        assert client.post("/v1/admin/drain").status_code == 401
        assert client.get("/ready").status_code == 200
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01))
    with TestClient(app, client=("127.0.0.1", 4242)) as client:
        assert client.post("/v1/admin/drain").status_code == 200


@pytest.mark.parametrize("route", _WS_ROUTES)
def test_non_ascii_authorization_is_unauthorized_not_a_traceback(route):
    """Starlette decodes headers latin-1; compare_digest on such a str raises."""
    headers = {b"Authorization": b"Bearer \xff"}
    app = create_app(EchoEngine, _AUTH)
    with TestClient(app) as client:
        assert client.get("/v1/metadata", headers=headers).status_code == 401
        assert (
            client.post("/v1/sessions", json={"mode": "mt_asr"}, headers=headers).status_code == 401
        )
        with pytest.raises(WebSocketDenialResponse) as excinfo:  # noqa: SIM117
            with client.websocket_connect(route, subprotocols=["dicon.v1"], headers=headers):
                pass
        assert excinfo.value.status_code == 401


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "10.42.2.4", "example.net", ""])
def test_a_reachable_bind_without_a_credential_refuses_to_start(host):
    with pytest.raises(RuntimeError) as excinfo:
        resolve_bind_host({"DICON_HOST": host})
    assert "DICON_AUTH_HEADER" in str(excinfo.value)
    assert resolve_bind_host({"DICON_HOST": host, "DICON_AUTH_HEADER": _SECRET}) == host
    assert resolve_bind_host({"DICON_HOST": host, "DICON_AUTH_DISABLED": "1"}) == host
    assert _SECRET not in str(excinfo.value)  # the value never reaches an error


@pytest.mark.parametrize("host", [None, "127.0.0.1", "::1", "localhost", "127.5.5.5"])
def test_loopback_binds_need_no_credential_and_are_the_default(host):
    env = {} if host is None else {"DICON_HOST": host}
    assert resolve_bind_host(env) == (host or "127.0.0.1")


# --- F2: the escape hatch must not be advertised, and must not be silent -----


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "10.42.2.4", "example.net", ""])
def test_the_startup_refusal_does_not_teach_its_own_bypass(host):
    """The realistic path to an open service is an error message that offers one."""
    with pytest.raises(RuntimeError) as excinfo:
        resolve_bind_host({"DICON_HOST": host})
    message = str(excinfo.value)
    assert "DICON_AUTH_DISABLED" not in message
    assert "disable" not in message.lower()
    assert "opt out" not in message.lower()
    # It still has to say what to do instead.
    assert "DICON_AUTH_HEADER" in message and "127.0.0.1" in message


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "10.42.2.4", "example.net"])
@pytest.mark.parametrize("flag", ["1", "true", "YES", " on "])
def test_the_escape_hatch_logs_an_error_event_every_time(host, flag, caplog):
    with caplog.at_level(logging.ERROR, logger="dicon_serve.server"):
        assert resolve_bind_host({"DICON_HOST": host, "DICON_AUTH_DISABLED": flag}) == host
    records = [
        record
        for record in caplog.records
        if record.getMessage() == "auth.disabled_on_routable_bind"
    ]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    fields = records[0].fields
    assert fields["auth_configured"] is False
    assert fields["bind_host"] == host
    assert "UNAUTHENTICATED" in fields["detail"]


@pytest.mark.parametrize(
    "env",
    [
        {"DICON_HOST": "127.0.0.1", "DICON_AUTH_DISABLED": "1"},  # not routable
        {
            "DICON_HOST": "0.0.0.0",
            "DICON_AUTH_HEADER": _SECRET,
            "DICON_AUTH_DISABLED": "1",
        },  # authenticated
        {"DICON_HOST": "0.0.0.0", "DICON_AUTH_DISABLED": "no"},  # not honoured
    ],
)
def test_no_hatch_event_when_the_hatch_did_not_open(env, caplog):
    with caplog.at_level(logging.ERROR, logger="dicon_serve.server"):  # noqa: SIM117
        with contextlib.suppress(RuntimeError):
            resolve_bind_host(env)
    assert not [
        record
        for record in caplog.records
        if record.getMessage() == "auth.disabled_on_routable_bind"
    ]


def test_the_hatch_event_renders_as_one_json_line_without_the_credential(caplog):
    """The JSON formatter is what an operator's log aggregator actually reads."""
    with caplog.at_level(logging.ERROR, logger="dicon_serve.server"):
        resolve_bind_host({"DICON_HOST": "0.0.0.0", "DICON_AUTH_DISABLED": "1"})
    (record,) = [r for r in caplog.records if r.getMessage() == "auth.disabled_on_routable_bind"]
    payload = json.loads(JsonFormatter().format(record))
    assert payload["level"] == "error"
    assert payload["event"] == "auth.disabled_on_routable_bind"
    assert payload["auth_configured"] is False
    assert _SECRET not in json.dumps(payload)


# --- F2: the posture is externally observable -------------------------------


@pytest.mark.parametrize("config, expected", [(ServiceConfig(), False), (_AUTH, True)])
def test_metrics_carry_an_auth_configured_gauge(config, expected):
    app = create_app(EchoEngine, config)
    headers = {"Authorization": _CREDENTIAL} if expected else {}
    with TestClient(app) as client:
        body = client.get("/metrics", headers=headers).text
        assert "# TYPE dicon_auth_configured gauge" in body
        assert f"dicon_auth_configured {1.0 if expected else 0.0}" in body


def test_metadata_reports_that_the_worker_is_serving_unauthenticated():
    """The open case is the one that matters, and it needs no credential to see."""
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1))
    with TestClient(app) as client:
        assert client.get("/v1/metadata").json()["auth_configured"] is False
    app = create_app(EchoEngine, _AUTH)
    with TestClient(app) as client:
        metadata = client.get("/v1/metadata", headers={"Authorization": _CREDENTIAL}).json()
        assert metadata["auth_configured"] is True
        # An added field must not disturb what the smoke job gates on.
        assert metadata["protocol_version"] == "1.0"
        assert set(metadata) >= {
            "service",
            "service_version",
            "protocol_version",
            "ready",
            "draining",
            "model",
            "limits",
        }


# --- F3/F6: a credential that is too weak, or unpresentable, is rejected -----


@pytest.mark.parametrize(
    "credential",
    [
        "zq9",  # three characters
        "",  # empty
        "Bearer zq9",  # the scheme word carries no secrecy
        "Bearer zq9456789abcde",  # fifteen characters, one short
        "zq9456789abcde",  # fifteen, no scheme word
    ],
)
def test_a_trivially_short_credential_is_rejected_at_config_time(credential):
    with pytest.raises(ValueError) as excinfo:
        ServiceConfig(auth_header=credential)
    assert "auth_header" in str(excinfo.value)
    assert "zq9" not in str(excinfo.value)  # the value never reaches an error


@pytest.mark.parametrize(
    "credential",
    [
        "Bearer f4c1a8d0e2b6947ç",  # a byte >= 0x80 after utf-8
        "Bearer €0123456789abcdef",  # euro sign
        "Bearer 0123456789abcdef ",  # trailing whitespace HTTP strips
        " Bearer 0123456789abcdef",  # leading whitespace HTTP strips
        "Bearer 0123456789abcdef\n",  # CR/LF is forbidden in a value
    ],
)
def test_an_unpresentable_credential_is_rejected_at_config_time(credential):
    """It would 401 every caller while looking correctly configured."""
    with pytest.raises(ValueError):
        ServiceConfig(auth_header=credential)


@pytest.mark.parametrize(
    "credential",
    [
        "Bearer 0123456789abcdef",  # exactly at the floor
        "0123456789abcdef",  # no scheme word
        "Basic " + "a" * 40,
    ],
)
def test_a_credential_at_or_above_the_floor_is_accepted(credential):
    assert ServiceConfig(auth_header=credential).auth_header == credential


@pytest.mark.parametrize("credential", ["zq9", "Bearer zq9", "zq9é0123456789abc"])
def test_the_fence_rejects_a_weak_credential_before_anything_loads(credential):
    """A fence that accepts a one-character credential has no lock behind it."""
    with pytest.raises(ValueError) as excinfo:
        resolve_bind_host({"DICON_HOST": "0.0.0.0", "DICON_AUTH_HEADER": credential})
    assert "zq9" not in str(excinfo.value)


# --- SR-092: the credential arrives in a FILE, and holds more than one -------

_SECOND = "Bearer 9d4B7e2A0c6F5183"  # the "new" value during a rotation


def _credential_file(tmp_path, body):
    path = tmp_path / "credential"
    path.write_text(body)
    return str(path)


def test_a_credential_file_is_read_and_is_the_deployed_form(tmp_path):
    """The value must never have to appear in an env var a host can leak."""
    path = _credential_file(tmp_path, _CREDENTIAL)
    assert resolve_auth_credentials({"DICON_AUTH_HEADER_FILE": path}) == (_CREDENTIAL,)
    assert resolve_bind_host({"DICON_HOST": "0.0.0.0", "DICON_AUTH_HEADER_FILE": path}) == "0.0.0.0"


@pytest.mark.parametrize(
    "body",
    [
        _CREDENTIAL,  # no trailing newline
        _CREDENTIAL + "\n",  # exactly one, the `echo` case
        _CREDENTIAL + "\n\n\n",  # trailing blank lines
        "\n" + _CREDENTIAL + "\n",  # a leading blank line
    ],
)
def test_exactly_one_newline_per_line_is_stripped_and_blank_lines_ignored(tmp_path, body):
    """`echo value > file` must not produce a refusal about whitespace.

    config.py rejects surrounding whitespace, so a newline left on the value
    would 401 every caller behind an error message that never says "newline".
    Nothing else is stripped: see the leading-space case below.
    """
    path = _credential_file(tmp_path, body)
    assert resolve_auth_credentials({"DICON_AUTH_HEADER_FILE": path}) == (_CREDENTIAL,)


def test_every_line_of_the_file_is_accepted_so_a_rotation_costs_no_401s(tmp_path):
    """Add the new value, roll, move clients, remove the old value, roll again.

    A worker that accepted only one value would 401 every client that had
    already moved on, for the whole rotation window, because an L4 load
    balancer sends them to whichever half of the fleet it likes.
    """
    path = _credential_file(tmp_path, f"{_CREDENTIAL}\n{_SECOND}\n")
    assert resolve_auth_credentials({"DICON_AUTH_HEADER_FILE": path}) == (_CREDENTIAL, _SECOND)
    config = ServiceConfig(auth_headers=(_CREDENTIAL, _SECOND), batch_wait_ms=1)
    app = create_app(EchoEngine, config)
    with TestClient(app) as client:
        for credential in (_CREDENTIAL, _SECOND):  # the LATER entry too
            response = client.get("/v1/metadata", headers={"Authorization": credential})
            assert response.status_code == 200
            assert response.json()["auth_configured"] is True
        assert (
            client.get("/v1/metadata", headers={"Authorization": "Bearer " + "z" * 20}).status_code
            == 401
        )
        body = client.get("/metrics", headers={"Authorization": _SECOND}).text
        assert "dicon_auth_configured 1.0" in body


def test_an_empty_credential_file_is_no_credential_and_still_fences_the_bind(tmp_path):
    """The dangerous reading of an empty file is "auth configured, value empty"."""
    for body in ("", "\n", "   \n\n\t\n"):
        path = _credential_file(tmp_path, body)
        assert resolve_auth_credentials({"DICON_AUTH_HEADER_FILE": path}) == ()
        assert ServiceConfig(auth_headers=()).accepted_auth_headers == ()
        with pytest.raises(RuntimeError) as excinfo:
            resolve_bind_host({"DICON_HOST": "0.0.0.0", "DICON_AUTH_HEADER_FILE": path})
        message = str(excinfo.value)
        assert "DICON_AUTH_HEADER" in message and "127.0.0.1" in message
        assert "DICON_AUTH_DISABLED" not in message  # never teaches its bypass


@pytest.mark.parametrize(
    "entry",
    [
        " " + _CREDENTIAL,  # a leading space HTTP would strip
        _CREDENTIAL + " ",  # a trailing space, same
        "Bearer zq9é0123456789abc",  # non-ASCII: unpresentable
        "Bearer zq9456789abcde",  # fifteen characters, one short
    ],
)
def test_every_entry_is_validated_and_the_value_never_reaches_the_error(tmp_path, entry):
    """One bad line refuses the whole file: a half-loaded fleet is worse."""
    path = _credential_file(tmp_path, f"{_CREDENTIAL}\n{entry}\n")
    with pytest.raises(ValueError) as excinfo:
        resolve_auth_credentials({"DICON_AUTH_HEADER_FILE": path})
    message = str(excinfo.value)
    assert "line 2" in message and path in message
    assert entry.strip() not in message and "zq9" not in message


def test_a_missing_or_unreadable_file_names_the_path_and_nothing_else(tmp_path):
    missing = str(tmp_path / "absent")
    with pytest.raises(RuntimeError) as excinfo:
        resolve_auth_credentials({"DICON_AUTH_HEADER_FILE": missing})
    assert missing in str(excinfo.value)

    unreadable = tmp_path / "unreadable"
    unreadable.write_text(_CREDENTIAL)
    unreadable.chmod(0o000)
    try:
        if os.access(str(unreadable), os.R_OK):  # root ignores the mode
            pytest.skip("running as root: the mode cannot make a file unreadable")
        with pytest.raises(RuntimeError) as excinfo:
            resolve_auth_credentials({"DICON_AUTH_HEADER_FILE": str(unreadable)})
    finally:
        unreadable.chmod(0o600)
    message = str(excinfo.value)
    assert str(unreadable) in message
    assert _SECRET not in message


def test_setting_both_the_file_and_the_variable_is_refused(tmp_path):
    """Precedence is what an operator gets wrong mid-rotation; refuse instead."""
    path = _credential_file(tmp_path, _CREDENTIAL)
    with pytest.raises(RuntimeError) as excinfo:
        resolve_auth_credentials({"DICON_AUTH_HEADER_FILE": path, "DICON_AUTH_HEADER": _CREDENTIAL})
    message = str(excinfo.value)
    assert "DICON_AUTH_HEADER" in message and "DICON_AUTH_HEADER_FILE" in message
    assert _SECRET not in message
    with pytest.raises(ValueError):
        ServiceConfig(auth_header=_CREDENTIAL, auth_headers=(_SECOND,))


def test_authorize_compares_every_entry_rather_than_stopping_at_a_match():
    """Uniform timing: an early return would leak which entry matched."""
    compared = []
    real = secrets.compare_digest

    def counting(left, right):
        compared.append(right)
        return real(left, right)

    config = ServiceConfig(auth_headers=(_CREDENTIAL, _SECOND))
    with mock.patch.object(app_module.secrets, "compare_digest", counting):
        asyncio.run(app_module._authorize(config, _CREDENTIAL))  # FIRST matches
        assert len(compared) == 2  # both still compared
        compared.clear()
        with pytest.raises(Unauthorized):
            asyncio.run(app_module._authorize(config, "Bearer " + "z" * 20))
        assert len(compared) == 2


def test_tail_below_one_encoder_frame_declines_a_sub_subsampling_flush():
    """A final flush shorter than one subsampling window must be declined.

    Regression for the crash found by the SR-091 MT harness on 2026-08-23
    (LibriSpeechMix test-clean-2mix cut 93, `test-clean-2mix-1681`): a 64-sample
    tail produced mel_length 9 against pre_cache 8, i.e. ONE effective frame,
    which conv subsampling reduces to ZERO encoder frames. The Conformer's
    relative-attention rel_shift then reshaped an empty tensor and raised
    "cannot reshape tensor of 0 elements into shape [1, 8, -1, 0]", killing the
    session. 75 of that set's 2620 cuts (2.9%) end in such a tail.
    """
    engine = object.__new__(RealStreamingEngine)
    engine._final_padding_samples = 0
    engine.pipeline = SimpleNamespace(
        aligner=SimpleNamespace(hop_samples=160, subsampling_factor=8)
    )
    window = 8 * 160  # one encoder frame's worth of audio

    def tail(remaining_samples):
        state = SimpleNamespace(audio=SimpleNamespace(end=100_000 + remaining_samples))
        transcript = SimpleNamespace(mel_index=100_000 // 160)
        return engine._tail_below_one_encoder_frame(state, transcript)

    # The measured failure: a 64-sample tail is far below one window.
    assert tail(64) is True
    # Nothing left at all -- the case the older guard already covered.
    assert tail(0) is True
    # One sample short of a window is still unusable.
    assert tail(window - 1) is True


class _RecordingAsr:
    """Fake ASR scheduler for driving `_asr_round` without a model.

    Records `submit_owned`/`finalize_without_audio` calls instead of running
    an encoder, and exposes just the surface `_asr_round` touches:
    `model.encoder.streaming_cfg`, `ready_rows`, `submit_owned`, `tick`, and
    `finalize_without_audio`.
    """

    def __init__(self, streaming_cfg):
        self.model = SimpleNamespace(encoder=SimpleNamespace(streaming_cfg=streaming_cfg))
        self.submitted = []
        self.finalized = []
        self.ready_rows = ()

    def submit_owned(self, work):
        self.submitted.append(work)

    def tick(self):
        return []

    def finalize_without_audio(self, row, audio_time):
        self.finalized.append((row, audio_time))
        return AsrEmission(row=row, words=(), partial_tokens=(), emitted_frames=0, final=True)


def test_asr_round_forces_finalisation_and_clears_the_row_for_a_short_final_tail():
    """SR-096 / #64: declining sub-window work must pair with forced finalisation.

    `_prepare_asr_work` DECLINES a final flush whose tail cannot fill one
    encoder frame (the crash fixed in 7cb9071, `_tail_below_one_encoder_frame`).
    If `_asr_round` did not also force `finalize_without_audio` for that exact
    row, the row would sit in `state.rows` forever -- no more audio is ever
    coming for a diar-final, diar-done session -- turning the crash into a
    hang, which is worse. This asserts the two halves are actually wired
    together: no ASR work submitted, `finalize_without_audio` called with the
    right `audio_time`, a `final` event emitted, and -- the anti-hang property
    -- the row removed from `state.rows`.
    """
    streaming_cfg = SimpleNamespace(chunk_size=8, pre_encode_cache_size=2, shift_size=6)

    class _NoPreprocessor:
        def __call__(self, *, input_signal, length):
            pytest.fail("a declined short tail must never reach feature extraction")

    engine = object.__new__(RealStreamingEngine)
    engine._final_padding_samples = 0
    engine.asr = _RecordingAsr(streaming_cfg)
    engine.pipeline = SimpleNamespace(
        cfg=SimpleNamespace(device="cpu", diar_mask_mode="hard"),
        aligner=SimpleNamespace(hop_samples=160, n_fft=0, subsampling_factor=8),
        model=SimpleNamespace(preprocessor=_NoPreprocessor()),
    )
    audio = FloatAudioRing()
    audio.append(np.zeros(64, dtype=np.float32))  # far below the 1280-sample window
    row = RowRef("s", 1, 0)
    transcript = _Transcript(row=row, mel_index=0, frame_cursor=0)
    state = SimpleNamespace(
        session_id="s",
        audio=audio,
        received=64,
        probabilities=ProbabilityRing(),
        diar_done=True,
        diar_final=True,
        mode=Mode.MT,
        rows={0: transcript},
    )
    engine.sessions = {"s": state}

    events = {"s": []}
    result = engine._asr_round(events, {})

    assert engine.asr.submitted == []
    assert engine.asr.finalized == [(row, 64 / 16_000)]
    assert [event.kind for event in events["s"]] == ["final"]
    # The anti-hang property: the row is closed, not left open with no more
    # audio ever coming to trigger another attempt.
    assert 0 not in state.rows
    assert result is True


def test_asr_round_submits_work_for_a_full_window_tail_and_skips_forced_finalisation():
    """Negative control for the SR-096 pairing above.

    A tail that clears one whole encoder window (>= `subsampling_factor *
    hop_samples`) must NOT be declined -- this proves the guard is not
    silently over-declining every final flush. Real ASR work must be
    submitted and the forced-finalisation branch must not fire for this row.
    """
    streaming_cfg = SimpleNamespace(chunk_size=8, pre_encode_cache_size=2, shift_size=6)

    class _StackPreprocessor:
        def __call__(self, *, input_signal, length):
            # Deterministic two-bin mel with no padding-sensitive operation,
            # matching the idiom used by the ASR-preprocessing tests above.
            return torch.stack((input_signal, input_signal + 1), dim=1), length

    engine = object.__new__(RealStreamingEngine)
    engine._final_padding_samples = 0
    engine.asr = _RecordingAsr(streaming_cfg)
    engine.pipeline = SimpleNamespace(
        cfg=SimpleNamespace(device="cpu", diar_mask_mode="hard"),
        aligner=SimpleNamespace(hop_samples=160, n_fft=0, subsampling_factor=8),
        model=SimpleNamespace(preprocessor=_StackPreprocessor()),
    )
    window = 8 * 160  # subsampling_factor * hop_samples -- exactly one encoder window
    audio = FloatAudioRing()
    audio.append(np.arange(window, dtype=np.float32))
    row = RowRef("s", 1, 0)
    transcript = _Transcript(row=row, mel_index=0, frame_cursor=0)
    probabilities = ProbabilityRing()
    values = np.zeros((8, 4), dtype=np.float32)
    values[:, :2] = 0.75
    probabilities.append(values)
    state = SimpleNamespace(
        session_id="s",
        audio=audio,
        probabilities=probabilities,
        diar_done=True,
        diar_final=True,
        mode=Mode.MT,
        rows={0: transcript},
    )
    engine.sessions = {"s": state}

    events = {"s": []}
    engine._asr_round(events, {})

    assert len(engine.asr.submitted) == 1
    assert engine.asr.submitted[0].row == row
    assert engine.asr.finalized == []


# --- SR-098 (#66): clean drain close and same-instance session resume --------
#
# Resume ships DEFAULT OFF: a session that outlives its transport keeps its
# worker slot, and nothing in this fast tier can measure the capacity cost of
# that (no model, no audio). Time is driven through tiny configured windows
# plus condition polls, never fixed delays.


def _wait_until(predicate, timeout=5.0, interval=0.01):
    """Poll a condition; tests assert on state changes, not elapsed time."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _collect_until_timeout(scheduler, session_id, timeout=0.2):
    async def drain():
        events = []
        while True:
            try:
                events.append(await scheduler.next_event(session_id, timeout=timeout))
            except asyncio.TimeoutError:
                return events

    return drain


def _lost_transport():
    """A minimal WebSocket whose receive() always ends in an abrupt disconnect.

    TestClient cancels the app task before it can process a client-side
    disconnect (pre-existing behaviour, verified against the pristine tree),
    so tests drive ``_serve_claimed_websocket``'s transport-loss branch
    directly and deterministically.
    """

    class LostTransport:
        async def accept(self, subprotocol=None):
            pass

        async def receive(self):
            raise WebSocketDisconnect(1000)

        async def send_json(self, payload):
            pass

        async def close(self, code=1000, reason=None):
            pass

    return LostTransport()


def _end_websocket(ws):
    """Exit a WebSocketTestSession, tolerating TestClient's cancel race.

    Exiting sends the disconnect and immediately cancels the app task; when
    the handler is mid-cleanup the session future ends cancelled and
    ``__exit__`` raises ``CancelledError`` (pre-existing behaviour, verified
    against the pristine tree). The portal is still torn down by then, so
    swallowing it leaves no thread behind.
    """
    with contextlib.suppress(asyncio.CancelledError, concurrent.futures.CancelledError):
        ws.__exit__(None, None, None)


def test_resume_defaults_off_and_off_disconnect_destroys_the_session():
    """With the switch off, disconnect destroys the session as always and no
    replay state is ever retained."""

    async def scenario():
        engine = EchoEngine()
        config = ServiceConfig(batch_wait_ms=1)
        assert config.resume_enabled is False  # the default IS the off switch
        scheduler = Scheduler(lambda: engine, config)
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
            sid = accepted.session_id
            await scheduler.start_stream(sid)
            await scheduler.next_event(sid)
            assert scheduler._resume_buffers == {}  # absence, not just default
            await app_module._serve_claimed_websocket(_lost_transport(), scheduler, sid, config)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if sid in engine.cancelled:
                    break
                await asyncio.sleep(0.02)
            assert sid in engine.cancelled  # destroyed, as today
            assert sid not in scheduler._claimed_transports
            assert sid not in scheduler._event_queues
            assert scheduler._resume_buffers == {}  # nothing retained
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_a_detached_session_survives_disconnect_then_grace_expires_it():
    async def scenario():
        engine = EchoEngine()
        # The grace must be wide enough that the "survived" assertion below
        # cannot lose a race with the reaper on a loaded runner: it asserts a
        # state that is only true INSIDE the window. At 50 ms this test failed
        # on CI (run 33151603019) while passing locally, which is the signature
        # of a timing assumption, not a regression. Expiry is still genuinely
        # observed — the loop below polls for it rather than assuming it.
        config = ServiceConfig(batch_wait_ms=1, resume_enabled=True, resume_grace_seconds=2.0)
        scheduler = Scheduler(lambda: engine, config)
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            sid = accepted.session_id
            await scheduler.start_stream(sid)
            await scheduler.next_event(sid)
            await app_module._serve_claimed_websocket(_lost_transport(), scheduler, sid, config)
            assert sid not in scheduler._claimed_transports  # reattachable
            assert (await scheduler.stats())["active_sessions"] == 1
            assert sid not in engine.cancelled  # survived
            assert sid in scheduler._resume_buffers
            # Generous because the grace is now 2 s and a loaded runner adds
            # scheduling delay on top; the loop breaks as soon as it expires,
            # so the normal cost is the grace, not this bound.
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if (await scheduler.stats())["active_sessions"] == 0:
                    break
                await asyncio.sleep(0.02)
            assert (await scheduler.stats())["active_sessions"] == 0
            assert sid in engine.cancelled  # then cancelled
            assert sid not in scheduler._resume_buffers
            with pytest.raises(ResumeUnavailable) as gone:
                await scheduler.begin_resume(sid, 0)
            assert gone.value.reason == "unknown_session"
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_reattach_replays_exactly_the_events_after_the_presented_seq():
    """Positive control for every rejection test below: valid resumes work."""

    async def scenario():
        scheduler = Scheduler(
            EchoEngine,
            ServiceConfig(
                batch_wait_ms=1,
                resume_enabled=True,
                resume_buffer_events=32,
                resume_grace_seconds=30,
            ),
        )
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
            sid = accepted.session_id
            await scheduler.start_stream(sid)
            pcm = np.zeros(1600, dtype="<i2").tobytes()
            await scheduler.push_pcm(sid, pcm)
            await scheduler.push_pcm(sid, pcm)
            seen = await _collect_until_timeout(scheduler, sid)()
            assert [(event["seq"], event["type"]) for event in seen] == [
                (0, "session.state"),
                (1, "transcript.partial"),
                (2, "transcript.partial"),
            ]
            # The transport died after seq 1: seq 2 is the one missed event.
            missed = await scheduler.begin_resume(sid, 1)
            assert missed == 1
            replayed = await _collect_until_timeout(scheduler, sid)()
            # Strictly after seq 1, in order, no duplicates, no gaps — then
            # the ack, which carries the next seq so order stays monotonic.
            assert [(event["seq"], event["type"]) for event in replayed] == [
                (2, "transcript.partial"),
                (3, "session.resumed"),
            ]
            assert replayed[-1]["replayed_events"] == 1
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_resume_older_than_the_retained_buffer_fails_without_partial_replay():
    async def scenario():
        scheduler = Scheduler(
            EchoEngine,
            ServiceConfig(
                batch_wait_ms=1,
                resume_enabled=True,
                resume_buffer_events=4,
                resume_grace_seconds=30,
            ),
        )
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            sid = accepted.session_id
            await scheduler.start_stream(sid)
            await scheduler.next_event(sid)  # session.state, seq 0
            for _ in range(6):
                await scheduler.ping(sid)
                await scheduler.next_event(sid)  # pong, seqs 1..6
            ring = scheduler._resume_buffers[sid]
            assert [event["seq"] for event in ring] == [3, 4, 5, 6]
            with pytest.raises(ResumeUnavailable) as excinfo:
                await scheduler.begin_resume(sid, 1)
            assert excinfo.value.reason == "gap"
            assert "start a new session" in excinfo.value.message
            # Not one replayed event, and the claim was left untouched.
            assert not scheduler._event_queues[sid]._items
            assert scheduler.claim(sid)
            scheduler.release(sid)
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_resume_from_beyond_newest_or_with_no_history_is_refused():
    async def scenario():
        scheduler = Scheduler(
            EchoEngine,
            ServiceConfig(
                batch_wait_ms=1,
                resume_enabled=True,
                resume_buffer_events=8,
                resume_grace_seconds=30,
            ),
        )
        await scheduler.start()
        try:
            fresh = await scheduler.create(SessionCreate(mode=Mode.MT))
            with pytest.raises(ResumeUnavailable) as empty:
                await scheduler.begin_resume(fresh.session_id, 0)
            assert empty.value.reason == "gap"
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            sid = accepted.session_id
            await scheduler.start_stream(sid)
            await scheduler.next_event(sid)
            # A client claiming events it was never sent cannot be served.
            with pytest.raises(ResumeUnavailable) as ahead:
                await scheduler.begin_resume(sid, 99)
            assert ahead.value.reason == "gap"
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_resume_of_unknown_completed_or_cancelled_sessions_is_rejected():
    """Each rejection names `unknown_session`; the positive control above
    proves an identical setup succeeds when the session is live."""

    async def scenario():
        scheduler = Scheduler(
            EchoEngine, ServiceConfig(batch_wait_ms=1, resume_enabled=True, resume_grace_seconds=30)
        )
        await scheduler.start()
        try:
            with pytest.raises(ResumeUnavailable) as unknown:
                await scheduler.begin_resume("0" * 32, 0)
            assert unknown.value.reason == "unknown_session"

            completed = await scheduler.create(SessionCreate(mode=Mode.MT))
            await scheduler.start_stream(completed.session_id)
            await scheduler.next_event(completed.session_id)
            await scheduler.finish(completed.session_id)
            while (await scheduler.next_event(completed.session_id))["type"] != "session.completed":
                pass  # delivery releases the mailbox
            with pytest.raises(ResumeUnavailable) as done:
                await scheduler.begin_resume(completed.session_id, 0)
            assert done.value.reason == "unknown_session"

            cancelled = await scheduler.create(SessionCreate(mode=Mode.MT))
            await scheduler.cancel(cancelled.session_id)
            with pytest.raises(ResumeUnavailable) as gone:
                await scheduler.begin_resume(cancelled.session_id, 0)
            assert gone.value.reason == "unknown_session"
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_the_resume_ring_stays_bounded_over_a_long_session():
    async def scenario():
        scheduler = Scheduler(
            EchoEngine,
            ServiceConfig(
                batch_wait_ms=1,
                resume_enabled=True,
                resume_buffer_events=8,
                resume_grace_seconds=30,
            ),
        )
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            sid = accepted.session_id
            await scheduler.start_stream(sid)
            await scheduler.next_event(sid)
            ring = scheduler._resume_buffers[sid]
            for _ in range(40):
                await scheduler.ping(sid)
                await scheduler.next_event(sid, timeout=0.5)
                assert len(ring) <= 8  # never grows past its bound
            # Contiguous ascending window over the newest events only.
            assert [event["seq"] for event in ring] == list(range(33, 41))
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_an_unreattached_detached_session_is_cancelled_when_grace_expires():
    async def scenario():
        engine = EchoEngine()
        scheduler = Scheduler(
            lambda: engine,
            ServiceConfig(batch_wait_ms=1, resume_enabled=True, resume_grace_seconds=0.05),
        )
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            sid = accepted.session_id
            await scheduler.start_stream(sid)
            await scheduler.next_event(sid)
            await scheduler.detach_transport(sid)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if (await scheduler.stats())["active_sessions"] == 0:
                    break
                await asyncio.sleep(0.02)
            assert (await scheduler.stats())["active_sessions"] == 0
            assert sid in engine.cancelled
            assert sid not in scheduler._resume_buffers
            with pytest.raises(ResumeUnavailable) as gone:
                await scheduler.begin_resume(sid, 0)
            assert gone.value.reason == "unknown_session"
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_a_stale_detach_never_marks_a_live_reattached_session():
    """The ATTACH/DETACH race: the old transport's DETACH lands after the
    reattach. Marking detached there would let grace expiry kill a live,
    attached stream."""

    async def scenario():
        engine = EchoEngine()
        scheduler = Scheduler(
            lambda: engine,
            ServiceConfig(batch_wait_ms=1, resume_enabled=True, resume_grace_seconds=0.05),
        )
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            sid = accepted.session_id
            await scheduler.start_stream(sid)
            await scheduler.next_event(sid)
            await scheduler.push_pcm(sid, np.zeros(1600, dtype="<i2").tobytes())
            scheduler._claimed_transports.discard(sid)  # old transport lost
            assert await scheduler.begin_resume(sid, 0) == 1
            future = concurrent.futures.Future()
            scheduler._control.put_nowait(_Command(_Kind.DETACH, sid, None, future))
            await asyncio.wrap_future(future)  # stale DETACH lands
            deadline = time.monotonic() + 0.5  # several grace windows
            while time.monotonic() < deadline:
                assert (await scheduler.stats())["active_sessions"] == 1
                await asyncio.sleep(0.02)
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_websocket_reattach_replays_then_continues_live():
    app = create_app(
        EchoEngine,
        ServiceConfig(
            batch_wait_ms=1, resume_enabled=True, resume_buffer_events=16, resume_grace_seconds=30
        ),
    )
    audio = np.zeros(1600, dtype="<i2").tobytes()
    with TestClient(app) as client:
        scheduler = app.state.scheduler
        accepted = client.post(
            "/v1/sessions", json={"mode": "mt_asr", "expected_num_speakers": 1}
        ).json()
        url = accepted["websocket_url"]
        # No context manager: exiting one while the handler is mid-detach
        # cancels the app task (TestClient behaviour, pre-existing), so the
        # first socket's lifetime is managed explicitly.
        ws = client.websocket_connect(url, subprotocols=["dicon.v1"]).__enter__()
        try:
            ws.send_json({"type": "stream.start"})
            first = ws.receive_json()
            ws.send_bytes(audio)
            partial = ws.receive_json()
            assert first["seq"] == 0 and partial["seq"] == 1
            ws.close()  # abrupt transport loss
            sid = accepted["session_id"]
            assert _wait_until(lambda: sid not in scheduler._claimed_transports)
            reattached = client.websocket_connect(
                f"{url}?last_seq={partial['seq'] - 1}", subprotocols=["dicon.v1"]
            ).__enter__()
            try:
                replayed = reattached.receive_json()
                ack = reattached.receive_json()
                assert replayed["seq"] == partial["seq"]
                assert replayed["type"] == "transcript.partial"
                assert ack["type"] == "session.resumed"
                assert ack["replayed_events"] == 1
                assert ack["seq"] == partial["seq"] + 1
                reattached.send_bytes(audio)  # live events continue the seq
                live = reattached.receive_json()
                assert live["seq"] == ack["seq"] + 1
                assert live["type"] == "transcript.partial"
            finally:
                _end_websocket(reattached)
        finally:
            _end_websocket(ws)


def test_resume_authorization_is_identical_to_a_fresh_connection():
    """A session id is a public identifier, never a bearer token."""
    app = create_app(
        EchoEngine,
        ServiceConfig(
            auth_header=_CREDENTIAL,
            batch_wait_ms=1,
            resume_enabled=True,
            resume_buffer_events=16,
            resume_grace_seconds=30,
        ),
    )
    headers = {"Authorization": _CREDENTIAL}
    with TestClient(app) as client:
        scheduler = app.state.scheduler
        accepted = client.post("/v1/sessions", json={"mode": "mt_asr"}, headers=headers).json()
        url = accepted["websocket_url"]
        ws = client.websocket_connect(url, subprotocols=["dicon.v1"], headers=headers).__enter__()
        try:
            ws.send_json({"type": "stream.start"})
            state = ws.receive_json()
            ws.close()
        finally:
            _end_websocket(ws)
        sid = accepted["session_id"]
        assert _wait_until(lambda: sid not in scheduler._claimed_transports)
        # Unauthenticated reattach: refused at the handshake exactly like an
        # unauthenticated fresh connect on the same URL.
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect(f"{url}?last_seq={state['seq']}", subprotocols=["dicon.v1"]),
        ):
            pass
        with pytest.raises(WebSocketDenialResponse) as fresh_denied:  # noqa: SIM117
            with client.websocket_connect(url, subprotocols=["dicon.v1"]):
                pass
        assert denied.value.status_code == fresh_denied.value.status_code == 401
        assert (
            denied.value.json()["error"]["code"]
            == fresh_denied.value.json()["error"]["code"]
            == "unauthorized"
        )
        # Positive control: the same reattach WITH the credential resumes.
        with client.websocket_connect(
            f"{url}?last_seq={state['seq']}", subprotocols=["dicon.v1"], headers=headers
        ) as ws:
            ack = ws.receive_json()
            assert ack["type"] == "session.resumed"
            assert ack["replayed_events"] == 0


def test_a_resume_request_against_a_worker_with_resume_disabled_is_refused():
    """Explicit refusal, never a silent fallback to an ordinary connect."""
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1))
    with TestClient(app) as client:
        accepted = client.post("/v1/sessions", json={"mode": "mt_asr"}).json()
        url = f"{accepted['websocket_url']}?last_seq=0"
        with pytest.raises(WebSocketDisconnect) as excinfo:  # noqa: SIM117
            with client.websocket_connect(url, subprotocols=["dicon.v1"]) as ws:
                event = ws.receive_json()
                assert event["type"] == "error"
                assert event["code"] == "validation"
                assert "disabled" in event["message"]
                ws.receive_json()  # next read hits the close frame
        assert excinfo.value.code == 4400  # positive control: resume-on test above
        # ...and the session itself is untouched by the refused attempt.
        assert accepted["session_id"] in app.state.scheduler._event_queues


def _read_until_close(ws, timeout: float = 5.0):
    """Collect events until the server closes; return (events, close code).

    Bounded deliberately. ``ws.receive_json()`` blocks forever when the server
    never sends a close frame, so an unbounded loop turns a close-code
    regression (#79) into a HUNG test run instead of a failing one — measured:
    with the explicit close removed from ``_serve_claimed_websocket``, the two
    end-to-end close-code tests produced no output at all until an external
    watchdog killed them, while the ``_RecordingTransport`` test failed in
    3.04 s. A healthy server closes immediately, so this ceiling is never
    reached and costs no wall time.
    """

    def collect():
        events = []
        while True:
            try:
                events.append(ws.receive_json())
            except WebSocketDisconnect as exc:
                return events, exc.code

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(collect).result(timeout=timeout)
    except concurrent.futures.TimeoutError as exc:
        raise AssertionError(
            "server never sent a close frame within "
            f"{timeout}s; a real client observes that as an abrupt 1006 (#79)"
        ) from exc
    finally:
        pool.shutdown(wait=False)


class _RecordingTransport:
    """Minimal transport for driving ``_serve_claimed_websocket`` directly."""

    def __init__(self):
        self.closed = []
        self.sent = []
        self._server_done = asyncio.Event()

    async def accept(self, subprotocol=None):
        pass

    async def receive(self):
        await self._server_done.wait()  # park like a real receiver
        raise WebSocketDisconnect(1000)

    async def send_json(self, payload):
        self.sent.append(payload["type"])
        if payload["type"] == "session.completed":
            self._server_done.set()

    async def close(self, code=1000, reason=None):
        self.closed.append((code, reason))


def test_drain_terminal_event_closes_the_socket_with_code_1001():
    """Part 1's core contract, driven deterministically: when the terminal
    event arrives because a drain cancelled the session, the transport gets a
    real close frame — 1001, not an abrupt end."""

    async def scenario():
        engine = EchoEngine()
        config = ServiceConfig(batch_wait_ms=1)
        scheduler = Scheduler(lambda: engine, config)
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            sid = accepted.session_id
            await scheduler.start_stream(sid)
            await scheduler.next_event(sid)
            await scheduler.finish(sid)  # completed lands in mailbox
            scheduler._draining = True  # the drain cancelled it
            transport = _RecordingTransport()
            await app_module._serve_claimed_websocket(transport, scheduler, sid, config)
            assert transport.closed == [(1001, "server draining")]
            assert transport.sent[-1] == "session.completed"
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_terminal_completion_closes_the_socket_with_code_1000():
    """Without this close, clients see 1006 and cannot distinguish success
    from a network failure."""

    async def scenario():
        engine = EchoEngine()
        config = ServiceConfig(batch_wait_ms=1)
        scheduler = Scheduler(lambda: engine, config)
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            sid = accepted.session_id
            await scheduler.start_stream(sid)
            await scheduler.next_event(sid)
            await scheduler.finish(sid)
            transport = _RecordingTransport()
            await app_module._serve_claimed_websocket(transport, scheduler, sid, config)
            assert transport.closed == [(1000, "session completed")]
            assert transport.sent[-1] == "session.completed"
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_successful_session_closes_with_code_1000():
    engine = EchoEngine()
    app = create_app(lambda: engine, ServiceConfig(auth_header=_CREDENTIAL, batch_wait_ms=1))
    headers = {"Authorization": _CREDENTIAL}
    with TestClient(app) as client:
        accepted = client.post("/v1/sessions", json={"mode": "mt_asr"}, headers=headers).json()
        with client.websocket_connect(
            accepted["websocket_url"], subprotocols=["dicon.v1"], headers=headers
        ) as ws:
            ws.send_json({"type": "stream.start"})
            assert ws.receive_json()["type"] == "session.state"
            ws.send_json({"type": "stream.end"})
            events, close_code = _read_until_close(ws)
    assert events[-1]["type"] == "session.completed"
    assert close_code == 1000


def test_established_stream_validation_failure_delivers_error_then_closes():
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1))
    with TestClient(app) as client:
        accepted = client.post("/v1/sessions", json={"mode": "mt_asr"}).json()
        with client.websocket_connect(accepted["websocket_url"], subprotocols=["dicon.v1"]) as ws:
            ws.send_json({"type": "stream.start"})
            assert ws.receive_json()["type"] == "session.state"
            ws.send_json({"type": "not-a-real-message"})
            events, close_code = _read_until_close(ws)
    assert events[0]["type"] == "error"
    assert events[0]["code"] == "validation"
    assert events[0]["retryable"] is False
    assert close_code == 4400


def test_admin_drain_endpoint_produces_the_same_notice_and_1001_close():
    engine = EchoEngine()
    app = create_app(
        lambda: engine,
        ServiceConfig(auth_header=_CREDENTIAL, batch_wait_ms=1, drain_timeout_seconds=0.01),
    )
    headers = {"Authorization": _CREDENTIAL}
    with TestClient(app) as client:
        accepted = client.post("/v1/sessions", json={"mode": "mt_asr"}, headers=headers).json()
        with client.websocket_connect(
            accepted["websocket_url"], subprotocols=["dicon.v1"], headers=headers
        ) as ws:
            ws.send_json({"type": "stream.start"})
            assert ws.receive_json()["type"] == "session.state"
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                posted = pool.submit(client.post, "/v1/admin/drain", headers=headers)
                notice = ws.receive_json()
                completed = ws.receive_json()
                events, close_code = _read_until_close(ws)
                assert posted.result().json() == {"draining": True, "active_sessions": 0}
        assert notice["type"] == "drain.notice"
        assert completed["type"] == "session.completed"
        assert events == []
        assert close_code == 1001  # the actual close code
        assert accepted["session_id"] in engine.cancelled


def test_resume_env_parsing_defaults_to_off_and_validates_values():
    assert resume_config_from_env({}) == {}
    for value in ("0", "false", "no", "off", "", "  "):
        assert resume_config_from_env({"DICON_SESSION_RESUME": value}) == {}
    assert resume_config_from_env({"DICON_SESSION_RESUME": "1"}) == {"resume_enabled": True}
    parsed = resume_config_from_env(
        {
            "DICON_SESSION_RESUME": "true",
            "DICON_RESUME_BUFFER_EVENTS": "512",
            "DICON_RESUME_GRACE_SECONDS": "2.5",
        }
    )
    assert parsed == {
        "resume_enabled": True,
        "resume_buffer_events": 512,
        "resume_grace_seconds": 2.5,
    }
    with pytest.raises(ValueError, match="DICON_RESUME_BUFFER_EVENTS"):
        resume_config_from_env({"DICON_SESSION_RESUME": "1", "DICON_RESUME_BUFFER_EVENTS": "zero"})
    with pytest.raises(ValueError, match="DICON_RESUME_GRACE_SECONDS"):
        resume_config_from_env({"DICON_SESSION_RESUME": "1", "DICON_RESUME_GRACE_SECONDS": "-1"})
    with pytest.raises(ValueError, match="positive"):
        ServiceConfig(resume_buffer_events=0)
    with pytest.raises(ValueError, match="positive"):
        ServiceConfig(resume_grace_seconds=0)


def test_detached_grace_boundary_is_strict_and_clearable():
    session = Session("s", "r", Mode.MT, "auto")
    assert not session.detached_beyond_grace(now=100.0, grace_seconds=10.0)
    session.mark_detached(now=90.0)
    assert not session.detached_beyond_grace(now=100.0, grace_seconds=10.0)
    assert session.detached_beyond_grace(now=100.01, grace_seconds=10.0)
    session.clear_detached()
    assert not session.detached_beyond_grace(now=200.0, grace_seconds=10.0)


def test_websocket_denial_sends_no_headers_of_its_own():
    """Regression: duplicate Content-Length made the 401 unparseable.

    uvicorn's sansio WebSocket path builds this denial with
    `conn.reject(status, body)` -- which already sets Content-Length and
    Content-Type -- and then calls `response.headers.update(our_headers)`.
    websockets' `Headers.update` APPENDS rather than replaces, because a header
    may legitimately repeat, so any header we set arrives as a second
    Content-Length and a second, contradicting Content-Type. A strict client
    (the `websockets` library, and any browser) then refuses to parse the
    response at all with `InvalidMessage: did not receive a valid HTTP
    response`, which silently broke the documented "treat a 401 on the upgrade
    as an auth failure" contract for every real client.

    Starlette's in-process TestClient is lenient about duplicated headers and
    never caught this; it was found by pointing a real client at a real server.
    So this test pins the property directly rather than through TestClient.
    """
    sent = {}

    class RecordingWebSocket:
        async def send_denial_response(self, response):
            sent["response"] = response

    async def deny():
        await app_module._deny_websocket(RecordingWebSocket(), Unauthorized("nope"))

    asyncio.run(deny())
    response = sent["response"]
    assert response.status_code == 401
    assert response.raw_headers == [], (
        "the denial response must set no headers; uvicorn appends its own and "
        "duplicates make the response unparseable to strict clients"
    )
    assert json.loads(response.body)["error"]["code"] == "unauthorized"


def test_a_finished_session_logs_how_it_ended(caplog):
    """#233: the worker log must say how a session ended once the client is gone."""

    async def scenario():
        scheduler = Scheduler(EchoEngine, ServiceConfig(batch_wait_ms=1))
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT))
            await scheduler.start_stream(accepted.session_id)
            await scheduler.push_pcm(accepted.session_id, np.zeros(1600, dtype="<i2").tobytes())
            await scheduler.finish(accepted.session_id)
            while (await scheduler.next_event(accepted.session_id))["type"] != "session.completed":
                pass
        finally:
            await scheduler.shutdown()

    with caplog.at_level(logging.INFO, logger="dicon_serve.scheduler"):
        asyncio.run(scenario())
    (record,) = [r for r in caplog.records if r.getMessage() == "session.completed"]
    assert record.fields["reason"] == "end_of_stream"
    assert record.fields["finalization_seconds"] >= 0
    assert record.fields["partials_coalesced"] == 0
    assert record.fields["slow_consumer"] is False


def _queued(kind, session_id):
    return _Command(kind, session_id, None, concurrent.futures.Future())


def test_collection_ends_once_every_streaming_session_has_supplied_audio():
    # #259: each connection has one audio push in flight, so once every
    # streaming session has one queued, waiting for more cannot grow the batch.
    scheduler = Scheduler(EchoEngine, ServiceConfig(batch_wait_ms=400, max_sessions=2))
    scheduler._commands.put_nowait(_queued(_Kind.AUDIO, "a"))
    scheduler._commands.put_nowait(_queued(_Kind.FINISH, "b"))
    began = time.monotonic()
    commands = scheduler._collect_commands({"a", "b"})
    assert [c.session_id for c in commands] == ["a", "b"]
    assert time.monotonic() - began < 0.2


def test_collection_waits_for_a_missing_streaming_session():
    scheduler = Scheduler(EchoEngine, ServiceConfig(batch_wait_ms=300, max_sessions=2))
    scheduler._commands.put_nowait(_queued(_Kind.AUDIO, "a"))
    began = time.monotonic()
    commands = scheduler._collect_commands({"a", "b"})
    assert [c.session_id for c in commands] == ["a"]
    assert time.monotonic() - began >= 0.25
