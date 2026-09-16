"""Fast, model-free guards for the meeting admission attribution."""

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "attribute_ts_meeting_admission", ROOT / "scripts/attribute_ts_meeting_admission.py"
)
assert SPEC and SPEC.loader
ATTR = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = ATTR
SPEC.loader.exec_module(ATTR)

N_FRAMES = 250
SUPERVISIONS = [("A", 0.0, 10.0), ("B", 10.0, 20.0)]
SESSIONS = {"m1": SUPERVISIONS}


def _activity(frames, quiet=0.05):
    values = [quiet] * N_FRAMES
    for frame in frames:
        values[frame] = 0.9
    return values


def _trial(present, target, primed, reference):
    return {
        "session_id": "m1",
        "target_present": present,
        "target_speaker": target,
        "primed_slot": primed,
        "reference_slot": reference,
    }


def test_oracle_frames_marks_half_open_intervals():
    speakers, activity = ATTR.oracle_frames(SUPERVISIONS, N_FRAMES)
    assert speakers == ["A", "B"]
    assert activity[0, :125].sum() == 125 and activity[0, 125:].sum() == 0
    assert activity[1, :125].sum() == 0 and activity[1, 125:].sum() == 125


def test_attribute_trial_reports_target_share_and_dominant():
    speakers, oracle = ATTR.oracle_frames(SUPERVISIONS, N_FRAMES)
    result = ATTR.attribute_trial(
        _activity(range(40)), speakers, oracle, target_present=True, target_speaker="A"
    )
    assert result["active_frames"] == 40
    assert result["dominant_speaker"] == "A"
    assert result["target_share"] == 1.0
    assert result["slot_purity"] == 1.0


def test_attribute_trial_separates_early_drift_from_start_wrong():
    speakers, oracle = ATTR.oracle_frames(SUPERVISIONS, N_FRAMES)
    early = ATTR.attribute_trial(
        _activity(range(40)), speakers, oracle, target_present=True, target_speaker="B"
    )
    late = ATTR.attribute_trial(
        _activity(range(200, 240)), speakers, oracle, target_present=True, target_speaker="B"
    )
    assert early["early_dominant_speaker"] == "A" and late["early_dominant_speaker"] == "B"


def test_attribute_classifies_and_reproduces_the_run_counts():
    entries = [
        {"trial": _trial(True, "A", 0, 0), "activity": _activity(range(40))},
        {"trial": _trial(True, "A", 0, 1), "activity": _activity(range(40))},
        {"trial": _trial(True, "A", 0, 1), "activity": _activity(range(125, 165))},
        {"trial": _trial(True, "A", 0, 0), "activity": _activity([])},
        {"trial": _trial(False, "Z", 2, None), "activity": _activity(range(40))},
        {"trial": _trial(False, "Z", 2, None), "activity": _activity([])},
    ]
    result = ATTR.attribute(entries, SESSIONS)
    summary = result["summary"]
    assert summary["correct_locks"] == 1
    assert summary["wrong_locks"] == 2
    assert summary["wrong_locks_target_majority"] == 1
    assert summary["wrong_locks_other_speaker"] == 1
    assert summary["false_rejections"] == 1
    assert summary["absent_false_accepts"] == 1
    assert summary["wrong_locks_target_share"]["mean"] == 0.5
    assert summary["wrong_locks_target_share"]["dominant_is_target"] == 1
    assert summary["wrong_locks_target_share"]["early_dominant_is_target"] == 1


def test_check_run_totals_rejects_a_mismatch():
    summary = {
        "present_trials": 1,
        "absent_trials": 0,
        "correct_locks": 1,
        "wrong_locks": 0,
        "false_rejections": 0,
        "absent_false_accepts": 0,
    }
    ATTR.check_run_totals(summary, dict(summary))
    try:
        ATTR.check_run_totals(summary, {"correct_locks": 2})
    except ValueError as error:
        assert "correct_locks" in str(error)
    else:  # pragma: no cover - the assertion above must fail
        raise AssertionError("a mismatched run summary must raise")


def test_load_pairs_rejects_a_length_mismatch(tmp_path):
    result = tmp_path / "result.json"
    result.write_text(
        json.dumps({"trials": [{"session_id": "m1"}], "summary": {"correct_locks": 1}})
    )
    activity = tmp_path / "activity.jsonl"
    activity.write_text("")
    try:
        ATTR._load_pairs([(result, activity)])
    except ValueError as error:
        assert "dump rows" in str(error)
    else:  # pragma: no cover
        raise AssertionError("a length mismatch must raise")
