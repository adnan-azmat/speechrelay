#!/usr/bin/env python
"""Drive genuine concurrent sessions through the HTTP/WebSocket service."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf
from websockets.asyncio.client import connect


def _http_json(url: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url,
        data=data,
        method="GET" if data is None else "POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def _load_pcm(path: str, seconds: float) -> bytes:
    audio, rate = sf.read(path, dtype="float32")
    if rate != 16_000 or audio.ndim != 1:
        raise ValueError(f"{path}: expected 16 kHz mono audio")
    audio = audio[: int(seconds * rate)]
    return np.clip(audio * 32768, -32768, 32767).astype("<i2").tobytes()


def _expected_speakers(policy: str, index: int):
    """Resolve one session's `expected_num_speakers` from the arm's policy.

    "cycle" is the historical behaviour and stays the default so every number
    measured before this option existed remains comparable: sessions take
    1, 2, 3, 4 speakers in turn, which averages 2.5 reserved ASR rows. It is
    also why no published figure describes a genuine 4-speaker load -- issue
    #51. A fixed count makes every session in the arm reserve the same rows.
    """
    if policy == "cycle":
        return (index % 4) + 1
    if policy == "auto":
        return "auto"
    return int(policy)


async def _one_session(
    base: str,
    pcm: bytes,
    index: int,
    *,
    mode: str,
    enrollment: bytes | None,
    pacing: str,
    expected_speakers: str = "cycle",
    cancel_after_s: float | None = None,
) -> dict:
    expected = _expected_speakers(expected_speakers, index)
    requested = time.perf_counter()
    ws_base = base.replace("http://", "ws://")
    events: list[dict] = []
    receipts: list[float] = []
    start = end_sent = enrollment_started = None
    async with connect(
        ws_base + "/v1/stream", subprotocols=["dicon.v1"], max_size=2**20, ping_interval=None
    ) as websocket:
        await websocket.send(
            json.dumps(
                {
                    "type": "session.create",
                    "mode": mode,
                    "expected_num_speakers": expected,
                    "client_request_id": f"bench-{index}",
                }
            )
        )
        accepted = json.loads(await websocket.recv())
        created = time.perf_counter()
        if accepted.get("type") != "session.accepted":
            return {
                "index": index,
                "accepted": False,
                "status": 503 if accepted.get("retryable") else 400,
                "response": accepted,
                "admission_s": created - requested,
            }
        if enrollment is not None:
            enrollment_started = time.perf_counter()
            await websocket.send(
                json.dumps(
                    {
                        "type": "enrollment.submit",
                        "audio_b64": base64.b64encode(enrollment).decode(),
                    }
                )
            )
        await websocket.send(json.dumps({"type": "stream.start"}))
        start = time.perf_counter()

        async def receive() -> None:
            while True:
                event = json.loads(await websocket.recv())
                events.append(event)
                receipts.append(time.perf_counter())
                if event["type"] == "session.completed":
                    return

        receiver = asyncio.create_task(receive())
        if pacing == "realtime":
            await asyncio.sleep((index % 4) * 0.12)
        chunk_bytes = int(0.32 * 16_000) * 2
        sent_bytes = 0
        for offset in range(0, len(pcm), chunk_bytes):
            chunk = pcm[offset : offset + chunk_bytes]
            await websocket.send(chunk)
            sent_bytes += len(chunk)
            if pacing == "realtime":
                target = start + sent_bytes / 2 / 16_000
                await asyncio.sleep(max(0.0, target - time.perf_counter()))
            if cancel_after_s is not None and sent_bytes / 2 / 16_000 >= cancel_after_s:
                break
        message = (
            {"type": "session.cancel", "reason": "benchmark cancellation"}
            if cancel_after_s is not None
            else {"type": "stream.end"}
        )
        await websocket.send(json.dumps(message))
        end_sent = time.perf_counter()
        await asyncio.wait_for(receiver, timeout=180)

    partial_receipts = [
        (event, received)
        for event, received in zip(events, receipts, strict=False)
        if event["type"] == "transcript.partial"
    ]
    ready_receipts = [
        received
        for event, received in zip(events, receipts, strict=False)
        if event["type"] == "session.state" and event.get("state") == "ready"
    ]
    partial_lag = [
        received - (start + float(event["audio_end_s"])) for event, received in partial_receipts
    ]
    # Stream position of each partial, so lag can be judged as a *curve* against
    # where in the session it was measured. A p99 alone cannot distinguish a
    # worker holding realtime from one falling steadily behind (SR-008).
    partial_audio_end_s = [float(event["audio_end_s"]) for event, _ in partial_receipts]
    completed_at = receipts[-1]
    return {
        "index": index,
        "accepted": True,
        "expected_num_speakers": expected,
        "audio_s": sent_bytes / 2 / 16_000,
        "admission_s": created - requested,
        "enrollment_setup_s": (
            ready_receipts[0] - enrollment_started
            if enrollment_started is not None and ready_receipts
            else None
        ),
        "time_to_first_partial_s": (partial_receipts[0][1] - start if partial_receipts else None),
        "partial_lag_s": partial_lag,
        "partial_audio_end_s": partial_audio_end_s,
        "finalization_s": completed_at - end_sent,
        "wall_s": completed_at - start,
        "final_rows": sum(event["type"] == "transcript.final" for event in events),
        "target_not_found": any(event.get("status") == "target_not_found" for event in events),
        "terminal_reason": events[-1].get("reason"),
    }


def _summary(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50": None, "p95": None, "p99": None, "max": None}
    data = np.asarray(values)
    return {
        "n": len(values),
        "p50": float(np.percentile(data, 50)),
        "p95": float(np.percentile(data, 95)),
        "p99": float(np.percentile(data, 99)),
        "max": float(data.max()),
    }


def _per_mode(accepted: list[dict]) -> dict:
    """Split an arm's latencies by session mode.

    In a mixed arm the question is not the aggregate but whether the MT
    sessions degraded while a TS session was enrolling.
    """
    report = {}
    for name in sorted({row["mode"] for row in accepted}):
        rows = [row for row in accepted if row["mode"] == name]
        report[name] = {
            "sessions": len(rows),
            "partial_lag": _summary([value for row in rows for value in row["partial_lag_s"]]),
            "time_to_first_partial": _summary(
                [
                    row["time_to_first_partial_s"]
                    for row in rows
                    if row["time_to_first_partial_s"] is not None
                ]
            ),
            "enrollment_setup": _summary(
                [row["enrollment_setup_s"] for row in rows if row["enrollment_setup_s"] is not None]
            ),
            "finalization": _summary([row["finalization_s"] for row in rows]),
        }
    return report


async def _arm(
    base: str,
    pcm: bytes,
    count: int,
    mode: str,
    enrollment: bytes | None,
    pacing: str,
    *,
    process_pid: int,
    physical_cores: int,
    mixed_durations: bool = False,
    cancel_after_s: float | None = None,
    expected_speakers: str = "cycle",
    ts_sessions: int | None = None,
) -> dict:
    """Run `count` concurrent sessions.

    `ts_sessions` makes the arm heterogeneous: that many enrolled TS sessions
    start alongside `count - ts_sessions` MT sessions. Mixed traffic is the
    case the shipped `max_sessions_with_enrollment=1` exists to avoid, because
    enrollment setup is serialized by the sole model owner and could stall
    live MT sessions; the arm reports each mode separately so that shows up.
    """
    before = _process_usage(process_pid)
    started = time.perf_counter()
    inputs = [
        pcm[: int(len(pcm) * (0.55 + 0.15 * (index % 4)))] if mixed_durations else pcm
        for index in range(count)
    ]
    if ts_sessions is None:
        modes = [mode] * count
        # Enrollment follows the session's mode, not the presence of the CLI
        # flag: a mixed run supplies enrollment audio, and submitting it on an
        # MT session is a protocol error the service correctly rejects.
        enrollments = [enrollment if mode == "ts_asr" else None] * count
    else:
        modes = ["ts_asr"] * ts_sessions + ["mt_asr"] * (count - ts_sessions)
        enrollments = [enrollment] * ts_sessions + [None] * (count - ts_sessions)
    sessions = await asyncio.gather(
        *(
            _one_session(
                base,
                inputs[index],
                index,
                mode=modes[index],
                enrollment=enrollments[index],
                pacing=pacing,
                expected_speakers=expected_speakers,
                cancel_after_s=cancel_after_s,
            )
            for index in range(count)
        )
    )
    for row, session_mode in zip(sessions, modes, strict=False):
        row["mode"] = session_mode
    elapsed = time.perf_counter() - started
    after = _process_usage(process_pid)
    accepted = [row for row in sessions if row["accepted"]]
    partials = [value for row in accepted for value in row["partial_lag_s"]]
    aggregate_audio = sum(row["audio_s"] for row in accepted)
    return {
        "requested_sessions": count,
        "accepted_sessions": len(accepted),
        "rejected_sessions": count - len(accepted),
        "pacing": pacing,
        "wall_s": elapsed,
        "ts_sessions": ts_sessions,
        "per_mode": _per_mode(accepted) if ts_sessions is not None else None,
        "mixed_durations": mixed_durations,
        "cancel_after_s": cancel_after_s,
        "aggregate_audio_s": aggregate_audio,
        "throughput_audio_seconds_per_wall_second": (aggregate_audio / max(elapsed, 1e-9)),
        "cpu": {
            "process_cpu_seconds": after[0] - before[0],
            "average_physical_capacity_percent": (
                (after[0] - before[0]) / max(elapsed, 1e-9) / physical_cores * 100
            ),
            "rss_bytes_after": after[1],
        },
        "admission": _summary([row["admission_s"] for row in sessions]),
        "enrollment_setup": _summary(
            [row["enrollment_setup_s"] for row in accepted if row["enrollment_setup_s"] is not None]
        ),
        "time_to_first_partial": _summary(
            [
                row["time_to_first_partial_s"]
                for row in accepted
                if row["time_to_first_partial_s"] is not None
            ]
        ),
        "partial_lag": _summary(partials),
        "finalization": _summary([row["finalization_s"] for row in accepted]),
        "sessions": sessions,
    }


def _process_usage(pid: int) -> tuple[float, int]:
    stat = Path(f"/proc/{pid}/stat").read_text()
    fields = stat[stat.rfind(")") + 2 :].split()
    ticks = int(fields[11]) + int(fields[12])
    rss_kib = 0
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            rss_kib = int(line.split()[1])
            break
    return ticks / os.sysconf("SC_CLK_TCK"), rss_kib * 1024


async def _wait_ready(base: str, process: subprocess.Popen) -> float:
    started = time.perf_counter()
    while time.perf_counter() - started < 240:
        if process.poll() is not None:
            raise RuntimeError(f"service exited during startup with {process.returncode}")
        try:
            status, body = await asyncio.to_thread(_http_json, base + "/ready")
            if status == 200 and body.get("ready"):
                return time.perf_counter() - started
        except (OSError, ValueError):
            pass
        await asyncio.sleep(0.25)
    raise TimeoutError("service did not become ready")


def service_command(service_cpus: str | None, executable: str | None = None) -> list[str]:
    """Build the service launch argv, pinning the SERVICE to its own cores.

    The driver and the service are separate processes with opposite needs. The
    service must own whole model cores; the driver must merely stay responsive
    enough to answer a websocket ping. Wrapping the DRIVER in `taskset` gives
    the service the right cores only by inheritance, and drags the driver onto
    them too -- measured on Slurm job 5764 (2026-08-30, node01), where the
    eight CPUs the sbatch reserved for drivers sat at 0.0% busy while every
    driver competed with a 97%-saturated service and sessions died with
    `1011 keepalive ping timeout`. Pin the service here instead, and leave the
    caller free to place the driver somewhere else.

    `service_cpus` is a taskset list such as "28,29". None means inherit,
    which is the pre-existing behaviour and keeps every caller that does not
    pass the flag byte-identical.
    """
    argv = [executable or sys.executable, "-m", "dicon_serve.service.server"]
    if service_cpus:
        argv = ["taskset", "-c", service_cpus, *argv]
    return argv


def service_environment(args, port: int) -> dict[str, str]:
    """The worker variables one benchmark run sets over the caller's environment."""
    # The old `dicon` engine is what this harness measures (the prequant
    # artifact, several sessions per worker). Named here because HEAT4 is the
    # service default and refuses to start without its own artifact (#318).
    return {
        "DICON_ASR_ENGINE": "dicon",
        "DICON_PREQUANT_ARTIFACT": args.artifact,
        "DICON_SORTFORMER_NEMO": args.sortformer,
        "DICON_THREADS": str(args.threads),
        "DICON_PORT": str(port),
        "DICON_MAX_SESSIONS": str(args.max_sessions),
        "DICON_MAX_SORTFORMER_SESSIONS": str(args.max_sessions),
        "DICON_MAX_ASR_ROWS": str(args.max_rows),
        "DICON_MAX_ASR_BATCH_ROWS": str(args.max_batch_rows),
        "DICON_MAX_ENROLLED_ASR_ROWS": str(args.max_rows),
        # Capacity experiments deliberately exceed the conservative production
        # mixed/enrolled-session limit so overload can be observed.
        "DICON_MAX_SESSIONS_WITH_ENROLLMENT": str(args.max_sessions),
        "DICON_IDLE_TIMEOUT_SECONDS": "120",
        "DICON_WS_PING_SECONDS": "120",
    }


