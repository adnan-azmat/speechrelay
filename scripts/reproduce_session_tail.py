#!/usr/bin/env python
"""Reproduce #233: lag over a long live session, and words lost at Finish.

Two phases, both on real two-speaker recordings cut from evaluation manifests:

* ``offline`` decodes each clip, and variants of it that end mid-word,
  mid-sentence and after silence, through the live engine twice: as sent, and
  with trailing silence appended. The padded decode is the reference. Words it
  holds in the last 10 s that the unpadded decode lacks are words lost at
  Finish. It also records how far the diarizer's frames reach at completion,
  which separates a missing ASR lookahead (hypothesis A) from missing diarizer
  frames (hypothesis B).
* ``live`` starts the real service pinned to its own cores and streams each
  clip over the WebSocket at 1x, several times. It records partial lag and
  server CPU per 10 s of audio (hypothesis C), partials the client never saw,
  and the final transcript's last words against the offline decodes.

The pass/fail thresholds below are chosen policy values, not measurements.
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import gzip
import itertools
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import benchmark_service

RATE = 16_000
TAIL_S = 10.0
PAD_S = 3.0
BUCKET_S = 10.0
LAG_LIMIT_S = 3.0
LAG_GROWTH_LIMIT_S = 0.5
POLICY_NOTE = (
    f"Lag limit {LAG_LIMIT_S} s per 10 s bucket median and growth limit "
    f"{LAG_GROWTH_LIMIT_S} s (last bucket minus second) are CHOSEN POLICY VALUES."
)


def load_clips(spec_path: str) -> list[dict]:
    """Cut each named window out of its manifest recording as 16 kHz mono."""
    clips = []
    for spec in json.loads(Path(spec_path).read_text()):
        with gzip.open(spec["manifest"], "rt") as handle:
            cut = next(json.loads(line) for line in handle if json.loads(line)["id"] == spec["cut"])
        source = cut["recording"]["sources"][0]["source"]
        with sf.SoundFile(source) as audio:
            if audio.samplerate != RATE or audio.channels != 1:
                raise ValueError(f"{source}: expected 16 kHz mono")
            audio.seek(int(spec["start_s"] * RATE))
            samples = audio.read(int(spec["seconds"] * RATE), dtype="float32")
        end = spec["start_s"] + spec["seconds"]
        speakers = {
            sup["speaker"]
            for sup in cut["supervisions"]
            if sup["start"] < end and sup["start"] + sup["duration"] > spec["start_s"]
        }
        clips.append({"name": spec["name"], "audio": samples, "speakers": sorted(speakers)})
    return clips


# ---------------------------------------------------------------- offline


def _decode(pipeline, audio: np.ndarray) -> dict:
    """Decode as a two-speaker live session would, in 0.32 s chunks.

    Mirrors `Pipeline._transcribe_live`, which fixes the speaker count at the
    pipeline maximum; the playground session under test asked for two. It also
    records how far the diarizer's frames reach when the session completes.
    """
    from dicon_serve.service.engine import AudioWork
    from dicon_serve.service.protocol import Mode
    from dicon_serve.service.real_engine import RealEngineConfig, RealStreamingEngine
    from dicon_serve.service.session import Session

    engine = RealStreamingEngine(
        RealEngineConfig(
            pipeline=pipeline.cfg,
            max_sortformer_sessions=1,
            max_asr_rows=2,
            slot_min_evidence_frames=max(1, round(pipeline.cfg.min_active_s * 12.5)),
        ),
        pipeline=pipeline,
    )
    session = Session("tail", "tail", Mode.MT, 2)
    events = []
    engine.open(session)
    # The engine forgets a session once it completes; keep its state to read
    # how far the diarizer got.
    state = engine.sessions[session.session_id]
    try:
        chunk = int(0.32 * RATE)
        for offset in range(0, len(audio), chunk):
            end = min(offset + chunk, len(audio))
            produced = engine.process(
                [AudioWork(session.session_id, audio[offset:end], final=end == len(audio))]
            )
            events.extend(produced[session.session_id])
        diar_frames = int(state.probabilities.end)
    finally:
        engine.close()
    if not any(event.kind == "completed" for event in events):
        raise RuntimeError("final flush did not complete")
    # A slot released under the speaker cap finalizes its words; if it is
    # admitted again, its next final continues the same speaker.
    words: dict[int, list[dict]] = {}
    for event in events:
        if event.kind == "final":
            words.setdefault(int(event.payload["speaker"].rsplit("_", 1)[1]), []).extend(
                {"w": w.word, "start": round(w.start, 2), "end": round(w.end, 2)}
                for w in event.payload["_words"]
            )
    speakers = [{"slot": slot, "words": items} for slot, items in sorted(words.items())]
    return {
        "speakers": speakers,
        "diar_uncovered_s": round(max(0.0, len(audio) / (RATE * 0.08) - diar_frames) * 0.08, 3),
    }


def _slot_words(result: dict) -> dict[int, list[dict]]:
    return {speaker["slot"]: speaker["words"] for speaker in result["speakers"]}


def lost_tail_words(reference: dict, candidate: dict, end_s: float) -> dict:
    """Words of `reference` ending in the last TAIL_S that `candidate` lacks.

    Slots are comparable because both decodes see identical audio until the
    end. The alignment covers each slot's whole transcript so an earlier
    difference cannot be counted as a tail loss.
    """
    lost, total = [], 0
    ours = _slot_words(candidate)
    for slot, words in _slot_words(reference).items():
        mine = [word["w"] for word in ours.get(slot, [])]
        theirs = [word["w"] for word in words]
        matcher = difflib.SequenceMatcher(a=theirs, b=mine, autojunk=False)
        matched = {
            i
            for block in matcher.get_matching_blocks()
            for i in range(block.a, block.a + block.size)
        }
        for index, word in enumerate(words):
            if word["end"] >= end_s - TAIL_S and word["start"] < end_s:
                total += 1
                if index not in matched:
                    lost.append({"slot": slot, **word})
    return {"tail_words": total, "lost": lost}


def tail_cut_points(result: dict, clip_s: float) -> dict[str, float]:
    """Choose clip ends that fall mid-word, mid-sentence and after silence.

    Chosen from the full clip's padded decode, in its last 25 s, so every
    variant still carries long-session state.
    """
    words = sorted(
        (word for speaker in result["speakers"] for word in speaker["words"]),
        key=lambda word: word["start"],
    )
    window = [w for w in words if clip_s - 25 <= w["start"] and w["end"] <= clip_s - 2]
    cuts = {}
    long_words = [w for w in window if w["end"] - w["start"] >= 0.3]
    if long_words:
        word = long_words[len(long_words) // 2]
        cuts["mid_word"] = round((word["start"] + word["end"]) / 2, 2)
    for before, after in itertools.pairwise(window):
        if 0.0 <= after["start"] - before["end"] <= 0.15:
            cuts["mid_sentence"] = round(before["end"], 2)
            break
    for before, after in itertools.pairwise(words):
        if clip_s - 25 <= before["end"] and after["start"] - before["end"] >= 1.5:
            cuts["after_silence"] = round(before["end"] + 1.0, 2)
            break
    return cuts


def run_offline(args, clips: list[dict]) -> dict:
    from dicon_serve.pipeline import Pipeline, PipelineConfig

    pipeline = Pipeline(
        PipelineConfig(
            prequant_artifact=args.artifact, sortformer_nemo=args.sortformer, threads=args.threads
        )
    )
    padding = np.zeros(int(PAD_S * RATE), dtype=np.float32)
    report = {}
    for clip in clips:
        clip_s = len(clip["audio"]) / RATE
        full_padded = _decode(pipeline, np.concatenate([clip["audio"], padding]))
        cuts = {"full": clip_s, **tail_cut_points(full_padded, clip_s)}
        variants = {}
        for label, end_s in cuts.items():
            audio = clip["audio"][: int(end_s * RATE)]
            plain = _decode(pipeline, audio)
            padded = (
                full_padded
                if label == "full"
                else _decode(pipeline, np.concatenate([audio, padding]))
            )
            variants[label] = {
                "end_s": end_s,
                "plain_diar_uncovered_s": plain["diar_uncovered_s"],
                "padded_diar_uncovered_s": padded["diar_uncovered_s"],
                **lost_tail_words(padded, plain, end_s),
                "plain": plain["speakers"],
                "padded": padded["speakers"],
            }
        report[clip["name"]] = {
            "audio_s": clip_s,
            "speakers": clip["speakers"],
            "variants": variants,
        }
    return report


# ------------------------------------------------------------------- live


async def _stream(base: str, pcm: bytes, pid: int, name: str) -> dict:
    events, receipts, cpu = [], [], []
    ws_base = base.replace("http://", "ws://")
    async with benchmark_service.connect(
        ws_base + "/v1/stream", subprotocols=["dicon.v1"], max_size=2**20, ping_interval=None
    ) as websocket:
        await websocket.send(
            json.dumps(
                {
                    "type": "session.create",
                    "mode": "mt_asr",
                    "expected_num_speakers": 2,
                    "client_request_id": name,
                }
            )
        )
        accepted = json.loads(await websocket.recv())
        if accepted.get("type") != "session.accepted":
            raise RuntimeError(f"session refused: {accepted}")
        await websocket.send(json.dumps({"type": "stream.start"}))
        start = time.perf_counter()

        async def receive() -> None:
            while True:
                event = json.loads(await websocket.recv())
                events.append(event)
                receipts.append(time.perf_counter() - start)
                if event["type"] == "session.completed":
                    return

        receiver = asyncio.create_task(receive())
        chunk = int(0.32 * RATE) * 2
        for offset in range(0, len(pcm), chunk):
            await websocket.send(pcm[offset : offset + chunk])
            sent_s = (offset + chunk) / 2 / RATE
            if not cpu or sent_s - cpu[-1][0] >= BUCKET_S:
                cpu.append((sent_s, benchmark_service._process_usage(pid)[0]))
            await asyncio.sleep(max(0.0, start + sent_s - time.perf_counter()))
        await websocket.send(json.dumps({"type": "stream.end"}))
        end_sent = time.perf_counter() - start
        await asyncio.wait_for(receiver, timeout=180)
    cpu.append((len(pcm) / 2 / RATE, benchmark_service._process_usage(pid)[0]))
    return {"events": events, "receipts": receipts, "cpu": cpu, "end_sent_s": end_sent}


def summarize_live(raw: dict, audio_s: float) -> dict:
    """Per-bucket lag and CPU, client-visible partial gaps, and final text."""
    buckets: dict[int, list[float]] = {}
    held: dict[str, int] = {}
    gaps = 0
    finals = {}
    for event, received in zip(raw["events"], raw["receipts"], strict=True):
        if event["type"] == "transcript.partial":
            end = float(event["audio_end_s"])
            buckets.setdefault(int(end // BUCKET_S), []).append(received - end)
            speaker = event["speaker"]
            if held.get(speaker, 0) != event["stable_prefix_words"]:
                gaps += 1
            held[speaker] = event["stable_prefix_words"] + len(event["appended"])
        elif event["type"] == "transcript.final":
            finals.setdefault(event["speaker"], []).extend(event["text"].split())
    lag = [
        {
            "bucket_s": index * BUCKET_S,
            "n": len(values),
            "median_s": round(float(np.median(values)), 3),
            "max_s": round(max(values), 3),
        }
        for index, values in sorted(buckets.items())
    ]
    cpu = raw["cpu"]
    rtf = [
        {
            "audio_from_s": a0,
            "audio_to_s": a1,
            "cpu_s_per_audio_s": round((c1 - c0) / max(a1 - a0, 1e-9), 3),
        }
        for (a0, c0), (a1, c1) in itertools.pairwise(cpu)
        if a1 > a0
    ]
    completed = raw["events"][-1]
    return {
        "audio_s": audio_s,
        "lag_per_bucket": lag,
        "cpu_per_bucket": rtf,
        "partial_gaps_seen": gaps,
        "finalization_s": round(raw["receipts"][-1] - raw["end_sent_s"], 3),
        "completed_reason": completed.get("reason"),
        "finals": finals,
    }


def compare_finals(live_finals: dict[str, list[str]], offline: dict, end_s: float) -> dict:
    """Word-align the live final text per speaker against an offline decode."""
    by_speaker = {f"speaker_{speaker['slot']}": speaker for speaker in offline}
    lost, extra, total = 0, 0, 0
    for name, speaker in by_speaker.items():
        words = speaker["words"]
        mine = live_finals.get(name, [])
        matcher = difflib.SequenceMatcher(a=[w["w"] for w in words], b=mine, autojunk=False)
        matched = {
            i
            for block in matcher.get_matching_blocks()
            for i in range(block.a, block.a + block.size)
        }
        tail = [i for i, w in enumerate(words) if w["end"] >= end_s - TAIL_S]
        total += len(tail)
        lost += sum(i not in matched for i in tail)
        extra += len(mine) - sum(block.size for block in matcher.get_matching_blocks())
    return {"tail_words": total, "tail_lost": lost, "unmatched_live_words": extra}


def verdict(runs: list[dict]) -> dict:
    worst = max(bucket["median_s"] for run in runs for bucket in run["lag_per_bucket"])
    growth = max(
        run["lag_per_bucket"][-1]["median_s"] - run["lag_per_bucket"][1]["median_s"]
        for run in runs
        if len(run["lag_per_bucket"]) > 2
    )
    return {
        "worst_bucket_median_lag_s": worst,
        "worst_lag_growth_s": round(growth, 3),
        "lag_within_limit": worst <= LAG_LIMIT_S,
        "lag_flat": growth <= LAG_GROWTH_LIMIT_S,
    }


def live_environment(args, port: int) -> dict[str, str]:
    """The worker variables the live run sets over the caller's environment."""
    # The old `dicon` engine is what this harness measures (the prequant
    # artifact). Named here because HEAT4 is the service default and refuses to
    # start without its own artifact (#318).
    return {
        "DICON_ASR_ENGINE": "dicon",
        "DICON_PREQUANT_ARTIFACT": args.artifact,
        "DICON_SORTFORMER_NEMO": args.sortformer,
        "DICON_THREADS": str(args.threads),
        "DICON_PORT": str(port),
        "DICON_MAX_SPEAKERS_PER_SESSION": "2",
        "DICON_MAX_SORTFORMER_SESSIONS": "4",
        "DICON_MAX_ASR_BATCH_ROWS": "2",
    }


