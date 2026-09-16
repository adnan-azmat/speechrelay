#!/usr/bin/env python
"""Attribute meeting TS admission failures to the primed slot's speaker.

``scripts/evaluate_ts_admission_meetings.py`` records only the primed slot's
per-frame activity, so a recorded dump answers *whether* a lock was admitted but
not *why* it failed.  This joins a dump to the session manifest's reference
supervisions and measures, for every wrong lock and absent false accept, how much
of the primed slot's active audio belongs to the target speaker.  It answers the
#112 direction-2 question: a wrong lock that is mostly the target is a
shared-slot / mapping ambiguity; a wrong lock that is mostly another speaker is a
prefill or slot-assignment error, and no evidence threshold can fix it.

Model-free: it reads a recorded dump and a lhotse manifest, never a checkpoint.
It reproduces the harness admission counts and refuses to report attribution when
they disagree with the run's own summary, because a statistic derived from rows
that do not reproduce the run is measuring the wrong thing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from evaluate_ts_admission_meetings import _read_sessions

from dicon_serve.service import target_evidence

#: The first window is compared with the whole meeting to separate a slot that
#: was wrong from the start (prefill) from one that migrates later (drift).
EARLY_WINDOW_S = 30.0

#: A wrong lock whose primed slot holds the target for at least this share of its
#: active frames is a shared slot, not a lock on another identity.
TARGET_MAJORITY = 0.5


def oracle_frames(
    supervisions: Sequence[tuple[str, float, float]],
    n_frames: int,
    frame_hz: float = target_evidence.FRAME_HZ,
) -> tuple[list[str], np.ndarray]:
    """Per-speaker frame activity from a session's reference supervisions.

    Frame ``f`` covers ``[f / frame_hz, (f + 1) / frame_hz)``; a supervision marks
    the frames its interval overlaps.  The resulting frame grid is identical to
    the harness's sample activity pooled at its own frame rate.
    """
    speakers = sorted({speaker for speaker, _, _ in supervisions})
    index = {speaker: position for position, speaker in enumerate(speakers)}
    activity = np.zeros((len(speakers), n_frames), dtype=np.float32)
    for speaker, start, end in supervisions:
        first = max(0, int(start * frame_hz))
        last = min(n_frames, math.ceil(end * frame_hz))
        if last > first:
            activity[index[speaker], first:last] = 1.0
    return speakers, activity


def attribute_trial(
    activity: Sequence[float],
    speakers: Sequence[str],
    oracle: np.ndarray,
    *,
    target_present: bool,
    target_speaker: str | None,
    threshold: float = target_evidence.THRESHOLD,
    early_window_s: float = EARLY_WINDOW_S,
) -> dict[str, Any]:
    """Describe which speaker the primed slot's active frames belong to."""
    hard = np.asarray(activity, dtype=np.float32) >= threshold
    active_frames = int(hard.sum())
    if active_frames:
        overlap = oracle[:, hard].sum(axis=1)
        dominant_index = int(np.argmax(overlap))
        dominant_speaker = str(speakers[dominant_index])
        dominant_frames = int(overlap[dominant_index])
    else:
        overlap = np.zeros(len(speakers), dtype=np.float64)
        dominant_speaker, dominant_frames = None, 0

    early_frames = min(len(hard), round(early_window_s * target_evidence.FRAME_HZ))
    early = hard[:early_frames]
    if early.any():
        early_overlap = oracle[:, :early_frames][:, early].sum(axis=1)
        early_dominant = str(speakers[int(np.argmax(early_overlap))])
    else:
        early_dominant = None

    target_share = None
    if target_present and target_speaker in speakers and active_frames:
        target_share = float(overlap[speakers.index(target_speaker)] / active_frames)

    return {
        "active_frames": active_frames,
        "dominant_speaker": dominant_speaker,
        "dominant_frames": dominant_frames,
        "slot_purity": dominant_frames / active_frames if active_frames else None,
        "target_share": target_share,
        "early_dominant_speaker": early_dominant,
    }