async def main_async(args) -> dict:
    pcm = _load_pcm(args.wav, args.seconds)
    enrollment = _load_pcm(args.enrollment, 12) if args.enrollment else None
    port = args.port
    base = f"http://127.0.0.1:{port}"
    environment = {**os.environ, **service_environment(args, port)}
    log = Path(args.output).with_suffix(".server.log").open("w")
    process = subprocess.Popen(
        service_command(getattr(args, "service_cpus", None)),
        env=environment,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        load_s = await _wait_ready(base, process)
        arms = []
        for count in args.loads:
            arms.append(
                await _arm(
                    base,
                    pcm,
                    count,
                    args.mode,
                    enrollment,
                    "realtime",
                    process_pid=process.pid,
                    physical_cores=args.threads,
                    expected_speakers=args.expected_speakers,
                )
            )
        if not args.core_arms_only:
            arms.append(
                await _arm(
                    base,
                    pcm,
                    min(4, args.max_sessions),
                    args.mode,
                    enrollment,
                    "burst",
                    process_pid=process.pid,
                    physical_cores=args.threads,
                    expected_speakers=args.expected_speakers,
                )
            )
            arms.append(
                await _arm(
                    base,
                    pcm,
                    min(8, args.max_sessions),
                    args.mode,
                    enrollment,
                    "realtime",
                    process_pid=process.pid,
                    physical_cores=args.threads,
                    expected_speakers=args.expected_speakers,
                    mixed_durations=True,
                )
            )
            arms.append(
                await _arm(
                    base,
                    pcm,
                    min(4, args.max_sessions),
                    args.mode,
                    enrollment,
                    "realtime",
                    process_pid=process.pid,
                    physical_cores=args.threads,
                    expected_speakers=args.expected_speakers,
                    cancel_after_s=2.0,
                )
            )
        for ts_count, mt_count in args.mixed:
            arms.append(
                await _arm(
                    base,
                    pcm,
                    ts_count + mt_count,
                    "mt_asr",
                    enrollment,
                    "realtime",
                    process_pid=process.pid,
                    physical_cores=args.threads,
                    expected_speakers=args.expected_speakers,
                    ts_sessions=ts_count,
                )
            )
        _, metadata = await asyncio.to_thread(_http_json, base + "/v1/metadata")
        with urllib.request.urlopen(base + "/metrics") as response:
            metrics = response.read().decode()
        return {
            "schema_version": 1,
            "complete": True,
            "mode": args.mode,
            "label": args.label,
            "audio_seconds_per_session": len(pcm) / 2 / 16_000,
            "physical_cores": args.threads,
            "load_and_warm_s": load_s,
            "expected_speakers": args.expected_speakers,
            "hostname": socket.gethostname(),
            "arms": arms,
            "metadata": metadata,
            "prometheus_text": metrics,
        }
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=70)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        log.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--sortformer", required=True)
    parser.add_argument("--wav", required=True)
    parser.add_argument("--enrollment")
    parser.add_argument("--mode", choices=("mt_asr", "ts_asr"), default="mt_asr")
    parser.add_argument("--loads", type=int, nargs="+", default=[1, 2, 4, 8, 12, 16, 20])
    parser.add_argument("--seconds", type=float, default=12)
    parser.add_argument(
        "--expected-speakers",
        default="cycle",
        choices=("cycle", "auto", "1", "2", "3", "4"),
        help=(
            "`expected_num_speakers` for every session. "
            "'cycle' (the default) is the historical "
            "behaviour -- 1, 2, 3, 4 in turn, averaging 2.5 "
            "reserved ASR rows -- and every number measured "
            "before this flag existed used it. Pass '4' for "
            "a genuine 4-speaker load (issue #51); a "
            "4-speaker session reserves 4 rows, so raise "
            "--max-rows to match."
        ),
    )
    parser.add_argument(
        "--threads", type=int, default=16, help="physical CPU cores available to the worker"
    )
    parser.add_argument(
        "--core-arms-only",
        action="store_true",
        help="skip burst, mixed-duration, and cancellation arms",
    )
    parser.add_argument("--max-sessions", type=int, default=20)
    parser.add_argument("--max-rows", type=int, default=48)
    parser.add_argument("--max-batch-rows", type=int, default=2)
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument(
        "--label",
        default="",
        help=("identifies this run in a paired comparison, e.g. a commit subject"),
    )
    parser.add_argument(
        "--mixed",
        default="",
        help=(
            "comma-separated TS+MT concurrent arms, e.g. '1+1,1+2,1+3'. Each runs "
            "that many enrolled and unenrolled sessions together and reports their "
            "latencies separately."
        ),
    )
    parser.add_argument(
        "--service-cpus",
        default=None,
        help=(
            "taskset CPU list the SERVICE is pinned to, e.g. '28,29'. Pin the "
            "service here rather than wrapping this driver in taskset: a driver "
            "sharing the model's saturated cores misses websocket keepalives and "
            "the resulting 1011 is indistinguishable from a real worker collapse."
        ),
    )
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    # The guard exists to stop an accidental run on a shared login node, not
    # because anything here needs Slurm: SLURM_JOB_ID is read nowhere else, and
    # provenance is recorded from socket.gethostname(). Cloud SKU validation is
    # now a deployment requirement (DEPLOYMENT.md §4 says to re-benchmark the
    # exact instance type), and those hosts have no scheduler, so allow an
    # explicit opt-out for a dedicated machine the operator owns.
    if not os.environ.get("SLURM_JOB_ID") and not os.environ.get("DICON_ALLOW_NON_SLURM"):
        parser.error(
            "benchmark_service.py must run under Slurm, or set "
            "DICON_ALLOW_NON_SLURM=1 on a dedicated host you own "
            "(never a shared login node)"
        )
    if args.mode == "ts_asr" and not args.enrollment:
        parser.error("TS-ASR requires --enrollment")
    if args.threads < 1:
        parser.error("--threads must be positive")
    try:
        args.mixed = [
            tuple(int(part) for part in arm.split("+")) for arm in args.mixed.split(",") if arm
        ]
    except ValueError:
        parser.error("--mixed arms must look like '1+2'")
    if any(len(arm) != 2 or min(arm) < 0 or sum(arm) < 1 for arm in args.mixed):
        parser.error("--mixed arms must look like '1+2' with at least one session")
    if args.mixed and not args.enrollment:
        parser.error("mixed arms need --enrollment for their TS sessions")
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        report = asyncio.run(main_async(args))
    except Exception as exc:
        # `phase` distinguishes "the service never came up" from "it ran and
        # then died under load". They look identical in a results directory and
        # mean opposite things: the first is a misconfiguration, the second is
        # a capacity result. A reader must not have to string-match to tell.
        phase = "startup" if "during startup" in str(exc) else "run"
        report = {
            "complete": False,
            "phase": phase,
            "error": type(exc).__name__,
            "message": str(exc),
        }
        raise
    finally:
        output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
