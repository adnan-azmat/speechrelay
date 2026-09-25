#!/usr/bin/env python3
"""Find where one speaker's words go in a long two-speaker session (#245).

Drives the serving engine over a clip in 0.32 s chunks, as a two-speaker MT
session does, and records per minute: each reference speaker's speech, each
diarizer slot's active frames, the selector's admitted slots and evidence, and
the committed words under each label. The per-frame slot probabilities are saved
beside the report so selector policies can be replayed without the models.

    python scripts/diagnose_long_session.py --artifact A --sortformer S \
        --wav mix_2spk_3600s.wav --sidecar mix_2spk_3600s.json --output out.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
from pathlib import Path

import numpy as np
import soundfile as sf

RATE = 16_000
FRAME_HZ = 12.5
CHUNK_S = 0.32


def _git(*argv: str) -> str:
    return subprocess.run(["git", *argv], capture_output=True, text=True, check=True).stdout.strip()


def decode(args, audio: np.ndarray) -> dict:
    from dicon_serve.pipeline import Pipeline, PipelineConfig
    from dicon_serve.service.engine import AudioWork
    from dicon_serve.service.protocol import Mode
    from dicon_serve.service.real_engine import RealEngineConfig, RealStreamingEngine
    from dicon_serve.service.session import Session

    pipeline = Pipeline(
        PipelineConfig(
            prequant_artifact=args.artifact, sortformer_nemo=args.sortformer, threads=args.threads
        )
    )
    engine = RealStreamingEngine(
        RealEngineConfig(pipeline=pipeline.cfg, max_sortformer_sessions=1, max_asr_rows=2),
        pipeline=pipeline,
    )
    session = Session("long", "long", Mode.MT, 2)
    engine.open(session)
    state = engine.sessions[session.session_id]
    selector = state.selector
    probabilities: list[np.ndarray] = []
    evidence: list[dict] = []
    update = selector.update

    def recording_update(block):
        probabilities.append(np.asarray(block, dtype=np.float32))
        selected = update(block)
        evidence.append(
            {
                "frame": selector.frame_index,
                "selected": list(selected),
                "speech_frames": [slot.speech_frames for slot in selector.slots],
                "consecutive_off": [slot.consecutive_off for slot in selector.slots],
            }
        )
        return selected

    selector.update = recording_update
    events, started = [], time.monotonic()
    try:
        chunk = int(CHUNK_S * RATE)
        for offset in range(0, len(audio), chunk):
            end = min(offset + chunk, len(audio))
            produced = engine.process(
                [AudioWork(session.session_id, audio[offset:end], final=end == len(audio))]
            )
            for event in produced[session.session_id]:
                events.append((end / RATE, event))
    finally:
        engine.close()
    return {
        "probabilities": np.concatenate(probabilities),
        "evidence": evidence,
        "events": events,
        "wall_s": time.monotonic() - started,
    }


def minute_table(sidecar: dict, decoded: dict, audio_s: float) -> list[dict]:
    minutes = int(np.ceil(audio_s / 60))
    active = decoded["probabilities"] >= 0.5
    rows = []
    for minute in range(minutes):
        lo, hi = minute * 60.0, (minute + 1) * 60.0
        speech = [0.0] * len(sidecar["speakers"])
        for turn in sidecar["turns"]:
            overlap = min(hi, turn["end_s"]) - max(lo, turn["start_s"])
            if overlap > 0:
                speech[turn["speaker_index"]] += overlap
        frames = active[int(lo * FRAME_HZ) : int(hi * FRAME_HZ)].sum(axis=0)
        # The selector's state after the last block that ended inside this minute.
        state = next(
            (e for e in reversed(decoded["evidence"]) if e["frame"] <= hi * FRAME_HZ), None
        )
        rows.append(
            {
                "minute": minute,
                "ref_speech_s": [round(value, 1) for value in speech],
                "slot_active_frames": [int(value) for value in frames],
                "selected": state["selected"] if state else [],
                "speech_frames": state["speech_frames"] if state else [],
                "consecutive_off": state["consecutive_off"] if state else [],
                "words": {},
            }
        )
    # Partials carry `audio_end_s` in session time; word timestamps are
    # relative to the row, which is wrong for a row admitted late.
    for _, event in decoded["events"]:
        if event.kind != "partial" or not event.payload["appended"]:
            continue
        row = rows[min(minutes - 1, int(event.payload["audio_end_s"] // 60))]
        label = event.payload["speaker"]
        row["words"][label] = row["words"].get(label, 0) + len(event.payload["appended"])
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--sortformer", required=True)
    parser.add_argument("--wav", type=Path, required=True)
    parser.add_argument("--sidecar", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=16)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    sidecar = json.loads(args.sidecar.read_text())
    digest = hashlib.sha256(args.wav.read_bytes()).hexdigest()
    if digest != sidecar["wav_sha256"]:
        raise SystemExit(f"clip hash {digest} does not match its sidecar")
    audio, rate = sf.read(args.wav, dtype="float32")
    if rate != RATE or audio.ndim != 1:
        raise SystemExit("expected a mono 16 kHz clip")

    decoded = decode(args, audio)
    np.save(args.output.with_suffix(".probabilities.npy"), decoded["probabilities"])
    report = {
        "git_revision": _git("rev-parse", "HEAD"),
        "git_dirty": bool(_git("status", "--porcelain")),
        "wav_sha256": digest,
        "audio_s": len(audio) / RATE,
        "wall_s": round(decoded["wall_s"], 1),
        "speaker_events": [
            {"at_s": round(at, 2), **event.payload}
            for at, event in decoded["events"]
            if event.kind == "speaker"
        ],
        "minutes": minute_table(sidecar, decoded, len(audio) / RATE),
    }
    args.output.write_text(json.dumps(report, indent=1) + "\n")


if __name__ == "__main__":
    main()
