#!/usr/bin/env python
"""Judge whether a `benchmark_service.py` run measured real capacity.

CLAUDE.md binds every capacity claim to two rules: sessions must last at
least 120 s, and lag must be FLAT, not merely small. This analyser makes
both rules executable. It pools every partial an arm recorded as
(`audio_end_s`, `lag_s`) pairs — the two arrays `benchmark_service.py`
stores precisely so lag can be judged as a curve — measures the published
mean-quartile drift and emits one verdict per arm. The thresholds reproduce
the tiering published in `docs/AZURE_VALIDATION.md` for 120 s campaigns.

The script reads only the JSON that `benchmark_service.py --output` wrote;
no audio, no service imports, so it runs anywhere the report lands.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

MIN_CAPACITY_SESSION_S = 120.0
FLAT_MAX_DRIFT_S = 0.15
MARGINAL_MAX_DRIFT_S = 0.35
DIVERGING_MIN_DRIFT_S = 1.0
DIVERGING_MIN_SLOPE_S_PER_S = 0.01
MIN_PAIRS_FOR_SLOPE = 3
PRICEABLE_VERDICTS = ("flat", "marginal")

NO_CAPACITY_CLAIM_MESSAGE = (
    "sessions shorter than 120 s cannot support a capacity claim")
SHORT_SESSION_WARNING = (
    "> NOT A CAPACITY MEASUREMENT: sessions are shorter than 120 s.")


def classify_drift(drift_s: float | None,
                   slope_s_per_audio_s: float | None) -> str:
    """Classify published mean-quartile drift after duration and admission.

    The slope is an independent divergence signal, rather than a tiebreak.
    """
    if drift_s is None:
        return "insufficient_data"
    # Test divergence before flat: a small drift can still have a disqualifying
    # slope, which is precisely what the independent slope rule catches.
    if (drift_s > DIVERGING_MIN_DRIFT_S
            or (slope_s_per_audio_s is not None
                and slope_s_per_audio_s >= DIVERGING_MIN_SLOPE_S_PER_S)):
        return "diverging"
    if drift_s <= FLAT_MAX_DRIFT_S:
        return "flat"
    if drift_s <= MARGINAL_MAX_DRIFT_S:
        return "marginal"
    return "rising"


def decide_verdict(audio_seconds_per_session: float, rejected_sessions: int,
                   drift_s: float | None,
                   slope_s_per_audio_s: float | None) -> tuple[str, str | None]:
    """Apply the verdict gates in order; the first match wins.

    The duration gate comes first because CLAUDE.md forbids quoting any
    number from a short arm, no matter how flat it looks. Over-admission
    comes next because an arm that rejected load describes a smaller load
    than its label, so its lag curve is not evidence about the label.
    """
    if audio_seconds_per_session < MIN_CAPACITY_SESSION_S:
        return "no_capacity_claim", NO_CAPACITY_CLAIM_MESSAGE
    if rejected_sessions > 0:
        return "over_admitted", None
    return classify_drift(drift_s, slope_s_per_audio_s), None


def _dig(row: dict, path: str):
    for key in path.split("."):
        if not isinstance(row, dict):
            return None
        row = row.get(key)
    return row


def pooled_partials(arm: dict) -> list[tuple[float, float]]:
    """Pool every accepted session's partials as (`audio_end_s`, `lag_s`).

    Rejected sessions are skipped: they never streamed, so their rows carry
    no `partial_lag_s` and they have nothing to say about lag under load.
    """
    pairs: list[tuple[float, float]] = []
    for row in arm.get("sessions") or []:
        if not isinstance(row, dict) or not row.get("accepted"):
            continue
        ends = row.get("partial_audio_end_s") or []
        lags = row.get("partial_lag_s") or []
        pairs.extend((float(end), float(lag))
                     for end, lag in zip(ends, lags))
    return pairs


def drift_over_stream(pairs: list[tuple[float, float]],
                      audio_seconds_per_session: float) -> float | None:
    """Return the published mean last-quartile lag minus first-quartile lag.

    This is the definition recorded in `sr008-20260821/summary.json`:
    `flat.last_quartile_mean_lag_s - flat.first_quartile_mean_lag_s`.
    Partials at `audio_end_s >= 0.75 * duration` form the last quartile;
    those before `0.25 * duration` form the first. None means either
    quartile is empty.
    """
    if not pairs:
        return None
    first_cut = 0.25 * audio_seconds_per_session
    last_cut = 0.75 * audio_seconds_per_session
    first = [lag for end, lag in pairs if end < first_cut]
    last = [lag for end, lag in pairs if end >= last_cut]
    if not first or not last:
        return None
    return float(np.mean(last) - np.mean(first))


def drift_median_over_stream(pairs: list[tuple[float, float]],
                             audio_seconds_per_session: float) -> float | None:
    """Return the old median-decile statistic as an outlier check only.

    Deciles are over `audio_end_s` in [0, `audio_seconds_per_session`]:
    the first decile is `audio_end_s < 0.1 * duration`, the last is
    `audio_end_s >= 0.9 * duration`. This is not the published statistic;
    it is an outlier-robustness cross-check. Material disagreement with
    `drift_s` indicates that a few stalled partials are moving the mean.
    """
    if not pairs:
        return None
    first_cut = 0.1 * audio_seconds_per_session
    last_cut = 0.9 * audio_seconds_per_session
    first = [lag for end, lag in pairs if end < first_cut]
    last = [lag for end, lag in pairs if end >= last_cut]
    if not first or not last:
        return None
    return float(np.median(last) - np.median(first))


def lag_slope(pairs: list[tuple[float, float]]) -> float | None:
    """Ordinary least-squares slope of lag on stream position, in seconds
    of lag gained per second of audio.

    None when the fit carries no information: fewer than three points, or
    no spread in stream position at all.
    """
    if len(pairs) < MIN_PAIRS_FOR_SLOPE:
        return None
    x = np.array([end for end, _ in pairs])
    if x.max() == x.min():
        return None
    y = np.array([lag for _, lag in pairs])
    return float(np.polyfit(x, y, 1)[0])


def analyze_arm(arm: dict, audio_seconds_per_session: float,
                host_cost_per_hour: float | None) -> dict:
    """Compute the flatness statistics and verdict for one arm."""
    pairs = pooled_partials(arm)
    n_partials = len(pairs)
    if n_partials:
        lags = np.array([lag for _, lag in pairs])
        lag_p50 = float(np.percentile(lags, 50))
        lag_p95 = float(np.percentile(lags, 95))
        lag_p99 = float(np.percentile(lags, 99))
        lag_max = float(lags.max())
    else:
        lag_p50 = lag_p95 = lag_p99 = lag_max = None
    drift = drift_over_stream(pairs, audio_seconds_per_session)
    drift_median = drift_median_over_stream(pairs, audio_seconds_per_session)
    slope = lag_slope(pairs)
    rejected = arm.get("rejected_sessions") or 0
    verdict_name, message = decide_verdict(
        audio_seconds_per_session, rejected, drift, slope)
    # A price must never be derived from an arm the analyser refused to
    # bless, so cost appears only on flat and marginal verdicts.
    usd = None
    accepted = arm.get("accepted_sessions") or 0
    if (host_cost_per_hour is not None and accepted > 0
            and verdict_name in PRICEABLE_VERDICTS):
        usd = round(host_cost_per_hour / accepted, 3)
    return {
        "requested_sessions": arm.get("requested_sessions"),
        "accepted_sessions": accepted,
        "rejected_sessions": rejected,
        "pacing": arm.get("pacing"),
        "n_partials": n_partials,
        "lag_p50": lag_p50,
        "lag_p95": lag_p95,
        "lag_p99": lag_p99,
        "lag_max": lag_max,
        "drift_s": drift,
        "drift_median_s": drift_median,
        "slope_s_per_audio_s": slope,
        "host_cpu_percent": _dig(
            arm, "cpu.average_physical_capacity_percent"),
        "verdict": verdict_name,
        "message": message,
        "usd_per_session_hour": usd,
    }


def is_recorded_collapse(report: dict) -> bool:
    """True when the harness recorded that this run died rather than ran.

    `benchmark_service.py` writes `{"complete": false, "error", "message"}`
    when its driver or service dies. That is a RESULT, not corrupt input --
    §16 has a COLLAPSED tier for exactly this -- so it must not be confused
    with a malformed file. Treating it as malformed aborted a whole layout
    sweep under `set -e` (Slurm job 5724, 2026-08-30).
    """
    return (isinstance(report, dict)
            and report.get("complete") is False
            and not isinstance(report.get("arms"), list))


def collapsed_report(report: dict, path: str) -> dict:
    """Render a recorded collapse as one arm carrying the COLLAPSED verdict."""
    return {
        "path": path,
        "hostname": report.get("hostname"),
        "mode": report.get("mode"),
        "physical_cores": report.get("physical_cores"),
        "audio_seconds_per_session": report.get("audio_seconds_per_session"),
        "arms": [{
            "requested_sessions": report.get("requested_sessions"),
            "accepted_sessions": 0, "rejected_sessions": 0,
            "pacing": None, "n_partials": 0,
            "lag_p50": None, "lag_p95": None, "lag_p99": None, "lag_max": None,
            "drift_s": None, "drift_median_s": None,
            "slope_s_per_audio_s": None, "host_cpu_percent": None,
            # A run that never started is a misconfiguration, not a capacity
            # result, and must never be read as one (Slurm jobs 5724/5726).
            "verdict": ("failed_to_start"
                        if report.get("phase") == "startup" else "collapsed"),
            "message": report.get("message") or report.get("error"),
            "usd_per_session_hour": None,
        }],
    }


def analyze_report(report: dict, host_cost_per_hour: float | None,
                   path: str) -> dict:
    """Analyse every arm in one `benchmark_service.py` report.

    Raises ValueError when the input is too malformed to judge; refusing
    to guess is the point of this script. A run the harness recorded as
    INCOMPLETE is not malformed -- it collapsed, and that is reported.
    """
    if not isinstance(report, dict):
        raise ValueError("report is not a JSON object")
    if is_recorded_collapse(report):
        return collapsed_report(report, path)
    if not isinstance(report.get("arms"), list):
        raise ValueError("report has no 'arms' list")
    if not all(isinstance(arm, dict) for arm in report["arms"]):
        raise ValueError("'arms' entries are not objects")
    duration = report.get("audio_seconds_per_session")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        raise ValueError(
            "report has no numeric 'audio_seconds_per_session'")
    return {
        "path": path,
        "hostname": report.get("hostname"),
        "mode": report.get("mode"),
        "physical_cores": report.get("physical_cores"),
        "audio_seconds_per_session": float(duration),
        "arms": [analyze_arm(arm, float(duration), host_cost_per_hour)
                 for arm in report["arms"]],
    }


def pool_reports(reports: list[dict], paths: list[str]) -> dict:
    """Merge corresponding arms from worker reports into one layout report.

    Every worker must have run identical arms so the resulting rows describe
    one measured layout rather than a guessed comparison.
    """
    first = reports[0]
    arms = first["arms"]
    duration = first["audio_seconds_per_session"]
    for report in reports[1:]:
        if len(report["arms"]) != len(arms):
            raise ValueError("pooled reports have different arm counts")
        if report["audio_seconds_per_session"] != duration:
            raise ValueError(
                "pooled reports have different audio_seconds_per_session")
    # Each worker's own core count, used both to weight its CPU share and to
    # give the pooled report the width of the whole host.
    widths = [report.get("physical_cores") or 0 for report in reports]
    total_cores = sum(widths)
    pooled_arms: list[dict] = []
    for index, first_arm in enumerate(arms):
        matching_arms = [report["arms"][index] for report in reports]
        pacing = first_arm.get("pacing")
        if any(arm.get("pacing") != pacing for arm in matching_arms[1:]):
            raise ValueError(
                f"pooled reports have different pacing in arm {index}")
        # `benchmark_service.py` computes this as
        # process_cpu_seconds / elapsed / physical_cores * 100, where
        # physical_cores is THAT WORKER's width. It is therefore already a
        # percentage of the worker's own cores, not of the host, so the
        # layout's host CPU is the CORE-WEIGHTED MEAN, never the sum --
        # summing would report 648% for an arm published at 81.0%. Verified
        # against sr008-20260821/summary.json `host_cpu_pct` to two decimals
        # on five layouts: 8x2 MT 81.02, 8x2 TS 90.27, 4x4 53.92, 2x8 59.07,
        # 1x16 91.34.
        cpu_values = [_dig(arm, "cpu.average_physical_capacity_percent")
                      for arm in matching_arms]
        cpu = (sum(value * width for value, width in zip(cpu_values, widths))
               / total_cores
               if all(value is not None for value in cpu_values)
               and total_cores else None)
        pooled_arm = dict(first_arm)
        pooled_arm.update({
            "requested_sessions": sum(
                arm.get("requested_sessions") or 0 for arm in matching_arms),
            "accepted_sessions": sum(
                arm.get("accepted_sessions") or 0 for arm in matching_arms),
            "rejected_sessions": sum(
                arm.get("rejected_sessions") or 0 for arm in matching_arms),
            "sessions": [session for arm in matching_arms
                         for session in arm.get("sessions") or []],
            "cpu": {"average_physical_capacity_percent": cpu},
        })
        pooled_arms.append(pooled_arm)
    return {
        "path": ",".join(paths),
        "hostname": first.get("hostname"),
        "mode": first.get("mode"),
        # The host's width is the sum of the workers' widths -- an 8x2 layout
        # is 16 cores, not the 2 that any one worker reports.
        "physical_cores": total_cores or first.get("physical_cores"),
        "audio_seconds_per_session": float(duration),
        "workers": len(reports),
        "arms": pooled_arms,
    }


def _cell(value: float | None, unit: str = "") -> str:
    return "—" if value is None else f"{value:.2f}{unit}"


def render_markdown(reports: list[dict], *, pooled: bool = False) -> str:
    """Render one table per report file, warning loudly when a file's
    sessions were too short to support any capacity claim."""
    lines: list[str] = []
    for entry in reports:
        duration = entry.get("audio_seconds_per_session")
        duration_text = ("unknown" if duration is None
                         else f"{duration:.1f} s")
        lines.append(
            f"`{entry['path']}` — host `{entry['hostname']}`, "
            f"{duration_text} per session")
        if any(arm["verdict"] == "no_capacity_claim"
               for arm in entry["arms"]):
            lines.append(SHORT_SESSION_WARNING)
        lines.append("")
        workers_header = " | workers" if pooled else ""
        workers_rule = " |---:" if pooled else ""
        lines.append("| load | pacing | sessions | lag p99 | drift "
                     f"| verdict | host CPU | $/session-hr{workers_header} |")
        lines.append("|---:|---|---:|---:|---:|---|---:|---:"
                     f"{workers_rule}|")
        for arm in entry["arms"]:
            cpu = arm["host_cpu_percent"]
            usd = arm["usd_per_session_hour"]
            lines.append(
                f"| {arm['requested_sessions']} | {arm['pacing']} "
                f"| {arm['accepted_sessions']} "
                f"| {_cell(arm['lag_p99'], ' s')} "
                f"| {_cell(arm['drift_s'], ' s')} "
                f"| {arm['verdict']} "
                f"| {'—' if cpu is None else f'{cpu:.1f}%'} "
                f"| {'—' if usd is None else f'${usd:.3f}' }"
                f"{' | ' + str(entry['workers']) if pooled else ''} |")
        lines.append("")
    return "\n".join(lines).rstrip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", nargs="+", metavar="RESULTS_JSON",
                        help="benchmark_service.py --output file(s)")
    parser.add_argument("--host-cost-per-hour", type=float, default=None,
                        help="price the blessed arms' sessions, e.g. "
                             "0.6260 for Standard_F16als_v6")
    parser.add_argument("--markdown", action="store_true",
                        help="emit a Markdown table instead of JSON")
    parser.add_argument("--pool", action="store_true",
                        help="treat corresponding arms in input files as one "
                             "layout")
    parser.add_argument("--require-flat", action="store_true",
                        help="exit 1 if any arm's verdict is not 'flat'")
    parser.add_argument("--out", type=Path, default=None,
                        help="write to PATH instead of stdout")
    args = parser.parse_args(argv)
    reports = []
    raw_reports = []
    for path in args.results:
        try:
            report = json.loads(Path(path).read_text())
        except (OSError, ValueError) as exc:
            print(f"analyze_capacity: cannot use {path}: {exc}",
                  file=sys.stderr)
            return 2
        try:
            reports.append(analyze_report(
                report, args.host_cost_per_hour, str(path)))
            raw_reports.append(report)
        except ValueError as exc:
            print(f"analyze_capacity: cannot use {path}: {exc}",
                  file=sys.stderr)
            return 2
    if args.pool:
        # A layout is only as healthy as its worst worker: if any worker
        # recorded a collapse, the LAYOUT collapsed, and pooling the
        # survivors would describe a smaller layout than the label. Say so
        # instead of quietly measuring the ones that lived.
        collapsed = [path for path, report in zip(args.results, raw_reports)
                     if is_recorded_collapse(report)]
        if collapsed:
            survivor = next((r for r in raw_reports
                             if not is_recorded_collapse(r)), {})
            entry = collapsed_report(
                {**survivor,
                 "message": (f"{len(collapsed)} of {len(raw_reports)} workers "
                             f"collapsed: {', '.join(collapsed)}")},
                ",".join(args.results))
            entry["workers"] = len(raw_reports)
            reports = [entry]
        else:
            try:
                pooled = pool_reports(raw_reports, args.results)
            except ValueError as exc:
                print(f"analyze_capacity: cannot pool inputs: {exc}",
                      file=sys.stderr)
                return 2
            reports = [analyze_report(
                pooled, args.host_cost_per_hour, pooled["path"])]
            reports[0]["workers"] = pooled["workers"]
    if args.markdown:
        text = render_markdown(reports, pooled=args.pool)
    else:
        text = json.dumps({"schema_version": 2, "reports": reports},
                          indent=2)
    if args.out is not None:
        args.out.write_text(text + "\n")
    else:
        print(text)
    if args.require_flat and any(arm["verdict"] != "flat"
                                 for entry in reports
                                 for arm in entry["arms"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