def _load_pairs(pairs: Sequence[tuple[Path, Path]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Zip each result's trials with its dump, rejecting a length mismatch."""
    trials: list[dict[str, Any]] = []
    totals = {
        "present_trials": 0,
        "absent_trials": 0,
        "correct_locks": 0,
        "wrong_locks": 0,
        "false_rejections": 0,
        "absent_false_accepts": 0,
    }
    for result_path, activity_path in pairs:
        result = json.loads(result_path.read_text())
        activity = [
            json.loads(line) for line in activity_path.read_text().splitlines() if line.strip()
        ]
        if len(activity) != len(result["trials"]):
            raise ValueError(
                f"{result_path}: {len(result['trials'])} trials but "
                f"{activity_path}: {len(activity)} dump rows"
            )
        for trial, row in zip(result["trials"], activity, strict=True):
            trials.append({"trial": trial, "activity": row["activity"]})
        for key in totals:
            totals[key] += int(result["summary"].get(key, 0))
    return trials, totals


def attribute(
    trials: Sequence[dict[str, Any]],
    sessions: dict[str, Sequence[tuple[str, float, float]]],
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for entry in trials:
        trial, activity = entry["trial"], entry["activity"]
        session_id = str(trial["session_id"])
        if session_id not in sessions:
            raise ValueError(f"{session_id}: session is not in the manifest")
        n_frames = len(activity)
        speakers, oracle = oracle_frames(sessions[session_id], n_frames)
        hard = np.asarray(activity, dtype=np.float32) >= target_evidence.THRESHOLD
        lock_frame = target_evidence.first_active_frame(hard, target_evidence.required_frames())
        admitted = lock_frame is not None
        correct = bool(
            trial["target_present"] and admitted and trial["primed_slot"] == trial["reference_slot"]
        )
        record = {
            "session_id": session_id,
            "target_present": bool(trial["target_present"]),
            "target_speaker": trial["target_speaker"],
            "reference_slot": trial["reference_slot"],
            "primed_slot": trial["primed_slot"],
            "admitted": admitted,
            "correct_slot": correct,
            **attribute_trial(
                activity,
                speakers,
                oracle,
                target_present=bool(trial["target_present"]),
                target_speaker=trial["target_speaker"],
            ),
        }
        if trial["target_present"]:
            if not admitted:
                record["outcome"] = "false_rejection"
            elif correct:
                record["outcome"] = "correct_lock"
            elif record["target_share"] is not None and record["target_share"] >= TARGET_MAJORITY:
                record["outcome"] = "wrong_lock_target_majority"
            else:
                record["outcome"] = "wrong_lock_other_speaker"
        else:
            record["outcome"] = "absent_false_accept" if admitted else "absent_rejected"
        rows.append(record)
    return {"trials": rows, "summary": _summarize(rows)}


def _mean(values: list[float]) -> float | None:
    return float(sum(values) / len(values)) if values else None


def _median(values: list[float]) -> float | None:
    return float(np.median(values)) if values else None


def _summarize(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    def has(record: dict[str, Any], outcome: str) -> bool:
        return record["outcome"] == outcome

    correct = [row for row in rows if has(row, "correct_lock")]
    wrong = [row for row in rows if row["outcome"].startswith("wrong_lock")]
    other = [row for row in wrong if has(row, "wrong_lock_other_speaker")]
    majority = [row for row in wrong if has(row, "wrong_lock_target_majority")]
    absent_accepts = [row for row in rows if has(row, "absent_false_accept")]
    present = [row for row in rows if row["target_present"]]
    absent = [row for row in rows if not row["target_present"]]

    def shares(group: Sequence[dict[str, Any]]) -> list[float]:
        return [row["target_share"] for row in group if row["target_share"] is not None]

    return {
        "present_trials": len(present),
        "absent_trials": len(absent),
        "correct_locks": len(correct),
        "wrong_locks": len(wrong),
        "false_rejections": sum(has(row, "false_rejection") for row in rows),
        "absent_false_accepts": len(absent_accepts),
        "correct_locks_target_share": {
            "n": len(shares(correct)),
            "mean": _mean(shares(correct)),
            "median": _median(shares(correct)),
        },
        "wrong_locks_target_share": {
            "n": len(shares(wrong)),
            "mean": _mean(shares(wrong)),
            "median": _median(shares(wrong)),
            "dominant_is_target": sum(
                row["dominant_speaker"] == row["target_speaker"] for row in wrong
            ),
            "early_dominant_is_target": sum(
                row["early_dominant_speaker"] == row["target_speaker"] for row in wrong
            ),
        },
        "wrong_locks_target_majority": len(majority),
        "wrong_locks_other_speaker": len(other),
        "absent_false_accepts_slot_purity": {
            "n": len(absent_accepts),
            "mean": _mean(
                [row["slot_purity"] for row in absent_accepts if row["slot_purity"] is not None]
            ),
            "distinct_dominant_speakers": len(
                {row["dominant_speaker"] for row in absent_accepts if row["dominant_speaker"]}
            ),
        },
    }


def check_run_totals(summary: dict[str, Any], run_totals: dict[str, int]) -> None:
    """Refuse attribution whose reproduced admission disagrees with the run."""
    for key, expected in run_totals.items():
        observed = summary.get(key)
        if observed != expected:
            raise ValueError(
                f"admission mismatch for {key}: reproduced={observed}, run summary={expected}"
            )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pair",
        nargs=2,
        action="append",
        metavar=("RESULT", "ACTIVITY"),
        required=True,
        help="a run result JSON and its matching slot-activity JSON Lines (repeatable)",
    )
    parser.add_argument("--manifest", required=True, type=Path, help="the run's lhotse JSONL")
    parser.add_argument("--corpus", required=True, help="corpus label, e.g. ami-sdm")
    parser.add_argument("--output", required=True, type=Path, help="attribution JSON path")
    return parser


def main() -> None:
    args = _parser().parse_args()
    manifest = args.manifest.resolve()
    if not manifest.is_file():
        raise SystemExit(f"manifest not found: {manifest}")
    pairs = [(Path(result).resolve(), Path(activity).resolve()) for result, activity in args.pair]
    sessions = {
        session["session_id"]: session["supervisions"] for session in _read_sessions(manifest)
    }
    trials, run_totals = _load_pairs(pairs)
    report: dict[str, Any] = {
        "corpus": args.corpus,
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "pairs": [str(result) for result, _ in pairs],
        "gate": {
            "threshold": target_evidence.THRESHOLD,
            "required_frames": target_evidence.required_frames(),
        },
        "run_summary": run_totals,
    }
    result = attribute(trials, sessions)
    report.update(result)
    try:
        check_run_totals(result["summary"], run_totals)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    summary = result["summary"]
    print(
        f"{args.corpus}: correct {summary['correct_locks']} / wrong {summary['wrong_locks']} / "
        f"rejected {summary['false_rejections']} / absent-accept {summary['absent_false_accepts']}"
    )
    mean_share = summary["wrong_locks_target_share"]["mean"]
    purity = summary["absent_false_accepts_slot_purity"]["mean"]
    print(
        f"  wrong locks: other-speaker {summary['wrong_locks_other_speaker']}, "
        f"target-majority {summary['wrong_locks_target_majority']}, "
        f"target-share mean {'n/a' if mean_share is None else f'{mean_share:.3f}'}"
    )
    print(f"  absent accepts: slot purity mean {'n/a' if purity is None else f'{purity:.3f}'}")
    print(f"wrote {args.output}")


if __name__ == "__main__":
    main()
