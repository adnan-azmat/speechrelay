#!/usr/bin/env python
"""Generate causal Sortformer slot evidence for non-leaky TS matching."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dicon_serve.streaming.alignment import StnoAligner
from dicon_serve.streaming.diarizer import SortformerStreamingStno
from evaluate_target_profile import (
    choose_enrollment,
    greedy_map,
    load_wav,
    parse_textgrid,
    tier_activity,
)


def _aligner() -> StnoAligner:
    return StnoAligner(
        sample_rate=16_000,
        hop_samples=160,
        n_fft=512,
        stft_pad_amount=512,
        subsampling_factor=8,
        conv_all_paddings=2,
        conv_kernel_size=3,
        conv_stride=2,
        conv_ceil_mode=False,
        conv_repeat_num=3,
    )


def _speakers(session: str, tiers: dict) -> list[str]:
    ids = [session.split("_", 1)[0].split("-")[0], session.split("_", 1)[1].split("-")[0]]
    found = [speaker for speaker in ids if speaker in tiers]
    return found if len(found) == 2 else sorted(tiers)


def _absent_enrollment(index: dict, excluded: set[str]):
    for speaker in sorted(index, key=int):
        if speaker in excluded:
            continue
        utterance, path, duration = max(index[speaker], key=lambda row: float(row[2]))
        if float(duration) >= 3:
            return speaker, utterance, path
    raise RuntimeError("no absent-speaker enrollment candidate")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-manifest", type=Path, required=True)
    parser.add_argument("--eval-root", type=Path, required=True)
    parser.add_argument("--enroll-index", type=Path, required=True)
    parser.add_argument("--sortformer", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--max-items", type=int, default=40)
    parser.add_argument("--absent-every", type=int, default=5)
    parser.add_argument("--target-threshold", type=float, default=0.75)
    parser.add_argument("--max-other", type=float)
    parser.add_argument("--min-margin", type=float, default=0.0)
    parser.add_argument(
        "--evidence-mode", choices=("concat", "soft_masked", "weighted"), default="concat"
    )
    args = parser.parse_args()
    if not os.environ.get("SLURM_JOB_ID"):
        parser.error("real Sortformer evidence generation must run under Slurm")

    source = [json.loads(line) for line in args.source_manifest.open()]
    source = source[: args.max_items]
    enroll_index = json.loads(args.enroll_index.read_text())
    aligner = _aligner()
    diarizer = SortformerStreamingStno(
        aligner,
        nemo_path=args.sortformer,
        chunk_len=12,
        chunk_right_context=4,
        fifo_len=188,
        spkcache_len=188,
    )
    args.evidence_root.mkdir(parents=True, exist_ok=True)
    rows = []
    for index, item in enumerate(source):
        session = item["session_id"]
        audio = load_wav(args.eval_root / item["mix_clean"])
        tiers = parse_textgrid(args.eval_root / item["textgrid"])
        speakers = _speakers(session, tiers)
        activities = np.stack([tier_activity(tiers[speaker], len(audio)) for speaker in speakers])
        probabilities = diarizer.slot_probs_for_audio(audio)
        hard = diarizer.slot_activity(probabilities)
        mapping = greedy_map(activities, hard, aligner, len(audio))

        target_present = index % args.absent_every != 0
        target_slot = None
        if target_present:
            speaker_index = index % len(speakers)
            if speaker_index not in mapping:
                continue
            speaker = speakers[speaker_index]
            enrollment = choose_enrollment(enroll_index, speaker, session)
            if enrollment is None:
                continue
            enrollment_id = Path(enrollment).stem
            target_slot = mapping[speaker_index]
        else:
            speaker, enrollment_id, enrollment = _absent_enrollment(enroll_index, set(speakers))

        selected: dict[int, list[np.ndarray]] = {slot: [] for slot in range(4)}
        selected_samples = {slot: 0 for slot in range(4)}
        evidence = []
        samples_per_frame = aligner.samples_per_frame
        for frame_end in range(13, len(probabilities) + 1, 13):
            frame_start = max(0, frame_end - 13)
            window = probabilities[frame_start:frame_end]
            for slot in range(4):
                if args.evidence_mode in {"soft_masked", "weighted"}:
                    history_start = max(0, frame_end - int(8 * 12.5))
                    history = probabilities[history_start:frame_end]
                    other = np.delete(history, slot, axis=1).max(axis=1)
                    weights = np.clip(history[:, slot] * (1.0 - other), 0.0, 1.0)
                    sample_start = history_start * samples_per_frame
                    sample_end = min(frame_end * samples_per_frame, len(audio))
                    sample_weights = np.repeat(weights, samples_per_frame)[
                        : sample_end - sample_start
                    ]
                    clip = audio[sample_start:sample_end]
                    if args.evidence_mode == "soft_masked":
                        clip = clip * sample_weights
                    effective_s = float(sample_weights.sum() / 16_000)
                    if effective_s < 0.5:
                        continue
                    name = f"{index:04d}-{session}-slot{slot}-frame{frame_end}.wav"
                    path = args.evidence_root / name
                    sf.write(path, clip, 16_000, subtype="PCM_16")
                    item = {
                        "slot": slot,
                        "end_s": frame_end / 12.5,
                        "audio": str(path),
                        "duration_s": effective_s,
                    }
                    if args.evidence_mode == "weighted":
                        mask_path = path.with_suffix(".weights.npy")
                        np.save(mask_path, weights.astype(np.float32))
                        item["weights"] = str(mask_path)
                    evidence.append(item)
                    continue
                others = np.delete(window, slot, axis=1)
                other = others.max(axis=1)
                usable = (window[:, slot] >= args.target_threshold) & (
                    window[:, slot] - other >= args.min_margin
                )
                if args.max_other is not None:
                    usable &= other <= args.max_other
                for local in np.flatnonzero(usable):
                    sample_start = (frame_start + int(local)) * samples_per_frame
                    sample_end = min(sample_start + samples_per_frame, len(audio))
                    if sample_end > sample_start:
                        value = audio[sample_start:sample_end].copy()
                        selected[slot].append(value)
                        selected_samples[slot] += len(value)
                while selected_samples[slot] > 8 * 16_000 and len(selected[slot]) > 1:
                    selected_samples[slot] -= len(selected[slot].pop(0))
                if selected_samples[slot] < int(0.5 * 16_000):
                    continue
                clip = np.concatenate(selected[slot])
                name = f"{index:04d}-{session}-slot{slot}-frame{frame_end}.wav"
                path = args.evidence_root / name
                sf.write(path, clip, 16_000, subtype="PCM_16")
                evidence.append(
                    {
                        "slot": slot,
                        "end_s": frame_end / 12.5,
                        "audio": str(path),
                        "duration_s": len(clip) / 16_000,
                    }
                )
        if not evidence:
            continue
        rows.append(
            {
                "session_id": session,
                "enrollment_audio": str(enrollment),
                "enrollment_source_id": enrollment_id,
                "mixture_source_id": session,
                "evidence_method": (
                    f"sortformer_causal_{args.evidence_mode}_t{args.target_threshold:g}_"
                    f"o{args.max_other}_m{args.min_margin:g}_cumulative"
                ),
                "target_present": target_present,
                "target_slot": target_slot,
                "evidence": evidence,
            }
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text("".join(json.dumps(row) + "\n" for row in rows))
        print(f"[{index + 1}/{len(source)}] rows={len(rows)}", flush=True)


if __name__ == "__main__":
    main()
