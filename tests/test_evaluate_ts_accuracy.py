"""Fast, model-free guards for the cross-host TS accuracy report."""

import copy
import importlib.util
import io
import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "evaluate_ts_accuracy", ROOT / "scripts/evaluate_ts_accuracy.py"
)
assert SPEC and SPEC.loader
TS = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TS
SPEC.loader.exec_module(TS)
PAIR_SPEC = importlib.util.spec_from_file_location(
    "pair_ts_accuracy", ROOT / "scripts/pair_accuracy_runs.py"
)
assert PAIR_SPEC and PAIR_SPEC.loader
PAIR = importlib.util.module_from_spec(PAIR_SPEC)
sys.modules[PAIR_SPEC.name] = PAIR
PAIR_SPEC.loader.exec_module(PAIR)

# Copied from a real prequant.py artifact manifest; update if that schema changes.
REAL_ARTIFACT_MANIFEST = {
    "format": "dicon_serve_prequant",
    "format_version": 1,
    "torch_version": "2.6.0+cpu",
    "quantized_engine": "fbgemm",
    "source_nemo": "nvidia/stt_en_fastconformer_hybrid_large_streaming_multi",
    "precision": "int8_per_channel_asr_only",
    "exclude": ["decoder"],
    "fddt_fused_on_load": True,
    "state_file": "model_int8.pt",
    "state_bytes": 1234,
    "build_timing_s": 12.3,
    "quantization": {"scheme": "per_channel"},
    "fusion": {"fddt": True},
}


def _artifact(tmp_path, manifest=None, state_bytes=b"int8 state"):
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    payload = copy.deepcopy(REAL_ARTIFACT_MANIFEST if manifest is None else manifest)
    (artifact / "manifest.json").write_text(json.dumps(payload))
    state_file = payload.get("state_file")
    if state_file is not None:
        (artifact / state_file).write_bytes(state_bytes)
    return artifact


def _trials():
    return [
        {
            "session_id": "b",
            "mix_clean": "b.wav",
            "textgrid": "b.TextGrid",
            "target_present": True,
            "target_speaker": "2",
            "enrollment_audio": "e2.wav",
            "enrollment_source_id": "e2",
        },
        {
            "session_id": "a",
            "mix_clean": "a.wav",
            "textgrid": "a.TextGrid",
            "target_present": False,
            "target_speaker": "9",
            "enrollment_audio": "e9.wav",
            "enrollment_source_id": "e9",
        },
    ]


def _report(limit=None):
    selected = _trials() if limit is None else _trials()[:limit]
    report = TS.build_report(
        trials=selected,
        limit=limit,
        environment={
            "hostname": "host",
            "torch": "2.6.0+cpu",
            "torch_threads": 16,
            "allocated_physical_cores": 16,
            "cpu_features": {},
            "artifact": "/artifact",
        },
        artifact_metadata={"manifest": copy.deepcopy(REAL_ARTIFACT_MANIFEST)},
    )
    for trial in selected:
        report["sessions"].append(
            {
                "session_id": trial["session_id"],
                "target_present": trial["target_present"],
                "admitted": not trial["target_present"],
                "correct_slot": False,
                "lock_s": None,
                "independent": {
                    "text": "hyp",
                    "score": {
                        "session_id": trial["session_id"],
                        "cp_errors": 1 if trial["target_present"] else 0,
                        "cp_length": 10 if trial["target_present"] else 0,
                        "cp_wer": 0.1 if trial["target_present"] else 0.0,
                    },
                },
            }
        )
    report.update(status="passed", completed_cuts=len(report["sessions"]))
    return report


def test_pairing_helper_accepts_ts_schema(tmp_path):
    baseline, candidate = _report(), _report()
    PAIR.build_report(
        baseline,
        candidate,
        baseline_path=str(tmp_path / "intel.json"),
        candidate_path=str(tmp_path / "amd.json"),
        samples=20,
    )
    broken = copy.deepcopy(candidate)
    del broken["sessions"][0]["independent"]["score"]
    with pytest.raises(KeyError, match="score"):
        PAIR.build_report(baseline, broken, baseline_path="a", candidate_path="b", samples=20)


