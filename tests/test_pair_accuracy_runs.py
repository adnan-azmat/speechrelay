"""Guard rails for the cross-run pairing helper.

Synthetic reports only — no model, no audio, no network. What is under test is
that the helper REFUSES to pair two runs that did not measure the same thing,
because a silent mispairing would produce a confident and wrong verdict, and
that the verdict it prints has the sign, the failure branch and the provenance
the caller is entitled to assume.
"""

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts/pair_accuracy_runs.py"
_SCRIPT_SPEC = importlib.util.spec_from_file_location("pair_accuracy_runs", _SCRIPT_PATH)
assert _SCRIPT_SPEC is not None and _SCRIPT_SPEC.loader is not None
_SCRIPT = importlib.util.module_from_spec(_SCRIPT_SPEC)
sys.modules[_SCRIPT_SPEC.name] = _SCRIPT
_SCRIPT_SPEC.loader.exec_module(_SCRIPT)
pair = _SCRIPT.pair

_SCHEDULES = {"aligned": 1, "stagger4": 4, "stagger8": 8}


def _score(session_id, errors, length):
    return {
        "session_id": session_id,
        "cp_errors": errors,
        "cp_length": length,
        "cp_wer": errors / length,
    }


def _report(
    errors,
    *,
    lengths=(100, 100, 100),
    sha="abc",
    seed=20260805,
    texts=None,
    threads=16,
    cores=16,
    status="passed",
    requested=3,
    completed=3,
    margin=0.10,
    schedules=None,
):
    sessions = []
    texts = texts or [f"hyp-{index}" for index in range(len(errors))]
    for index, (error, length) in enumerate(zip(errors, lengths, strict=False)):
        score = _score(f"cut-{index}", error, length)
        sessions.append(
            {
                "session_id": f"cut-{index}",
                "independent": {"score": score, "text": texts[index]},
                "batched": {
                    name: {"score": dict(score), "text": texts[index]}
                    for name in (schedules or _SCHEDULES)
                },
            }
        )
    return {
        "status": status,
        "requested_cuts": requested,
        "completed_cuts": completed,
        "cutset": "/corpus.jsonl.gz",
        "cutset_sha256": sha,
        "config": {
            "shuffle_seed": seed,
            "batch_rows": 2,
            "blank_bias": 0.5,
            "attention_context": [70, 13],
            "schedules": dict(schedules or _SCHEDULES),
            "noninferiority_margin_pp": margin,
        },
        "environment": {
            "hostname": "host-a",
            "torch": "2.6.0+cpu",
            "torch_threads": threads,
            "allocated_physical_cores": cores,
            "cpu_features": {"avx512_bf16": False},
            "artifact": "/artifact",
        },
        "artifact_metadata": {"manifest": {"files": {"model_int8.pt": {"sha256": "deadbeef"}}}},
        "sessions": sessions,
    }


def _run_cli(tmp_path, monkeypatch, baseline, candidate, *extra):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(baseline))
    b.write_text(json.dumps(candidate))
    monkeypatch.setattr(
        sys, "argv", ["pair_accuracy_runs.py", str(a), str(b), "--bootstrap-samples", "200", *extra]
    )
    _SCRIPT.main()


# --- the statistic -------------------------------------------------------


def test_identical_runs_have_zero_delta():
    report = _report([1, 2, 3])
    result = pair(report, copy.deepcopy(report), samples=200)
    assert result["delta_pp"] == 0.0
    assert result["ci95_pp"] == [0.0, 0.0]


def test_candidate_worse_is_positive():
    result = pair(_report([1, 1, 1]), _report([2, 2, 2]), samples=200)
    # three extra errors over 300 reference words = +1.0 pp.
    assert result["delta_pp"] == pytest.approx(1.0)
    assert result["ci95_pp"][1] > 0.0


def test_candidate_better_is_negative():
    result = pair(_report([2, 2, 2]), _report([1, 1, 1]), samples=200)
    assert result["delta_pp"] == pytest.approx(-1.0)


def test_batched_arm_pairs_too():
    result = pair(_report([1, 1, 1]), _report([2, 2, 2]), arm="aligned", samples=200)
    assert result["delta_pp"] == pytest.approx(1.0)


# --- guards: mismatched values -------------------------------------------


def test_different_cutset_is_refused():
    with pytest.raises(ValueError, match="cutset_sha256"):
        pair(_report([1, 1, 1]), _report([1, 1, 1], sha="def"), samples=200)


