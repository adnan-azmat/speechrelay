#!/usr/bin/env python
"""Evaluate downstream expected-speaker-count selection on meeting data."""

from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
from lhotse import CutSet

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.append("/home3/adnan/repos/DiCoNe")

from dicon.eval.scoring import aggregate, score_session
from dicon.eval.seglst import normalize_hyp_segments, reference_segments, words_to_segments
from dicon.txt_norm import get_text_norm

from dicon_serve.pipeline import Pipeline, PipelineConfig
from dicon_serve.service.speaker import SpeakerCountSelector
from dicon_serve.streaming.diarizer import stno_from_slot_activity

ROOT = Path("/home3/adnan/data/TS_ASR/cpu_eval_20260802")
PRESET = "cpu_c12lc1rc4_1p28s"


def _oracle(cut, speakers: list[str], frames: int) -> np.ndarray:
    activity = np.zeros((len(speakers), frames), dtype=np.float32)
    lookup = {speaker: index for index, speaker in enumerate(speakers)}
    for supervision in cut.supervisions:
        if supervision.speaker not in lookup:
            continue
        start = max(0, int(np.floor(float(supervision.start) * 12.5)))
        end = min(frames, int(np.ceil(float(supervision.end) * 12.5)))
        activity[lookup[supervision.speaker], start:end] = 1
    return activity


def _der(reference: np.ndarray, hypothesis: np.ndarray) -> dict:
    r, h = reference.shape[0], hypothesis.shape[0]
    best = 0.0
    if r and h:
        overlap = reference @ hypothesis.T
        if h <= r:
            best = max(
                sum(overlap[perm[j], j] for j in range(h))
                for perm in itertools.permutations(range(r), h)
            )
        else:
            best = max(
                sum(overlap[i, perm[i]] for i in range(r))
                for perm in itertools.permutations(range(h), r)
            )
    ref_count, hyp_count = reference.sum(0), hypothesis.sum(0)
    miss = float(np.maximum(ref_count - hyp_count, 0).sum())
    false_alarm = float(np.maximum(hyp_count - ref_count, 0).sum())
    confusion = float(np.minimum(ref_count, hyp_count).sum() - best)
    denominator = float(ref_count.sum())
    return {
        "miss": miss,
        "false_alarm": false_alarm,
        "confusion": confusion,
        "errors": miss + false_alarm + confusion,
        "reference": denominator,
    }


def _selection(probs: np.ndarray, expected) -> tuple[tuple[int, ...], float]:
    selector = SpeakerCountSelector(expected)
    history = []
    for frame in probs:
        history.append(selector.update(frame[None]))
    final = history[-1] if history else ()
    stable = next(
        (
            index
            for index in range(len(history))
            if all(value == final for value in history[index:])
        ),
        len(history),
    )
    return final, stable / 12.5


def _hypothesis(results, slots: tuple[int, ...], session: str, norm):
    segments = []
    for result, slot in zip(results, slots, strict=False):
        segments.extend(words_to_segments(result.words, session, f"slot_{slot}", 1.0))
    return normalize_hyp_segments(segments, norm)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--eval-root", default=str(ROOT))
    parser.add_argument("--datasets", nargs="+", default=["ami_sdm_test", "nsf_eval_small_gt"])
    parser.add_argument("--max-cuts", type=int, default=6)
    parser.add_argument("--start-cut", type=int, default=0)
    args = parser.parse_args()
    if not os.environ.get("SLURM_JOB_ID"):
        parser.error("real ASR evaluation must run under Slurm")
    root = Path(args.eval_root)
    pipeline = Pipeline(
        PipelineConfig(
            prequant_artifact=args.artifact, threads=16, diar_mask_mode="hard", blank_bias=0.5
        )
    )
    norm = get_text_norm("whisper_nsf")
    requested = []
    for dataset in args.datasets:
        requested.extend(
            (dataset, cut)
            for cut in CutSet.from_file(root / "master_manifests" / f"{dataset}.jsonl.gz")
        )
    requested = requested[args.start_cut : args.start_cut + args.max_cuts]
    expected_values = ["auto", 1, 2, 3, 4]
    arms = {str(value): [] for value in expected_values}
    raw = []
    for position, (dataset, cut) in enumerate(requested):
        audio = cut.load_audio()
        audio = np.asarray(audio[0] if audio.ndim > 1 else audio, dtype=np.float32)
        probs = np.load(root / "masks/sortformer_fp32" / dataset / PRESET / f"{cut.id}.npy").astype(
            np.float32
        )
        hard = (probs >= 0.5).astype(np.float32)
        speakers = sorted({supervision.speaker for supervision in cut.supervisions})
        oracle = _oracle(cut, speakers, len(probs))
        selections = {str(value): _selection(probs, value) for value in expected_values}
        decoded = {}
        decode_s = {}
        for slots in {value[0] for value in selections.values()}:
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
        refs = reference_segments(cut, cut.id, norm)
        row = {
            "session_id": cut.id,
            "dataset": dataset,
            "reference_speakers": len(speakers),
            "arms": {},
        }
        for key, (slots, stable_s) in selections.items():
            scored = score_session(refs, _hypothesis(decoded[slots], slots, cut.id, norm))
            selected_activity = hard[:, list(slots)].T if slots else np.zeros((0, len(probs)))
            diar = _der(oracle, selected_activity)
            scored.update(
                {
                    "dataset": dataset,
                    "selected_slots": list(slots),
                    "rows_avoided_vs_four": 4 - len(slots),
                    "stabilized_s": stable_s,
                    "decode_s": decode_s[slots],
                    "real_speaker_deletions": max(0, len(speakers) - len(slots)),
                    "der": diar,
                }
            )
            arms[key].append(scored)
            row["arms"][key] = scored
        raw.append(row)
        payload = {
            "complete": position + 1 == len(requested),
            "hardware": {"hostname": os.uname().nodename, "physical_cores": 16},
            "precision": "saved fp32 Sortformer probabilities + dynamic-int8 ASR",
            "profile": {
                "sortformer": "12:4/fifo188/cache188",
                "blank_bias": 0.5,
                "mask_mode": "hard",
                "asr_context": [70, 13],
            },
            "n_completed": position + 1,
            "sessions": raw,
            "start_cut": args.start_cut,
            "summary": {key: _summarize(values) for key, values in arms.items()},
        }
        Path(args.output).write_text(json.dumps(payload, indent=2) + "\n")
        print(f"[{position + 1}/{len(requested)}] {dataset}/{cut.id}", flush=True)


def _summarize(rows: list[dict]) -> dict:
    if not rows:
        return {}
    scored = aggregate(rows)
    diar_errors = sum(row["der"]["errors"] for row in rows)
    diar_ref = sum(row["der"]["reference"] for row in rows)
    return {
        **scored,
        "der": diar_errors / max(diar_ref, 1),
        "mean_rows_avoided_vs_four": float(np.mean([row["rows_avoided_vs_four"] for row in rows])),
        "mean_stabilized_s": float(np.mean([row["stabilized_s"] for row in rows])),
        "decode_s": float(sum(row["decode_s"] for row in rows)),
        "real_speaker_deletions": sum(row["real_speaker_deletions"] for row in rows),
    }


if __name__ == "__main__":
    main()
