#!/usr/bin/env python
"""Validate bounded buffers and RSS on a long real-checkpoint live session."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import resource
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dicon_serve.pipeline import PipelineConfig  # noqa: E402
from dicon_serve.service.config import ServiceConfig  # noqa: E402
from dicon_serve.service.protocol import Mode, SessionCreate  # noqa: E402
from dicon_serve.service.real_engine import RealEngineConfig, RealStreamingEngine  # noqa: E402
from dicon_serve.service.scheduler import Scheduler  # noqa: E402


def _rss_bytes() -> int:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024


def _cpu_seconds() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return usage.ru_utime + usage.ru_stime


def _segment_marker(audio_s: float, wall: float) -> dict:
    return {"audio_s": audio_s, "wall": wall, "cpu_s": _cpu_seconds()}


def _close_segment(marker: dict, audio_s: float) -> dict:
    audio = audio_s - marker["audio_s"]
    return {
        "audio_from_s": marker["audio_s"],
        "audio_to_s": audio_s,
        "wall_s": time.perf_counter() - marker["wall"],
        "cpu_s": _cpu_seconds() - marker["cpu_s"],
        "cpu_s_per_audio_s": (_cpu_seconds() - marker["cpu_s"]) / max(audio, 1e-9),
        "rss_bytes": _rss_bytes(),
    }


async def run(args) -> dict:
    audio, rate = sf.read(args.wav, dtype="float32")
    if rate != 16_000 or audio.ndim != 1 or not len(audio):
        raise ValueError("input must be non-empty 16 kHz mono audio")
    required = int(args.seconds * rate)
    audio = np.tile(audio, (required + len(audio) - 1) // len(audio))[:required]
    pcm = np.clip(audio * 32768, -32768, 32767).astype("<i2")
    pipeline = PipelineConfig(
        prequant_artifact=args.artifact, sortformer_nemo=args.sortformer, threads=args.threads
    )
    engine_config = RealEngineConfig(pipeline=pipeline, max_sortformer_sessions=1, max_asr_rows=4)
    scheduler = Scheduler(
        lambda: RealStreamingEngine(engine_config),
        ServiceConfig(
            max_sessions=1,
            max_sortformer_sessions=1,
            max_asr_rows=4,
            max_enrolled_asr_rows=4,
            max_audio_seconds=args.seconds + 1,
            max_queued_audio_seconds=2,
            idle_timeout_seconds=300,
            batch_wait_ms=1,
        ),
    )
    started = time.perf_counter()
    await scheduler.start()
    try:
        ready_s = time.perf_counter() - started
        rss_ready = _rss_bytes()
        accepted = await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=4))
        await scheduler.start_stream(accepted.session_id)

        async def consume():
            events = []
            while True:
                event = await scheduler.next_event(accepted.session_id)
                events.append(event)
                if event["type"] == "session.completed":
                    return events

        consumer = asyncio.create_task(consume())
        chunk = int(0.32 * rate)
        infer_started = time.perf_counter()
        # Bounded buffers are not the only way a long session can degrade. Any
        # per-step work that scales with transcript length - rebuilding a
        # cumulative string, deep-copying a growing RNNT hypothesis - is
        # invisible in an aggregate throughput number but shows up as a rising
        # cost per audio second across the session. Sample it in segments.
        segments: list[dict] = []
        segment_audio_s = max(args.seconds / 10, 1.0)
        marker = _segment_marker(0.0, infer_started)
        for offset in range(0, len(pcm), chunk):
            await scheduler.push_pcm(accepted.session_id, pcm[offset : offset + chunk].tobytes())
            position = (offset + chunk) / rate
            if position - marker["audio_s"] >= segment_audio_s:
                segments.append(_close_segment(marker, position))
                marker = _segment_marker(position, time.perf_counter())
        await scheduler.finish(accepted.session_id)
        events = await consumer
        infer_s = time.perf_counter() - infer_started
        metrics = scheduler.metrics.render()
        # The FIRST segment is always cheap: Sortformer's 188-frame speaker
        # cache and FIFO take ~30 s of audio to fill, so a short clip never
        # pays for them. Comparing against it reports that documented warm-up
        # as if it were growth. Compare steady state to steady state.
        steady = segments[1:]
        first, last = (steady[0], steady[-1]) if len(steady) > 1 else (None, None)
        return {
            "complete": True,
            "slurm_job_id": os.environ["SLURM_JOB_ID"],
            "audio_s": args.seconds,
            "load_and_warm_s": ready_s,
            "processing_wall_s": infer_s,
            "throughput": args.seconds / infer_s,
            "rss_ready_bytes": rss_ready,
            "peak_rss_bytes": _rss_bytes(),
            "partials": sum(x["type"] == "transcript.partial" for x in events),
            "finals": sum(x["type"] == "transcript.final" for x in events),
            "terminal_reason": events[-1].get("reason"),
            "segments": segments,
            # >1 means the session got more expensive per audio second as its
            # transcript grew. Flat is the claim being tested. Measured across
            # steady state only; `warmup_cpu_s_per_audio_s` is reported beside
            # it so excluding that segment stays visible rather than tacit.
            "late_over_early_cpu_ratio": (
                last["cpu_s_per_audio_s"] / first["cpu_s_per_audio_s"]
                if first and first["cpu_s_per_audio_s"]
                else None
            ),
            "warmup_cpu_s_per_audio_s": (segments[0]["cpu_s_per_audio_s"] if segments else None),
            "prometheus_text": metrics,
        }
    finally:
        await scheduler.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--sortformer", required=True)
    parser.add_argument("--wav", required=True)
    parser.add_argument("--seconds", type=float, default=300)
    parser.add_argument("--threads", type=int, default=16)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not os.environ.get("SLURM_JOB_ID"):
        parser.error("real-model validation must run under Slurm")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = asyncio.run(run(args))
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
