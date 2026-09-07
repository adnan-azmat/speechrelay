"""Paired current-serving A/B for the meeting posterior profile."""

import argparse
import json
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

from dicon_serve.model.decode_bias import apply_blank_bias, remove_blank_bias
from dicon_serve.pipeline import Pipeline, PipelineConfig
from dicon_serve.streaming.diarizer import slot_conditioning_from_probs, stno_from_slot_activity

ROOT = Path("/home3/adnan/data/TS_ASR/cpu_eval_20260802")
PRESET = "cpu_c12lc1rc4_1p28s"


def diar_activity(cut, speakers, n_frames):
    out = np.zeros((len(speakers), n_frames), dtype=np.float32)
    lookup = {s: i for i, s in enumerate(speakers)}
    for supervision in cut.supervisions:
        if supervision.speaker not in lookup:
            continue
        start = max(0, int(np.floor(float(supervision.start) * 12.5)))
        end = min(n_frames, int(np.ceil(float(supervision.end) * 12.5)))
        out[lookup[supervision.speaker], start:end] = 1.0
    return out


def greedy_map(oracle, slot_activity):
    overlap = oracle @ slot_activity
    mapping = {}
    overlap = overlap.copy()
    while overlap.size and overlap.max() >= 1:
        s, k = np.unravel_index(np.argmax(overlap), overlap.shape)
        mapping[int(s)] = int(k)
        overlap[s, :] = -1
        overlap[:, k] = -1
        if len(mapping) == min(overlap.shape):
            break
    return mapping


def hypothesis(results, speakers, session, norm):
    segments = []
    for result, speaker in zip(results, speakers, strict=False):
        segments.extend(words_to_segments(result.words, session, speaker, 1.0))
    return normalize_hyp_segments(segments, norm)


def paired_bootstrap(a, b, metric, seed=20260803, n_boot=10000):
    rng = np.random.default_rng(seed)
    deltas = np.empty(n_boot)
    n = len(a)
    for j in range(n_boot):
        idx = rng.integers(0, n, n)
        ae = sum(a[i][f"{metric}_errors"] for i in idx)
        al = sum(a[i][f"{metric}_length"] for i in idx)
        be = sum(b[i][f"{metric}_errors"] for i in idx)
        bl = sum(b[i][f"{metric}_length"] for i in idx)
        deltas[j] = be / max(bl, 1) - ae / max(al, 1)
    aa, bb = aggregate(a), aggregate(b)
    return {
        "delta_pp": 100 * (bb[f"{metric}_wer_micro"] - aa[f"{metric}_wer_micro"]),
        "ci95_pp": [100 * float(x) for x in np.percentile(deltas, [2.5, 97.5])],
        "p_profile_better": float(np.mean(deltas < 0)),
    }


def save(path, baseline, profile, meta):
    payload = {
        **meta,
        "baseline": aggregate(baseline),
        "profile": aggregate(profile),
        "paired_tcp": paired_bootstrap(baseline, profile, "tcp"),
        "paired_cp": paired_bootstrap(baseline, profile, "cp"),
        "sessions_baseline": baseline,
        "sessions_profile": profile,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2))


def main():
    global ROOT

    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--eval-root", default=str(ROOT))
    parser.add_argument("--nemo-path", default="/home3/adnan/exp/DiCoN/se_dicon/se_dicon.nemo")
    parser.add_argument("--datasets", nargs="+", default=["ami_sdm_test", "nsf_eval_small_gt"])
    parser.add_argument("--max-cuts", type=int)
    parser.add_argument("--profile-mask-mode", choices=("hard", "soft", "sharp"), default="sharp")
    parser.add_argument("--profile-gamma", type=float, default=0.7)
    parser.add_argument("--profile-blank-bias", type=float, default=0.0)
    args = parser.parse_args()
    ROOT = Path(args.eval_root)

    pipe = Pipeline(
        PipelineConfig(
            nemo_path=args.nemo_path,
            threads=16,
            quantize_asr=True,
            diar_mask_mode="hard",
            blank_bias=0.0,
        )
    )
    norm = get_text_norm("whisper_nsf")
    baseline, profile = [], []
    wall = {"baseline_decode_s": 0.0, "profile_decode_s": 0.0, "audio_s": 0.0}
    requested = []
    for dataset in args.datasets:
        cuts = list(CutSet.from_file(ROOT / "master_manifests" / f"{dataset}.jsonl.gz"))
        for cut in cuts:
            requested.append((dataset, cut))
    if args.max_cuts:
        requested = requested[: args.max_cuts]

    for i, (dataset, cut) in enumerate(requested):
        audio = cut.load_audio()
        if audio.ndim > 1:
            audio = audio[0]
        audio = audio.astype(np.float32)
        probs = np.load(
            ROOT / "masks" / "sortformer_fp32" / dataset / PRESET / f"{cut.id}.npy"
        ).astype(np.float32)
        hard_activity = (probs >= 0.5).astype(np.float32)
        speakers = sorted({s.speaker for s in cut.supervisions})
        oracle = diar_activity(cut, speakers, len(probs))
        mapping = greedy_map(oracle, hard_activity)
        matched = [(j, speaker, mapping[j]) for j, speaker in enumerate(speakers) if j in mapping]
        selected = [speaker for _, speaker, _ in matched]

        hard_masks = np.stack(
            [
                stno_from_slot_activity(hard_activity, slot, len(audio), pipe.aligner)
                for _, _, slot in matched
            ]
        )
        profile_activity = slot_conditioning_from_probs(
            probs, mask_mode=args.profile_mask_mode, soft_gamma=args.profile_gamma
        )
        profile_masks = np.stack(
            [
                stno_from_slot_activity(profile_activity, slot, len(audio), pipe.aligner)
                for _, _, slot in matched
            ]
        )
        pipe.streamer.set_enrollments([])

        remove_blank_bias(pipe.model)
        t0 = time.perf_counter()
        hard_results = pipe.streamer.stream_utterance(audio, hard_masks)
        wall["baseline_decode_s"] += time.perf_counter() - t0
        apply_blank_bias(pipe.model, args.profile_blank_bias)
        t0 = time.perf_counter()
        profile_results = pipe.streamer.stream_utterance(audio, profile_masks)
        wall["profile_decode_s"] += time.perf_counter() - t0
        wall["audio_s"] += len(audio) / 16000

        refs = reference_segments(cut, cut.id, norm)
        a = score_session(refs, hypothesis(hard_results, selected, cut.id, norm))
        b = score_session(refs, hypothesis(profile_results, selected, cut.id, norm))
        a["dataset"], b["dataset"] = dataset, dataset
        baseline.append(a)
        profile.append(b)
        meta = {
            "protocol": "current_cpu_12x4_int8_meetings",
            "n_requested": len(requested),
            "n_completed": len(baseline),
            "baseline_config": {"mask_mode": "hard", "blank_bias": 0.0},
            "profile_config": {
                "mask_mode": args.profile_mask_mode,
                "gamma": (args.profile_gamma if args.profile_mask_mode == "sharp" else None),
                "blank_bias": args.profile_blank_bias,
            },
            "precision": "saved fp32 12:4 Sortformer posteriors + per-channel int8 ASR",
            "datasets": args.datasets,
            "wall": wall,
        }
        save(Path(args.output), baseline, profile, meta)
        print(
            f"[{i + 1}/{len(requested)}] {dataset}/{cut.id} "
            f"hard_tcp={aggregate(baseline)['tcp_wer_micro']:.4f} "
            f"profile_tcp={aggregate(profile)['tcp_wer_micro']:.4f}",
            flush=True,
        )


if __name__ == "__main__":
    main()
