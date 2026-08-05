#!/usr/bin/env python
"""Measure RTF, latency and memory for one configuration on this machine.

    scripts/env.sh python scripts/benchmark.py \
        --wav meeting.wav --nemo-path se_dicon.nemo --quantize --threads 16

Reports the same numbers `docs/PERFORMANCE.md` quotes, so a new host can be
checked against them before it takes traffic. Nothing here trains, scores or
downloads anything.

`--capacity N` additionally soaks the ASR encoder at N concurrent streams and
reports the **worst** step, not the average: a streaming session that falls
behind never catches up, so capacity must be sized on the tail.
"""
import argparse
import json
import time

import numpy as np

from dicon_serve.pipeline import Pipeline, PipelineConfig
from dicon_serve.runtime import cpu_features, peak_rss_gb


def read_wav(path: str) -> np.ndarray:
    import soundfile as sf

    audio, sr = sf.read(path, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sr != 16000:
        raise SystemExit(f"{path}: need 16 kHz, got {sr}")
    return audio


def capacity_probe(pipeline: Pipeline, audio: np.ndarray, n_streams: int,
                   enrollment: np.ndarray | None = None) -> dict:
    """Push `n_streams` identical masks through one encoder pass.

    Uses an all-target mask so the measurement is about batch width only, not
    about which frames each speaker owns.
    """
    t_enc = pipeline.aligner.enc_len(len(audio))
    stno = np.zeros((n_streams, 4, t_enc), dtype=np.float32)
    stno[:, 1] = 1.0
    t0 = time.perf_counter()
    pipeline.streamer.set_enrollments(
        [enrollment] * n_streams if enrollment is not None else [])
    enrollment_s = time.perf_counter() - t0
    pipeline.streamer.stream_utterance(audio, stno)
    steps = [enc + dec for enc, dec in pipeline.streamer.step_times]
    audio_s = len(audio) / 16000
    return {
        "streams": n_streams,
        "enrolled": enrollment is not None,
        "enrollment_setup_s": round(enrollment_s, 4),
        "asr_rtf_mean": round(sum(steps) / audio_s, 4),
        "step_ms_p50": round(1000 * float(np.percentile(steps, 50)), 1),
        "step_ms_max": round(1000 * max(steps), 1),
        # A step covers 1.12 s of audio; worst-case RTF is what must stay < 1.
        "asr_rtf_worst_step": round(max(steps) / 1.12, 4),
        "rss_gb": round(pipeline.describe()["rss_after_load_gb"], 2),
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--wav", required=True)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--nemo-path")
    source.add_argument("--prequant-artifact")
    p.add_argument("--sortformer-nemo")
    p.add_argument("--threads", type=int, default=16)
    p.add_argument("--quantize", action="store_true")
    p.add_argument("--capacity", type=int, nargs="*", default=[],
                   help="also probe these concurrent-stream counts, e.g. --capacity 8 16 24 32")
    p.add_argument("--enroll-wav",
                   help="also install this enrollment (up to 12 s) on every capacity row")
    p.add_argument("--json", dest="json_out", default="")
    args = p.parse_args()

    audio = read_wav(args.wav)
    enrollment = (read_wav(args.enroll_wav)[:12 * 16000]
                  if args.enroll_wav else None)
    cfg = PipelineConfig(
        nemo_path=args.nemo_path,
        prequant_artifact=args.prequant_artifact,
        sortformer_nemo=args.sortformer_nemo,
        threads=args.threads,
        quantize_asr=args.quantize,
    )

    t0 = time.perf_counter()
    pipeline = Pipeline(cfg)
    cold_start_s = time.perf_counter() - t0

    out = pipeline.transcribe(audio)
    report = {
        "cpu": cpu_features(),
        "cold_start_s": round(cold_start_s, 2),
        "peak_rss_gb": round(peak_rss_gb(), 2),
        "transcribe": {k: out[k] for k in ("audio_s", "n_speakers", "timing")},
        "speakers": out["speakers"],
        "config": out["config"],
        "capacity": [capacity_probe(pipeline, audio, n, enrollment)
                     for n in args.capacity],
    }
    print(json.dumps(report, indent=2))

    t = out["timing"]
    print(f"\ncold start     {cold_start_s:.1f}s")
    print(f"pipeline RTF   {t['pipeline_rtf']:.3f}  "
          f"(diarizer {t.get('diarize_rtf', 0):.3f} + ASR {t.get('asr_rtf', 0):.3f})")
    print(f"latency        {out['config']['algorithmic_latency_s']:.2f}s")
    print(f"memory         {t['rss_gb']:.2f} GB resident, {t['peak_rss_gb']:.2f} GB peak")
    for row in report["capacity"]:
        verdict = "OK" if row["asr_rtf_worst_step"] + t.get("diarize_rtf", 0) < 0.75 else "TIGHT"
        print(f"{row['streams']:3d} streams  worst-step ASR RTF {row['asr_rtf_worst_step']:.3f}  {verdict}")

    if args.json_out:
        with open(args.json_out, "w") as f:
            json.dump(report, f, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
