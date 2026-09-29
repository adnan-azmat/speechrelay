"""Stored turns (#268). The ordinary path is pinned by the contract fixture."""

import json
from collections import OrderedDict
from unittest.mock import Mock

from dicon_serve.service.config import ServiceConfig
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


def test_a_cancelled_session_stores_the_turns_it_had(tmp_path):
    # A cancelled session gets no finals, so before #268 it stored no text.
    scheduler = Scheduler(Mock, ServiceConfig(content_spool_path=str(tmp_path)))
    engine = Mock()
    engine.open.return_value = None
    engine.metrics.return_value = {}
    sessions = OrderedDict()
    accepted = scheduler._create(sessions, engine, SessionCreate(mode=Mode.MT, store_content=True))
    session = sessions[accepted.session_id]
    scheduler._emit(session, "partial", partial("speaker_0", 1, 0, ["hello"], 0.64))
    scheduler._cancel(sessions, engine, session.session_id, "drain")
    scheduler._content_recorder.shutdown()
    path = tmp_path / session.session_id
    lines = [json.loads(line) for line in (path / "transcript.jsonl").read_text().splitlines()]
    assert [(line["type"], line["text"], line["start_s"]) for line in lines] == [
        ("transcript.turn", "hello", 0.64)
    ]
    assert json.loads((path / "manifest.json").read_text())["transcript_lines"] == 1
