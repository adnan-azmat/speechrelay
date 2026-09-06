#!/usr/bin/env python
"""Screen enrollment matching directly in Sortformer's speaker-cache space."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from dicon_serve.streaming.diarizer_batch import BatchedSortformerStreamingStno  # noqa: E402
from dicon_serve.service.speaker import TargetSlotMatcher  # noqa: E402
from generate_speaker_matching_manifest import _aligner, _absent_enrollment, _speakers  # noqa: E402
from evaluate_target_profile import (  # noqa: E402
    choose_enrollment,
    greedy_map,
    load_wav,
    parse_textgrid,
    tier_activity,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-manifest", type=Path, required=True)
    parser.add_argument("--eval-root", type=Path, required=True)
    parser.add_argument("--enroll-index", type=Path, required=True)
    parser.add_argument("--sortformer", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-items", type=int, default=40)
    parser.add_argument("--absent-every", type=int, default=5)
    args = parser.parse_args()
    if not os.environ.get("SLURM_JOB_ID"):
        parser.error("real-model evaluation must run under Slurm")
    rows = [json.loads(line) for line in args.source_manifest.open()][: args.max_items]
    enroll_index = json.loads(args.enroll_index.read_text())
    diarizer = BatchedSortformerStreamingStno(
        _aligner(),
        nemo_path=args.sortformer,
        chunk_len=12,
        chunk_right_context=4,
        fifo_len=188,
        spkcache_len=188,
    )
    results = []
    started = time.perf_counter()
    for index, item in enumerate(rows):
        session = item["session_id"]
        audio = load_wav(args.eval_root / item["mix_clean"])
        tiers = parse_textgrid(args.eval_root / item["textgrid"])
        speakers = _speakers(session, tiers)
        activities = np.stack([tier_activity(tiers[speaker], len(audio)) for speaker in speakers])
        probabilities, live_history = diarizer.slot_probabilities_and_profile_history(audio)
        live_profiles = live_history[-1][1] if live_history else {}
        mapping = greedy_map(activities, probabilities >= 0.5, _aligner(), len(audio))
        present = index % args.absent_every != 0
        if present:
            speaker_index = index % len(speakers)
            enrollment_path = choose_enrollment(enroll_index, speakers[speaker_index], session)
            if enrollment_path is None or speaker_index not in mapping:
                continue
            target_slot = mapping[speaker_index]
        else:
            _, _, enrollment_path = _absent_enrollment(enroll_index, set(speakers))
            target_slot = None
        enrollment_audio = load_wav(enrollment_path, 12.0)
        enrollment_probs, enrollment_profiles = diarizer.slot_probabilities_and_profiles(
            enrollment_audio
        )
        if enrollment_profiles:
            enrollment_slot = int(np.argmax(enrollment_probs.sum(axis=0)))
            enrollment_profile = enrollment_profiles.get(
                enrollment_slot, next(iter(enrollment_profiles.values()))
            )
            scores = {
                slot: float(np.dot(enrollment_profile, profile))
                for slot, profile in live_profiles.items()
            }
            profile_timeline = [
                {
                    "end_s": frame_end / 12.5,
                    "scores": {
                        str(slot): float(np.dot(enrollment_profile, profile))
                        for slot, profile in profiles.items()
                    },
                }
                for frame_end, profiles in live_history
            ]
            policies = {}
            for accept in (0.45, 0.50, 0.55, 0.60, 0.65, 0.70):
                for margin_threshold in (0.00, 0.03, 0.05, 0.08, 0.10):
                    for lock_updates in (1, 2):
                        matcher = TargetSlotMatcher(
                            enrollment_profile,
                            accept=accept,
                            reject=max(-1.0, accept - 0.15),
                            margin=margin_threshold,
                            lock_updates=lock_updates,
                            rematch_updates=3,
                        )
                        first_lock_frame = None
                        first_lock_slot = None
                        ever_wrong = False
                        for frame_end, profiles in live_history:
                            match = matcher.update(profiles)
                            if match.locked:
                                if first_lock_frame is None:
                                    first_lock_frame = frame_end
                                    first_lock_slot = match.slot
                                ever_wrong |= target_slot is None or match.slot != target_slot
                        key = f"a{accept:.2f}_m{margin_threshold:.2f}_l{lock_updates}"
                        policies[key] = {
                            "locked": matcher.result.locked,
                            "final_slot": matcher.result.slot,
                            "first_lock_slot": first_lock_slot,
                            "first_lock_s": (
                                None if first_lock_frame is None else first_lock_frame / 12.5
                            ),
                            "ever_wrong": ever_wrong,
                        }
        else:
            scores = {}
            profile_timeline = []
            policies = {}
        ranked = sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))
        best = ranked[0][0] if ranked else None
        margin = ranked[0][1] - ranked[1][1] if len(ranked) > 1 else None
        results.append(
            {
                "session_id": session,
                "target_present": present,
                "target_slot": target_slot,
                "best_slot": best,
                "correct": present and best == target_slot,
                "scores": {str(slot): score for slot, score in ranked},
                "margin": margin,
                "profile_timeline": profile_timeline,
                "policies": policies,
                "live_profiles": len(live_profiles),
                "enrollment_profiles": len(enrollment_profiles),
            }
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps({"complete": False, "sessions": results}, indent=2))
        print(f"[{index + 1}/{len(rows)}] {session} profiles={len(live_profiles)}", flush=True)
    present_rows = [row for row in results if row["target_present"]]
    absent_rows = [row for row in results if not row["target_present"]]
    policy_keys = sorted({key for row in results for key in row["policies"]})
    policy_summary = {}
    for key in policy_keys:
        present_policy = [row["policies"][key] for row in present_rows]
        absent_policy = [row["policies"][key] for row in absent_rows]
        correct = [
            policy
            for row, policy in zip(present_rows, present_policy)
            if policy["locked"] and policy["final_slot"] == row["target_slot"]
        ]
        lock_times = [
            policy["first_lock_s"] for policy in correct if policy["first_lock_s"] is not None
        ]
        policy_summary[key] = {
            "identification_accuracy": len(correct) / max(len(present_rows), 1),
            "false_rejection_rate": sum(not policy["locked"] for policy in present_policy)
            / max(len(present_rows), 1),
            "misidentification_rate": sum(
                policy["locked"] and policy["final_slot"] != row["target_slot"]
                for row, policy in zip(present_rows, present_policy)
            )
            / max(len(present_rows), 1),
            "ever_wrong_rate": sum(policy["ever_wrong"] for policy in present_policy)
            / max(len(present_rows), 1),
            "false_acceptance_rate": sum(policy["locked"] for policy in absent_policy)
            / max(len(absent_rows), 1),
            "mean_first_correct_lock_s": (
                sum(lock_times) / len(lock_times) if lock_times else None
            ),
        }
    payload = {
        "complete": True,
        "elapsed_s": time.perf_counter() - started,
        "sessions": results,
        "summary": {
            "sessions": len(results),
            "present": len(present_rows),
            "absent": len(absent_rows),
            "ranking_accuracy": (
                sum(row["correct"] for row in present_rows) / max(len(present_rows), 1)
            ),
            "present_without_profile": sum(row["best_slot"] is None for row in present_rows),
            "absent_with_profile": sum(row["best_slot"] is not None for row in absent_rows),
            "policies": policy_summary,
        },
    }
    args.output.write_text(json.dumps(payload, indent=2) + "\n")


if __name__ == "__main__":
    main()
