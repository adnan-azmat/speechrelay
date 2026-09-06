#!/usr/bin/env python
"""Compare two `benchmark_service.py` reports arm by arm.

Written for paired A/B runs: same node, same allocation, same corpus, one
code change between them. It refuses to compare arms that do not describe the
same workload, because a table that silently pairs 4 sessions against 8 is
worse than no table.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

FIELDS = (
    ("cpu.average_physical_capacity_percent", "CPU% of 16 cores"),
    ("throughput_audio_seconds_per_wall_second", "throughput audio-s/s"),
    ("enrollment_setup.p99", "enrollment setup p99 s"),
    ("time_to_first_partial.p99", "first partial p99 s"),
    ("partial_lag.p99", "partial lag p99 s"),
    ("finalization.p99", "finalization p99 s"),
)

GAUGES = (
    "enrollment_asr_memory_worst_seconds",
    "enrollment_sortformer_prefill_worst_seconds",
    "asr_worst_step_seconds",
    "sortformer_worst_step_seconds",
    "asr_compute_rtf",
    "sortformer_compute_rtf",
)


def _dig(row: dict, path: str):
    for key in path.split("."):
        if not isinstance(row, dict):
            return None
        row = row.get(key)
    return row


def _key(arm: dict) -> tuple:
    return (
        arm["requested_sessions"],
        arm["pacing"],
        arm.get("ts_sessions"),
        arm.get("mixed_durations"),
        arm.get("cancel_after_s"),
    )


def _label(key: tuple) -> str:
    sessions, pacing, ts_sessions, mixed, cancel = key
    parts = [f"{sessions} sessions", pacing]
    if ts_sessions is not None:
        parts.append(f"{ts_sessions} TS + {sessions - ts_sessions} MT")
    if mixed:
        parts.append("mixed durations")
    if cancel is not None:
        parts.append(f"cancel@{cancel}s")
    return ", ".join(parts)


def _gauges(report: dict) -> dict[str, float]:
    """Read the final value of the engine gauges out of the Prometheus dump."""
    values = {}
    for line in report.get("prometheus_text", "").splitlines():
        if line.startswith("#") or " " not in line:
            continue
        name, _, value = line.rpartition(" ")
        for gauge in GAUGES:
            if name == f"dicon_{gauge}":
                try:
                    values[gauge] = float(value)
                except ValueError:
                    pass
    return values


def compare(baseline: dict, treatment: dict) -> str:
    if not (baseline.get("complete") and treatment.get("complete")):
        raise SystemExit("both reports must be complete runs")
    lines = [
        f"baseline:  {baseline.get('label', '?')} on {baseline.get('hostname')}",
        f"treatment: {treatment.get('label', '?')} on {treatment.get('hostname')}",
        "",
    ]
    if baseline.get("hostname") != treatment.get("hostname"):
        lines.append("WARNING: different hosts - this is not a paired measurement.")
        lines.append("")
    left = {_key(arm): arm for arm in baseline["arms"]}
    right = {_key(arm): arm for arm in treatment["arms"]}
    for key in left:
        if key not in right:
            lines.append(f"skipped (absent from treatment): {_label(key)}")
            continue
        lines.append(_label(key))
        for path, title in FIELDS:
            before, after = _dig(left[key], path), _dig(right[key], path)
            if before is None or after is None:
                continue
            delta = "" if not before else f"  ({(after - before) / before:+.1%})"
            lines.append(f"    {title:<28} {before:>9.3f} -> {after:>9.3f}{delta}")
        lines.append("")
    before_gauges, after_gauges = _gauges(baseline), _gauges(treatment)
    if before_gauges and after_gauges:
        lines.append("end-of-run engine gauges")
        for gauge in GAUGES:
            before, after = before_gauges.get(gauge), after_gauges.get(gauge)
            if before is None or after is None:
                continue
            delta = "" if not before else f"  ({(after - before) / before:+.1%})"
            lines.append(f"    {gauge:<44} {before:>9.4f} -> {after:>9.4f}{delta}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("treatment", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    text = compare(json.loads(args.baseline.read_text()), json.loads(args.treatment.read_text()))
    print(text)
    if args.output:
        args.output.write_text(text + "\n")


if __name__ == "__main__":
    main()
