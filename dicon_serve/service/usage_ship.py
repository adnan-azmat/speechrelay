"""Rotate and ship durable usage journals without involving the worker process."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import socket
import stat
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

_IMDS_URL = (
    "http://169.254.169.254/metadata/identity/oauth2/token?"
    "api-version=2018-02-01&resource=https://storage.azure.com/"
)
_PENDING_TIMESTAMP_FORMAT = "%Y%m%dT%H%M%S.%fZ"
_LOGGER = logging.getLogger("dicon_serve.usage_ship")


class BlobUploader(Protocol):
    """The small boundary that keeps network I/O out of ship_once tests."""

    def put(self, name: str, data: bytes) -> None: ...


class AzureBlobUploader:
    """Azure Blob uploader using managed identity and only the standard library."""

    def __init__(self, account: str, container: str) -> None:
        self._account = account
        self._container = container

    def put(self, name: str, data: bytes) -> None:
        token_request = urllib.request.Request(_IMDS_URL, headers={"Metadata": "true"})
        with urllib.request.urlopen(token_request, timeout=10) as response:
            if not 200 <= response.status < 300:
                raise OSError(f"IMDS returned HTTP {response.status}")
            token = json.load(response)["access_token"]
        blob = "/".join(
            urllib.parse.quote(part, safe="") for part in (self._container, *name.split("/"))
        )
        upload_request = urllib.request.Request(
            f"https://{self._account}.blob.core.windows.net/{blob}",
            data=data,
            method="PUT",
            headers={
                "Authorization": f"Bearer {token}",
                "x-ms-blob-type": "BlockBlob",
                "x-ms-version": "2021-08-06",
                "Content-Type": "application/x-ndjson",
            },
        )
        with urllib.request.urlopen(upload_request, timeout=60) as response:
            if not 200 <= response.status < 300:
                raise OSError(f"Blob upload returned HTTP {response.status}")


@dataclass(frozen=True)
class ShipResult:
    rotated: int = 0
    uploaded: int = 0
    failed: int = 0
    bytes_uploaded: int = 0


def _pending_name(journal: Path, now: datetime, hostname: str, pid: int) -> str:
    utc = now.astimezone(timezone.utc)
    return f"{journal.name}.{utc.strftime(_PENDING_TIMESTAMP_FORMAT)}-{hostname}-{pid}.pending"


def _blob_name(prefix: str, pending: Path) -> str:
    # The timestamp belongs to the claimed file, not to this upload attempt.
    # Its fixed format keeps date selection stable across retries after midnight.
    match = re.search(r"\.(\d{8}T\d{6}\.\d{6}Z)-", pending.name)
    if match is None:
        raise ValueError("pending file name has no ship timestamp")
    timestamp = match.group(1)
    date = datetime.strptime(timestamp, _PENDING_TIMESTAMP_FORMAT).date().isoformat()
    return f"{prefix.strip('/')}/{date}/{pending.name}"


def _tighten_pending_mode(path: Path) -> None:
    if stat.S_IMODE(path.stat().st_mode) != 0o600:
        os.chmod(path, 0o600)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def pending_files(journal_path: str) -> list[Path]:
    """Return pending batches oldest-first, including batches from a dead tick."""
    journal = Path(journal_path)
    return sorted(journal.parent.glob("*.pending"), key=lambda path: path.name)


def ship_once(
    journal_path: str,
    uploader: BlobUploader,
    *,
    prefix: str,
    now: datetime,
    hostname: str,
    pid: int,
    wait: bool = False,
) -> ShipResult:
    """Claim a journal atomically, then upload every pending batch oldest-first.

    ``wait`` blocks on another ship's lock instead of skipping, for the shutdown ship.
    """
    journal = Path(journal_path)
    lock_path = journal.with_name(f"{journal.name}.shiplock")
    lock_fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _LOGGER.info("usage.ship_locked")
            return ShipResult()
        rotated = 0
        if journal.exists() and journal.stat().st_size:
            pending = journal.with_name(_pending_name(journal, now, hostname, pid))
            os.rename(journal, pending)
            _tighten_pending_mode(pending)
            rotated = 1

        uploaded = failed = bytes_uploaded = 0
        for pending in pending_files(journal_path):
            try:
                _tighten_pending_mode(pending)
                data = pending.read_bytes()
                uploader.put(_blob_name(prefix, pending), data)
            except Exception as exc:
                # Type and blob name only. The record bodies hold key_ids, and
                # an exception string is not a safe place to risk one; a bare
                # counter with no reason would make a failing timer
                # undiagnosable from journalctl.
                _LOGGER.error(
                    "usage.ship_upload_failed name=%s error=%s", pending.name, type(exc).__name__
                )
                failed += 1
                continue
            pending.unlink()
            uploaded += 1
            bytes_uploaded += len(data)
        return ShipResult(
            rotated=rotated, uploaded=uploaded, failed=failed, bytes_uploaded=bytes_uploaded
        )
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def default_identity() -> tuple[datetime, str, int]:
    """Runtime values kept out of the deterministic shipping core."""
    return datetime.now(timezone.utc), socket.gethostname(), os.getpid()
