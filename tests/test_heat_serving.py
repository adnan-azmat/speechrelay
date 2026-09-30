"""Model-free HEAT ownership and serving lifecycle checks."""

import inspect
from types import SimpleNamespace

import numpy as np

from dicon_serve.service.heat_engine import HeatStreamingEngine
from dicon_serve.service.protocol import Mode
from dicon_serve.service.session import Session
from dicon_serve.streaming.asr_batch import AsrEmission
from dicon_serve.streaming.events import WordEvent
from dicon_serve.streaming.heat_router import CausalActivityRouter


def engine():
    obj = HeatStreamingEngine.__new__(HeatStreamingEngine)
    obj.streams, obj.speakers = 4, 8
    obj.heat, obj.sessions = {}, {}
    obj._generation = obj.overflow_frames = obj.unknown_words = obj.max_rows_seen = 0
    obj.config = SimpleNamespace(slot_min_evidence_frames=1, slot_preroll_frames=25)
    obj.diarizer = SimpleNamespace(
        add_session=lambda _: None, diarizer=SimpleNamespace(subsampling=8)
    )
    obj.asr = SimpleNamespace(add_row=lambda *a, **kw: None, _rows={})
    return obj


def push(obj, name, activity):
    state = obj.sessions[name]
    begin, _ = state.probabilities.append(activity)
    events = []
    obj._on_probabilities(state, begin, activity, events)
    return events


def test_eight_identities_reuse_four_rows_and_keep_session_isolation():
    obj = engine()
    for name in ("a", "b"):
        obj.open(Session(name, name, Mode.MT, "auto"))
    for slot in range(8):
        activity = np.zeros((2, 8))
        activity[:, slot] = 1
        push(obj, "a", activity)
    assert len(obj.sessions["a"].rows) == 4
    assert not obj.sessions["b"].rows
    owners = obj.heat["a"].owners.slice(0, 16)
    assert set(owners[owners >= 0]) == set(range(8))
    assert obj.overflow_frames == 0
    assert obj._owner(obj.sessions["a"], 3, 1.12, 1.28) == 7


def test_lazy_rows_and_explicit_overflow():
    obj = engine()
    obj.open(Session("a", "a", Mode.MT, "auto"))
    push(obj, "a", np.tile([1, 1, 0, 0, 0, 0, 0, 0], (15, 1)))
    assert len(obj.sessions["a"].rows) == 2
    events = push(obj, "a", np.ones((1, 8)))
    assert len(obj.sessions["a"].rows) == 4
    assert obj.overflow_frames == 4
    assert any(e.kind == "speaker" and e.payload["speaker"] == "unknown" for e in events)


def test_pending_word_survives_expired_history_without_guessing_extended_word():
    obj = engine()
    obj.open(Session("a", "a", Mode.MT, "auto"))
    push(obj, "a", np.tile([0, 0, 0, 0, 0, 1, 0, 0], (20, 1)))
    state = obj.sessions["a"]
    owner = obj._owner(state, 0, 0.16, 0.40)
    obj.heat["a"].pending[0] = (0.16, 0.40, owner)
    push(obj, "a", np.zeros((500, 8)))
    obj.heat["a"].owners.discard_before(145)
    assert obj._owner(state, 0, 0.16, 0.40) == 5
    assert obj._owner(state, 0, 0.16, 40.0) == -1


def test_final_is_grouped_by_physical_owner_and_late_times_are_global():
    obj = engine()
    obj.open(Session("a", "a", Mode.MT, "auto"))
    push(obj, "a", np.zeros((100, 8)))
    push(obj, "a", np.tile([0, 0, 0, 0, 0, 0, 1, 0], (20, 1)))
    state = obj.sessions["a"]
    row = state.rows[0]
    row.time_origin_seconds = 8.0
    events = []
    obj._publish_emission(
        state,
        row,
        AsrEmission(row.row, (WordEvent("hello", 0.0, 0.16, 10.0),), (), 2, True),
        events,
    )
    obj._flush_committed(state, events, final=True)
    assert events[0].payload["speaker"] == "speaker_6"
    assert obj.heat["a"].transcripts[6][0].start == 8.0
    # Stored turns get the late row's word in session time too (#271).
    assert events[0].payload["_word_times"] == [(8.0, 8.16)]
    assert not state.rows


def test_router_is_chunk_invariant():
    activity = np.random.default_rng(7).integers(0, 2, (100, 8))
    whole = CausalActivityRouter(8, 4, "least_recent").push(activity)
    router = CausalActivityRouter(8, 4, "least_recent")
    pieces = [router.push(a).owners for a in np.array_split(activity, 7)]
    np.testing.assert_array_equal(whole.owners, np.concatenate(pieces))


def test_pending_word_blocks_only_its_speakers_later_committed_words():
    obj = engine()
    obj.open(Session("a", "a", Mode.MT, "auto"))
    push(obj, "a", np.zeros((100, 8)))
    state = obj.sessions["a"]
    heat = obj.heat["a"]
    heat.pending[0] = (0.16, 0.32, 2)
    heat.waiting = {
        2: [WordEvent("later", 0.8, 0.96, 2.0)],
        3: [WordEvent("other", 0.8, 0.96, 2.0)],
    }
    events = []
    obj._flush_committed(state, events)
    assert [e.payload["speaker"] for e in events] == ["speaker_3"]
    heat.pending.clear()
    heat.waiting[2].append(WordEvent("earlier", 0.16, 0.32, 3.0))
    obj._flush_committed(state, events)
    assert events[-1].payload["appended"] == ["earlier", "later"]
    assert [w.word for w in heat.transcripts[2]] == ["earlier", "later"]


def test_final_keeps_published_order_when_word_start_times_tie():
    obj = engine()
    obj.diarizer.remove_session = lambda _: None
    obj.open(Session("a", "a", Mode.MT, "auto"))
    state = obj.sessions["a"]
    state.diar_final = state.diar_done = True
    # Two reused rows can attribute words with the same start but different
    # ends. Finalizing must not reorder words already sent in partials.
    obj.heat["a"].transcripts[7] = [
        WordEvent("first", 1.0, 1.4, 2.0),
        WordEvent("second", 1.0, 1.2, 3.0),
    ]
    events = []
    obj._finish_if_ready(state, events)
    assert events[0].payload["text"] == "first second"
    assert sum(event.kind == "completed" for event in events) == 1


def test_heat4_closes_a_speakers_last_word_while_the_dicon_engine_does_not(monkeypatch):
    # #274: HEAT4 enables the idle close; the rollback engine keeps the old rule.
    from dicon_serve.service.real_engine import RealStreamingEngine
    from dicon_serve.streaming.asr_batch import AsrBatchScheduler

    def fake_init(self, config, *, pipeline=None):
        self.asr = AsrBatchScheduler.__new__(AsrBatchScheduler)
        self.asr.idle_close_frames = None
        self.diarizer = SimpleNamespace(diarizer=SimpleNamespace(n_slots=8))

    monkeypatch.setattr(RealStreamingEngine, "__init__", fake_init)
    config = SimpleNamespace(max_asr_batch_rows=2, pipeline=SimpleNamespace(quantize_diar=False))
    assert HeatStreamingEngine(config, pipeline=object()).asr.idle_close_frames == 13
    default = inspect.signature(AsrBatchScheduler).parameters["idle_close_frames"].default
    assert default is None
