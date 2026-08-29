#!/usr/bin/env python
"""Judge whether a `benchmark_service.py` run measured real capacity.

CLAUDE.md binds every capacity claim to two rules: sessions must last at
least 120 s, and lag must be FLAT, not merely small. This analyser makes
both rules executable. It pools every partial an arm recorded as
(`audio_end_s`, `lag_s`) pairs — the two arrays `benchmark_service.py`
stores precisely so lag can be judged as a curve — measures how far lag
rose between the first and last decile of stream position, and emits one
verdict per arm. The thresholds reproduce the four judgements published in
`docs/DEPLOYMENT.md` for the `Standard_F16als_v6` 120 s campaign.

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
FLAT_MAX_RISE_S = 0.20
MARGINAL_MAX_RISE_S = 0.50
MIN_PAIRS_FOR_SLOPE = 3
PRICEABLE_VERDICTS = ("flat", "marginal")

NO_CAPACITY_CLAIM_MESSAGE = (
    "sessions shorter than 120 s cannot support a capacity claim")
SHORT_SESSION_WARNING = (
    "> NOT A CAPACITY MEASUREMENT: sessions are shorter than 120 s.")


def classify_rise(rise_s: float | None) -> str:
    """Classify a measured lag rise once the duration and admission gates
    have already passed.

    `rise_s` is the median lag in the last decile of stream position minus
    the median lag in the first decile. Medians, not means: one stalled
    partial must not turn a flat arm into a rising one.
    """
    if rise_s is None:
        return "insufficient_data"
    if rise_s <= FLAT_MAX_RISE_S:
        return "flat"
    if rise_s <= MARGINAL_MAX_RISE_S:
        return "marginal"
    return "rising"


def decide_verdict(audio_seconds_per_session: float, rejected_sessions: int,
                   rise_s: float | None) -> tuple[str, str | None]:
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
    return classify_rise(rise_s), None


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


def rise_over_stream(pairs: list[tuple[float, float]],
                     audio_seconds_per_session: float) -> float | None:
    """Median lag in the last decile minus median lag in the first decile.

    Deciles are over `audio_end_s` in [0, `audio_seconds_per_session`]:
    the first decile is `audio_end_s < 0.1 * duration`, the last is
    `audio_end_s >= 0.9 * duration`. None when either decile is empty —
    a curve with no beginning or no end cannot be judged.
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
    rise = rise_over_stream(pairs, audio_seconds_per_session)
    rejected = arm.get("rejected_sessions") or 0
    verdict_name, message = decide_verdict(
        audio_seconds_per_session, rejected, rise)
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
        "rise_s": rise,
        "slope_s_per_audio_s": lag_slope(pairs),
        "host_cpu_percent": _dig(
            arm, "cpu.average_physical_capacity_percent"),
        "verdict": verdict_name,
        "message": message,
        "usd_per_session_hour": usd,
    }


def analyze_report(report: dict, host_cost_per_hour: float | None,
                   path: str) -> dict:
    """Analyse every arm in one `benchmark_service.py` report.

    Raises ValueError when the input is too malformed to judge; refusing
    to guess is the point of this script.
    """
    if not isinstance(report, dict):
        raise ValueError("report is not a JSON object")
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


def _cell(value: float | None, unit: str = "") -> str:
    return "—" if value is None else f"{value:.2f}{unit}"


def render_markdown(reports: list[dict]) -> str:
    """Render one table per report file, warning loudly when a file's
    sessions were too short to support any capacity claim."""
    lines: list[str] = []
    for entry in reports:
        lines.append(
            f"`{entry['path']}` — host `{entry['hostname']}`, "
            f"{entry['audio_seconds_per_session']:.1f} s per session")
        if any(arm["verdict"] == "no_capacity_claim"
               for arm in entry["arms"]):
            lines.append(SHORT_SESSION_WARNING)
        lines.append("")
        lines.append("| load | pacing | sessions | lag p99 | rise "
                     "| verdict | host CPU | $/session-hr |")
        lines.append("|---:|---|---:|---:|---:|---|---:|---:|")
        for arm in entry["arms"]:
            cpu = arm["host_cpu_percent"]
            usd = arm["usd_per_session_hour"]
            lines.append(
                f"| {arm['requested_sessions']} | {arm['pacing']} "
                f"| {arm['accepted_sessions']} "
                f"| {_cell(arm['lag_p99'], ' s')} "
                f"| {_cell(arm['rise_s'], ' s')} "
                f"| {arm['verdict']} "
                f"| {'—' if cpu is None else f'{cpu:.1f}%'} "
                f"| {'—' if usd is None else f'${usd:.3f}'} |")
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
    parser.add_argument("--require-flat", action="store_true",
                        help="exit 1 if any arm's verdict is not 'flat'")
    parser.add_argument("--out", type=Path, default=None,
                        help="write to PATH instead of stdout")
    args = parser.parse_args(argv)
    reports = []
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
        except ValueError as exc:
            print(f"analyze_capacity: cannot use {path}: {exc}",
                  file=sys.stderr)
            return 2
    if args.markdown:
        text = render_markdown(reports)
    else:
        text = json.dumps({"schema_version": 1, "reports": reports},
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
