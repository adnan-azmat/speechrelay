#!/usr/bin/env python
"""Measure correct and incorrect expected counts on two-speaker Libri2Mix."""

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
sys.path.append("/home3/adnan/repos/DiCoNe")

from dicon.eval.scoring import score_session  # noqa: E402
from dicon.txt_norm import get_text_norm  # noqa: E402
from dicon_serve.pipeline import Pipeline, PipelineConfig  # noqa: E402
from dicon_serve.streaming.diarizer import stno_from_slot_activity  # noqa: E402
from evaluate_expected_count import _der, _selection, _summarize  # noqa: E402
from evaluate_target_profile import (  # noqa: E402
    hyp_segments,
    load_wav,
    parse_textgrid,
    ref_segments,
    tier_activity,
)
from generate_speaker_matching_manifest import _speakers  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-manifest", type=Path, required=True)
    parser.add_argument("--eval-root", type=Path, required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--sortformer", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-items", type=int, default=10)
    args = parser.parse_args()
    if not os.environ.get("SLURM_JOB_ID"):
        parser.error("real-model evaluation must run under Slurm")

    source = [json.loads(line) for line in args.source_manifest.open()][: args.max_items]
    pipeline = Pipeline(
        PipelineConfig(
            prequant_artifact=str(args.artifact),
            sortformer_nemo=str(args.sortformer),
            threads=16,
            diar_mask_mode="hard",
            blank_bias=0.5,
        )
    )
    norm = get_text_norm("whisper_nsf")
    expected_values = ["auto", 1, 2, 3, 4]
    arms = {str(value): [] for value in expected_values}
    rows = []
    for position, item in enumerate(source):
        session = item["session_id"]
        audio = load_wav(args.eval_root / item["mix_clean"])
        tiers = parse_textgrid(args.eval_root / item["textgrid"])
        speakers = _speakers(session, tiers)
        oracle_samples = np.stack(
            [tier_activity(tiers[speaker], len(audio)) for speaker in speakers]
        )
        probabilities = pipeline.diarizer.slot_probs_for_audio(audio)
        hard = (probabilities >= 0.5).astype(np.float32)
        oracle = pipeline.aligner.pool(oracle_samples, len(audio))
        selections = {str(value): _selection(probabilities, value) for value in expected_values}
        decoded, decode_s = {}, {}
        for slots in set(value[0] for value in selections.values()):
            if not slots:
                decoded[slots], decode_s[slots] = [], 0.0
                continue
            masks = np.stack(
                [
                    stno_from_slot_activity(hard, slot, len(audio), pipeline.aligner)
                    for slot in slots
                ]
            )
            started = time.perf_counter()
            decoded[slots] = pipeline.streamer.stream_utterance(audio, masks)
            decode_s[slots] = time.perf_counter() - started
        references = ref_segments(tiers, speakers, session, norm)
        duration = len(audio) / 16_000
        row = {"session_id": session, "reference_speakers": len(speakers), "arms": {}}
        for key, (slots, stabilized_s) in selections.items():
            hypotheses = hyp_segments(
                decoded[slots], [f"slot_{slot}" for slot in slots], session, duration, norm
            )
            scored = score_session(references, hypotheses)
            selected_activity = (
                hard[:, list(slots)].T if slots else np.zeros((0, len(probabilities)))
            )
            scored_frames = min(oracle.shape[1], selected_activity.shape[1])
            scored.update(
                {
                    "dataset": "Libri2Mix-test-max",
                    "selected_slots": list(slots),
                    "rows_avoided_vs_four": 4 - len(slots),
                    "stabilized_s": stabilized_s,
                    "decode_s": decode_s[slots],
                    "real_speaker_deletions": max(0, len(speakers) - len(slots)),
                    "der": _der(oracle[:, :scored_frames], selected_activity[:, :scored_frames]),
                }
            )
            arms[key].append(scored)
            row["arms"][key] = scored
        rows.append(row)
        payload = {
            "complete": position + 1 == len(source),
            "slurm_job_id": os.environ["SLURM_JOB_ID"],
            "hardware": {"hostname": os.uname().nodename, "physical_cores": 16},
            "precision": "fp32 Sortformer + per-channel dynamic-int8 ASR",
            "profile": {
                "sortformer": "12:4/fifo188/cache188",
                "mask_mode": "hard",
                "blank_bias": 0.5,
                "asr_context": [70, 13],
                "decoding": "RNNT greedy",
            },
            "n_completed": len(rows),
            "sessions": rows,
            "summary": {key: _summarize(values) for key, values in arms.items()},
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(payload, indent=2) + "\n")
        print(f"[{position + 1}/{len(source)}] {session}", flush=True)


if __name__ == "__main__":
    main()
