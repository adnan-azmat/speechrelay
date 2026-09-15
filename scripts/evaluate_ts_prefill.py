#!/usr/bin/env python
"""End-to-end non-oracle TS-ASR evaluation for enrollment-prefilled Sortformer."""

from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.append("/home3/adnan/repos/DiCoNe")

from dicon.eval.scoring import aggregate, score_session
from dicon.txt_norm import get_text_norm
from evaluate_target_profile import (
    choose_enrollment,
    greedy_map,
    hyp_segments,
    load_wav,
    parse_textgrid,
    ref_segments,
    tier_activity,
)
from generate_speaker_matching_manifest import (
    _absent_enrollment,
    _speakers,
)

from dicon_serve.pipeline import Pipeline, PipelineConfig
from dicon_serve.service import target_evidence
from dicon_serve.streaming.diarizer_batch import BatchedSortformerStreamingStno


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-manifest", type=Path, required=True)
    parser.add_argument("--eval-root", type=Path, required=True)
    parser.add_argument("--enroll-index", type=Path, required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--sortformer", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-items", type=int, default=40)
    parser.add_argument("--absent-every", type=int, default=5)
    parser.add_argument("--prefill-seconds", type=float, default=12.0)
    parser.add_argument("--prefill-gap-seconds", type=float, default=1.0)
    parser.add_argument("--prefill-chunk-len", type=int, default=12)
    args = parser.parse_args()
    if not os.environ.get("SLURM_JOB_ID"):
        parser.error("real-model evaluation must run under Slurm")

    source = [json.loads(line) for line in args.source_manifest.open()][: args.max_items]
    enroll_index = json.loads(args.enroll_index.read_text())
    pipeline = Pipeline(
        PipelineConfig(
            prequant_artifact=str(args.artifact),
            sortformer_nemo=str(args.sortformer),
            threads=16,
            diar_mask_mode="soft",
            blank_bias=0.5,
        )
    )
    diarizer = BatchedSortformerStreamingStno.from_loaded(
        pipeline.diarizer.model, pipeline.aligner, "cpu"
    )
    norm = get_text_norm("whisper_nsf")
    production_scores, oracle_scores, rows = [], [], []
    started = time.perf_counter()
    decode_s = 0.0
    for index, item in enumerate(source):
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
        enrollment = load_wav(enrollment_path, 12.0)
        prefill_samples = round(args.prefill_seconds * 16_000)
        gap = np.zeros(round(args.prefill_gap_seconds * 16_000), dtype=np.float32)
        prefix = np.concatenate((enrollment[:prefill_samples], gap))
        _, prefix_probs = diarizer.streaming_state_and_probabilities_for_audio(
            prefix, chunk_len=args.prefill_chunk_len
        )
        primed_slot = int(np.argmax(prefix_probs.sum(axis=0)))
        probabilities, _ = diarizer.slot_probabilities_after_prefill(
            prefix, audio, prefill_chunk_len=args.prefill_chunk_len
        )
        mapping = greedy_map(activities, probabilities >= 0.5, pipeline.aligner, len(audio))
        reference_slot = None if speaker_index is None else mapping.get(speaker_index)
        active = probabilities[:, primed_slot] >= target_evidence.THRESHOLD
        lock_frame = target_evidence.first_active_frame(active, target_evidence.required_frames())
        admitted = lock_frame is not None
        lock_s = None if lock_frame is None else (lock_frame + 1) / target_evidence.FRAME_HZ
        production_result = None
        oracle_result = None
        pipeline.streamer.set_enrollments([enrollment])
        if admitted:
            stno = pipeline.diarizer.stno_for_slot(probabilities, primed_slot, len(audio))[None]
            before = time.perf_counter()
            production_result = pipeline.streamer.stream_utterance(audio, stno)[0]
            decode_s += time.perf_counter() - before
        if present and reference_slot is not None:
            if admitted and reference_slot == primed_slot:
                oracle_result = production_result
            else:
                pipeline.streamer.set_enrollments([enrollment])
                stno = pipeline.diarizer.stno_for_slot(probabilities, reference_slot, len(audio))[
                    None
                ]
                before = time.perf_counter()
                oracle_result = pipeline.streamer.stream_utterance(audio, stno)[0]
                decode_s += time.perf_counter() - before

        row = {
            "session_id": session,
            "target_present": present,
            "primed_slot": primed_slot,
            "reference_slot": reference_slot,
            "admitted": admitted,
            "correct_slot": present and admitted and primed_slot == reference_slot,
            "lock_s": lock_s,
            "target_slot_speech_s": float(active.sum() / target_evidence.FRAME_HZ),
            "production_text": None if production_result is None else production_result.text,
            "oracle_text": None if oracle_result is None else oracle_result.text,
        }
        if present:
            references = ref_segments(tiers, [speakers[speaker_index]], session, norm)
            duration = len(audio) / 16_000
            production = score_session(
                references,
                []
                if production_result is None
                else hyp_segments(
                    [production_result], [speakers[speaker_index]], session, duration, norm
                ),
            )
            oracle = score_session(
                references,
                []
                if oracle_result is None
                else hyp_segments(
                    [oracle_result], [speakers[speaker_index]], session, duration, norm
                ),
            )
            production_scores.append(production)
            oracle_scores.append(oracle)
            row["production_score"] = production
            row["oracle_slot_score"] = oracle
        rows.append(row)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps({"complete": False, "sessions": rows}, indent=2))
        print(f"[{index + 1}/{len(source)}] {session} admitted={admitted}", flush=True)

    present_rows = [row for row in rows if row["target_present"]]
    absent_rows = [row for row in rows if not row["target_present"]]
    correct_lock_times = [row["lock_s"] for row in present_rows if row["correct_slot"]]
    payload = {
        "complete": True,
        "slurm_job_id": os.environ["SLURM_JOB_ID"],
        "hardware": {
            "hostname": os.uname().nodename,
            "physical_cores": 16,
            "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        },
        "precision": "fp32 Sortformer + per-channel dynamic-int8 ASR/enrollment",
        "profile": {
            "prefill_enrollment_s": args.prefill_seconds,
            "prefill_gap_s": args.prefill_gap_seconds,
            "prefill_chunk_len": args.prefill_chunk_len,
            "minimum_target_evidence_frames": target_evidence.required_frames(),
            "mask_mode": "soft",
            "blank_bias": 0.5,
            "asr_context": [70, 13],
            "decoding": "RNNT greedy",
        },
        "elapsed_s": time.perf_counter() - started,
        "decode_s": decode_s,
        "sessions": rows,
        "summary": {
            "sessions": len(rows),
            "present": len(present_rows),
            "absent": len(absent_rows),
            "identification_accuracy": sum(row["correct_slot"] for row in present_rows)
            / max(len(present_rows), 1),
            "false_rejection_rate": sum(not row["admitted"] for row in present_rows)
            / max(len(present_rows), 1),
            "misidentification_rate": sum(
                row["admitted"] and not row["correct_slot"] for row in present_rows
            )
            / max(len(present_rows), 1),
            "false_acceptance_rate": sum(row["admitted"] for row in absent_rows)
            / max(len(absent_rows), 1),
            "mean_correct_lock_s": (
                float(np.mean(correct_lock_times)) if correct_lock_times else None
            ),
            "production_target": aggregate(production_scores),
            "oracle_slot_target": aggregate(oracle_scores),
        },
    }
    args.output.write_text(json.dumps(payload, indent=2) + "\n")


if __name__ == "__main__":
    main()
