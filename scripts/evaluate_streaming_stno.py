"""Fair STNO-vs-Sortformer target-ASR evaluation in two Slurm phases.

``generate`` runs the target-conditioned streaming STNO network on a GPU and
saves one mask per reference speaker.  Enrollment utterances are selected from
the independent LibriSpeech enrollment index and exclude utterances present in
the mixture.  ``evaluate`` runs the current fp32 Sortformer and int8 SE-DiCoN-en
on CPU, decodes both mask sources with the same enrollment and blank bias, and
scores the paired outputs.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))
sys.path.append("/home3/adnan/repos/DiCoNe")

from evaluate_target_profile import (  # noqa: E402
    choose_enrollment,
    greedy_map,
    hyp_segments,
    load_wav,
    paired_bootstrap,
    parse_textgrid,
    ref_segments,
    summarize,
    tier_activity,
)


EVAL_ROOT = Path("/home3/adnan/DICOW/evaluation_ts_asr_methods")
MANIFEST = EVAL_ROOT / "datasets/l2m/wav16k/max/test/manifest.jsonl"
ENROLL_INDEX = Path("/home3/adnan/data/TS_ASR/dicon_manifests/enroll_librispeech_index.json")
STNO_SNAPSHOT = Path(
    "/home3/adnan/.cache/huggingface/hub/"
    "models--Adnan256--streaming-target-stno-wavlm-base/snapshots/"
    "c6b9385da104187ae5366fb392f2b1127dc196cd"
)
DIARIZEN = Path("/home3/adnan/DICOW/Target_Speaker_DiCoW/DiariZen")


def _rows(manifest: Path, max_items: int) -> list[dict]:
    return [json.loads(line) for line in manifest.open()][:max_items]


def _speakers(session: str, tiers: dict) -> list[str]:
    ids = [session.split("_", 1)[0].split("-")[0], session.split("_", 1)[1].split("-")[0]]
    speakers = [x for x in ids if x in tiers]
    return speakers if len(speakers) == 2 else sorted(tiers)


def generate(args) -> None:
    sys.path.insert(0, str(DIARIZEN))
    import torch
    from diarizen.pipelines.target_conditioned import TargetConditionedSTNOPipeline

    root = Path(args.eval_root)
    rows = _rows(Path(args.manifest), args.max_items)
    enroll_index = json.loads(Path(args.enroll_index).read_text())
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    pipeline = TargetConditionedSTNOPipeline(
        diarizen_hub=Path(args.stno_snapshot), device=torch.device(args.device)
    )
    load_s = time.perf_counter() - t0
    trials, infer_s, audio_s = [], 0.0, 0.0

    for i, row in enumerate(rows):
        session = row["session_id"]
        audio = load_wav(root / row["mix_clean"])
        tiers = parse_textgrid(root / row["textgrid"])
        speakers = _speakers(session, tiers)
        masks, probabilities, enrollment_paths, target_times = [], [], [], []
        for speaker in speakers:
            enrollment = choose_enrollment(enroll_index, speaker, session)
            if enrollment is None:
                raise RuntimeError(f"no independent enrollment for {session}/{speaker}")
            t1 = time.perf_counter()
            result = pipeline.infer_streaming(
                mixed_audio=torch.from_numpy(audio).unsqueeze(0),
                reference_audio=enrollment,
                mixed_sample_rate=16000,
                chunk_s=args.chunk_s,
                lookback_s=args.lookback_s,
            )
            elapsed = time.perf_counter() - t1
            mask = result["stno"].detach().cpu().numpy().astype(np.float32)
            if mask.shape[0] != 4 and mask.shape[-1] == 4:
                mask = mask.T
            if mask.shape[0] != 4:
                raise RuntimeError(f"bad STNO shape {mask.shape} for {session}/{speaker}")
            masks.append(mask)
            probabilities.append(result["probs"].detach().cpu().numpy().astype(np.float32))
            enrollment_paths.append(enrollment)
            target_times.append(elapsed)
            infer_s += elapsed

        mask_file = f"{i:04d}_{session}.npz"
        np.savez_compressed(out / mask_file, stno=np.stack(masks), probs=np.stack(probabilities))
        duration = len(audio) / 16000
        audio_s += duration
        trials.append(
            {
                "row": row,
                "speakers": speakers,
                "enrollment_paths": enrollment_paths,
                "mask_file": mask_file,
                "target_infer_s": target_times,
                "audio_s": duration,
            }
        )
        print(f"[{i + 1}/{len(rows)}] {session} stno={sum(target_times):.2f}s", flush=True)

    payload = {
        "protocol": "independent_enrollment_streaming_target_stno",
        "model": str(args.stno_snapshot),
        "chunk_s": args.chunk_s,
        "lookback_s": args.lookback_s,
        "frame_step_s": float(pipeline.frame_step),
        "load_s": load_s,
        "infer_s": infer_s,
        "audio_s": audio_s,
        "trials": trials,
    }
    (out / "trials.json").write_text(json.dumps(payload, indent=2))


def _binary_stats(pred: np.ndarray, oracle: np.ndarray) -> dict:
    pred = np.asarray(pred) >= 0.5
    oracle = np.asarray(oracle) >= 0.5
    tp = int(np.sum(pred & oracle))
    fp = int(np.sum(pred & ~oracle))
    fn = int(np.sum(~pred & oracle))
    return {"tp": tp, "fp": fp, "fn": fn}


def _sum_binary(rows: list[dict]) -> dict:
    tp = sum(x["tp"] for x in rows)
    fp = sum(x["fp"] for x in rows)
    fn = sum(x["fn"] for x in rows)
    precision = tp / max(tp + fp, 1)
    recall = tp / max(tp + fn, 1)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / max(precision + recall, 1e-12),
    }


def _soft_stno(binary_probs: np.ndarray) -> np.ndarray:
    """[T,2] target/other posteriors -> [4,T] soft STNO simplex."""
    target = binary_probs[:, 0]
    other = binary_probs[:, 1]
    return np.stack(
        [(1 - target) * (1 - other), target * (1 - other), (1 - target) * other, target * other]
    ).astype(np.float32)


def evaluate(args) -> None:
    from dicon.eval.scoring import score_session
    from dicon.txt_norm import get_text_norm
    from dicon_serve.pipeline import Pipeline, PipelineConfig
    from dicon_serve.streaming.diarizer import (
        resample_stno_to_encoder,
        slot_conditioning_from_probs,
        stno_from_slot_activity,
    )

    root = Path(args.eval_root)
    mask_root = Path(args.mask_dir)
    generated = json.loads((mask_root / "trials.json").read_text())
    norm = get_text_norm("whisper_nsf")
    cfg = PipelineConfig(
        prequant_artifact=args.prequant_artifact,
        threads=args.threads,
        diar_mask_mode="soft",
        blank_bias=args.blank_bias,
    )
    t0 = time.perf_counter()
    pipe = Pipeline(cfg)
    load_s = time.perf_counter() - t0

    sort_scores, stno_scores, stno_soft_scores = [], [], []
    sort_mask_stats, stno_mask_stats = [], []
    wall = {
        "sortformer_s": 0.0,
        "sortformer_asr_s": 0.0,
        "stno_asr_s": 0.0,
        "stno_soft_asr_s": 0.0,
        "audio_s": 0.0,
    }
    completed = []

    for i, trial in enumerate(generated["trials"]):
        row = trial["row"]
        session = row["session_id"]
        audio = load_wav(root / row["mix_clean"])
        tiers = parse_textgrid(root / row["textgrid"])
        speakers = trial["speakers"]
        activities = np.stack([tier_activity(tiers[x], len(audio)) for x in speakers])

        t1 = time.perf_counter()
        probs = pipe.diarizer.slot_probs_for_audio(audio)
        wall["sortformer_s"] += time.perf_counter() - t1
        hard_activity = pipe.diarizer.slot_activity(probs)
        mapping = greedy_map(activities, hard_activity, pipe.aligner, len(audio))
        if len(mapping) != len(speakers):
            print(f"skip {session}: Sortformer matched {len(mapping)}/{len(speakers)}", flush=True)
            continue
        soft_activity = slot_conditioning_from_probs(probs, mask_mode="soft")
        sort_masks = np.stack(
            [
                stno_from_slot_activity(soft_activity, mapping[j], len(audio), pipe.aligner)
                for j in range(len(speakers))
            ]
        )

        saved = np.load(mask_root / trial["mask_file"])
        raw_stno = saved["stno"]
        stno_masks = np.stack(
            [
                resample_stno_to_encoder(
                    mask, len(audio), pipe.aligner, frame_hz=1.0 / generated["frame_step_s"]
                )
                for mask in raw_stno
            ]
        )
        raw_probs = saved["probs"]
        stno_soft_masks = np.stack(
            [
                resample_stno_to_encoder(
                    _soft_stno(probs),
                    len(audio),
                    pipe.aligner,
                    frame_hz=1.0 / generated["frame_step_s"],
                )
                for probs in raw_probs
            ]
        )
        enrollments = [load_wav(path, 12.0) for path in trial["enrollment_paths"]]
        pipe.streamer.set_enrollments(enrollments)

        t1 = time.perf_counter()
        sort_results = pipe.streamer.stream_utterance(audio, sort_masks)
        wall["sortformer_asr_s"] += time.perf_counter() - t1
        t1 = time.perf_counter()
        stno_results = pipe.streamer.stream_utterance(audio, stno_masks)
        wall["stno_asr_s"] += time.perf_counter() - t1
        t1 = time.perf_counter()
        stno_soft_results = pipe.streamer.stream_utterance(audio, stno_soft_masks)
        wall["stno_soft_asr_s"] += time.perf_counter() - t1
        duration = len(audio) / 16000
        wall["audio_s"] += duration

        refs = ref_segments(tiers, speakers, session, norm)
        sort_score = score_session(
            refs, hyp_segments(sort_results, speakers, session, duration, norm)
        )
        stno_score = score_session(
            refs, hyp_segments(stno_results, speakers, session, duration, norm)
        )
        stno_soft_score = score_session(
            refs, hyp_segments(stno_soft_results, speakers, session, duration, norm)
        )
        sort_scores.append(sort_score)
        stno_scores.append(stno_score)
        stno_soft_scores.append(stno_soft_score)

        oracle_enc = pipe.aligner.pool(activities.astype(np.float32), len(audio))
        per_target = []
        for j, speaker in enumerate(speakers):
            sort_stat = _binary_stats(sort_masks[j, 1] + sort_masks[j, 3], oracle_enc[j])
            stno_stat = _binary_stats(stno_masks[j, 1] + stno_masks[j, 3], oracle_enc[j])
            sort_mask_stats.append(sort_stat)
            stno_mask_stats.append(stno_stat)
            per_target.append({"speaker": speaker, "sortformer": sort_stat, "stno": stno_stat})
        completed.append(
            {
                "session_id": session,
                "sortformer": sort_score,
                "stno": stno_score,
                "stno_soft": stno_soft_score,
                "mask_stats": per_target,
            }
        )
        print(
            f"[{i + 1}/{len(generated['trials'])}] {session} "
            f"sort={sort_score['cp_wer']:.4f} stno={stno_score['cp_wer']:.4f} "
            f"stno_soft={stno_soft_score['cp_wer']:.4f}",
            flush=True,
        )

    output = {
        "protocol": "paired_target_asr_same_int8_model_enrollment_bias",
        "n_requested": len(generated["trials"]),
        "n_completed": len(completed),
        "sortformer": summarize(sort_scores),
        "streaming_stno": summarize(stno_scores),
        "streaming_stno_soft": summarize(stno_soft_scores),
        "paired_stno_minus_sortformer": paired_bootstrap(sort_scores, stno_scores),
        "paired_stno_soft_minus_sortformer": paired_bootstrap(sort_scores, stno_soft_scores),
        "mask_activity": {
            "sortformer": _sum_binary(sort_mask_stats),
            "streaming_stno": _sum_binary(stno_mask_stats),
        },
        "precision": "fp32 diarizers; per-channel int8 SE-DiCoN-en and enrollment",
        "blank_bias": args.blank_bias,
        "cpu_pipeline_load_s": load_s,
        "wall": wall,
        "stno_gpu_generation": {
            k: generated[k] for k in ("load_s", "infer_s", "audio_s", "chunk_s", "lookback_s")
        },
        "sessions": completed,
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(output, indent=2))
    print(
        json.dumps(
            {
                k: output[k]
                for k in (
                    "n_completed",
                    "sortformer",
                    "streaming_stno",
                    "streaming_stno_soft",
                    "paired_stno_minus_sortformer",
                    "paired_stno_soft_minus_sortformer",
                    "mask_activity",
                    "wall",
                )
            },
            indent=2,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--eval-root", default=str(EVAL_ROOT))
    common.add_argument("--manifest", default=str(MANIFEST))

    gen = sub.add_parser("generate", parents=[common])
    gen.add_argument("--enroll-index", default=str(ENROLL_INDEX))
    gen.add_argument("--stno-snapshot", default=str(STNO_SNAPSHOT))
    gen.add_argument("--output-dir", required=True)
    gen.add_argument("--max-items", type=int, default=10)
    gen.add_argument("--chunk-s", type=float, default=1.0)
    gen.add_argument("--lookback-s", type=float, default=20.0)
    gen.add_argument("--device", default="cuda:0")
    gen.set_defaults(func=generate)

    ev = sub.add_parser("evaluate", parents=[common])
    ev.add_argument("--mask-dir", required=True)
    ev.add_argument("--output", required=True)
    ev.add_argument("--prequant-artifact", required=True)
    ev.add_argument("--threads", type=int, default=16)
    ev.add_argument("--blank-bias", type=float, default=0.5)
    ev.set_defaults(func=evaluate)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
