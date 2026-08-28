"""Durable, append-only usage records without a billing transport dependency."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from dicon_serve.service.metrics import Metrics
from dicon_serve.service.session import Session


class UsageJournal:
    """Write sensitive key-scoped usage records as fsynced JSONL, when enabled."""

    def __init__(self, path: str | None, metrics: Metrics) -> None:
        self._path = path
        self._metrics = metrics
        self._logger = logging.getLogger("dicon_serve.usage")

    def emit(self, session: Session, *, sample_rate: int, terminal: bool,
             reason: str | None = None) -> None:
        if self._path is None:
            return
        seq = session.usage_record_seq
        record = {
            "schema_version": 1,
            "record_id": f"{session.session_id}:{seq}",
            "session_id": session.session_id,
            "key_id": session.key_id,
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
            "emitted_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "terminal": terminal,
            "reason": reason if terminal else None,
        }
        try:
            encoded = (json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
            self._write(encoded)
        except Exception:
            # Accounting degradation must never fail inference or disclose IDs.
            self._logger.error("usage.journal_write_failed")
            self._metrics.inc("usage_records_dropped")
            return
        session.usage_record_seq += 1
        session.usage_last_checkpoint_samples = session.processed_audio_samples
        self._metrics.inc("usage_records_written")

    def _write(self, line: bytes) -> None:
        path = Path(self._path)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            # Existing files may predate this worker: tighten their mode too.
            os.fchmod(fd, 0o600)
            if os.write(fd, line) != len(line):
                raise OSError("short usage journal write")
            os.fsync(fd)
        finally:
            os.close(fd)
