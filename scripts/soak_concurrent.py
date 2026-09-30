#!/usr/bin/env python
"""Measure whether real concurrent streaming sessions remain at realtime.

Short, single-client probes conceal queue growth: content can look prompt at
the beginning of a stream while a CPU worker is already losing ground.  This
client sends several independently connected sessions in realtime and receives
events concurrently with their audio.  Its latency series is deliberately
anchored to ``audio_end_s`` so the resulting slope can disprove capacity.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import numpy as np
import soundfile as sf
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

SAMPLE_RATE = 16_000
CHUNK_BYTES = int(0.32 * SAMPLE_RATE) * 2


def endpoint_url(value: str) -> str:
    """Accept either a stream URL or an HTTP/WebSocket base URL.

    Credentials must never make it into the report.  In particular, dropping
    query parameters is intentional: a URL query is not a supported auth path
    for this client and could otherwise persist a secret in the JSON artifact.
    """
    value = value.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
    parts = urlsplit(value)
    path = parts.path.rstrip("/")
    if not path.endswith("/v1/stream"):
        path += "/v1/stream"
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, path, "", ""))


def load_pcm(path: str, min_seconds: float) -> tuple[bytes, float, bool, int]:
    """Load 16 kHz mono PCM and repeat it rather than shortening the soak."""
    audio, rate = sf.read(path, dtype="float32")
    if rate != SAMPLE_RATE or audio.ndim != 1:
        raise ValueError(f"{path}: expected 16 kHz mono audio")
    if len(audio) == 0:
        raise ValueError(f"{path}: audio must not be empty")
    pcm = np.clip(audio * 32768, -32768, 32767).astype("<i2").tobytes()
    target_bytes = math.ceil(min_seconds * SAMPLE_RATE) * 2
    loops = max(1, math.ceil(target_bytes / len(pcm)))
    sent = (pcm * loops)[:target_bytes]
    return sent, len(audio) / rate, loops > 1, loops


def percentile(values: list[float], q: float) -> float | None:
    return float(np.percentile(values, q)) if values else None


def refusal_details(payload: dict[str, Any]) -> tuple[Any, Any, Any]:
    """Return the admission-refusal details, preferring top-level fields."""
    error = payload.get("error", {})
    if not isinstance(error, dict):
        error = {}
    return (
        payload.get("code", error.get("code")),
        payload.get("message", error.get("message")),
        payload.get("retryable", error.get("retryable")),
    )


def connect_delay(index: int, stagger_seconds: float) -> float:
    return index * stagger_seconds


async def capture_close_code(websocket: Any, result: dict[str, Any]) -> None:
    result["close_code"] = websocket.close_code
    # A normal worker closes after completion.  If it leaves the socket open,
    # close it cleanly so the observed code remains explicit.
    if result["close_code"] is None:
        await websocket.close()
        result["close_code"] = websocket.close_code


class TranscriptAccumulator:
    """Check the append-only partial contract while retaining final text.

    ``stable_prefix_words`` must equal the committed count before this partial.
    A mismatch is evidence of a dropped partial under backpressure; a later
    final may repair display text but must not erase that measurement failure.
    """

    def __init__(self) -> None:
        self.words: dict[str, list[str]] = {}
        self.gaps: dict[str, int] = defaultdict(int)
        self.finals: dict[str, str] = {}

    def partial(self, event: dict[str, Any]) -> None:
        speaker = str(event["speaker"])
        words = self.words.setdefault(speaker, [])
        if len(words) != int(event["stable_prefix_words"]):
            self.gaps[speaker] += 1
        words.extend(str(word) for word in event["appended"])

    def final(self, event: dict[str, Any]) -> None:
        speaker = str(event["speaker"])
        self.finals[speaker] = str(event["text"])
        self.words[speaker] = self.finals[speaker].split()


async def one_session(
    index: int,
    url: str,
    pcm: bytes,
    headers: dict[str, str],
    subprotocols: list[str],
    start_gate: asyncio.Event,
    readiness: asyncio.Queue[None],
    connect_delay_seconds: float = 0.0,
    record_partials: bool = False,
    speakers: int = 2,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "session_index": index,
        "samples": [],
        "gaps": {},
        "error_events": 0,
        "completed": False,
        "close_code": None,
        "failure": None,
        "refusal_code": None,
        "refusal_message": None,
        "refusal_retryable": None,
        "sender_drift_s": None,
    }
    # [speaker, words appended, audio_end_s] per partial, so a long soak can be
    # checked for a speaker swap against the clip's reference turns (#53).
    # "partial_words" keeps the appended words themselves, so each word's
    # publication time can be scored against the clip and split words found (#276).
    if record_partials:
        result["partials"] = []
        result["partial_words"] = []
    view = TranscriptAccumulator()
    websocket = None
    stream_start: float | None = None
    try:
        if connect_delay_seconds > 0:
            # Stagger admission only; start_gate still releases all audio clocks together.
            await asyncio.sleep(connect_delay_seconds)
        async with connect(
            url,
            subprotocols=subprotocols,
            additional_headers=headers or None,
            max_size=2**20,
            ping_interval=None,
            proxy=None,
        ) as websocket:
            await websocket.send(
                json.dumps(
                    {"type": "session.create", "mode": "mt_asr", "expected_num_speakers": speakers}
                )
            )
            accepted = json.loads(await websocket.recv())
            if accepted.get("type") != "session.accepted":
                (result["refusal_code"], result["refusal_message"], result["refusal_retryable"]) = (
                    refusal_details(accepted)
                )
                result["failure"] = (
                    f"session was not accepted: {result['refusal_message']}"
                    if result["refusal_message"] is not None
                    else "session was not accepted"
                )
                readiness.put_nowait(None)
                try:
                    await websocket.recv()
                except ConnectionClosed as exc:
                    result["close_code"] = exc.code
                await capture_close_code(websocket, result)
                return result
            # Not a secret (a session id is a public identifier); it ties this
            # session to the worker log that created it, so a stall in one
            # session can be traced to one worker (#261).
            result["session_id"] = accepted.get("session_id")
            readiness.put_nowait(None)
            await start_gate.wait()
            await websocket.send(json.dumps({"type": "stream.start"}))

            async def receive() -> None:
                nonlocal stream_start
                try:
                    while True:
                        event = json.loads(await websocket.recv())
                        kind = event.get("type")
                        if kind == "transcript.partial":
                            view.partial(event)
                            if record_partials:
                                result["partials"].append(
                                    [
                                        str(event["speaker"]),
                                        len(event["appended"]),
                                        float(event["audio_end_s"]),
                                    ]
                                )
                                result["partial_words"].append(
                                    [
                                        str(event["speaker"]),
                                        float(event["audio_end_s"]),
                                        list(event["appended"]),
                                    ]
                                )
                            # The sender assigns this immediately before its first
                            # binary send, which is the protocol-defined anchor.
                            if stream_start is not None:
                                received = time.perf_counter()
                                audio_end = float(event["audio_end_s"])
                                result["samples"].append(
                                    {
                                        "audio_end_s": audio_end,
                                        "recv_wall_offset": received - stream_start,
                                        "latency_s": received - (stream_start + audio_end),
                                        "session_index": index,
                                    }
                                )
                        elif kind == "transcript.final":
                            view.final(event)
                        elif kind == "error":
                            result["error_events"] += 1
                        elif kind == "session.completed":
                            result["completed"] = True
                            return
                except ConnectionClosed:
                    return

            receiver = asyncio.create_task(receive())
            # Creating the receiver before audio begins prevents client-side
            # buffering from masquerading as server latency.
            stream_start = time.perf_counter()
            sent_samples = 0
            for offset in range(0, len(pcm), CHUNK_BYTES):
                chunk = pcm[offset : offset + CHUNK_BYTES]
                sent_samples += len(chunk) // 2
                # Pace against an ABSOLUTE schedule, and send at the END of the
                # window the chunk covers. Two separate corrections:
                #
                # 1. Audio covering [t - 0.32, t) does not exist until t on a
                #    real microphone. Sending it at t - 0.32 runs 320 ms ahead
                #    of realtime and biases every latency by -0.32 s.
                # 2. Per-chunk `sleep(0.32)` ACCUMULATES overshoot. At ~1.3 ms
                #    per iteration the client falls ~0.004 s behind its own
                #    audio clock per second of audio, which is reported as
                #    rising content latency and is indistinguishable from a
                #    worker below realtime. Sleeping until an absolute deadline
                #    derived from stream_start removes that drift entirely.
                target = stream_start + sent_samples / SAMPLE_RATE
                delay = target - time.perf_counter()
                if delay > 0:
                    await asyncio.sleep(delay)
                await websocket.send(chunk)
            # How far the SENDER itself ended up from its own schedule. Near
            # zero means the rising-lag verdict below describes the server, not
            # this client. Report it rather than assuming it.
            result["sender_drift_s"] = time.perf_counter() - (
                stream_start + sent_samples / SAMPLE_RATE
            )
            await websocket.send(json.dumps({"type": "stream.end"}))
            try:
                await asyncio.wait_for(receiver, timeout=180)
            except TimeoutError:
                result["failure"] = "timed out waiting for session.completed"
            if not receiver.done():
                receiver.cancel()
            await capture_close_code(websocket, result)
    except InvalidStatus as exc:
        status = exc.response.status_code
        result["failure"] = (
            f"authorization failure (HTTP {status}; credential "
            f"{'supplied' if headers or len(subprotocols) > 1 else 'not supplied'})"
            if status in (401, 403)
            else f"handshake rejected (HTTP {status})"
        )
    except ConnectionClosed as exc:
        result["close_code"] = exc.code
        result["failure"] = "websocket closed before completion"
    except Exception as exc:  # Deliberately don't serialize exception text: it can contain a URL.
        result["failure"] = f"connection/protocol failure ({type(exc).__name__})"
    # Let the coordinator release accepted peers even when this handshake failed.
    readiness.put_nowait(None)
    result["gaps"] = dict(view.gaps)
    if websocket is not None and result["close_code"] is None:
        result["close_code"] = websocket.close_code
    return result


def bucket_samples(samples: list[dict[str, Any]], seconds: float) -> list[dict[str, Any]]:
    groups: dict[float, list[float]] = defaultdict(list)
    for sample in samples:
        groups[math.floor(float(sample["audio_end_s"]) / seconds) * seconds].append(
            sample["latency_s"]
        )
    return [
        {
            "start_s": start,
            "sample_count": len(values),
            "p50_s": percentile(values, 50),
            "p90_s": percentile(values, 90),
            "max_s": max(values),
        }
        for start, values in sorted(groups.items())
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav")
    parser.add_argument("--url", default="wss://api.speechrelay.online/v1/stream")
    parser.add_argument("--sessions", type=int, default=2)
    parser.add_argument("--min-seconds", type=float, default=120)
    parser.add_argument("--bucket-seconds", type=float, default=15)
    parser.add_argument("--max-slope", type=float, default=0.02)
    parser.add_argument("--connect-stagger-seconds", type=float, default=0.0)
    parser.add_argument("--auth-header", default=os.environ.get("DICON_AUTHORIZATION"))
    parser.add_argument("--bearer-subprotocol", default=os.environ.get("DICON_BEARER"))
    parser.add_argument("--json", dest="json_path")
    parser.add_argument("--record-partials", action="store_true")
    parser.add_argument("--speakers", type=int, default=2, help="expected_num_speakers to request")
    args = parser.parse_args()
    if args.sessions < 1 or args.min_seconds <= 0 or args.bucket_seconds <= 0:
        parser.error("--sessions, --min-seconds, and --bucket-seconds must be positive")
    if args.connect_stagger_seconds < 0:
        parser.error("--connect-stagger-seconds must be non-negative")
    try:
        pcm, wav_duration, looped, loop_count = load_pcm(args.wav, args.min_seconds)
    except ValueError as exc:
        parser.error(str(exc))
    url = endpoint_url(args.url)
    headers = {"Authorization": args.auth_header} if args.auth_header else {}
    subprotocols = ["dicon.v1"] + (
        [f"bearer.{args.bearer_subprotocol}"] if args.bearer_subprotocol else []
    )
    started = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    async def run() -> list[dict[str, Any]]:
        gate = asyncio.Event()
        readiness: asyncio.Queue[None] = asyncio.Queue()
        tasks = [
            asyncio.create_task(
                one_session(
                    i,
                    url,
                    pcm,
                    headers,
                    subprotocols,
                    gate,
                    readiness,
                    connect_delay(i, args.connect_stagger_seconds),
                    args.record_partials,
                    args.speakers,
                )
            )
            for i in range(args.sessions)
        ]
        # All sessions perform admission independently; only then are their
        # stream clocks released together, making them genuine concurrent load.
        for _ in tasks:
            await readiness.get()
        gate.set()
        return await asyncio.gather(*tasks)

    results = asyncio.run(run())
    samples = [sample for result in results for sample in result["samples"]]
    buckets = bucket_samples(samples, args.bucket_seconds)
    steady = [bucket for bucket in buckets if bucket["start_s"] >= 30]
    slope: float | None = None
    if len(steady) >= 2:
        slope = float(
            np.polyfit([b["start_s"] for b in steady], [b["p50_s"] for b in steady], 1)[0]
        )
    flatness = "FLAT" if slope is not None and slope < args.max_slope else "RISING"
    aggregate_values = [sample["latency_s"] for sample in samples]
    report = {
        "started_at_utc": started,
        "endpoint_url": url,
        "sessions": args.sessions,
        "min_seconds": args.min_seconds,
        "bucket_seconds": args.bucket_seconds,
        "max_slope": args.max_slope,
        "connect_stagger_seconds": args.connect_stagger_seconds,
        "wav_path": str(Path(args.wav)),
        "wav_duration_s": wav_duration,
        "audio_looped": looped,
        "audio_loop_count": loop_count,
        "session_results": results,
        "raw_samples": samples,
        "buckets": buckets,
        "flatness": {
            "warmup_excluded_before_s": 30,
            "slope_s_per_audio_s": slope,
            "verdict": flatness,
        },
        "aggregate": {
            "sample_count": len(samples),
            "p50_s": percentile(aggregate_values, 50),
            "p90_s": percentile(aggregate_values, 90),
            "p99_s": percentile(aggregate_values, 99),
            "max_s": max(aggregate_values) if aggregate_values else None,
        },
    }
    for result in results:
        values = [s["latency_s"] for s in result["samples"]]
        print(
            f"session {result['session_index']} ({result.get('session_id')}): "
            f"close={result['close_code']} samples={len(values)} "
            f"p50={percentile(values, 50)} p90={percentile(values, 90)} "
            f"p99={percentile(values, 99)} "
            f"max={max(values) if values else None} gaps={result['gaps']} "
            f"errors={result['error_events']} "
            f"completed={result['completed']} sender_drift_s={result['sender_drift_s']}"
            + (
                f" refusal={result['refusal_message']}"
                if result["refusal_message"] is not None
                else ""
            )
        )
    refusals = defaultdict(int)
    for result in results:
        if result["failure"] is not None and result["failure"].startswith(
            "session was not accepted"
        ):
            refusals[result["refusal_message"]] += 1
    for message, count in refusals.items():
        print(f'refusals: {count} x "{message if message is not None else "<no message>"}"')
    print(f"audio: wav_duration={wav_duration:.3f}s looped={looped} loop_count={loop_count}")
    print("buckets (combined sessions; by audio_end_s): start_s samples p50_s p90_s max_s")
    for bucket in buckets:
        print(
            f"{bucket['start_s']:.3f} {bucket['sample_count']} {bucket['p50_s']:.6f} "
            f"{bucket['p90_s']:.6f} {bucket['max_s']:.6f}"
        )
    print(
        "flatness: excludes buckets before 30s as warm-up; threshold is a harness "
        "heuristic, not a measured system invariant."
    )
    print(f"flatness verdict: {flatness}; slope_s_per_audio_s={slope}; max_slope={args.max_slope}")
    if args.json_path:
        Path(args.json_path).write_text(json.dumps(report, indent=2) + "\n")
    failures = []
    if any(r["close_code"] != 1000 for r in results):
        failures.append("non-1000 close code")
    if any(r["gaps"] for r in results):
        failures.append("dropped-partial gap")
    if any(r["error_events"] for r in results):
        failures.append("error event")
    if any(not r["completed"] for r in results):
        failures.append("missing session.completed")
    if flatness != "FLAT":
        failures.append("rising or insufficient flatness trend")
    if failures:
        print("FAIL: " + "; ".join(failures))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
