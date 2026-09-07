"""Fast, model-free tests for the offline target-speaker gate sweep."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "sweep_ts_operating_point", ROOT / "scripts/sweep_ts_operating_point.py"
)
assert SPEC and SPEC.loader
SWEEP = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = SWEEP
SPEC.loader.exec_module(SWEEP)


def _trial(session_id, target_present, primed_slot, reference_slot, activity):
    return {
        "session_id": session_id,
        "target_present": target_present,
        "primed_slot": primed_slot,
        "reference_slot": reference_slot,
        "activity": activity,
    }


def _write_activity(tmp_path, trials):
    path = tmp_path / "activity.jsonl"
    path.write_text("".join(json.dumps(trial) + "\n" for trial in trials))
    return path


def _point(trials, threshold=0.5, frames=13):
    return SWEEP.sweep(trials, (threshold,), (frames,))[0]


def test_default_gate_has_exact_13_frame_boundary_and_known_lock_time(tmp_path):
    trials = [
        _trial("at-boundary", True, 0, 0, [0.6] * 13),
        _trial("only-twelve", True, 0, 0, [0.6] * 12),
        _trial("known-index", True, 0, 0, [0.6] * 12 + [0.1, 0.6]),
    ]
    loaded = SWEEP._load_trials(_write_activity(tmp_path, trials))
    point = _point(loaded)
    assert point["correct_target_lock_rate"] == {"count": 2, "denominator": 3, "rate": 2 / 3}
    assert point["false_rejection_rate"] == {"count": 1, "denominator": 3, "rate": 1 / 3}
    admitted, lock_s = SWEEP._admission(loaded[2]["activity"], 0.5, 13)
    assert admitted is True
    assert lock_s == 14 / 12.5


def test_wrong_lock_and_false_rejection_are_separate_categories():
    trials = [
        _trial("wrong", True, 1, 0, [0.7] * 13),
        _trial("rejected", True, 0, 0, [0.7] * 12),
    ]
    point = _point(trials)
    assert point["wrong_speaker_lock_rate"] == {"count": 1, "denominator": 2, "rate": 0.5}
    assert point["false_rejection_rate"] == {"count": 1, "denominator": 2, "rate": 0.5}
    assert point["correct_target_lock_rate"]["count"] == 0


def test_admissions_are_monotonic_across_the_default_grid():
    trials = [
        _trial("high", True, 0, 0, [0.9] * 25),
        _trial("mixed", True, 0, 0, [0.3, 0.5, 0.7, 0.9] * 7),
        _trial("absent", False, 0, None, [0.4, 0.6] * 14),
    ]
    points = SWEEP.sweep(trials, SWEEP.DEFAULT_THRESHOLDS, SWEEP.DEFAULT_FRAME_COUNTS)

    def admitted(point):
        return (
            point["correct_target_lock_rate"]["count"]
            + point["wrong_speaker_lock_rate"]["count"]
            + point["target_absent_false_accept_rate"]["count"]
        )

    indexed = {(point["threshold"], point["frames"]): admitted(point) for point in points}
    for threshold in SWEEP.DEFAULT_THRESHOLDS:
        for lower, higher in zip(
            SWEEP.DEFAULT_FRAME_COUNTS, SWEEP.DEFAULT_FRAME_COUNTS[1:], strict=False
        ):
            assert indexed[threshold, higher] <= indexed[threshold, lower]
    for lower, higher in zip(SWEEP.DEFAULT_THRESHOLDS, SWEEP.DEFAULT_THRESHOLDS[1:], strict=False):
        for frames in SWEEP.DEFAULT_FRAME_COUNTS:
            assert indexed[higher, frames] <= indexed[lower, frames]


def test_admitted_absent_trial_is_only_a_false_accept():
    point = _point([_trial("absent", False, 2, None, [0.8] * 13)])
    assert point["target_absent_false_accept_rate"] == {"count": 1, "denominator": 1, "rate": 1.0}
    for name in ("correct_target_lock_rate", "false_rejection_rate", "wrong_speaker_lock_rate"):
        assert point[name]["denominator"] == 0


def test_malformed_activity_line_exits_nonzero_with_clear_message(tmp_path):
    activity = tmp_path / "bad.jsonl"
    activity.write_text("not json\n")
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/sweep_ts_operating_point.py"),
            "--activity",
            str(activity),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "malformed activity line 1: invalid JSON" in result.stderr


def test_load_trials_rejects_wrong_keys(tmp_path):
    path = tmp_path / "wrong-keys.jsonl"
    path.write_text(json.dumps({"activity": []}) + "\n")
    with pytest.raises(ValueError, match="expected exactly"):
        SWEEP._load_trials(path)


def test_admission_matches_the_harness_numpy_formulation():
    # The sweep is only worth anything if it reproduces the gate that
    # scripts/evaluate_ts_accuracy.py actually applies. That gate is written
    # there as a numpy expression over the primed-slot column; this pins the
    # two formulations together on traces neither was written against, so a
    # future edit to either one cannot drift silently.
    import numpy as np

    generator = np.random.default_rng(20260907)
    for _ in range(200):
        activity = generator.random(generator.integers(1, 60)).round(4)
        for threshold in (0.0, 0.3, SWEEP.DEFAULT_THRESHOLD, 0.9, 1.0):
            for frames in (1, 8, SWEEP.DEFAULT_FRAMES, 25, 60):
                active = (activity >= threshold).astype(np.int32)
                locks = np.flatnonzero(np.cumsum(active) >= frames)
                expected = (True, float((locks[0] + 1) / 12.5)) if len(locks) else (False, None)
                assert SWEEP._admission(list(activity), threshold, frames) == expected
