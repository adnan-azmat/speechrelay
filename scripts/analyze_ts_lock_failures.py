#!/usr/bin/env python
"""Describe covariates of target-speaker lock outcomes from an existing run.

The summary-to-row check is deliberately performed before any stratification.
On 2026-09-05 a ``cutset_sha256`` computed the wrong way looked exactly like a
provenance disaster and nearly stopped a $3 run.  A statistic derived from rows
that disagree with the run's own summary is measuring the wrong thing: check
the instrument before believing it.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np

DEFAULT_EVAL_ROOT = Path("/home3/adnan/DICOW/evaluation_ts_asr_methods")
DEFAULT_SPEAKERS = Path(
    "/home3/adnan/data/TS_ASR/librimix_dicow/data/librispeech/LibriSpeech/SPEAKERS.TXT"
)


def parse_textgrid(path: Path) -> dict[str, list[tuple[float, float, str]]]:
    """Parse the small, ooTextFile IntervalTier subset used by Libri2Mix."""
    lines = path.read_text().splitlines()
    tiers: dict[str, list[tuple[float, float, str]]] = {}
    index = 0
    while index < len(lines):
        if not lines[index].strip().startswith("item ["):
            index += 1
            continue
        end = index + 1
        while end < len(lines) and not lines[end].strip().startswith("item ["):
            end += 1
        block = lines[index:end]
        values: dict[str, str] = {}
        for line in block:
            stripped = line.strip()
            if "=" in stripped:
                key, value = (part.strip() for part in stripped.split("=", 1))
                values.setdefault(key, value.strip().strip('"'))
        if values.get("class") == "IntervalTier" and "name" in values:
            intervals: list[tuple[float, float, str]] = []
            pos = 0
            while pos < len(block):
                if block[pos].strip().startswith("intervals ["):
                    fields: dict[str, str] = {}
                    pos += 1
                    while pos < len(block) and not block[pos].strip().startswith("intervals ["):
                        stripped = block[pos].strip()
                        if "=" in stripped:
                            key, value = (part.strip() for part in stripped.split("=", 1))
                            fields[key] = value.strip().strip('"')
                        pos += 1
                    if {"xmin", "xmax", "text"} <= fields.keys():
                        intervals.append(
                            (float(fields["xmin"]), float(fields["xmax"]), fields["text"])
                        )
                    continue
                pos += 1
            tiers[values["name"]] = intervals
        index = end
    return tiers


def load_genders(path: Path) -> dict[str, str]:
    genders = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith(";"):
            continue
        fields = [field.strip() for field in line.split("|")]
        if len(fields) >= 2:
            genders[fields[0]] = fields[1]
    return genders


def active_intervals(intervals: list[tuple[float, float, str]]) -> list[tuple[float, float]]:
    return [(start, end) for start, end, text in intervals if text]


def interval_total(intervals: list[tuple[float, float]]) -> float:
    return sum(end - start for start, end in intervals)


def overlap_seconds(left: list[tuple[float, float]], right: list[tuple[float, float]]) -> float:
    return sum(
        max(0.0, min(a_end, b_end) - max(a_start, b_start))
        for a_start, a_end in left
        for b_start, b_end in right
    )


def classify_outcomes(rows: list[dict[str, Any]]) -> dict[str, int]:
    present = [row for row in rows if row.get("target_present") is True]
    return {
        "target_present_sessions": len(present),
        "correct_target_locks": sum(
            bool(row.get("admitted")) and bool(row.get("correct_slot")) for row in present
        ),
        "wrong_speaker_locks": sum(
            bool(row.get("admitted")) and not bool(row.get("correct_slot")) for row in present
        ),
        "false_rejections": sum(not bool(row.get("admitted")) for row in present),
    }


def guard_summary(report: dict[str, Any]) -> dict[str, int]:
    counts = classify_outcomes(report["sessions"])
    summary = report.get("summary", {})
    for key, observed in counts.items():
        expected = summary.get(key)
        if observed != expected:
            raise SystemExit(f"summary mismatch for {key}: rows={observed}, summary={expected}")
    return counts


def wilson_interval(successes: int, total: int, z: float = 1.959963984540054) -> list[float | None]:
    if total == 0:
        return [None, None]
    proportion = successes / total
    denominator = 1 + z * z / total
    centre = (proportion + z * z / (2 * total)) / denominator
    radius = (
        z * math.sqrt((proportion * (1 - proportion) + z * z / (4 * total)) / total) / denominator
    )
    return [max(0.0, centre - radius), min(1.0, centre + radius)]


def fisher_exact_two_sided(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher p-value: probabilities no greater than observed."""
    row_one, row_two, col_one = a + b, c + d, a + c
    total = row_one + row_two
    denominator = math.comb(total, col_one)

    def probability(x: int) -> float:
        return math.comb(row_one, x) * math.comb(row_two, col_one - x) / denominator

    low, high = max(0, col_one - row_two), min(row_one, col_one)
    observed = probability(a)
    return min(
        1.0, sum(probability(x) for x in range(low, high + 1) if probability(x) <= observed + 1e-15)
    )


