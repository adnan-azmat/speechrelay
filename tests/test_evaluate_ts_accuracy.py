"""Fast, model-free guards for the cross-host TS accuracy report."""
import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("evaluate_ts_accuracy", ROOT / "scripts/evaluate_ts_accuracy.py")
assert SPEC and SPEC.loader
TS = importlib.util.module_from_spec(SPEC); sys.modules[SPEC.name] = TS; SPEC.loader.exec_module(TS)
PAIR_SPEC = importlib.util.spec_from_file_location("pair_ts_accuracy", ROOT / "scripts/pair_accuracy_runs.py")
assert PAIR_SPEC and PAIR_SPEC.loader
PAIR = importlib.util.module_from_spec(PAIR_SPEC); sys.modules[PAIR_SPEC.name] = PAIR; PAIR_SPEC.loader.exec_module(PAIR)


def _trials():
    return [{"session_id": "b", "mix_clean": "b.wav", "textgrid": "b.TextGrid", "target_present": True,
             "target_speaker": "2", "enrollment_audio": "e2.wav", "enrollment_source_id": "e2"},
            {"session_id": "a", "mix_clean": "a.wav", "textgrid": "a.TextGrid", "target_present": False,
             "target_speaker": "9", "enrollment_audio": "e9.wav", "enrollment_source_id": "e9"}]


def _report(limit=None):
    report = TS.build_report(trials=_trials(), limit=limit,
        environment={"hostname": "host", "torch": "2.6.0+cpu", "torch_threads": 16,
                     "allocated_physical_cores": 16, "cpu_features": {}, "artifact": "/artifact"},
        artifact_metadata={"manifest": {"files": {"model_int8.pt": {"sha256": "x"}}}})
    for trial in (_trials() if limit is None else _trials()[:limit]):
        report["sessions"].append({"session_id": trial["session_id"], "target_present": trial["target_present"],
            "admitted": not trial["target_present"], "correct_slot": False, "lock_s": None,
            "independent": {"text": "hyp", "score": {"session_id": trial["session_id"],
                "cp_errors": 1 if trial["target_present"] else 0,
                "cp_length": 10 if trial["target_present"] else 0, "cp_wer": .1 if trial["target_present"] else 0.}}})
    report.update(status="passed", completed_cuts=len(report["sessions"]))
    return report


def test_pairing_helper_accepts_ts_schema(tmp_path):
    baseline, candidate = _report(), _report()
    PAIR.build_report(baseline, candidate, baseline_path=str(tmp_path / "intel.json"),
                      candidate_path=str(tmp_path / "amd.json"), samples=20)
    broken = copy.deepcopy(candidate); del broken["sessions"][0]["independent"]["score"]
    with pytest.raises(KeyError, match="score"):
        PAIR.build_report(baseline, broken, baseline_path="a", candidate_path="b", samples=20)


def test_corpus_hash_is_sorted_and_detects_changed_trial():
    assert TS.corpus_sha256(_trials()) == TS.corpus_sha256(list(reversed(_trials())))
    changed = _trials(); changed[0]["enrollment_source_id"] = "other"
    assert TS.corpus_sha256(_trials()) != TS.corpus_sha256(changed)


def test_limit_is_explicitly_not_gate_eligible():
    assert _report()["gate_eligible"] is True
    limited = _report(1)
    assert limited["limit"] == 1 and limited["gate_eligible"] is False


def test_present_and_absent_rates_are_not_pooled():
    rows = [
        {"target_present": True, "admitted": False, "correct_slot": False, "lock_s": None,
         "independent": {"score": {"cp_errors": 1, "cp_length": 10}}},
        {"target_present": False, "admitted": True, "correct_slot": False, "lock_s": None,
         "independent": {"score": {"cp_errors": 0, "cp_length": 0}}},
        {"target_present": False, "admitted": False, "correct_slot": False, "lock_s": None,
         "independent": {"score": {"cp_errors": 0, "cp_length": 0}}},
    ]
    summary = TS._summary(rows, lambda scores: {"n": len(scores)})
    assert summary["false_rejection_rate"] == 1.0
    assert summary["target_absent_false_accept_rate"] == 0.5
    pooled = (1 + 1) / 3
    assert summary["false_rejection_rate"] != pooled
    assert summary["target_absent_false_accept_rate"] != pooled