def test_slot_activity_dump_has_only_offline_sweep_inputs_and_rounds_probabilities():
    dump = io.StringIO()
    TS._write_slot_activity(
        dump,
        {"session_id": "session", "target_present": True},
        primed_slot=1,
        reference_slot=None,
        probabilities=np.array([[0.1, 0.123456], [0.2, 0.99999]]),
    )
    assert json.loads(dump.getvalue()) == {
        "session_id": "session",
        "target_present": True,
        "primed_slot": 1,
        "reference_slot": None,
        "activity": [0.1235, 1.0],
    }


def test_corpus_hash_is_sorted_and_detects_changed_trial():
    assert TS.corpus_sha256(_trials()) == TS.corpus_sha256(list(reversed(_trials())))
    changed = _trials()
    changed[0]["enrollment_source_id"] = "other"
    assert TS.corpus_sha256(_trials()) != TS.corpus_sha256(changed)


def test_limit_is_explicitly_not_gate_eligible():
    assert _report()["gate_eligible"] is True
    limited = _report(1)
    assert limited["limit"] == 1 and limited["gate_eligible"] is False


def test_prepared_report_preserves_real_limit_from_main_call_shape():
    prepared = [
        {**_trials()[index % len(_trials())], "session_id": f"s{index}"} for index in range(3)
    ]
    common = {
        "prepared_trials": prepared,
        "environment": {},
        "artifact_metadata": {},
        "requested_cuts": 3,
        "excluded_enrollment_session_ids": [],
        "requested_trials": prepared,
    }
    limited = TS.build_prepared_report(limit=3, **common)
    assert limited["gate_eligible"] is False
    assert limited["limit"] == 3
    assert limited["config"]["limit"] == 3
    full = TS.build_prepared_report(limit=None, **common)
    assert full["gate_eligible"] is True


def test_present_and_absent_rates_are_not_pooled():
    rows = [
        {
            "target_present": True,
            "admitted": False,
            "correct_slot": False,
            "lock_s": None,
            "independent": {"score": {"cp_errors": 1, "cp_length": 10}},
        },
        {
            "target_present": False,
            "admitted": True,
            "correct_slot": False,
            "lock_s": None,
            "independent": {"score": {"cp_errors": 0, "cp_length": 0}},
        },
        {
            "target_present": False,
            "admitted": False,
            "correct_slot": False,
            "lock_s": None,
            "independent": {"score": {"cp_errors": 0, "cp_length": 0}},
        },
    ]
    summary = TS._summary(rows, lambda scores: {"n": len(scores)})
    assert summary["false_rejection_rate"] == 1.0
    assert summary["target_absent_false_accept_rate"] == 0.5
    pooled = (1 + 1) / 3
    assert summary["false_rejection_rate"] != pooled
    assert summary["target_absent_false_accept_rate"] != pooled


def test_artifact_metadata_accepts_real_manifest_without_files(tmp_path):
    metadata = TS._artifact_metadata(_artifact(tmp_path))
    assert set(REAL_ARTIFACT_MANIFEST) == {
        "format",
        "format_version",
        "torch_version",
        "quantized_engine",
        "source_nemo",
        "precision",
        "exclude",
        "fddt_fused_on_load",
        "state_file",
        "state_bytes",
        "build_timing_s",
        "quantization",
        "fusion",
    }
    assert metadata["manifest"] == REAL_ARTIFACT_MANIFEST
    assert metadata["torch_version"] == REAL_ARTIFACT_MANIFEST["torch_version"]


def test_artifact_metadata_requires_state_file(tmp_path):
    manifest = copy.deepcopy(REAL_ARTIFACT_MANIFEST)
    del manifest["state_file"]
    with pytest.raises(ValueError, match="no state_file"):
        TS._artifact_metadata(_artifact(tmp_path, manifest))


def test_artifact_metadata_requires_existing_state_file(tmp_path):
    manifest = copy.deepcopy(REAL_ARTIFACT_MANIFEST)
    manifest["state_file"] = "missing.pt"
    artifact = _artifact(tmp_path, manifest)
    (artifact / "missing.pt").unlink()
    with pytest.raises(FileNotFoundError, match="state file is missing"):
        TS._artifact_metadata(artifact)


