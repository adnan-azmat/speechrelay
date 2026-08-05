#!/usr/bin/env python
"""Example v1 client for MT-ASR or one-enrollment TS-ASR."""

from __future__ import annotations

import argparse
import base64
import json
import os
import time

import numpy as np
import soundfile as sf
from websockets.sync.client import connect


def read_pcm(path: str, max_seconds: float | None = None) -> bytes:
    audio, rate = sf.read(path, dtype="float32")
    if rate != 16_000 or audio.ndim != 1:
        raise SystemExit(f"{path}: expected 16 kHz mono audio")
    if max_seconds is not None:
        audio = audio[:int(max_seconds * rate)]
    return np.clip(audio * 32768, -32768, 32767).astype("<i2").tobytes()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("wav")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--mode", choices=("mt_asr", "ts_asr"), default="mt_asr")
    parser.add_argument("--enrollment")
    parser.add_argument("--expected-num-speakers", choices=("auto", "1", "2", "3", "4"),
                        default="auto")
    parser.add_argument("--realtime", action="store_true")
    args = parser.parse_args()
    if args.mode == "ts_asr" and not args.enrollment:
        parser.error("--enrollment is required in ts_asr mode")

    expected = ("auto" if args.expected_num_speakers == "auto"
                else int(args.expected_num_speakers))
    ws_url = args.url.replace("http://", "ws://").replace("https://", "wss://")
    ws_url += "/v1/stream"
    audio = read_pcm(args.wav)
    authorization = os.environ.get("DICON_AUTHORIZATION")
    ws_headers = {"Authorization": authorization} if authorization else None
    with connect(ws_url, subprotocols=["dicon.v1"], additional_headers=ws_headers) as websocket:
        websocket.send(json.dumps({"type": "session.create", "mode": args.mode,
                                   "expected_num_speakers": expected}))
        accepted = json.loads(websocket.recv())
        if accepted.get("type") != "session.accepted":
            raise SystemExit(f"session creation failed: {accepted}")
        if args.enrollment:
            websocket.send(json.dumps({
                "type": "enrollment.submit",
                "audio_b64": base64.b64encode(read_pcm(args.enrollment, 12)).decode(),
            }))
        websocket.send(json.dumps({"type": "stream.start"}))
        chunk_bytes = int(.32 * 16_000) * 2
        for offset in range(0, len(audio), chunk_bytes):
            websocket.send(audio[offset:offset + chunk_bytes])
            if args.realtime:
                time.sleep(len(audio[offset:offset + chunk_bytes]) / 2 / 16_000)
        websocket.send(json.dumps({"type": "stream.end"}))
        while True:
            event = json.loads(websocket.recv())
            print(json.dumps(event, ensure_ascii=False))
            if event["type"] == "session.completed":
                break


if __name__ == "__main__":
    main()
