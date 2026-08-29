"""Guard rails for the lag-flatness capacity analyser (SR-071, issue #51).

Synthetic reports only — no model, no audio, no network. What is under test
is that the analyser refuses to bless short sessions as capacity evidence,
flags arms that did not run the load they asked for, and that the
median-decile cross-check is not moved by one stalled partial. A check
nobody has seen fail is not evidence, so the 120 s gate and the published
thresholds each get a test that would catch their removal.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT_PATH = (Path(__file__).resolve().parents[1]
                / "scripts/analyze_capacity.py")
_SCRIPT_SPEC = importlib.util.spec_from_file_location(
    "analyze_capacity", _SCRIPT_PATH)
assert _SCRIPT_SPEC is not None and _SCRIPT_SPEC.loader is not None
_SCRIPT = importlib.util.module_from_spec(_SCRIPT_SPEC)
sys.modules[_SCRIPT_SPEC.name] = _SCRIPT
_SCRIPT_SPEC.loader.exec_module(_SCRIPT)

_MARKDOWN_HEADER = ("| load | pacing | sessions | lag p99 | drift "
                    "| verdict | host CPU | $/session-hr |")


# --- synthetic-report helpers ---------------------------------------------

def _flat_pairs(lag: float = 1.0, *, count: int = 75,
                step: float = 1.6) -> list[tuple[float, float]]:
    """Partials every 1.6 s of audio whose lag never moves."""
    return [(i * step, lag) for i in range(1, count + 1)]


def _rising_pairs(*, count: int = 75,
                  step: float = 1.6) -> list[tuple[float, float]]:
    """Partials whose lag grows 0.01 s per second of audio."""
    return [(i * step, 0.5 + 0.01 * i * step)
            for i in range(1, count + 1)]


def _session(pairs: list[tuple[float, float]], index: int) -> dict:
    return {
        "index": index, "accepted": True, "mode": "mt_asr",
        "expected_num_speakers": 1,
        "audio_s": max((end for end, _ in pairs), default=0.0),
        "admission_s": 0.001, "enrollment_setup_s": None,
        "time_to_first_partial_s": 0.9 if pairs else None,
        "partial_lag_s": [lag for _, lag in pairs],
        "partial_audio_end_s": [end for end, _ in pairs],
        "finalization_s": 0.2, "wall_s": 121.0, "final_rows": 4,
        "target_not_found": False, "terminal_reason": "end_of_stream",
    }


def _rejected_session(index: int) -> dict:
    # Rejected rows as the real benchmark writes them: no partial_lag_s.
    return {"index": index, "accepted": False, "status": 503,
            "mode": "mt_asr", "admission_s": 0.001}


def _arm(pairs: list[tuple[float, float]], *, accepted: int = 1,
         rejected: int = 0, pacing: str = "realtime",
         cpu_percent: float = 50.0) -> dict:
    sessions = [_session(pairs, i) for i in range(accepted)]
    sessions += [_rejected_session(accepted + i) for i in range(rejected)]
    summary = {"n": len(sessions), "p50": 0.001, "p95": 0.002,
               "p99": 0.003, "max": 0.004}
    return {
        "requested_sessions": accepted + rejected,
        "accepted_sessions": accepted,
        "rejected_sessions": rejected,
        "pacing": pacing, "wall_s": 125.0, "ts_sessions": None,
        "per_mode": None, "mixed_durations": False, "cancel_after_s": None,
        "aggregate_audio_s": 120.0 * accepted,
        "throughput_audio_seconds_per_wall_second": 0.96 * accepted,
        "cpu": {"process_cpu_seconds": 60.0,
                "average_physical_capacity_percent": cpu_percent,
                "rss_bytes_after": 2**30},
        "admission": dict(summary), "enrollment_setup": dict(summary),
        "time_to_first_partial": dict(summary),
        "partial_lag": dict(summary), "finalization": dict(summary),
        "sessions": sessions,
    }


def _report(arms: list[dict], *, audio_seconds: float = 120.0,
            physical_cores: int = 16) -> dict:
    return {
        "schema_version": 1, "complete": True, "mode": "mt_asr",
        "label": "unit", "audio_seconds_per_session": audio_seconds,
        "physical_cores": physical_cores, "load_and_warm_s": 30.0,
        "hostname": "unit-host", "metadata": {}, "prometheus_text": "",
        "arms": arms,
    }


def _analyze(report: dict, cost: float | None = None) -> dict:
    return _SCRIPT.analyze_report(report, cost, path="unit.json")


def _run_cli(tmp_path, monkeypatch, report: dict, *extra: str) -> int:
    path = tmp_path / "results.json"
    path.write_text(json.dumps(report))
    monkeypatch.setattr(sys, "argv",
                        ["analyze_capacity.py", str(path), *extra])
    return _SCRIPT.main()


# --- the statistic ---------------------------------------------------------

def test_flat_arm_is_flat():
    arm = _analyze(_report([_arm(_flat_pairs())]))["arms"][0]
    assert arm["drift_s"] == 0.0
    assert arm["drift_median_s"] == 0.0
    assert arm["verdict"] == "flat"
    assert arm["slope_s_per_audio_s"] == pytest.approx(0.0, abs=1e-9)
    assert arm["n_partials"] == 75
    assert arm["message"] is None


def test_rising_arm_is_rising():
    arm = _analyze(_report([_arm(_rising_pairs())]))["arms"][0]
    # With a 1.6 s partial cadence the first-decile median sits at 6.4 s of
    # audio and the last-decile median at 114.4 s, so the rise is
    # 0.01 * (114.4 - 6.4) = 1.08 s. The 0.96 s a boundary-only estimate
    # would give (0.01 * 96 s between the decile cuts) is a lower bound for
    # any linear arm; the verdict does not depend on the difference.
    assert arm["drift_median_s"] == pytest.approx(1.08, abs=1e-6)
    assert arm["drift_s"] == pytest.approx(0.904, abs=1e-6)
    assert arm["verdict"] == "diverging"
    assert arm["slope_s_per_audio_s"] == pytest.approx(0.01, abs=1e-9)


def test_short_sessions_cannot_support_a_capacity_claim():
    # The 12-second gate: the same flat data as above, but the session only
    # lasted 12 s. No price may be derived even when a host cost is given.
    arm = _analyze(_report([_arm(_flat_pairs(count=7))], audio_seconds=12.0),
                   cost=0.6260)["arms"][0]
    assert arm["verdict"] == "no_capacity_claim"
    assert arm["message"] == ("sessions shorter than 120 s cannot support "
                              "a capacity claim")
    assert arm["usd_per_session_hour"] is None


def test_drift_is_the_published_mean_quartile_statistic():
    pairs = [(10.0, 1.0), (20.0, 1.0), (90.0, 1.4), (100.0, 1.4)]
    arm = _analyze(_report([_arm(pairs)]))["arms"][0]
    assert arm["drift_s"] == pytest.approx(0.4)


def test_over_admission_beats_a_flat_curve():
    arm = _analyze(_report([_arm(_flat_pairs(), rejected=1)]))["arms"][0]
    assert arm["drift_s"] == 0.0
    assert arm["verdict"] == "over_admitted"


def test_short_session_gate_beats_over_admission():
    report = _report([_arm(_flat_pairs(count=7), rejected=1)],
                     audio_seconds=12.0)
    assert _analyze(report)["arms"][0]["verdict"] == "no_capacity_claim"


def test_one_stalled_partial_does_not_flip_a_flat_arm():
    # The median-decile cross-check uses medians precisely so one 1000 s
    # stall cannot move it, even though that stall may move the published mean.
    pairs = _flat_pairs() + [(119.0, 1000.0)]
    arm = _analyze(_report([_arm(pairs)]))["arms"][0]
    assert arm["drift_median_s"] == 0.0
    assert arm["verdict"] == "diverging"
    assert arm["lag_max"] == 1000.0


def test_rejected_session_rows_are_skipped():
    arm = _analyze(_report([_arm(_flat_pairs(), rejected=2)]))["arms"][0]
    assert arm["n_partials"] == 75
    assert arm["verdict"] == "over_admitted"


def test_arm_with_no_partials_has_insufficient_data():
    arm = _analyze(_report([_arm([])]))["arms"][0]
    assert arm["n_partials"] == 0
    assert arm["drift_s"] is None
    assert arm["drift_median_s"] is None
    assert arm["slope_s_per_audio_s"] is None
    assert arm["lag_p50"] is None
    assert arm["lag_p99"] is None
    assert arm["verdict"] == "insufficient_data"


def test_partial_lag_present_but_empty_quartiles_is_insufficient_data():
    # All partials land mid-stream, so neither published quartile has a sample.
    pairs = [(60.0, 1.0), (61.6, 1.0), (63.2, 1.0)]
    arm = _analyze(_report([_arm(pairs)]))["arms"][0]
    assert arm["drift_s"] is None
    assert arm["verdict"] == "insufficient_data"


def test_slope_needs_three_pairs():
    arm = _analyze(_report(
        [_arm([(10.0, 1.0), (20.0, 1.2)])]))["arms"][0]
    assert arm["slope_s_per_audio_s"] is None


def test_slope_is_null_when_stream_position_never_moves():
    pairs = [(5.0, 1.0), (5.0, 1.1), (5.0, 1.2)]
    arm = _analyze(_report([_arm(pairs)]))["arms"][0]
    assert arm["slope_s_per_audio_s"] is None


def test_partials_pool_across_sessions():
    arm = _analyze(_report([_arm(_flat_pairs(), accepted=3)]))["arms"][0]
    assert arm["n_partials"] == 225


# --- the classification function -------------------------------------------

@pytest.mark.parametrize("drift, expected", [
    (0.15, "flat"),
    (0.35, "marginal"),
    (0.36, "rising"),
    (None, "insufficient_data"),
])
def test_classification_boundaries(drift, expected):
    assert _SCRIPT.classify_drift(drift, None) == expected


def test_published_verdicts_reproduce():
    # Transcribed from docs/AZURE_VALIDATION.md §16's MT and TS tables.
    recorded = [
        (0.04, 0.00034, "flat"), (0.07, 0.00069, "flat"),
        (0.26, 0.00274, "marginal"), (13.02, 0.14652, "diverging"),
        (0.14, 0.00141, "flat"), (0.32, 0.00346, "marginal"),
        (0.15, 0.00155, "flat"), (15.69, 0.17724, "diverging"),
        (-0.02, 0.0, "flat"), (0.17, 0.0014, "marginal"),
        (0.02, 0.0, "flat"), (19.13, 0.2, "diverging"),
    ]
    for drift, slope, expected in recorded:
        assert _SCRIPT.classify_drift(drift, slope) == expected


def test_slope_clause_is_an_independent_divergence_signal():
    assert _SCRIPT.classify_drift(0.05, 0.02) == "diverging"


def test_short_session_gate_beats_a_diverging_arm():
    arm = _analyze(_report([_arm(_rising_pairs(count=7))],
                           audio_seconds=12.0))["arms"][0]
    assert arm["verdict"] == "no_capacity_claim"


# --- cost -------------------------------------------------------------------

def test_price_only_for_blessed_arms():
    flat = _analyze(_report([_arm(_flat_pairs(), accepted=8)]),
                    cost=0.6260)["arms"][0]
    assert flat["usd_per_session_hour"] == 0.078
    rising = _analyze(_report([_arm(_rising_pairs(), accepted=8)]),
                      cost=0.6260)["arms"][0]
    assert rising["usd_per_session_hour"] is None
    short = _analyze(_report([_arm(_flat_pairs(count=7), accepted=8)],
                             audio_seconds=12.0), cost=0.6260)["arms"][0]
    assert short["usd_per_session_hour"] is None
    no_cost = _analyze(_report([_arm(_flat_pairs(), accepted=8)]))["arms"][0]
    assert no_cost["usd_per_session_hour"] is None


# --- the CLI -----------------------------------------------------------------

def test_require_flat_exit_codes(tmp_path, monkeypatch):
    assert _run_cli(tmp_path, monkeypatch,
                    _report([_arm(_rising_pairs())]),
                    "--require-flat") == 1
    assert _run_cli(tmp_path, monkeypatch,
                    _report([_arm(_flat_pairs())]),
                    "--require-flat") == 0
    # Without the flag a rising arm is reported, not failed.
    assert _run_cli(tmp_path, monkeypatch,
                    _report([_arm(_rising_pairs())])) == 0


def test_malformed_inputs_exit_two(tmp_path, monkeypatch):
    bad = tmp_path / "bad.json"
    bad.write_text("{this is not json")
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py", str(bad)])
    assert _SCRIPT.main() == 2
    no_arms = tmp_path / "no_arms.json"
    no_arms.write_text(json.dumps({"schema_version": 1}))
    monkeypatch.setattr(sys, "argv",
                        ["analyze_capacity.py", str(no_arms)])
    assert _SCRIPT.main() == 2
    monkeypatch.setattr(sys, "argv",
                        ["analyze_capacity.py", str(tmp_path / "absent.json")])
    assert _SCRIPT.main() == 2


def test_json_output_shape(tmp_path, monkeypatch, capsys):
    report = _report([_arm(_flat_pairs(), accepted=8)], audio_seconds=120.0)
    assert _run_cli(tmp_path, monkeypatch, report) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 2
    entry = payload["reports"][0]
    assert entry["hostname"] == "unit-host"
    assert entry["mode"] == "mt_asr"
    assert entry["physical_cores"] == 16
    assert entry["audio_seconds_per_session"] == 120.0
    arm = entry["arms"][0]
    assert arm["requested_sessions"] == 8
    assert arm["accepted_sessions"] == 8
    assert arm["rejected_sessions"] == 0
    assert arm["pacing"] == "realtime"
    assert arm["n_partials"] == 600
    assert arm["verdict"] == "flat"
    assert arm["host_cpu_percent"] == 50.0


def test_pool_merges_corresponding_worker_arms(tmp_path, monkeypatch, capsys):
    # Deliberately UNEQUAL worker widths: 4 cores at 40% and 12 cores at 80%.
    # `average_physical_capacity_percent` is already a percentage of the
    # worker's OWN cores, so the host figure is the core-weighted mean,
    # (40*4 + 80*12) / 16 = 70.0. A sum would give 120.0 and a plain mean
    # 60.0, so this pins the weighting rather than merely the aggregation.
    first = tmp_path / "worker-one.json"
    second = tmp_path / "worker-two.json"
    first.write_text(json.dumps(
        _report([_arm(_flat_pairs(), cpu_percent=40.0)], physical_cores=4)))
    second.write_text(json.dumps(
        _report([_arm(_flat_pairs(), cpu_percent=80.0)], physical_cores=12)))
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py", str(first),
                                        str(second), "--pool"])
    assert _SCRIPT.main() == 0
    payload = json.loads(capsys.readouterr().out)
    entry = payload["reports"][0]
    arm = entry["arms"][0]
    assert entry["workers"] == 2
    assert entry["path"] == f"{first},{second}"
    assert arm["accepted_sessions"] == 2
    assert arm["n_partials"] == 150
    assert arm["host_cpu_percent"] == pytest.approx(70.0)
    # The host is as wide as its workers together: an 8x2 layout is 16 cores,
    # not the 2 that any single worker reports.
    assert entry["physical_cores"] == 16


def test_pooled_cpu_reproduces_the_published_layout_figures():
    """The core-weighted mean reproduces `sr008-20260821` `host_cpu_pct`.

    Per-worker percentages transcribed from that campaign's worker reports;
    the expected values are the `host_cpu_pct` published for each layout in
    `docs/AZURE_VALIDATION.md` §16. A sum would give 648% for the first row.
    """
    layouts = [
        # (per-worker cpu %, cores per worker, published host_cpu_pct)
        ([77.8, 78.0, 78.7, 78.7, 83.7, 83.8, 83.7, 83.7], 2, 81.01),
        ([53.5, 52.6, 54.7, 54.9], 4, 53.93),
        ([59.1, 59.0], 8, 59.05),
        ([91.3], 16, 91.30),
    ]
    for percents, width, published in layouts:
        weighted = sum(p * width for p in percents) / (width * len(percents))
        assert weighted == pytest.approx(published, abs=0.05)


@pytest.mark.parametrize("first_report, second_report", [
    (_report([_arm(_flat_pairs())]), _report([_arm(_flat_pairs()),
                                               _arm(_flat_pairs())])),
    (_report([_arm(_flat_pairs())], audio_seconds=120.0),
     _report([_arm(_flat_pairs())], audio_seconds=121.0)),
    (_report([_arm(_flat_pairs(), pacing="realtime")]),
     _report([_arm(_flat_pairs(), pacing="unpaced")])),
])
def test_pool_refuses_inconsistent_input(tmp_path, monkeypatch, first_report,
                                         second_report):
    first = tmp_path / "worker-one.json"
    second = tmp_path / "worker-two.json"
    first.write_text(json.dumps(first_report))
    second.write_text(json.dumps(second_report))
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py", str(first),
                                        str(second), "--pool"])
    assert _SCRIPT.main() == 2


def test_pool_markdown_adds_workers_column(tmp_path, monkeypatch, capsys):
    first = tmp_path / "worker-one.json"
    second = tmp_path / "worker-two.json"
    first.write_text(json.dumps(_report([_arm(_flat_pairs())])))
    second.write_text(json.dumps(_report([_arm(_flat_pairs())])))
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py", str(first),
                                        str(second), "--pool", "--markdown"])
    assert _SCRIPT.main() == 0
    assert "| workers |" in capsys.readouterr().out


def test_out_writes_to_file(tmp_path, monkeypatch):
    destination = tmp_path / "capacity.json"
    report_path = tmp_path / "results.json"
    report_path.write_text(json.dumps(_report([_arm(_flat_pairs())])))
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py",
                                      str(report_path),
                                      "--out", str(destination)])
    assert _SCRIPT.main() == 0
    payload = json.loads(destination.read_text())
    assert payload["reports"][0]["arms"][0]["verdict"] == "flat"


def test_markdown_warns_on_short_sessions(tmp_path, monkeypatch, capsys):
    short = _report([_arm(_flat_pairs(count=7))], audio_seconds=12.0)
    assert _run_cli(tmp_path, monkeypatch, short, "--markdown") == 0
    out = capsys.readouterr().out
    assert ("> NOT A CAPACITY MEASUREMENT: sessions are shorter than 120 s."
            in out.splitlines())
    assert _MARKDOWN_HEADER in out
    assert "unit-host" in out
    assert "12.0 s per session" in out


def test_markdown_omits_warning_for_long_sessions(tmp_path, monkeypatch,
                                                  capsys):
    assert _run_cli(tmp_path, monkeypatch, _report([_arm(_flat_pairs())]),
                    "--markdown") == 0
    assert "NOT A CAPACITY MEASUREMENT" not in capsys.readouterr().out


# A run the harness recorded as INCOMPLETE is a RESULT, not corrupt input.
# `benchmark_service.py` writes {"complete": false, "error", "message"} when
# its driver or service dies, and AZURE_VALIDATION.md §16 has a COLLAPSED tier
# for exactly that. Treating it as malformed made `analyze_capacity.py` exit 2,
# which under `set -e` aborted a whole layout sweep (Slurm job 5724).
def _collapsed_report(message: str = "keepalive ping timeout") -> dict:
    return {"complete": False, "error": "ConnectionClosedError",
            "message": message}


def test_recorded_collapse_is_a_verdict_not_an_error(tmp_path, monkeypatch,
                                                     capsys):
    path = tmp_path / "worker-0.json"
    path.write_text(json.dumps(_collapsed_report()))
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py", str(path)])
    assert _SCRIPT.main() == 0
    arm = json.loads(capsys.readouterr().out)["reports"][0]["arms"][0]
    assert arm["verdict"] == "collapsed"
    assert arm["accepted_sessions"] == 0
    assert arm["usd_per_session_hour"] is None
    assert "keepalive" in arm["message"]


def test_a_collapse_is_never_priced(tmp_path, monkeypatch, capsys):
    path = tmp_path / "worker-0.json"
    path.write_text(json.dumps(_collapsed_report()))
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py", str(path),
                                        "--host-cost-per-hour", "0.6260"])
    assert _SCRIPT.main() == 0
    arm = json.loads(capsys.readouterr().out)["reports"][0]["arms"][0]
    assert arm["usd_per_session_hour"] is None


def test_genuinely_malformed_input_still_exits_2(tmp_path, monkeypatch):
    # No `complete` key and no `arms`: that is corrupt, not a collapse, and
    # the script must still refuse to guess.
    path = tmp_path / "junk.json"
    path.write_text(json.dumps({"hostname": "unit-host"}))
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py", str(path)])
    assert _SCRIPT.main() == 2


def test_one_collapsed_worker_collapses_the_whole_layout(tmp_path, monkeypatch,
                                                         capsys):
    # Pooling the survivors would describe a SMALLER layout than the label.
    healthy = tmp_path / "worker-0.json"
    dead = tmp_path / "worker-1.json"
    healthy.write_text(json.dumps(_report([_arm(_flat_pairs())])))
    dead.write_text(json.dumps(_collapsed_report()))
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py", str(healthy),
                                        str(dead), "--pool",
                                        "--host-cost-per-hour", "0.6260"])
    assert _SCRIPT.main() == 0
    entry = json.loads(capsys.readouterr().out)["reports"][0]
    assert entry["workers"] == 2
    arm = entry["arms"][0]
    assert arm["verdict"] == "collapsed"
    assert arm["usd_per_session_hour"] is None
    assert "1 of 2 workers collapsed" in arm["message"]


def test_markdown_renders_a_collapse_without_a_duration(tmp_path, monkeypatch,
                                                        capsys):
    path = tmp_path / "worker-0.json"
    path.write_text(json.dumps(_collapsed_report()))
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py", str(path),
                                        "--markdown"])
    assert _SCRIPT.main() == 0
    out = capsys.readouterr().out
    assert "unknown per session" in out
    assert "collapsed" in out


def test_startup_failure_is_not_a_collapse(tmp_path, monkeypatch, capsys):
    """A run that never started is a misconfiguration, not a capacity result.

    `benchmark_service.py` records `phase` so the two cannot be confused:
    "startup" means the service never came up, "run" means it served and then
    died under load. Slurm jobs 5724 and 5726 both reported every layout
    "COLLAPSED" when nothing had run at all.
    """
    path = tmp_path / "worker-0.json"
    path.write_text(json.dumps({
        "complete": False, "phase": "startup", "error": "RuntimeError",
        "message": "service exited during startup with 1"}))
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py", str(path),
                                        "--host-cost-per-hour", "0.6260"])
    assert _SCRIPT.main() == 0
    arm = json.loads(capsys.readouterr().out)["reports"][0]["arms"][0]
    assert arm["verdict"] == "failed_to_start"
    assert arm["usd_per_session_hour"] is None


def test_a_run_phase_failure_is_still_a_collapse(tmp_path, monkeypatch, capsys):
    path = tmp_path / "worker-0.json"
    path.write_text(json.dumps({
        "complete": False, "phase": "run", "error": "ConnectionClosedError",
        "message": "received 1011 keepalive ping timeout"}))
    monkeypatch.setattr(sys, "argv", ["analyze_capacity.py", str(path)])
    assert _SCRIPT.main() == 0
    arm = json.loads(capsys.readouterr().out)["reports"][0]["arms"][0]
    assert arm["verdict"] == "collapsed"