def test_artifact_metadata_hashes_real_state_file_bytes(tmp_path):
    state_bytes = b"actual quantized state bytes"
    metadata = TS._artifact_metadata(_artifact(tmp_path, state_bytes=state_bytes))
    import hashlib

    assert metadata["state_file_sha256"] == hashlib.sha256(state_bytes).hexdigest()


def _enrollment_index(tmp_path):
    return {
        "100": [
            ["mix-a", str(tmp_path / "mix-a.wav"), 2.0],
            ["first", str(tmp_path / "first.wav"), 5.0],
            ["filler-a", str(tmp_path / "filler-a.wav"), 4.0],
            ["filler-b", str(tmp_path / "filler-b.wav"), 4.0],
        ]
    }


def _published_choose(index, speaker, session):
    used = set(session.split("_"))
    candidates = [entry for entry in index.get(str(speaker), []) if entry[0] not in used]
    return max(candidates, key=lambda entry: float(entry[2]))[1] if candidates else None


def _synthetic_load(lengths):
    def load(path):
        return np.full(lengths[Path(path).stem], float(len(Path(path).stem)), dtype=np.float32)

    return load


def test_short_first_enrollment_concatenates_independent_utterances(tmp_path):
    index = _enrollment_index(tmp_path)
    lengths = {"mix-a": 32_000, "first": 80_000, "filler-a": 64_000, "filler-b": 64_000}
    enrollment = TS.build_enrollment(
        index, "100", "mix-a_mix-b", index["100"][1][1], _published_choose, _synthetic_load(lengths)
    )
    assert enrollment is not None
    samples, ids = enrollment
    assert len(samples) == 12 * 16_000
    assert ids == ["first", "filler-a", "filler-b"]
    assert samples[-1] == 8.0  # filler-b speech, not silence padding


def test_under_12_second_independent_pool_is_excluded_and_reported(tmp_path):
    index = {
        "100": [
            ["first", str(tmp_path / "first.wav"), 5.0],
            ["filler", str(tmp_path / "filler.wav"), 4.0],
        ]
    }
    enrollment = TS.build_enrollment(
        index,
        "100",
        "mix-a_mix-b",
        index["100"][0][1],
        _published_choose,
        _synthetic_load({"first": 80_000, "filler": 64_000}),
    )
    assert enrollment is None
    report = TS.build_report(
        trials=[],
        limit=None,
        environment={},
        artifact_metadata={},
        requested_cuts=1,
        excluded_enrollment_session_ids=["mix-a_mix-b"],
    )
    assert report["enrollment_excluded_cuts"] == 1
    assert report["excluded_enrollment_session_ids"] == ["mix-a_mix-b"]


def test_cutset_hash_uses_scored_trials_after_enrollment_exclusion():
    full = _trials()
    scored = [full[0]]
    report = TS.build_report(
        trials=scored,
        limit=None,
        environment={},
        artifact_metadata={},
        requested_cuts=2,
        excluded_enrollment_session_ids=[full[1]["session_id"]],
        requested_trials=full,
    )
    assert report["cutset_sha256"] == TS.corpus_sha256(scored)
    assert report["cutset_sha256"] != TS.corpus_sha256(full)


def test_enrollment_selection_is_deterministic(tmp_path):
    index = _enrollment_index(tmp_path)
    args = (index, "100", "mix-a_mix-b", index["100"][1][1], _published_choose)
    assert TS.enrollment_utterances(*args) == TS.enrollment_utterances(*args)
    assert [entry[0] for entry in TS.enrollment_utterances(*args)] == [
        "first",
        "filler-a",
        "filler-b",
    ]


def test_leaky_mixture_utterance_is_never_used_as_filler(tmp_path):
    index = _enrollment_index(tmp_path)
    selected = TS.enrollment_utterances(
        index, "100", "mix-a_mix-b", index["100"][1][1], _published_choose
    )
    assert [entry[0] for entry in selected] == ["first", "filler-a", "filler-b"]