def _level(name: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    wrong = sum(row["outcome"] == "wrong_speaker_lock" for row in rows)
    rejected = sum(row["outcome"] == "false_rejection" for row in rows)
    return {
        "level": name,
        "n": n,
        "wrong_speaker_locks": wrong,
        "rate": wrong / n if n else None,
        "wilson_95": wilson_interval(wrong, n),
        "false_rejections": rejected,
        "false_rejection_rate": rejected / n if n else None,
    }


def categorical_stratum(name: str, rows: list[dict[str, Any]], values: list[str]) -> dict[str, Any]:
    return {
        "name": name,
        "levels": [_level(value, [row for row in rows if row[name] == value]) for value in values],
    }


def quartile_stratum(name: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    usable = [row for row in rows if row[name] is not None]
    edges = (
        [
            float(value)
            for value in np.quantile([row[name] for row in usable], [0, 0.25, 0.5, 0.75, 1])
        ]
        if usable
        else []
    )
    if not usable:
        return {
            "name": name,
            "bin_edges": [],
            "missing_value_sessions": len(rows),
            "levels": [_level(f"Q{index}", []) for index in range(1, 5)],
        }
    levels = []
    for index in range(4):
        selected = [
            row
            for row in usable
            if int(np.searchsorted(edges[1:-1], row[name], side="right")) == index
        ]
        levels.append(_level(f"Q{index + 1}", selected))
    return {
        "name": name,
        "bin_edges": edges,
        "missing_value_sessions": len(rows) - len(usable),
        "levels": levels,
    }


def analyze_report(
    report: dict[str, Any], eval_root: Path, speakers: dict[str, str]
) -> dict[str, Any]:
    counts = guard_summary(report)
    eligible: list[dict[str, Any]] = []
    excluded: list[dict[str, str]] = []
    for row in report["sessions"]:
        if row.get("target_present") is not True:
            continue
        session = str(row.get("session_id"))
        tiers = parse_textgrid(eval_root / row["textgrid"])
        target = str(row["target_speaker"])
        if len(tiers) != 2:
            excluded.append(
                {"session_id": session, "reason": f"expected exactly 2 tiers, found {len(tiers)}"}
            )
            continue
        if target not in tiers:
            excluded.append(
                {"session_id": session, "reason": f"target_speaker {target} absent from tiers"}
            )
            continue
        other = next(name for name in tiers if name != target)
        if target not in speakers or other not in speakers:
            raise ValueError(
                f"{session}: speaker gender missing for "
                f"{target if target not in speakers else other}"
            )
        target_active, other_active = (
            active_intervals(tiers[target]),
            active_intervals(tiers[other]),
        )
        target_s, other_s = interval_total(target_active), interval_total(other_active)
        overlap = overlap_seconds(target_active, other_active)
        outcome = (
            "correct_lock"
            if row.get("admitted") and row.get("correct_slot")
            else ("wrong_speaker_lock" if row.get("admitted") else "false_rejection")
        )
        eligible.append(
            {
                "session_id": session,
                "outcome": outcome,
                "target_active_s": target_s,
                "other_active_s": other_s,
                "overlap_s": overlap,
                "overlap_ratio_of_target": overlap / target_s if target_s else None,
                "target_activity_share": target_s / (target_s + other_s)
                if target_s + other_s
                else None,
                "target_gender": speakers[target],
                "other_gender": speakers[other],
                "gender_pairing": "same" if speakers[target] == speakers[other] else "different",
            }
        )
    strata = [
        categorical_stratum("gender_pairing", eligible, ["same", "different"]),
        categorical_stratum("target_gender", eligible, ["F", "M"]),
        quartile_stratum("overlap_ratio_of_target", eligible),
        quartile_stratum("target_active_s", eligible),
        quartile_stratum("target_activity_share", eligible),
    ]
    pairing = strata[0]["levels"]
    a, b = pairing[0]["wrong_speaker_locks"], pairing[0]["n"] - pairing[0]["wrong_speaker_locks"]
    c, d = pairing[1]["wrong_speaker_locks"], pairing[1]["n"] - pairing[1]["wrong_speaker_locks"]
    strata[0]["fisher_exact_two_sided_p"] = fisher_exact_two_sided(a, b, c, d)
    return {
        "input_result": report.get("_input_result"),
        "cutset_sha256": report.get("cutset_sha256"),
        "source_manifest_sha256": report.get("source_manifest_sha256"),
        "outcome_counts": counts,
        "excluded_sessions": excluded,
        "eligible_sessions": len(eligible),
        "strata": strata,
        "generated_unix_s": time.time(),
    }


def print_table(result: dict[str, Any]) -> None:
    print(
        f"Outcome counts: {result['outcome_counts']}; excluded: {len(result['excluded_sessions'])}"
    )
    for stratum in result["strata"]:
        print(
            f"\n{stratum['name']}"
            + (f" edges={stratum['bin_edges']}" if "bin_edges" in stratum else "")
        )
        print("level                 n  wrong    rate             Wilson 95%  reject reject-rate")
        for level in stratum["levels"]:
            ci = level["wilson_95"]
            ci_text = "n/a" if ci[0] is None else f"[{ci[0]:.4f}, {ci[1]:.4f}]"
            rate = "n/a" if level["rate"] is None else f"{level['rate']:.4f}"
            rejection = (
                "n/a"
                if level["false_rejection_rate"] is None
                else f"{level['false_rejection_rate']:.4f}"
            )
            print(
                f"{level['level']:<20} {level['n']:>4} {level['wrong_speaker_locks']:>6} "
                f"{rate:>7} {ci_text:>22} {level['false_rejections']:>7} {rejection:>11}"
            )
        if "fisher_exact_two_sided_p" in stratum:
            print(f"two-sided Fisher exact p={stratum['fisher_exact_two_sided_p']:.6g}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--eval-root", type=Path, default=DEFAULT_EVAL_ROOT)
    parser.add_argument("--speakers", type=Path, default=DEFAULT_SPEAKERS)
    args = parser.parse_args()
    report = json.loads(args.result.read_text())
    report["_input_result"] = str(args.result)
    result = analyze_report(report, args.eval_root, load_genders(args.speakers))
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print_table(result)


if __name__ == "__main__":
    main()
