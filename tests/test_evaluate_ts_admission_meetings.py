"""Fast, model-free guards for the meeting-domain TS admission harness."""

import gzip
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "evaluate_ts_admission_meetings", ROOT / "scripts/evaluate_ts_admission_meetings.py"
)
assert SPEC and SPEC.loader
MEET = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MEET
SPEC.loader.exec_module(MEET)


def _session(session_id, supervisions, audio_path="audio.wav"):
    return {
        "session_id": session_id,
        "cut_id": f"{session_id}-0",
        "audio_path": audio_path,
        "supervisions": supervisions,
    }


def test_solo_intervals_remove_overlap_and_apply_min_duration():
    supervisions = [("A", 0.0, 10.0), ("B", 2.0, 4.0), ("B", 6.0, 14.0)]
    solo = MEET.solo_intervals(supervisions, min_duration=1.0)
    assert solo["A"] == [(0.0, 2.0), (4.0, 6.0)]
    assert solo["B"] == [(10.0, 14.0)]


def test_solo_intervals_drops_fully_blocked_speaker_and_short_pieces():
    solo = MEET.solo_intervals([("A", 0.0, 10.0), ("B", 1.0, 2.0)], min_duration=1.0)
    assert "A" in solo and "B" not in solo


def test_choose_enrollment_refuses_the_meeting_under_test():
    index = {
        "target": [
            {
                "recording_id": "meeting",
                "audio_path": "m.wav",
                "spans": [(0, 12)],
                "solo_seconds": 12.0,
            }
        ]
    }
    assert MEET.choose_enrollment(index, "target", "meeting", 12.0) is None
    other = {
        "recording_id": "elsewhere",
        "audio_path": "e.wav",
        "spans": [(0, 12)],
        "solo_seconds": 12.0,
    }
    index["target"].append(other)
    assert MEET.choose_enrollment(index, "target", "meeting", 12.0)["recording_id"] == "elsewhere"


def test_choose_enrollment_requires_the_minimum_and_is_deterministic():
    index = {
        "target": [
            {"recording_id": "b", "audio_path": "b.wav", "spans": [(0, 13)], "solo_seconds": 13.0},
            {"recording_id": "a", "audio_path": "a.wav", "spans": [(0, 11)], "solo_seconds": 11.0},
        ]
    }
    assert MEET.choose_enrollment(index, "target", "meeting", 12.0)["recording_id"] == "b"
    index["target"].append(
        {"recording_id": "a", "audio_path": "a.wav", "spans": [(0, 14)], "solo_seconds": 14.0}
    )
    assert MEET.choose_enrollment(index, "target", "meeting", 12.0)["recording_id"] == "a"


def test_choose_absent_speakers_excludes_everyone_in_the_meeting():
    index = {
        "here": [
            {"recording_id": "m", "audio_path": "m.wav", "spans": [(0, 12)], "solo_seconds": 12.0}
        ],
        "elsewhere": [
            {"recording_id": "m2", "audio_path": "m2.wav", "spans": [(0, 12)], "solo_seconds": 12.0}
        ],
    }
    assert MEET.choose_absent_speakers(index, {"here"}, "m", 12.0, 1) == ["elsewhere"]


def test_build_index_only_publishes_solo_audio():
    sessions = [_session("s1", [("A", 0.0, 6.0), ("B", 3.0, 9.0)])]
    index = MEET.build_index(sessions)
    assert index["A"][0]["spans"] == [(0.0, 3.0)]
    assert index["B"][0]["spans"] == [(6.0, 9.0)]


def test_trial_row_has_the_sweep_keys_and_rounds():
    probabilities = __import__("numpy").zeros((3, 4), dtype="float32")
    probabilities[:, 2] = [0.123456, 0.5, 0.9]
    row = MEET._trial_row(
        {"session_id": "s1", "target_present": True, "reference_slot": 1}, 2, probabilities
    )
    assert set(row) == {"session_id", "target_present", "primed_slot", "reference_slot", "activity"}
    assert row["activity"] == [0.1235, 0.5, 0.9]
    assert row["reference_slot"] == 1 and row["primed_slot"] == 2


def test_read_sessions_parses_the_lhotse_schema_without_lhotse(tmp_path):
    manifest = tmp_path / "sessions.jsonl.gz"
    cut = {
        "id": "sdm_A-0",
        "duration": 60.0,
        "supervisions": [
            {"speaker": "A", "start": 1.0, "duration": 2.0},
            {"speaker": "B", "start": 5.0, "duration": 1.0},
        ],
        "recording": {
            "id": "sdm_A",
            "sources": [{"type": "file", "source": "/data/A.wav"}],
        },
    }
    with gzip.open(manifest, "wt") as handle:
        handle.write(json.dumps(cut) + "\n")
    sessions = MEET._read_sessions(manifest)
    assert sessions[0]["session_id"] == "sdm_A"
    assert sessions[0]["audio_path"] == "/data/A.wav"
    assert sessions[0]["supervisions"] == [("A", 1.0, 3.0), ("B", 5.0, 6.0)]


def test_shard_is_a_deterministic_partition():
    sessions = [_session(f"s{index}", []) for index in range(5)]
    shards = [MEET._shard(sessions, index, 2) for index in range(2)]
    assert [session["session_id"] for session in shards[0]] == ["s0", "s2", "s4"]
    assert [session["session_id"] for session in shards[1]] == ["s1", "s3"]
