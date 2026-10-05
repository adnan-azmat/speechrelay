#!/usr/bin/env python
"""Prove that retryable overload admission leaves live sessions healthy.

Arms 2 and 3 raise --max-sessions to 4 purely so the session cap cannot fire
first. That is not a capacity claim and must never be read as one — those arms
still run exactly ONE established session, and the thing being proven is that
the SPEAKER cap refuses while that one session is unaffected.

The 0.50 s p99-delta threshold and the 0.01 s/s slope are CHOSEN POLICY
VALUES, NOT MEASUREMENTS.  They are deliberately recorded in every report so
they cannot be mistaken for observed capacity data.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import benchmark_service

P99_DELTA_LIMIT_S = 0.50
SLOPE_LIMIT_S_PER_S = 0.01
POLICY_VALUES_NOTE = (
    "The 0.50 s p99-delta threshold and the 0.01 s/s slope "
    "are CHOSEN POLICY VALUES, NOT MEASUREMENTS."
)
MIN_SECONDS = 120
SPEAKER_REFUSAL = "declared speaker count exceeds this worker's measured capability"
SESSION_REFUSAL = "active-session limit reached"
ARM_DEFINITIONS = (
    {
        "name": "four_core_sessions",
        "threads": 4,
        "max_sessions": 1,
        "kind": "sessions",
        "expected_message": SESSION_REFUSAL,
    },
    {
        "name": "two_core_speakers",
        "threads": 2,
        "max_sessions": 4,
        "kind": "speakers",
        "expected_message": SPEAKER_REFUSAL,
    },
    {
        "name": "two_core_auto",
        "threads": 2,
        "max_sessions": 4,
        "kind": "auto",
        "expected_message": SPEAKER_REFUSAL,
    },
)
MAX_SESSIONS_INTERPRETATION = (
    "Arms 2 and 3 raise --max-sessions to 4 purely so the session cap cannot "
    "fire first. That is not a capacity claim and must never be read as one — "
    "those arms still run exactly ONE established session, and the thing being "
    "proven is that the SPEAKER cap refuses while that one session is unaffected."
)


def window_stats(samples: list[dict]) -> dict:
    values = np.asarray([sample["lag_s"] for sample in samples], dtype=float)
    if not len(values):
        return {"count": 0, "p50": None, "p99": None, "mean": None}
    return {
        "count": len(values),
        "p50": float(np.percentile(values, 50)),
        "p99": float(np.percentile(values, 99)),
        "mean": float(values.mean()),
    }


def split_windows(samples: list[dict], attempt_timestamp_s: float) -> tuple[list[dict], list[dict]]:
    """Put boundary samples in post: they were observed at/after the attack."""
    return (
        [sample for sample in samples if sample["timestamp_s"] < attempt_timestamp_s],
        [sample for sample in samples if sample["timestamp_s"] >= attempt_timestamp_s],
    )


def lag_slope(samples: list[dict]) -> float | None:
    if len(samples) < 2:
        return None
    times = np.asarray([sample["timestamp_s"] for sample in samples], dtype=float)
    lags = np.asarray([sample["lag_s"] for sample in samples], dtype=float)
    if np.ptp(times) == 0:
        return None
    return float(np.polyfit(times, lags, 1)[0])


def _valid_overload(attempt: dict, expected_message: str) -> bool:
    error = attempt.get("body", {}).get("error", {})
    return (
        attempt.get("status") == 503
        and error.get("code") == "overload"
        and error.get("retryable") is True
        and error.get("message") == expected_message
    )


def decide_verdict(
    attempts: list[dict], sessions: list[dict], attempt_timestamp_s: float, expected_message: str
) -> dict:
    """Apply the benchmark policy without service, audio, or network dependencies."""
    attempt_ok = [_valid_overload(attempt, expected_message) for attempt in attempts]
    session_reports = []
    normal = []
    p99_ok = []
    slope_ok = []
    for session in sessions:
        pre, post = split_windows(session.get("samples", []), attempt_timestamp_s)
        pre_stats, post_stats = window_stats(pre), window_stats(post)
        delta = (
            None
            if pre_stats["p99"] is None or post_stats["p99"] is None
            else post_stats["p99"] - pre_stats["p99"]
        )
        slope = lag_slope(post)
        session_normal = (
            session.get("completed") is True
            and session.get("close_code") != 1011
            and not session.get("error")
            and not session.get("ended_early", False)
        )
        this_p99_ok = delta is not None and delta <= P99_DELTA_LIMIT_S
        this_slope_ok = slope is not None and slope <= SLOPE_LIMIT_S_PER_S
        normal.append(session_normal)
        p99_ok.append(this_p99_ok)
        slope_ok.append(this_slope_ok)
        session_reports.append(
            {
                "index": session.get("index"),
                "pre_window": pre_stats,
                "post_window": post_stats,
                "p99_delta_s": delta,
                "post_window_slope_s_per_s": slope,
                "completed_normally": session_normal,
                "p99_delta_ok": this_p99_ok,
                "flat_lag_ok": this_slope_ok,
            }
        )
    checks = {
        "all_attempts_refused_by_expected_cap": bool(attempt_ok) and all(attempt_ok),
        "all_established_completed_normally": bool(normal) and all(normal),
        "all_p99_deltas_within_limit": bool(p99_ok) and all(p99_ok),
        "all_post_windows_flat": bool(slope_ok) and all(slope_ok),
    }
    failed = [name for name, passed in checks.items() if not passed]
    return {
        "sessions": session_reports,
        "checks": checks,
        "verdict": "PASS" if not failed else "FAIL",
        "verdict_reason": "all checks passed" if not failed else "; ".join(failed),
    }


def _attempt_wav() -> bytes:
    """A valid, tiny wav: admission must happen before it can consume work."""
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16_000)
        wav.writeframes(b"\0\0" * 160)
    return output.getvalue()


def _post_attempt(base: str, expected_speakers: str | int) -> dict:
    url = base + "/v1/transcriptions?mode=mt_asr&expected_num_speakers=" + str(expected_speakers)
    request = urllib.request.Request(
        url, data=_attempt_wav(), method="POST", headers={"Content-Type": "audio/wav"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return {"status": response.status, "body": json.load(response)}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "body": json.load(exc)}
    except Exception as exc:
        return {"status": None, "body": None, "error": f"{type(exc).__name__}: {exc}"}


def _expected_for_kind(kind: str) -> str | int:
    return {"sessions": 1, "speakers": 4, "auto": "auto"}[kind]


def arm_service_cpus(service_cpus: str | None, threads: int) -> str | None:
    """Narrow the model mask to this arm's WORTH of cores.

    Each arm declares its own worker width, and a 2-core arm handed a 4-core
    mask is not a 2-core worker: it derives the right speaker cap from
    `DICON_THREADS`, so the REFUSAL it proves is still real, but its
    "established session unaffected" measurement would run with twice the CPU
    a shipped 2-core worker has -- an easier test than the one being claimed.
    """
    if not service_cpus:
        return service_cpus
    cpus = [part for part in service_cpus.split(",") if part]
    if len(cpus) < threads:
        raise SystemExit(f"--service-cpus has {len(cpus)} cpus but this arm needs {threads}")
    return ",".join(cpus[:threads])


async def _run_established(base: str, pcm: bytes, args) -> list[dict]:
    async def one(index: int) -> dict:
        try:
            result = await benchmark_service._one_session(
                base,
                pcm,
                index,
                mode="mt_asr",
                enrollment=None,
                pacing="realtime",
                expected_speakers="1",
            )
            completed_at = time.perf_counter()
            started_at = completed_at - result.get("wall_s", 0.0)
            result["samples"] = [
                {"timestamp_s": started_at + audio_end + lag, "lag_s": lag}
                for audio_end, lag in zip(
                    result.get("partial_audio_end_s", []),
                    result.get("partial_lag_s", []),
                    strict=False,
                )
            ]
            result["completed"] = (
                result.get("accepted") and result.get("terminal_reason") == "end_of_stream"
            )
            result["ended_early"] = result.get("audio_s", 0.0) < args.seconds - 0.32
            result["close_code"] = None
            return result
        except Exception as exc:
            return {
                "index": index,
                "samples": [],
                "completed": False,
                "ended_early": True,
                "close_code": 1011 if "1011" in str(exc) else None,
                "error": f"{type(exc).__name__}: {exc}",
            }

    return await asyncio.gather(*(one(index) for index in range(args.established)))


def arm_environment(args, arm: dict) -> dict[str, str]:
    """The worker variables one arm sets over the caller's environment."""
    # The old `dicon` engine is what this harness measures (the prequant
    # artifact). Named here because HEAT4 is the service default and refuses to
    # start without its own artifact (#318).
    return {
        "DICON_ASR_ENGINE": "dicon",
        "DICON_PREQUANT_ARTIFACT": args.artifact,
        "DICON_SORTFORMER_NEMO": args.sortformer,
        "DICON_THREADS": str(arm["threads"]),
        "DICON_PORT": str(args.port),
        "OMP_NUM_THREADS": str(arm["threads"]),
        "MKL_NUM_THREADS": str(arm["threads"]),
        "OMP_PROC_BIND": "close",
        "OMP_PLACES": "cores",
        "DICON_MAX_SESSIONS": str(arm["max_sessions"]),
        "DICON_MAX_SORTFORMER_SESSIONS": str(arm["max_sessions"]),
        "DICON_MAX_ASR_ROWS": str(args.max_rows),
        "DICON_MAX_ASR_BATCH_ROWS": "2",
        "DICON_MAX_ENROLLED_ASR_ROWS": str(args.max_rows),
        "DICON_IDLE_TIMEOUT_SECONDS": "120",
        "DICON_WS_PING_SECONDS": "120",
    }


