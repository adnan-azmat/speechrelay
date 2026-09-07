"""Paired current-serving A/B for target-speaker inference calibration."""

import argparse
import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.append("/home3/adnan/repos/DiCoNe")

from dicon.eval.scoring import aggregate, score_session
from dicon.txt_norm import get_text_norm

from dicon_serve.model.decode_bias import apply_blank_bias, remove_blank_bias
from dicon_serve.pipeline import Pipeline, PipelineConfig
from dicon_serve.streaming.diarizer import (
    slot_conditioning_from_probs,
    stno_from_slot_activity,
)

EVAL_ROOT = Path("/home3/adnan/DICOW/evaluation_ts_asr_methods")
MANIFEST = EVAL_ROOT / "datasets/l2m/wav16k/max/test/manifest.jsonl"
ENROLL_INDEX = Path("/home3/adnan/data/TS_ASR/dicon_manifests/enroll_librispeech_index.json")

_TIER_RE = re.compile(r'name\s*=\s*"(.+)"')
_NUM_RE = re.compile(r"(xmin|xmax)\s*=\s*([\d.]+)")
_TEXT_RE = re.compile(r'text\s*=\s*"(.*)"')


def parse_textgrid(path):
    tiers, tier, cur = {}, None, {}
    for line in Path(path).read_text(errors="replace").splitlines():
        line = line.strip()
        if m := _TIER_RE.match(line):
            tier = m.group(1)
            tiers[tier] = []
        elif tier is not None and (m := _NUM_RE.match(line)):
            cur[m.group(1)] = float(m.group(2))
        elif tier is not None and (m := _TEXT_RE.match(line)):
            text = m.group(1).strip()
            if text and "xmin" in cur and "xmax" in cur:
                tiers[tier].append((cur["xmin"], cur["xmax"], text))
            cur = {}
    return tiers


def load_wav(path, max_s=None):
    frames = int(max_s * 16000) if max_s else -1
    audio, sr = sf.read(path, dtype="float32", frames=frames)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    assert sr == 16000, (path, sr)
    return audio


def tier_activity(intervals, n_samples):
    out = np.zeros(n_samples, dtype=np.float32)
    for start, end, _ in intervals:
        out[int(start * 16000) : int(end * 16000)] = 1.0
    return out


def ref_segments(tiers, speakers, session, norm):
    out = []
    for spk in speakers:
        groups, cur = [], []
        for start, end, words in tiers[spk]:
            if cur and start - cur[-1][1] > 1.0:
                groups.append(cur)
                cur = []
            cur.append((start, end, words))
        if cur:
            groups.append(cur)
        for group in groups:
            words = norm(" ".join(x[2] for x in group))
            if words:
                out.append(
                    {
                        "session_id": session,
                        "speaker": spk,
                        "start_time": group[0][0],
                        "end_time": group[-1][1],
                        "words": words,
                    }
                )
    return out


def choose_enrollment(index, speaker, session):
    used = set(session.split("_"))
    candidates = [x for x in index.get(str(speaker), []) if x[0] not in used]
    return max(candidates, key=lambda x: float(x[2]))[1] if candidates else None


def greedy_map(activities, slot_activity, aligner, n_samples):
    oracle = aligner.pool(activities.astype(np.float32), n_samples)
    t = min(oracle.shape[1], slot_activity.shape[0])
    overlap = oracle[:, :t] @ slot_activity[:t]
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


def hyp_segments(results, speakers, session, duration, norm):
    out = []
    for result, spk in zip(results, speakers, strict=False):
        words = norm(result.text)
        if words:
            out.append(
                {
                    "session_id": session,
                    "speaker": spk,
                    "start_time": 0.0,
                    "end_time": duration,
                    "words": words,
                }
            )
    return out


def summarize(rows):
    return aggregate(rows)


def paired_bootstrap(a, b, seed=20260803, n_boot=10000):
    rng = np.random.default_rng(seed)
    deltas = np.empty(n_boot, dtype=np.float64)
    n = len(a)
    for j in range(n_boot):
        idx = rng.integers(0, n, n)
        ae = sum(a[i]["cp_errors"] for i in idx)
        al = sum(a[i]["cp_length"] for i in idx)
        be = sum(b[i]["cp_errors"] for i in idx)
        bl = sum(b[i]["cp_length"] for i in idx)
        deltas[j] = be / max(bl, 1) - ae / max(al, 1)
    return {
        "delta_pp": 100 * (summarize(b)["cp_wer_micro"] - summarize(a)["cp_wer_micro"]),
        "ci95_pp": [100 * float(x) for x in np.percentile(deltas, [2.5, 97.5])],
        "p_profile_better": float(np.mean(deltas < 0)),
    }


def write_result(path, baseline, profile, meta):
    payload = {
        **meta,
        "baseline": summarize(baseline),
        "profile": summarize(profile),
        "paired": paired_bootstrap(baseline, profile),
        "sessions_baseline": baseline,
        "sessions_profile": profile,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2))