def test_different_config_is_refused():
    with pytest.raises(ValueError, match="shuffle_seed"):
        pair(_report([1, 1, 1]), _report([1, 1, 1], seed=1), samples=200)


@pytest.mark.parametrize("key", _SCRIPT.CONFIG_KEYS)
def test_every_guarded_config_key_is_checked(key):
    candidate = _report([1, 1, 1])
    candidate["config"][key] = "changed"
    with pytest.raises(ValueError, match=key):
        pair(_report([1, 1, 1]), candidate, samples=200)


@pytest.mark.parametrize("key", _SCRIPT.ENVIRONMENT_KEYS)
def test_every_guarded_environment_key_is_checked(key):
    candidate = _report([1, 1, 1])
    candidate["environment"][key] = 2
    with pytest.raises(ValueError, match=key):
        pair(_report([1, 1, 1]), candidate, samples=200)


def test_thread_count_mismatch_is_refused():
    with pytest.raises(ValueError, match="torch_threads"):
        pair(_report([1, 1, 1]), _report([1, 1, 1], threads=2), samples=200)


def test_schedule_mismatch_is_refused():
    candidate = _report([1, 1, 1], schedules={"aligned": 1, "stagger4": 2, "stagger8": 8})
    with pytest.raises(ValueError, match="schedules"):
        pair(_report([1, 1, 1]), candidate, samples=200)


# --- guards: absent on BOTH sides is a failure, not a match ---------------


@pytest.mark.parametrize(
    "path",
    [
        ("cutset_sha256",),
        *[("config", key) for key in _SCRIPT.CONFIG_KEYS],
        *[("environment", key) for key in _SCRIPT.ENVIRONMENT_KEYS],
    ],
)
def test_key_absent_on_both_sides_is_refused(path):
    baseline, candidate = _report([1, 1, 1]), _report([1, 1, 1])
    for report in (baseline, candidate):
        node = report
        for key in path[:-1]:
            node = node[key]
        del node[path[-1]]
    with pytest.raises(ValueError, match="does not record"):
        pair(baseline, candidate, samples=200)


@pytest.mark.parametrize(
    "path",
    [
        ("cutset_sha256",),
        *[("config", key) for key in _SCRIPT.CONFIG_KEYS],
        *[("environment", key) for key in _SCRIPT.ENVIRONMENT_KEYS],
    ],
)
def test_key_null_on_both_sides_is_refused(path):
    baseline, candidate = _report([1, 1, 1]), _report([1, 1, 1])
    for report in (baseline, candidate):
        node = report
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = None
    with pytest.raises(ValueError, match=r"records .* as null"):
        pair(baseline, candidate, samples=200)


def test_reports_with_no_config_at_all_are_refused():
    baseline, candidate = _report([1, 1, 1]), _report([1, 1, 1])
    for report in (baseline, candidate):
        del report["config"]
        del report["cutset_sha256"]
    with pytest.raises(ValueError, match="does not record"):
        pair(baseline, candidate, samples=200)


# --- guards: run completeness --------------------------------------------


def test_unfinished_run_is_refused():
    with pytest.raises(ValueError, match="did not finish"):
        pair(_report([1, 1, 1], status="running", completed=1), _report([1, 1, 1]), samples=200)


def test_partial_run_is_refused():
    with pytest.raises(ValueError, match="candidate run is partial: 2 of 3"):
        pair(_report([1, 1, 1]), _report([1, 1, 1], completed=2), samples=200)


def test_missing_status_is_refused():
    baseline = _report([1, 1, 1])
    del baseline["status"]
    with pytest.raises(ValueError, match="does not record status"):
        pair(baseline, _report([1, 1, 1]), samples=200)


# --- guards: session alignment -------------------------------------------


def test_misaligned_session_ids_are_refused():
    candidate = _report([1, 1, 1])
    candidate["sessions"][0]["independent"]["score"]["session_id"] = "other"
    with pytest.raises(ValueError, match="not aligned"):
        pair(_report([1, 1, 1]), candidate, samples=200)


def test_different_session_count_is_refused():
    candidate = _report([1, 1, 1])
    candidate["sessions"] = candidate["sessions"][:2]
    candidate["requested_cuts"] = candidate["completed_cuts"] = 2
    with pytest.raises(ValueError, match="scored 3 and 2 sessions"):
        pair(_report([1, 1, 1]), candidate, samples=200)


