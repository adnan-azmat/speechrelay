"""Fast, model-free guards for the meeting verification sweep."""

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "sweep_ts_meeting_verification", ROOT / "scripts/sweep_ts_meeting_verification.py"
)
assert SPEC and SPEC.loader
SWEEP = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = SWEEP
SPEC.loader.exec_module(SWEEP)

TRIALS = [
    {"target_present": True, "admitted": True, "correct_slot": True, "verify_cosine": 0.8},
    {"target_present": True, "admitted": True, "correct_slot": True, "verify_cosine": 0.1},
    {"target_present": True, "admitted": True, "correct_slot": False, "verify_cosine": 0.2},
    {"target_present": True, "admitted": True, "correct_slot": False, "verify_cosine": 0.9},
    {"target_present": False, "admitted": True, "correct_slot": False, "verify_cosine": 0.05},
    {"target_present": False, "admitted": True, "correct_slot": False, "verify_cosine": 0.85},
    {"target_present": True, "admitted": False, "correct_slot": False, "verify_cosine": 0.5},
]


def _write_result(tmp_path, corpus="ami-sdm"):
    path = tmp_path / f"{corpus}.json"
    path.write_text(json.dumps({"corpus": corpus, "trials": TRIALS}))
    return path


def test_outcome_maps_every_admission_class():
    assert SWEEP._outcome(TRIALS[0]) == "correct_lock"
    assert SWEEP._outcome(TRIALS[2]) == "wrong_lock"
    assert SWEEP._outcome(TRIALS[4]) == "absent_false_accept"
    assert SWEEP._outcome(TRIALS[6]) == "false_rejection"
    assert SWEEP._outcome({"target_present": False, "admitted": False}) == "absent_rejected"


def test_load_rows_refuses_results_without_verification(tmp_path):
    path = tmp_path / "plain.json"
    path.write_text(json.dumps({"corpus": "x", "trials": [{"target_present": True}]}))
    try:
        SWEEP.load_rows([path])
    except ValueError as error:
        assert "--verify" in str(error)
    else:  # pragma: no cover
        raise AssertionError("a result without verification fields must be refused")


def test_sweep_counts_removed_bad_locks_and_lost_correct(tmp_path):
    rows = SWEEP.load_rows([_write_result(tmp_path)])
    points = {
        point["threshold"]: point
        for point in SWEEP.sweep(rows, "ami-sdm", "verify_cosine", [0.0, 0.5])
    }
    assert points[0.0]["wrong_removed"] == 0 and points[0.0]["correct_kept"] == 2
    point = points[0.5]
    assert point["correct_kept"] == 1 and point["correct_lost"] == 1
    assert point["wrong_removed"] == 1 and point["absent_removed"] == 1


def test_calibrate_respects_the_correct_lock_budget(tmp_path):
    rows = SWEEP.load_rows([_write_result(tmp_path)])
    points = SWEEP.sweep(rows, "ami-sdm", "verify_cosine", [0.0, 0.5])
    assert SWEEP.calibrate(points, cost_budget=0.0)["threshold"] == 0.0
    chosen = SWEEP.calibrate(points, cost_budget=0.5)
    assert chosen["threshold"] == 0.5
    assert chosen["wrong_removed"] + chosen["absent_removed"] == 2


def test_calibrate_returns_none_when_every_point_overspends():
    points = [
        {"threshold": 0.5, "correct_cost_rate": 0.5, "wrong_removed": 1, "absent_removed": 0},
    ]
    assert SWEEP.calibrate(points, cost_budget=0.1) is None
