"""Stored turns (#268). The ordinary path is pinned by the contract fixture."""

import json
from collections import OrderedDict
from unittest.mock import Mock

from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import EngineEvent
from dicon_serve.service.protocol import Mode, SessionCreate
from dicon_serve.service.scheduler import Scheduler
from dicon_serve.service.turns import TurnLog


def partial(speaker, revision, prefix, words, at):
    return {
        "speaker": speaker,
        "revision": revision,
        "stable_prefix_words": prefix,
        "appended": words,
        "open_word": "",
        "audio_end_s": at,
    }


def texts(log):
    return [(line["speaker"], line["text"]) for line in log.lines()]


def test_a_disagreeing_final_keeps_turn_positions_with_its_words():
    log = TurnLog()
    log.partial(partial("speaker_0", 1, 0, ["a", "b"], 1.0))
    log.partial(partial("speaker_1", 1, 0, ["x"], 2.0))
    log.partial(partial("speaker_0", 2, 2, ["c"], 3.0))
    log.final({"speaker": "speaker_0", "text": "A b"})
    # The later turn starts past the final's two words, so it goes.
    assert texts(log) == [("speaker_0", "A b"), ("speaker_1", "x")]


def test_a_missed_partial_waits_for_the_final():
    log = TurnLog()
    log.partial(partial("speaker_0", 1, 0, ["a"], 1.0))
    log.partial(partial("speaker_0", 3, 4, ["e"], 2.0))
    log.partial(partial("speaker_0", 4, 5, ["f"], 2.5))
    assert texts(log) == [("speaker_0", "a")]
    log.final({"speaker": "speaker_0", "text": "a b c d e f"})
    assert texts(log) == [("speaker_0", "a b c d e f")]
    # The final's words are placed at the latest position seen, as in play.
    assert (log.lines()[0]["start_s"], log.lines()[0]["end_s"]) == (1.0, 2.0)


def test_a_turn_carries_its_words_spoken_span_only_when_every_word_is_timed():
    log = TurnLog()
    log.partial(partial("speaker_0", 1, 0, ["a", "b"], 1.28), [(0.1, 0.4), (0.5, 0.9)])
    log.partial(partial("speaker_1", 1, 0, ["x"], 1.92))
    log.partial(partial("speaker_0", 2, 2, ["c"], 2.56), [(2.0, 2.2)])
    first, untimed, last = log.lines()
    # Spoken span inside the publication span, which lags it (#271).
    assert (first["speech_start_s"], first["speech_end_s"]) == (0.1, 0.9)
    assert (first["start_s"], first["end_s"]) == (1.28, 1.28)
    assert "speech_start_s" not in untimed
    assert (last["speech_start_s"], last["speech_end_s"]) == (2.0, 2.2)
    # A corrected final cannot say which time belongs to which new word.
    log.final({"speaker": "speaker_0", "text": "A b c"})
    assert all("speech_start_s" not in line for line in log.lines())


def test_a_word_held_back_from_the_last_turn_does_not_move_the_next_one():
    # Live shape (2026-09-30): speaker 0's last word "no", spoken at 10.4 s,
    # was published with their next turn at 31.36 s.
    log = TurnLog()
    log.partial(partial("speaker_0", 1, 0, ["all", "round"], 7.68), [(5.2, 5.5), (5.5, 5.9)])
    log.partial(partial("speaker_1", 1, 0, ["like"], 15.36), [(12.96, 13.2)])
    log.partial(
        partial("speaker_0", 2, 2, ["no", "needed", "to"], 31.36),
        [(10.4, 10.6), (29.4, 29.8), (29.8, 30.0)],
    )
    # "will" lagged its turn by about 5 s; the first two words here are
    # published 1.5 s later than the rest, which is ordinary.
    log.partial(
        partial("speaker_1", 2, 1, ["will", "as", "the"], 113.28),
        [(105.9, 106.0), (110.2, 110.5), (110.5, 110.8)],
    )
    log.partial(
        partial("speaker_1", 3, 4, ["winds", "that"], 113.92), [(112.1, 112.4), (112.4, 112.6)]
    )
    log.partial(partial("speaker_0", 3, 5, ["i"], 131.6), [(109.84, 109.92)])
    spans = [(line.get("speech_start_s"), line.get("speech_end_s")) for line in log.lines()]
    # A turn that is nothing but a late word keeps the time it was spoken.
    assert spans == [(5.2, 5.9), (12.96, 13.2), (29.4, 30.0), (110.2, 112.6), (109.84, 109.92)]


def test_a_cancelled_session_stores_the_turns_it_had(tmp_path):
    # A cancelled session gets no finals, so before #268 it stored no text.
    scheduler = Scheduler(Mock, ServiceConfig(content_spool_path=str(tmp_path)))
    engine = Mock()
    engine.open.return_value = None
    engine.metrics.return_value = {}
    sessions = OrderedDict()
    accepted = scheduler._create(sessions, engine, SessionCreate(mode=Mode.MT, store_content=True))
    session = sessions[accepted.session_id]
    wire = scheduler._event_queues[session.session_id] = Mock()
    wire.put.return_value = "queued"
    event = partial("speaker_0", 1, 0, ["hello"], 0.64)
    scheduler._engine_event(session, EngineEvent("partial", {**event, "_word_times": [(0.2, 0.5)]}))
    scheduler._cancel(sessions, engine, session.session_id, "drain")
    scheduler._content_recorder.shutdown()
    # The word times reach the stored turn and never the wire.
    assert "_word_times" not in wire.put.call_args_list[0].args[0]
    path = tmp_path / session.session_id
    lines = [json.loads(line) for line in (path / "transcript.jsonl").read_text().splitlines()]
    assert [
        (line["type"], line["text"], line["start_s"], line["speech_start_s"]) for line in lines
    ] == [("transcript.turn", "hello", 0.64, 0.2)]
    assert json.loads((path / "manifest.json").read_text())["transcript_lines"] == 1
