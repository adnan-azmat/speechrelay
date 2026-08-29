"""Durable, append-only usage records without a billing transport dependency.

The write happens on a dedicated writer thread behind a bounded queue, never on
the caller's. The caller is the single model-owning scheduler thread, and a
`fsync` issued there would put a filesystem in the inference path: write
*errors* could always be caught and counted, but a write that STALLS -- a hung
network mount, a FIFO with no reader -- has no timeout and would block every
session on the worker, not just the one being metered. Accounting must never be
able to take down inference, so `emit` only formats a record and enqueues it.

The cost of that is a narrower durability guarantee: a record that is queued but
not yet fsynced is lost if the process dies. That is the same *kind* of bounded
loss the checkpoint interval already accepts, and it errs in the customer's
favour. `close()` drains the queue so an orderly shutdown loses nothing.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
from datetime import datetime, timezone
from pathlib import Path

from dicon_serve.service.metrics import Metrics
from dicon_serve.service.session import Session

# Bounded on purpose. An unbounded queue would trade a scheduler stall for
# unbounded memory growth, which fails later and less legibly.
_QUEUE_SIZE = 4096
_SHUTDOWN = object()


class UsageJournal:
    """Write sensitive key-scoped usage records as fsynced JSONL, when enabled."""

    def __init__(self, path: str | None, metrics: Metrics, *,
                 queue_size: int = _QUEUE_SIZE) -> None:
        self._path = path
        self._metrics = metrics
        self._logger = logging.getLogger("dicon_serve.usage")
        self._queue: queue.Queue | None = None
        self._thread: threading.Thread | None = None
        if path is not None:
            self._queue = queue.Queue(maxsize=queue_size)
            self._thread = threading.Thread(target=self._drain, name="usage-journal",
                                            daemon=True)
            self._thread.start()

    def emit(self, session: Session, *, sample_rate: int, terminal: bool,
             reason: str | None = None) -> None:
        if self._queue is None:
            return
        seq = session.usage_record_seq
        record = {
            # v2 is additive: project_id is nullable, every other field is
            # unchanged, and cumulative-not-delta plus max-per-session_id
            # aggregation are untouched.
            "schema_version": 2,
            "record_id": f"{session.session_id}:{seq}",
            "session_id": session.session_id,
            "key_id": session.key_id,
            "project_id": session.project_id,
            "principal_kind": session.principal_kind,
            "mode": session.mode.value,
            # This is cumulative, never a delta: replay-safe aggregation takes
            # max per session, while deltas would double-count on replay.
            #
            # It is audio PROCESSED, not audio submitted. A session that
            # submits audio and is then cancelled or times out leaves accepted
            # audio unconsumed, and billing it would charge for work never
            # done. `cumulative_submitted_audio_seconds` is carried alongside
            # so an invoice can be reconciled against the `audio_seconds` the
            # client-facing `session.completed` event reports, which is the
            # submitted figure and can legitimately be larger.
            "cumulative_audio_seconds": session.processed_audio_samples / sample_rate,
            "cumulative_submitted_audio_seconds": session.audio_samples / sample_rate,
            "seq": seq,
            "emitted_at": datetime.now(timezone.utc).isoformat(
                timespec="milliseconds").replace("+00:00", "Z"),
            "terminal": terminal,
            "reason": reason if terminal else None,
        }
        # Formatting is the caller's cost; it touches no filesystem and cannot
        # block. The session is read here, on the scheduler thread, so the
        # record is a snapshot rather than a promise about later state.
        line = (json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
        try:
            self._queue.put_nowait(line)
        except queue.Full:
            # A full queue means the writer is not keeping up. Dropping is the
            # only option that keeps inference unaffected; the gap it leaves in
            # `seq` is detectable downstream.
            self._logger.error("usage.journal_queue_full")
            self._metrics.inc("usage_records_dropped")
            return
        session.usage_record_seq += 1
        session.usage_last_checkpoint_samples = session.processed_audio_samples

    def close(self, timeout: float = 5.0) -> None:
        """Drain queued records. Bounded, so a stalled writer cannot hang shutdown."""
        if self._queue is None or self._thread is None:
            return
        try:
            self._queue.put(_SHUTDOWN, timeout=timeout)
        except queue.Full:
            self._logger.error("usage.journal_shutdown_queue_full")
        self._thread.join(timeout)
        if self._thread.is_alive():
            # Daemon thread; the process may exit with records unwritten rather
            # than refuse to stop. Never block shutdown on the filesystem.
            self._logger.error("usage.journal_writer_did_not_stop")

    def _drain(self) -> None:
        while True:
            line = self._queue.get()          # type: ignore[union-attr]
            if line is _SHUTDOWN:
                return
            try:
                self._write(line)
            except Exception:
                # Accounting degradation must never fail inference or disclose IDs.
                self._logger.error("usage.journal_write_failed")
                self._metrics.inc("usage_records_dropped")
            else:
                self._metrics.inc("usage_records_written")

    def _write(self, line: bytes) -> None:
        path = Path(self._path)           # type: ignore[arg-type]
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            # Existing files may predate this worker: tighten their mode too.
            os.fchmod(fd, 0o600)
            if os.write(fd, line) != len(line):
                raise OSError("short usage journal write")
            os.fsync(fd)
        finally:
            os.close(fd)
