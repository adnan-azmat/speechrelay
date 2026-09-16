#!/usr/bin/env python
"""Sweep speaker-verification and ambiguity gates over meeting admission results.

The #112 decision is to test both candidate mechanisms on a small pooled probe
before building either.  ``evaluate_ts_admission_meetings.py --verify`` records,
per trial, a TitaNet enrollment-to-primed-slot cosine and Sortformer cache-profile
similarities.  This reads those result files and reports what a reject-below-
threshold rule would do: correct locks kept, wrong locks removed, absent false
accepts removed, and the added false rejections.

Model-free: it reads recorded result JSON only.  It says nothing about cpWER.
A threshold is calibrated on one corpus and reported on the others, never fit and
quoted on the same data.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

#: Reject a trial when its score is below the threshold.  ``margin`` fields are
#: ambiguity measures: a low margin means another slot fits the enrollment
#: almost as well as the primed slot.
RULES = (
    "verify_cosine",
    "verify_cosine_lock",
    "verify_cosine_lock3",
    "verify_cosine_lock5",
    "profile_primed",
    "profile_margin",
    "profile_primed_margin",
)

#: The most correct locks a calibration may give up, as a share of its correct
#: locks, before a threshold is rejected as too costly.
DEFAULT_COST_BUDGET = 0.10


def _outcome(trial: dict[str, Any]) -> str:
    if not trial.get("admitted"):
        return "false_rejection" if trial["target_present"] else "absent_rejected"
    if trial["target_present"]:
        return "correct_lock" if trial["correct_slot"] else "wrong_lock"
    return "absent_false_accept"


def load_rows(result_paths: list[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in result_paths:
        report = json.loads(path.read_text())
        corpus = str(report.get("corpus", path.stem))
        for trial in report["trials"]:
            if "verify_cosine" not in trial:
                raise ValueError(f"{path}: trials have no verification fields; run with --verify")
            row = {"corpus": corpus, "outcome": _outcome(trial)}
            row.update({rule: trial.get(rule) for rule in RULES})
            rows.append(row)
    return rows


def score_summary(rows: list[dict[str, Any]], corpus: str, rule: str) -> dict[str, Any]:
    """Mean/median score per outcome class, to see whether the score separates."""
    summary: dict[str, Any] = {}
    for outcome in ("correct_lock", "wrong_lock", "absent_false_accept"):
        values = [
            float(row[rule])
            for row in rows
            if row["corpus"] == corpus and row["outcome"] == outcome and row[rule] is not None
        ]
        values.sort()
        summary[outcome] = {
            "n": len(values),
            "mean": sum(values) / len(values) if values else None,
            "median": values[len(values) // 2] if values else None,
        }
    return summary


def sweep(rows: list[dict[str, Any]], corpus: str, rule: str, thresholds: list[float]) -> list:
    """Effect of rejecting every trial whose ``rule`` score is below a threshold."""
    selected = [row for row in rows if row["corpus"] == corpus]
    baseline = {
        "correct": sum(row["outcome"] == "correct_lock" for row in selected),
        "wrong": sum(row["outcome"] == "wrong_lock" for row in selected),
        "absent": sum(row["outcome"] == "absent_false_accept" for row in selected),
    }
    points = []
    for threshold in thresholds:
        correct_lost = wrong_removed = absent_removed = 0
        for row in selected:
            score = row[rule]
            if score is None or score >= threshold:
                continue
            if row["outcome"] == "correct_lock":
                correct_lost += 1
            elif row["outcome"] == "wrong_lock":
                wrong_removed += 1
            elif row["outcome"] == "absent_false_accept":
                absent_removed += 1
        points.append(
            {
                "threshold": threshold,
                **baseline,
                "correct_kept": baseline["correct"] - correct_lost,
                "correct_lost": correct_lost,
                "wrong_removed": wrong_removed,
                "absent_removed": absent_removed,
                "correct_cost_rate": (
                    correct_lost / baseline["correct"] if baseline["correct"] else 0.0
                ),
            }
        )
    return points


def calibrate(points: list[dict[str, Any]], cost_budget: float) -> dict[str, Any] | None:
    """Pick the threshold that removes the most bad locks inside a correct-lock budget."""
    allowed = [point for point in points if point["correct_cost_rate"] <= cost_budget]
    if not allowed:
        return None
    return max(
        allowed,
        key=lambda point: (point["wrong_removed"] + point["absent_removed"], point["threshold"]),
    )


def _grid(rule: str) -> list[float]:
    """Similarity rules reject below 0..0.8; margins can be negative."""
    values = [0.0, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8]
    if "margin" in rule:
        values = [-0.3, -0.2, -0.1, -0.05, 0.0, 0.05, 0.1, 0.2, 0.3]
    return [round(value, 2) for value in values]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--calibrate-corpus", help="corpus whose thresholds are chosen")
    parser.add_argument("--cost-budget", type=float, default=DEFAULT_COST_BUDGET)
    return parser


def main() -> None:
    args = _parser().parse_args()
    rows = load_rows([path.resolve() for path in args.result])
    corpora = sorted({row["corpus"] for row in rows})
    payload: dict[str, Any] = {"corpora": corpora, "rules": {}}
    for rule in RULES:
        payload["rules"][rule] = {
            corpus: {
                "scores": score_summary(rows, corpus, rule),
                "sweep": sweep(rows, corpus, rule, _grid(rule)),
            }
            for corpus in corpora
        }
        if args.calibrate_corpus and args.calibrate_corpus in corpora:
            points = payload["rules"][rule][args.calibrate_corpus]["sweep"]
            chosen = calibrate(points, args.cost_budget)
            payload["rules"][rule]["calibration"] = {
                "corpus": args.calibrate_corpus,
                "cost_budget": args.cost_budget,
                "chosen": chosen,
                "transfer": {
                    corpus: next(
                        (
                            point
                            for point in payload["rules"][rule][corpus]["sweep"]
                            if chosen and point["threshold"] == chosen["threshold"]
                        ),
                        None,
                    )
                    for corpus in corpora
                    if corpus != args.calibrate_corpus
                },
            }
    if args.output is not None:
        args.output.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    print("corpus               outcome                n  mean    median")
    for corpus in corpora:
        for rule in ("verify_cosine", "verify_cosine_lock", "profile_primed", "profile_margin"):
            for outcome, stats in payload["rules"][rule][corpus]["scores"].items():
                mean = "n/a" if stats["mean"] is None else f"{stats['mean']:.3f}"
                median = "n/a" if stats["median"] is None else f"{stats['median']:.3f}"
                print(
                    f"{corpus:<20} {rule + ':' + outcome:<30} {stats['n']:>3}  {mean:<6} {median}"
                )
    if args.output is not None:
        print(f"wrote {args.output}")


if __name__ == "__main__":
    main()