async def run_live(args, clips: list[dict], offline: dict | None) -> dict:
    port = args.port
    base = f"http://127.0.0.1:{port}"
    env = {**os.environ, **live_environment(args, port)}
    log = Path(args.output).with_suffix(".server.log").open("w")
    process = subprocess.Popen(
        benchmark_service.service_command(args.service_cpus),
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        await benchmark_service._wait_ready(base, process)
        report = {}
        for clip in clips:
            pcm = np.clip(clip["audio"] * 32768, -32768, 32767).astype("<i2").tobytes()
            audio_s = len(clip["audio"]) / RATE
            runs = []
            for repeat in range(args.repeats):
                raw = await _stream(base, pcm, process.pid, f"{clip['name']}-{repeat}")
                run = summarize_live(raw, audio_s)
                if offline is not None:
                    full = offline[clip["name"]]["variants"]["full"]
                    run["vs_offline_plain"] = compare_finals(run["finals"], full["plain"], audio_s)
                    run["vs_offline_padded"] = compare_finals(
                        run["finals"], full["padded"], audio_s
                    )
                runs.append(run)
            report[clip["name"]] = {"runs": runs, "verdict": verdict(runs)}
        with urllib.request.urlopen(base + "/metrics") as response:
            metrics = response.read().decode()
        report["_server_metrics"] = [
            line
            for line in metrics.splitlines()
            if "partial_events_coalesced" in line or "event_queue_overflows" in line
        ]
        return report
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=70)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
        log.close()


def _git(*argv: str) -> str:
    root = Path(__file__).resolve().parents[1]
    return subprocess.run(
        ["git", *argv], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--sortformer", required=True)
    parser.add_argument("--clips", required=True, help="JSON list of clip specs")
    parser.add_argument("--phase", choices=("offline", "live", "both"), default="both")
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--service-cpus", help="taskset list for the service process")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--port", type=int, default=18766)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    clips = load_clips(args.clips)
    result = {
        "schema_version": 1,
        "complete": False,
        "hostname": socket.gethostname(),
        "slurm_job_id": os.environ.get("SLURM_JOB_ID"),
        "git_sha": _git("rev-parse", "HEAD"),
        "git_dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
        "policy": POLICY_NOTE,
        "clips": {clip["name"]: clip["speakers"] for clip in clips},
    }
    output = Path(args.output)
    if args.phase in ("offline", "both"):
        result["offline"] = run_offline(args, clips)
        output.write_text(json.dumps(result, indent=2))
    if args.phase in ("live", "both"):
        result["live"] = asyncio.run(run_live(args, clips, result.get("offline")))
    result["complete"] = True
    output.write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