def test_different_reference_lengths_are_refused():
    with pytest.raises(AssertionError, match="different reference lengths"):
        pair(_report([1, 1, 1]), _report([1, 1, 1], lengths=(100, 100, 101)), samples=200)


def test_missing_arm_is_refused():
    baseline, candidate = _report([1, 1, 1]), _report([1, 1, 1])
    for report in (baseline, candidate):
        for session in report["sessions"]:
            del session["batched"]["stagger4"]
    with pytest.raises(ValueError, match="no arm 'stagger4'"):
        pair(baseline, candidate, arm="stagger4", samples=200)


def test_missing_hypothesis_text_is_refused():
    candidate = _report([1, 1, 1])
    for session in candidate["sessions"]:
        del session["independent"]["text"]
    with pytest.raises(ValueError, match="no hypothesis text"):
        pair(_report([1, 1, 1]), candidate, samples=200)


def test_empty_report_is_refused():
    empty = _report([1, 1, 1])
    empty["sessions"] = []
    with pytest.raises(ValueError, match="no scored sessions"):
        pair(empty, _report([1, 1, 1]), samples=200)


# --- divergence reporting ------------------------------------------------


def test_divergence_counts_both_directions():
    baseline = _report([1, 1, 1], texts=["a", "b", "c"])
    candidate = _report([3, 1, 0], texts=["a", "x", "z"])
    divergence = pair(baseline, candidate, samples=200)["divergence"]
    assert divergence["sessions"] == 3
    assert divergence["differing_texts"] == 2
    assert divergence["discordant_sessions"] == 2
    assert divergence["words_worse_in_candidate"] == 2
    assert divergence["words_better_in_candidate"] == 1
    assert divergence["net_words"] == 1
    assert divergence["worst_session"] == {
        "session_id": "cut-0",
        "delta_errors": 2,
        "direction": "candidate_worse",
    }


def test_divergence_survives_a_zero_mean():
    """A mean of zero must not be reported as "the transcripts agree"."""
    baseline = _report([2, 0, 1], texts=["a", "b", "c"])
    candidate = _report([0, 2, 1], texts=["x", "y", "c"])
    result = pair(baseline, candidate, samples=200)
    assert result["delta_pp"] == 0.0
    assert result["divergence"]["discordant_sessions"] == 2
    assert result["divergence"]["words_worse_in_candidate"] == 2
    assert result["divergence"]["words_better_in_candidate"] == 2


def test_worst_session_reports_candidate_better_direction():
    baseline = _report([9, 1, 1])
    candidate = _report([0, 1, 1])
    worst = pair(baseline, candidate, samples=200)["divergence"]["worst_session"]
    assert worst == {"session_id": "cut-0", "delta_errors": -9, "direction": "candidate_better"}


def test_identical_runs_report_no_divergence():
    report = _report([1, 2, 3])
    divergence = pair(report, copy.deepcopy(report), samples=200)["divergence"]
    assert divergence["discordant_sessions"] == 0
    assert divergence["differing_texts"] == 0
    assert divergence["worst_session"] is None


# --- the CLI verdict artifact --------------------------------------------


def test_cli_prints_a_verdict(tmp_path, capsys, monkeypatch):
    _run_cli(tmp_path, monkeypatch, _report([1, 1, 1]), _report([1, 1, 1]))
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "passed"
    assert payload["noninferiority_margin_pp"] == 0.10
    assert set(payload["arms"]) == {"independent", "aligned", "stagger4", "stagger8"}
    assert payload["arms"]["independent"]["status"] == "passed"


def test_cli_baseline_is_the_first_argument(tmp_path, capsys, monkeypatch):
    """Swapping argv must flip the sign — the argv->baseline mapping is load-bearing."""
    _run_cli(tmp_path, monkeypatch, _report([1, 1, 1]), _report([2, 2, 2]))
    payload = json.loads(capsys.readouterr().out)
    for arm in payload["arms"].values():
        assert arm["delta_pp"] == pytest.approx(1.0)
        assert arm["divergence"]["words_worse_in_candidate"] == 3
        assert arm["divergence"]["words_better_in_candidate"] == 0


def test_cli_reports_a_failure(tmp_path, capsys, monkeypatch):
    """A clearly worse candidate must not come back "passed"."""
    _run_cli(tmp_path, monkeypatch, _report([1, 1, 1]), _report([5, 5, 5]))
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "failed_noninferiority"
    for arm in payload["arms"].values():
        assert arm["status"] == "failed_noninferiority"
        assert arm["delta_pp"] == pytest.approx(4.0)


