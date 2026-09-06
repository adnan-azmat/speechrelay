#!/usr/bin/env python
"""Test priming Sortformer's arrival-order cache with non-leaky enrollment."""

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
from evaluate_target_profile import (  # noqa: E402
    choose_enrollment,
    greedy_map,
    load_wav,
    parse_textgrid,
    tier_activity,
)
from generate_speaker_matching_manifest import (  # noqa: E402
    _absent_enrollment,
    _aligner,
    _speakers,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-manifest", type=Path, required=True)
    parser.add_argument("--eval-root", type=Path, required=True)
    parser.add_argument("--enroll-index", type=Path, required=True)
    parser.add_argument("--sortformer", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--enrollment-seconds", type=float, default=6.0)
    parser.add_argument("--gap-seconds", type=float, default=1.0)
    parser.add_argument("--prefill-chunk-len", type=int, default=12)
    parser.add_argument("--max-items", type=int, default=40)
    parser.add_argument("--absent-every", type=int, default=5)
    args = parser.parse_args()
    if not os.environ.get("SLURM_JOB_ID"):
        parser.error("real-model evaluation must run under Slurm")

    rows = [json.loads(line) for line in args.source_manifest.open()][: args.max_items]
    enroll_index = json.loads(args.enroll_index.read_text())
    aligner = _aligner()
    diarizer = BatchedSortformerStreamingStno(
        aligner,
        nemo_path=args.sortformer,
        chunk_len=12,
        chunk_right_context=4,
        fifo_len=188,
        spkcache_len=188,
    )
    results = []
    started = time.perf_counter()
    gap = np.zeros(round(args.gap_seconds * 16_000), dtype=np.float32)
    for index, item in enumerate(rows):
        session = item["session_id"]
        audio = load_wav(args.eval_root / item["mix_clean"])
        tiers = parse_textgrid(args.eval_root / item["textgrid"])
        speakers = _speakers(session, tiers)
        activities = np.stack([tier_activity(tiers[speaker], len(audio)) for speaker in speakers])
        present = index % args.absent_every != 0
        if present:
            speaker_index = index % len(speakers)
            enrollment_path = choose_enrollment(enroll_index, speakers[speaker_index], session)
            if enrollment_path is None:
                continue
        else:
            _, _, enrollment_path = _absent_enrollment(enroll_index, set(speakers))
            speaker_index = None
        enrollment = load_wav(enrollment_path, args.enrollment_seconds)
        prefix = np.concatenate((enrollment, gap))
        _, prefix_probs = diarizer.streaming_state_and_probabilities_for_audio(
            prefix, chunk_len=args.prefill_chunk_len
        )
        primed_slot = int(
            np.argmax(prefix_probs[: max(1, len(prefix_probs) - len(gap) // 1280)].sum(axis=0))
        )
        mixture_probs, live_history = diarizer.slot_probabilities_after_prefill(
            prefix, audio, prefill_chunk_len=args.prefill_chunk_len
        )
        mapping = greedy_map(activities, mixture_probs >= 0.5, aligner, len(audio))
        target_slot = None if speaker_index is None else mapping.get(speaker_index)
        prefill_profile_history = diarizer.slot_probabilities_and_profile_history(prefix)[1]
        prefill_profiles = prefill_profile_history[-1][1] if prefill_profile_history else {}
        live_profiles = live_history[-1][1] if live_history else {}
        enrollment_profile = prefill_profiles.get(primed_slot)
        profile_scores = (
            {
                str(slot): float(np.dot(enrollment_profile, profile))
                for slot, profile in live_profiles.items()
            }
            if enrollment_profile is not None
            else {}
        )
        speech_frames = int((mixture_probs[:, primed_slot] >= 0.5).sum())
        target_frames = 0
        if target_slot is not None:
            oracle = aligner.pool(activities[speaker_index : speaker_index + 1], len(audio))[0]
            size = min(len(oracle), len(mixture_probs))
            target_frames = int(
                ((mixture_probs[:size, primed_slot] >= 0.5) & (oracle[:size] >= 0.5)).sum()
            )
        results.append(
            {
                "session_id": session,
                "target_present": present,
                "reference_target_slot": target_slot,
                "primed_slot": primed_slot,
                "correct": present and primed_slot == target_slot,
                "profile_scores": profile_scores,
                "mixture_speech_seconds_on_primed_slot": speech_frames / 12.5,
                "target_overlap_seconds_on_primed_slot": target_frames / 12.5,
                "mixture_seconds": len(audio) / 16_000,
            }
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps({"complete": False, "sessions": results}, indent=2))
        print(f"[{index + 1}/{len(rows)}] {session} slot={primed_slot}", flush=True)

    present_rows = [row for row in results if row["target_present"]]
    absent_rows = [row for row in results if not row["target_present"]]
    payload = {
        "complete": True,
        "slurm_job_id": os.environ["SLURM_JOB_ID"],
        "elapsed_s": time.perf_counter() - started,
        "enrollment_seconds": args.enrollment_seconds,
        "gap_seconds": args.gap_seconds,
        "prefill_chunk_len": args.prefill_chunk_len,
        "sessions": results,
        "summary": {
            "sessions": len(results),
            "present": len(present_rows),
            "absent": len(absent_rows),
            "slot_retention_accuracy": sum(row["correct"] for row in present_rows)
            / max(len(present_rows), 1),
            "absent_slot_speech_over_1s_rate": sum(
                row["mixture_speech_seconds_on_primed_slot"] >= 1.0 for row in absent_rows
            )
            / max(len(absent_rows), 1),
            "mean_absent_slot_speech_s": float(
                np.mean([row["mixture_speech_seconds_on_primed_slot"] for row in absent_rows])
            )
            if absent_rows
            else None,
        },
    }
    args.output.write_text(json.dumps(payload, indent=2) + "\n")


if __name__ == "__main__":
    main()