def main():
    global EVAL_ROOT

    p = argparse.ArgumentParser()
    p.add_argument("--output", required=True)
    p.add_argument("--eval-root", default=str(EVAL_ROOT))
    p.add_argument(
        "--manifest",
        default=None,
        help="defaults to <eval-root>/datasets/l2m/wav16k/max/test/manifest.jsonl",
    )
    p.add_argument("--enroll-index", default=str(ENROLL_INDEX))
    p.add_argument("--nemo-path", default="/home3/adnan/exp/DiCoN/se_dicon/se_dicon.nemo")
    p.add_argument("--num-shards", type=int, default=20)
    p.add_argument("--shard-index", type=int, default=0)
    p.add_argument("--max-items", type=int)
    args = p.parse_args()

    EVAL_ROOT = Path(args.eval_root)
    manifest = (
        Path(args.manifest)
        if args.manifest
        else (EVAL_ROOT / "datasets/l2m/wav16k/max/test/manifest.jsonl")
    )
    rows = [json.loads(x) for x in manifest.open()]
    rows = rows[args.shard_index :: args.num_shards]
    if args.max_items:
        rows = rows[: args.max_items]
    enroll_index = json.loads(Path(args.enroll_index).read_text())
    norm = get_text_norm("whisper_nsf")
    out_path = Path(args.output)

    cfg = PipelineConfig(
        nemo_path=args.nemo_path,
        threads=16,
        quantize_asr=True,
        diar_mask_mode="hard",
        blank_bias=0.0,
    )
    pipe = Pipeline(cfg)
    baseline, profile = [], []
    wall = {"diar_s": 0.0, "baseline_decode_s": 0.0, "profile_decode_s": 0.0, "audio_s": 0.0}

    for i, row in enumerate(rows):
        session = row["session_id"]
        audio = load_wav(EVAL_ROOT / row["mix_clean"])
        tiers = parse_textgrid(EVAL_ROOT / row["textgrid"])
        ids = [session.split("_", 1)[0].split("-")[0], session.split("_", 1)[1].split("-")[0]]
        speakers = [x for x in ids if x in tiers]
        if len(speakers) != 2:
            speakers = sorted(tiers)
        activities = np.stack([tier_activity(tiers[x], len(audio)) for x in speakers])

        t0 = time.perf_counter()
        probs = pipe.diarizer.slot_probs_for_audio(audio)
        wall["diar_s"] += time.perf_counter() - t0
        hard_activity = pipe.diarizer.slot_activity(probs)
        mapping = greedy_map(activities, hard_activity, pipe.aligner, len(audio))
        matched = [(j, spk, mapping[j]) for j, spk in enumerate(speakers) if j in mapping]
        if not matched:
            continue

        enrollments = []
        selected_speakers = []
        for _, spk, _ in matched:
            path = choose_enrollment(enroll_index, spk, session)
            enrollments.append(load_wav(path, 12.0) if path else None)
            selected_speakers.append(spk)
        pipe.streamer.set_enrollments(enrollments)

        hard_masks = np.stack(
            [
                stno_from_slot_activity(hard_activity, slot, len(audio), pipe.aligner)
                for _, _, slot in matched
            ]
        )
        soft_activity = slot_conditioning_from_probs(probs, mask_mode="soft")
        soft_masks = np.stack(
            [
                stno_from_slot_activity(soft_activity, slot, len(audio), pipe.aligner)
                for _, _, slot in matched
            ]
        )

        remove_blank_bias(pipe.model)
        t0 = time.perf_counter()
        hard_results = pipe.streamer.stream_utterance(audio, hard_masks)
        wall["baseline_decode_s"] += time.perf_counter() - t0
        apply_blank_bias(pipe.model, 0.5)
        t0 = time.perf_counter()
        soft_results = pipe.streamer.stream_utterance(audio, soft_masks)
        wall["profile_decode_s"] += time.perf_counter() - t0
        wall["audio_s"] += len(audio) / 16000

        refs = ref_segments(tiers, speakers, session, norm)
        duration = len(audio) / 16000
        baseline.append(
            score_session(
                refs, hyp_segments(hard_results, selected_speakers, session, duration, norm)
            )
        )
        profile.append(
            score_session(
                refs, hyp_segments(soft_results, selected_speakers, session, duration, norm)
            )
        )

        if (i + 1) % 10 == 0 or i + 1 == len(rows):
            meta = {
                "protocol": "current_cpu_12x4_int8_l2m_enroll",
                "n_requested": len(rows),
                "n_completed": len(baseline),
                "shard": f"{args.shard_index}/{args.num_shards}",
                "baseline_config": {"mask_mode": "hard", "blank_bias": 0.0},
                "profile_config": {"mask_mode": "soft", "blank_bias": 0.5},
                "precision": "fp32 Sortformer + per-channel int8 ASR/enrollment",
                "wall": wall,
            }
            write_result(out_path, baseline, profile, meta)
            delta = paired_bootstrap(baseline, profile, n_boot=1000)
            print(
                f"[{i + 1}/{len(rows)}] hard={summarize(baseline)['cp_wer_micro']:.4f} "
                f"profile={summarize(profile)['cp_wer_micro']:.4f} "
                f"delta={delta['delta_pp']:+.3f}pp",
                flush=True,
            )


if __name__ == "__main__":
    main()
