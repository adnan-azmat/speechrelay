#!/usr/bin/env python
"""Sweep target-speaker admission gates from recorded slot activity.

This recomputes admission only.  It says nothing about cpWER at any operating
point, because transcription quality needs the decode that only runs after
admission.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dicon_serve.service import target_evidence

# The gate is defined once in dicon_serve.service.target_evidence; the harness
# and the live engine import the same module.
DEFAULT_THRESHOLD = target_evidence.THRESHOLD
DEFAULT_FRAMES = target_evidence.required_frames()
FRAMES_PER_SECOND = target_evidence.FRAME_HZ
DEFAULT_THRESHOLDS = (0.3, 0.4, DEFAULT_THRESHOLD, 0.6, 0.7)
DEFAULT_FRAME_COUNTS = (8, DEFAULT_FRAMES, 20, 25)
LIMITATION = (
    "Limitation: this sweep recomputes admission only; it says nothing about cpWER at "
    "any operating point, because transcription quality needs the decode that only runs "
    "after admission."
)


def _parse_csv(value: str, converter: Any, option: str) -> tuple[Any, ...]:
    try:
        values = tuple(converter(item) for item in value.split(","))
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"{option} must be comma-separated numbers") from error
    if not values:
        raise argparse.ArgumentTypeError(f"{option} must not be empty")
    return values


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--activity", required=True, type=Path, help="slot-activity JSON Lines path"
    )
    parser.add_argument(
        "--thresholds",
        default=",".join(str(value) for value in DEFAULT_THRESHOLDS),
        type=lambda value: _parse_csv(value, float, "--thresholds"),
    )
    parser.add_argument(
        "--frames",
        default=",".join(str(value) for value in DEFAULT_FRAME_COUNTS),
        type=lambda value: _parse_csv(value, int, "--frames"),
    )
    parser.add_argument("--json", type=Path, help="write sweep results as JSON")
    return parser


def _load_trials(path: Path) -> list[dict[str, Any]]:
    trials = []
    required = {"session_id", "target_present", "primed_slot", "reference_slot", "activity"}
    with path.open() as source:
        for line_number, line in enumerate(source, 1):
            try:
                row = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"malformed activity line {line_number}: invalid JSON") from error
            if not isinstance(row, dict) or set(row) != required:
                raise ValueError(
                    f"malformed activity line {line_number}: expected exactly {sorted(required)}"
                )
            activity = row["activity"]
            if (
                not isinstance(row["target_present"], bool)
                or not isinstance(row["primed_slot"], int)
                or (
                    row["reference_slot"] is not None and not isinstance(row["reference_slot"], int)
                )
                or not isinstance(activity, list)
                or any(
                    not isinstance(value, (int, float)) or not math.isfinite(value)
                    for value in activity
                )
            ):
                raise ValueError(f"malformed activity line {line_number}: invalid trial values")
            trials.append(row)
    return trials


def _admission(activity: list[float], threshold: float, frames: int) -> tuple[bool, float | None]:
    lock_frame = target_evidence.first_active_frame(
        (probability >= threshold for probability in activity), frames
    )
    if lock_frame is None:
        return False, None
    return True, (lock_frame + 1) / FRAMES_PER_SECOND


def _rate(count: int, denominator: int) -> dict[str, int | float]:
    return {
        "count": count,
        "denominator": denominator,
        "rate": count / denominator if denominator else 0.0,
    }


def _operating_point(trials: list[dict[str, Any]], threshold: float, frames: int) -> dict[str, Any]:
    present = [trial for trial in trials if trial["target_present"]]
    absent = [trial for trial in trials if not trial["target_present"]]
    correct_locks = []
    false_rejections = 0
    wrong_locks = 0
    false_accepts = 0
    for trial in trials:
        admitted, lock_s = _admission(trial["activity"], threshold, frames)
        correct = (
            admitted and trial["target_present"] and trial["primed_slot"] == trial["reference_slot"]
        )
        if trial["target_present"]:
            if correct:
                correct_locks.append(lock_s)
            elif admitted:
                wrong_locks += 1
            else:
                false_rejections += 1
        elif admitted:
            false_accepts += 1
    return {
        "threshold": threshold,
        "frames": frames,
        "current_production_gate": threshold == DEFAULT_THRESHOLD and frames == DEFAULT_FRAMES,
        "correct_target_lock_rate": _rate(len(correct_locks), len(present)),
        "false_rejection_rate": _rate(false_rejections, len(present)),
        "wrong_speaker_lock_rate": _rate(wrong_locks, len(present)),
        "target_absent_false_accept_rate": _rate(false_accepts, len(absent)),
        "mean_correct_lock_s": {
            "count": len(correct_locks),
            "mean": sum(correct_locks) / len(correct_locks) if correct_locks else None,
        },
    }


def sweep(
    trials: list[dict[str, Any]], thresholds: tuple[float, ...], frames: tuple[int, ...]
) -> list[dict[str, Any]]:
    if any(count < 1 for count in frames):
        raise ValueError("--frames values must be positive")
    return [
        _operating_point(trials, threshold, count)
        for threshold in sorted(thresholds)
        for count in sorted(frames)
    ]


def _format_rate(metric: dict[str, int | float]) -> str:
    return f"{metric['rate']:.3f} ({metric['count']}/{metric['denominator']})"


def _print_table(points: list[dict[str, Any]]) -> None:
    headers = (
        "gate",
        "correct",
        "false reject",
        "wrong lock",
        "false accept",
        "mean correct lock s",
    )
    rows = []
    for point in points:
        marker = "*" if point["current_production_gate"] else " "
        mean = point["mean_correct_lock_s"]
        mean_text = "-- (0)" if mean["mean"] is None else f"{mean['mean']:.3f} ({mean['count']})"
        rows.append(
            (
                f"{marker} {point['threshold']:.3f}/{point['frames']}",
                _format_rate(point["correct_target_lock_rate"]),
                _format_rate(point["false_rejection_rate"]),
                _format_rate(point["wrong_speaker_lock_rate"]),
                _format_rate(point["target_absent_false_accept_rate"]),
                mean_text,
            )
        )
    widths = [
        max(len(header), *(len(row[index]) for row in rows)) for index, header in enumerate(headers)
    ]
    print("  ".join(header.ljust(widths[index]) for index, header in enumerate(headers)))
    for row in rows:
        print("  ".join(value.ljust(widths[index]) for index, value in enumerate(row)))
    print("* current production gate")
    print(LIMITATION)


def main() -> None:
    args = _parser().parse_args()
    try:
        points = sweep(_load_trials(args.activity), args.thresholds, args.frames)
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from error
    _print_table(points)
    if args.json is not None:
        args.json.write_text(json.dumps({"operating_points": points}, indent=2) + "\n")


if __name__ == "__main__":
    main()
