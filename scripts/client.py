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
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect


def read_pcm(path: str, max_seconds: float | None = None) -> bytes:
    audio, rate = sf.read(path, dtype="float32")
    if rate != 16_000 or audio.ndim != 1:
        raise SystemExit(f"{path}: expected 16 kHz mono audio")
    if max_seconds is not None:
        audio = audio[: int(max_seconds * rate)]
    return np.clip(audio * 32768, -32768, 32767).astype("<i2").tobytes()


class TranscriptView:
    """Reference consumer for append-only partials.

    A partial carries only the words committed since the last one plus the
    single in-flight word, so a receiver must accumulate. `stable_prefix_words`
    is the contract: if it does not match what we hold, a partial was dropped
    under backpressure and the text is incomplete until the final arrives.
    """

    def __init__(self) -> None:
        self.words: dict[str, list[str]] = {}
        self.open: dict[str, str] = {}
        self.gaps: set[str] = set()

    def partial(self, event: dict) -> None:
        speaker = event["speaker"]
        words = self.words.setdefault(speaker, [])
        if len(words) != event["stable_prefix_words"]:
            self.gaps.add(speaker)
        words.extend(event["appended"])
        self.open[speaker] = event["open_word"]

    def final(self, event: dict) -> None:
        speaker = event["speaker"]
        self.words[speaker] = event["text"].split()
        self.open[speaker] = ""
        self.gaps.discard(speaker)  # the final is authoritative

    def render(self, speaker: str) -> str:
        text = " ".join(self.words.get(speaker, []))
        pending = self.open.get(speaker, "")
        if pending:
            text = f"{text} {pending}".strip()
        return f"[gap] {text}" if speaker in self.gaps else text


def _connect(ws_url: str, ws_headers: dict[str, str] | None):
    """Report an auth rejection as one, not as a generic connection error.

    The worker rejects an unauthorized handshake with an HTTP 401 response
    (older builds sent a bare 403), which surfaces here as ``InvalidStatus``.
    """
    try:
        return connect(ws_url, subprotocols=["dicon.v1"], additional_headers=ws_headers)
    except InvalidStatus as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise SystemExit(
                f"authorization failed: the server rejected the handshake with HTTP {status}. "
                "Set DICON_AUTHORIZATION to the value the worker's DICON_AUTH_HEADER expects."
            ) from None
        raise SystemExit(f"the server rejected the handshake with HTTP {status}") from None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("wav")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--mode", choices=("mt_asr", "ts_asr"), default="mt_asr")
    parser.add_argument("--enrollment")
    parser.add_argument(
        "--expected-num-speakers", choices=("auto", "1", "2", "3", "4"), default="auto"
    )
    parser.add_argument("--realtime", action="store_true")
    args = parser.parse_args()
    if args.mode == "ts_asr" and not args.enrollment:
        parser.error("--enrollment is required in ts_asr mode")

    expected = "auto" if args.expected_num_speakers == "auto" else int(args.expected_num_speakers)
    ws_url = args.url.replace("http://", "ws://").replace("https://", "wss://")
    ws_url += "/v1/stream"
    audio = read_pcm(args.wav)
    authorization = os.environ.get("DICON_AUTHORIZATION")
    ws_headers = {"Authorization": authorization} if authorization else None
    with _connect(ws_url, ws_headers) as websocket:
        websocket.send(
            json.dumps(
                {"type": "session.create", "mode": args.mode, "expected_num_speakers": expected}
            )
        )
        accepted = json.loads(websocket.recv())
        if accepted.get("type") != "session.accepted":
            raise SystemExit(f"session creation failed: {accepted}")
        if args.enrollment:
            websocket.send(
                json.dumps(
                    {
                        "type": "enrollment.submit",
                        "audio_b64": base64.b64encode(read_pcm(args.enrollment, 12)).decode(),
                    }
                )
            )
        websocket.send(json.dumps({"type": "stream.start"}))
        chunk_bytes = int(0.32 * 16_000) * 2
        for offset in range(0, len(audio), chunk_bytes):
            websocket.send(audio[offset : offset + chunk_bytes])
            if args.realtime:
                time.sleep(len(audio[offset : offset + chunk_bytes]) / 2 / 16_000)
        websocket.send(json.dumps({"type": "stream.end"}))
        view = TranscriptView()
        while True:
            event = json.loads(websocket.recv())
            print(json.dumps(event, ensure_ascii=False))
            if event["type"] == "transcript.partial":
                view.partial(event)
            elif event["type"] == "transcript.final":
                view.final(event)
            elif event["type"] == "session.completed":
                break
        for speaker in sorted(view.words):
            print(f"{speaker}: {view.render(speaker)}")


if __name__ == "__main__":
    main()