async def run_arm(args, arm: dict) -> dict:
    """Launch one service for one admission path; never mix refusal kinds."""
    pcm = benchmark_service._load_pcm(args.wav, args.seconds)
    base = f"http://127.0.0.1:{args.port}"
    environment = {**os.environ, **arm_environment(args, arm)}
    output = Path(args.output)
    log = output.with_name(f"{output.stem}.{arm['name']}.server.log").open("w")
    process = subprocess.Popen(
        benchmark_service.service_command(arm_service_cpus(args.service_cpus, arm["threads"])),
        env=environment,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        load_s = await benchmark_service._wait_ready(base, process)
        established = asyncio.create_task(_run_established(base, pcm, args))
        await asyncio.sleep(args.attempt_at_s)
        attempt_timestamp_s = time.perf_counter()
        batch = await asyncio.gather(
            *(
                asyncio.to_thread(_post_attempt, base, _expected_for_kind(arm["kind"]))
                for _ in range(args.attempts)
            )
        )
        attempts = [
            {
                "kind": arm["kind"],
                "expected_num_speakers": _expected_for_kind(arm["kind"]),
                "attempt": number,
                **response,
            }
            for number, response in enumerate(batch)
        ]
        sessions = await established
        decision = decide_verdict(attempts, sessions, attempt_timestamp_s, arm["expected_message"])
        return {
            "name": arm["name"],
            "complete": True,
            "worker_threads": arm["threads"],
            "max_sessions": arm["max_sessions"],
            "established_sessions": args.established,
            "attempt_kind": arm["kind"],
            "expected_refusal_message": arm["expected_message"],
            "attempt_timestamp_s": attempt_timestamp_s,
            "load_and_warm_s": load_s,
            "attempts": attempts,
            "thresholds": {
                "p99_delta_limit_s": P99_DELTA_LIMIT_S,
                "post_window_slope_limit_s_per_s": SLOPE_LIMIT_S_PER_S,
                "policy_values_note": POLICY_VALUES_NOTE,
            },
            **decision,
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


async def main_async(args) -> dict:
    arms = []
    for arm in ARM_DEFINITIONS:
        arms.append(await run_arm(args, arm))
    failed = [arm["name"] for arm in arms if arm["verdict"] != "PASS"]
    return {
        "schema_version": 1,
        "complete": True,
        "max_sessions_interpretation": MAX_SESSIONS_INTERPRETATION,
        "thresholds": {
            "p99_delta_limit_s": P99_DELTA_LIMIT_S,
            "post_window_slope_limit_s_per_s": SLOPE_LIMIT_S_PER_S,
            "policy_values_note": POLICY_VALUES_NOTE,
        },
        "arms": arms,
        "verdict": "PASS" if not failed else "FAIL",
        "verdict_reason": "all arms passed" if not failed else "failing arms: " + ", ".join(failed),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--sortformer", required=True)
    parser.add_argument("--wav", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--established", type=int, default=1)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--attempt-at-s", type=float, default=90)
    parser.add_argument("--max-rows", type=int, default=2)
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument(
        "--service-cpus",
        default=None,
        help="taskset CPU list for each service child; leave driver unpinned here",
    )
    return parser


def validate_args(parser: argparse.ArgumentParser, args) -> None:
    if args.seconds < MIN_SECONDS:
        parser.error("--seconds must be at least 120 for a capacity claim")
    if args.established != 1:
        parser.error("--established must be 1: every arm proves one live session is unaffected")
    if args.attempts < 1 or args.max_rows < 2:
        parser.error("--attempts must be positive and --max-rows must be at least 2")
    if args.attempt_at_s <= 0 or args.attempt_at_s >= args.seconds:
        parser.error("--attempt-at-s must be after start and before --seconds")


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    validate_args(parser, args)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        report = asyncio.run(main_async(args))
    except Exception as exc:
        report = {
            "complete": False,
            "phase": "startup",
            "error": type(exc).__name__,
            "message": str(exc),
        }
        output.write_text(json.dumps(report, indent=2) + "\n")
        raise
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(f"overload arm {report['verdict']}: {report['verdict_reason']}")
    for arm in report["arms"]:
        print(f"  {arm['name']}: {arm['verdict']} ({arm['verdict_reason']})")
    if report["verdict"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