def test_noninferiority_bound_is_strict(tmp_path, capsys, monkeypatch):
    """CI upper bound exactly AT the margin fails: the gate is ``<``, not ``<=``."""
    probe = pair(_report([1, 1, 1]), _report([2, 2, 2]), samples=200)
    bound = probe["ci95_pp"][1]  # degenerate CI: every resample gives +1.0 pp.
    _run_cli(
        tmp_path,
        monkeypatch,
        _report([1, 1, 1], margin=bound),
        _report([2, 2, 2], margin=bound),
        "--noninferiority-margin-pp",
        repr(bound),
    )
    assert json.loads(capsys.readouterr().out)["status"] == "failed_noninferiority"

    wider = bound * 1.001
    _run_cli(
        tmp_path,
        monkeypatch,
        _report([1, 1, 1], margin=wider),
        _report([2, 2, 2], margin=wider),
        "--noninferiority-margin-pp",
        repr(wider),
    )
    assert json.loads(capsys.readouterr().out)["status"] == "passed"


def test_cli_records_provenance_from_the_inputs(tmp_path, capsys, monkeypatch):
    baseline = _report([1, 1, 1])
    candidate = _report([1, 1, 1])
    candidate["environment"]["hostname"] = "host-b"
    candidate["environment"]["cpu_features"]["avx512_bf16"] = True
    candidate["artifact_metadata"]["manifest"]["files"]["model_int8.pt"]["sha256"] = "cafef00d"
    _run_cli(tmp_path, monkeypatch, baseline, candidate)
    payload = json.loads(capsys.readouterr().out)
    assert payload["baseline_run"]["hostname"] == "host-a"
    assert payload["candidate_run"]["hostname"] == "host-b"
    assert payload["baseline_run"]["avx512_bf16"] is False
    assert payload["candidate_run"]["avx512_bf16"] is True
    assert payload["baseline_run"]["model_int8_sha256"] == "deadbeef"
    assert payload["candidate_run"]["model_int8_sha256"] == "cafef00d"
    assert payload["baseline_run"]["torch_version"] == "2.6.0+cpu"
    assert payload["baseline_run"]["completed_cuts"] == 3
    assert payload["cutset_sha256"] == "abc"
    for side in ("baseline_run", "candidate_run"):
        assert payload[side]["path"].endswith(".json")


def test_cli_writes_the_output_file(tmp_path, capsys, monkeypatch):
    destination = tmp_path / "verdict" / "pair.json"
    _run_cli(
        tmp_path, monkeypatch, _report([1, 1, 1]), _report([1, 1, 1]), "--output", str(destination)
    )
    written = json.loads(destination.read_text())
    assert written == json.loads(capsys.readouterr().out)


def test_each_arm_gets_its_own_bootstrap_seed(tmp_path, capsys, monkeypatch):
    """Four arms on one seed resample identical index sets: one pass, reported four times."""
    _run_cli(tmp_path, monkeypatch, _report([1, 1, 1]), _report([1, 1, 1]))
    payload = json.loads(capsys.readouterr().out)
    seeds = [arm["seed"] for arm in payload["arms"].values()]
    assert len(set(seeds)) == len(seeds)
    assert sorted(seeds) == [20260806, 20260807, 20260808, 20260809]


def test_cli_rejects_zero_bootstrap_samples(tmp_path, monkeypatch):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(_report([1, 1, 1])))
    b.write_text(json.dumps(_report([1, 1, 1])))
    monkeypatch.setattr(
        sys, "argv", ["pair_accuracy_runs.py", str(a), str(b), "--bootstrap-samples", "0"]
    )
    with pytest.raises(SystemExit):
        _SCRIPT.main()


def test_cli_rejects_a_margin_the_runs_did_not_use(tmp_path, monkeypatch):
    with pytest.raises(SystemExit):
        _run_cli(
            tmp_path,
            monkeypatch,
            _report([1, 1, 1]),
            _report([1, 1, 1]),
            "--noninferiority-margin-pp",
            "0.5",
        )


def test_cli_rejects_an_unknown_arm(tmp_path, monkeypatch):
    with pytest.raises(SystemExit):
        _run_cli(
            tmp_path, monkeypatch, _report([1, 1, 1]), _report([1, 1, 1]), "--arm", "stagger16"
        )
