"""Bounded, asynchronous local capture of opted-in session content.

The scheduler is the sole model-owning thread, so filesystem writes must stay
off it: a hung mount is worse than a dropped recording because it stalls every
inference session. Calls here only format a bounded queue; a daemon writer owns
the spool. An orderly shutdown drains the queue, while an overloaded or failed
writer degrades to counted dropped content.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from dicon_serve.service.metrics import Metrics
from dicon_serve.service.session import Session

_QUEUE_SIZE = 4096
_SHUTDOWN = object()


class ContentRecorder:
    """Write complete opted-in sessions to the local uploader spool contract."""

    def __init__(
        self, spool_path: str | None, metrics: Metrics, *, queue_size: int = _QUEUE_SIZE
    ) -> None:
        self._spool_path = spool_path
        self._metrics = metrics
        self._logger = logging.getLogger("dicon_serve.content")
        self._queue: queue.Queue | None = None
        self._thread: threading.Thread | None = None
        self._opened: dict[str, dict] = {}
        if spool_path is not None:
            self._queue = queue.Queue(maxsize=queue_size)
            self._thread = threading.Thread(
                target=self._drain, name="content-recorder", daemon=True
            )
            self._thread.start()

    def open(self, session: Session, *, sample_rate: int) -> None:
        self._enqueue(("open", self._snapshot(session, sample_rate)))

    def audio(self, session: Session, pcm: bytes | np.ndarray) -> None:
        if self._queue is None:
            return
        # Scheduler audio is float32 in [-1, 1); this is the exact inverse of
        # `_pcm_to_float`, preserving every int16 value including endpoints.
        if isinstance(pcm, np.ndarray):
            pcm = np.rint(pcm * 32768.0).clip(-32768, 32767).astype("<i2").tobytes()
        self._enqueue(("audio", session.session_id, pcm))

    def transcript(self, session: Session, event: dict) -> None:
        line = (json.dumps(event, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
        self._enqueue(("transcript", session.session_id, line))

    def close(self, session: Session, *, sample_rate: int, reason: str | None) -> None:
        snapshot = self._snapshot(session, sample_rate)
        snapshot["reason"] = reason or "completed"
        self._enqueue(("close", snapshot))

    def shutdown(self, timeout: float = 5.0) -> None:
        """Drain queued writes, bounded so a stalled filesystem cannot hang stop."""
        if self._queue is None or self._thread is None:
            return
        try:
            self._queue.put(_SHUTDOWN, timeout=timeout)
        except queue.Full:
            self._logger.error("content.shutdown_queue_full")
        self._thread.join(timeout)
        if self._thread.is_alive():
            self._logger.error("content.writer_did_not_stop")

    def _enqueue(self, record: tuple[Any, ...]) -> None:
        if self._queue is None:
            return
        try:
            self._queue.put_nowait(record)
        except queue.Full:
            self._logger.error("content.queue_full")
            self._metrics.inc("content_records_dropped")

    @staticmethod
    def _snapshot(session: Session, sample_rate: int) -> dict:
        return {
            "session_id": session.session_id,
            "request_id": session.request_id,
            "project_id": session.project_id,
            "key_id": session.key_id,
            "principal_kind": session.principal_kind,
            "surface": session.storage_surface,
            "mode": session.mode.value,
            "sample_rate": sample_rate,
            "retention_seconds": session.content_retention_seconds,
            "started_utc": _utc_now(),
            "processed_audio_samples": session.processed_audio_samples,
        }

    def _drain(self) -> None:
        while True:
            record = self._queue.get()  # type: ignore[union-attr]
            if record is _SHUTDOWN:
                return
            try:
                self._write(record)
            except Exception:
                self._logger.error("content.write_failed")
                self._metrics.inc("content_records_dropped")

    def _write(self, record: tuple[Any, ...]) -> None:
        kind = record[0]
        if kind == "open":
            snapshot = record[1]
            path = self._session_path(snapshot["session_id"])
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._opened[snapshot["session_id"]] = snapshot
            self._metrics.inc("content_sessions_opened")
        elif kind == "audio":
            data = record[2]
            with open(self._session_path(record[1]) / "audio.pcm", "ab") as handle:
                handle.write(data)
            self._metrics.inc("content_audio_bytes_written", len(data))
        elif kind == "transcript":
            with open(self._session_path(record[1]) / "transcript.jsonl", "ab") as handle:
                handle.write(record[2])
            self._metrics.inc("content_transcript_lines_written")
        elif kind == "close":
            snapshot = self._opened.pop(record[1]["session_id"], record[1])
            snapshot["processed_audio_samples"] = record[1]["processed_audio_samples"]
            snapshot["reason"] = record[1]["reason"]
            self._write_manifest(snapshot)

    def _session_path(self, session_id: str) -> Path:
        return Path(self._spool_path) / session_id  # type: ignore[arg-type]

    def _write_manifest(self, snapshot: dict) -> None:
        path = self._session_path(snapshot["session_id"])
        audio = path / "audio.pcm"
        transcript = path / "transcript.jsonl"
        audio_bytes = audio.stat().st_size if audio.exists() else 0
        transcript_lines = 0
        if transcript.exists():
            with open(transcript, "rb") as handle:
                transcript_lines = sum(1 for _ in handle)
        manifest = {
            "schema": 2,
            "session_id": snapshot["session_id"],
            "request_id": snapshot["request_id"],
            "project_id": snapshot["project_id"],
            "key_id": snapshot["key_id"],
            "principal_kind": snapshot["principal_kind"],
            "surface": snapshot["surface"],
            "mode": snapshot["mode"],
            "sample_rate": snapshot["sample_rate"],
            "retention_seconds": snapshot["retention_seconds"],
            "audio_bytes": audio_bytes,
            "transcript_lines": transcript_lines,
            "audio_seconds": snapshot["processed_audio_samples"] / snapshot["sample_rate"],
            "started_utc": snapshot["started_utc"],
            "ended_utc": _utc_now(),
            "reason": snapshot["reason"],
        }
        temporary = path / ".manifest.json.tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, separators=(",", ":"), sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.rename(temporary, path / "manifest.json")
        self._metrics.inc("content_manifests_written")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
