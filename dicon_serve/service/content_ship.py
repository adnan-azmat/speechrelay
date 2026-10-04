"""Ship completed local session recordings without involving the worker process."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import shutil
import socket
import stat
import struct
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dicon_serve.service.usage_ship import BlobUploader

_IMDS_URL = (
    "http://169.254.169.254/metadata/identity/oauth2/token?"
    "api-version=2018-02-01&resource=https://storage.azure.com/"
)
_LOGGER = logging.getLogger("dicon_serve.content_ship")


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
        content_type = {
            "audio.wav": "audio/wav",
            "transcript.jsonl": "application/x-ndjson",
            "manifest.json": "application/json",
        }.get(name.rsplit("/", 1)[-1], "application/octet-stream")
        upload_request = urllib.request.Request(
            f"https://{self._account}.blob.core.windows.net/{blob}",
            data=data,
            method="PUT",
            headers={
                "Authorization": f"Bearer {token}",
                "x-ms-blob-type": "BlockBlob",
                "x-ms-version": "2021-08-06",
                "Content-Type": content_type,
            },
        )
        with urllib.request.urlopen(upload_request, timeout=60) as response:
            if not 200 <= response.status < 300:
                raise OSError(f"Blob upload returned HTTP {response.status}")


TIERS = {604800: "7d", 2592000: "30d", 7776000: "90d"}
# (spool file, blob leaf) in upload order. The manifest goes last, so its presence
# means the session is complete.
UPLOADS = (
    ("audio.pcm", "audio.wav"),
    ("transcript.jsonl", "transcript.jsonl"),
    ("manifest.json", "manifest.json"),
)


@dataclass(frozen=True)
class ContentShipResult:
    shipped: int = 0
    skipped_incomplete: int = 0
    failed: int = 0
    bytes_uploaded: int = 0
    deleted: int = 0
    expired: int = 0


def _tighten_content_mode(path: Path) -> None:
    if stat.S_IMODE(path.stat().st_mode) != 0o600:
        os.chmod(path, 0o600)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def complete_sessions(spool_path: str) -> list[Path]:
    """Return complete session directories oldest-first by their directory names."""
    spool = Path(spool_path)
    if not spool.exists():
        return []
    return sorted(
        (path for path in spool.iterdir() if path.is_dir() and (path / "manifest.json").is_file()),
        key=lambda path: path.name,
    )


def _as_utc(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("ended_utc must include a timezone")
    return parsed.astimezone(timezone.utc)


def expired(manifest: dict, now: datetime) -> bool:
    """Return whether the retention promise recorded in this manifest has elapsed."""
    return now.astimezone(timezone.utc) >= _as_utc(manifest["ended_utc"]) + timedelta(
        seconds=int(manifest["retention_seconds"])
    )


def _delete_if_expired(session: Path, manifest: dict, now: datetime) -> bool:
    """Delete a completed recording whose retention ended before it could ship (#282).

    Uploading it then would publish content that should already be gone, and Azure's
    lifecycle rules cannot reach a recording still on this disk.
    """
    if not expired(manifest, now):
        return False
    shutil.rmtree(session)
    return True


@contextmanager
def _ship_lock(spool: Path, *, wait: bool) -> Iterator[bool]:
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_fd = os.open(spool / ".shiplock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def expire_spool(spool_path: str, now: datetime) -> int:
    """Delete expired completed recordings without shipping; needs no network.

    Holds the ship lock so a recording is never removed while it is being uploaded.
    A ship that holds the lock expires recordings itself, so skipping then is safe.
    """
    spool = Path(spool_path)
    if not spool.exists():
        return 0
    deleted = 0
    with _ship_lock(spool, wait=False) as acquired:
        if not acquired:
            return 0
        for session in complete_sessions(spool_path):
            try:
                manifest = json.loads((session / "manifest.json").read_bytes())
                deleted += _delete_if_expired(session, manifest, now)
            except Exception as exc:
                _LOGGER.error(
                    "content.expire_failed name=%s error=%s", session.name, type(exc).__name__
                )
    return deleted


# The reaper deletes by these names, so this function is the one definition of the layout.
def session_blob_prefix(prefix: str, manifest: dict[str, object]) -> str:
    tier = TIERS.get(manifest.get("retention_seconds"))
    # Azure lifecycle rules filter on this tier prefix and are the only server-side expiry
    # enforcement, so an unknown tier would never expire; leave the session in the spool.
    if tier is None:
        raise ValueError("unknown content retention tier")
    project_id = manifest.get("project_id")
    key_id = manifest.get("key_id")
    # Playground key_ids map to accounts through playground_grants while API sessions use their
    # project; this makes deleting one owner's content a prefix operation rather than a scan.
    # A playground key also carries its organization's Playground project for usage, so the
    # surface decides, not project_id: otherwise every organization member would list it (#103).
    if manifest.get("surface") == "playground":
        if not isinstance(key_id, str) or not key_id:
            raise ValueError("playground content has no key owner")
        owner_value = key_id
    else:
        owner_value = project_id if project_id is not None else key_id
    owner = str(owner_value if owner_value is not None else "_anonymous")
    session_id = str(manifest["session_id"])
    segments = (*prefix.strip("/").split("/"), tier, owner, session_id)
    return "/".join(urllib.parse.quote(segment, safe="") for segment in segments)


def _read_content(path: Path) -> bytes:
    if not path.exists():
        return b""
    _tighten_content_mode(path)
    return path.read_bytes()


def _wav_bytes(pcm: bytes, sample_rate: int) -> bytes:
    return (
        struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            36 + len(pcm),
            b"WAVE",
            b"fmt ",
            16,
            1,
            1,
            sample_rate,
            sample_rate * 2,
            2,
            16,
            b"data",
            len(pcm),
        )
        + pcm
    )


def ship_once(
    spool_path: str,
    uploader: BlobUploader,
    *,
    prefix: str,
    now: datetime,
    hostname: str,
    pid: int,
    wait: bool = False,
) -> ContentShipResult:
    """Upload completed session directories oldest-first, deleting only full successes.

    A timer run skips while another ship holds the lock. The shutdown ship waits instead
    (``wait=True``): it is the last chance before a scale-in deletes the disk (#275).
    """
    del hostname, pid  # Kept parallel to usage_ship's deterministic public boundary.
    spool = Path(spool_path)
    with _ship_lock(spool, wait=wait) as acquired:
        if not acquired:
            _LOGGER.info("content.ship_locked")
            return ContentShipResult()

        complete = complete_sessions(spool_path)
        skipped_incomplete = sum(
            1 for path in spool.iterdir() if path.is_dir() and path not in complete
        )
        shipped = failed = bytes_uploaded = deleted = expired_count = 0
        for session in complete:
            try:
                manifest_path = session / "manifest.json"
                _tighten_content_mode(manifest_path)
                manifest_data = manifest_path.read_bytes()
                manifest = json.loads(manifest_data)
                if _delete_if_expired(session, manifest, now):
                    expired_count += 1
                    continue
                base_name = session_blob_prefix(prefix, manifest)
                session_bytes = 0
                for local_name, blob_leaf in UPLOADS:
                    data = (
                        manifest_data
                        if local_name == "manifest.json"
                        else _read_content(session / local_name)
                    )
                    if local_name == "audio.pcm":
                        data = _wav_bytes(data, int(manifest["sample_rate"]))
                    uploader.put(f"{base_name}/{blob_leaf}", data)
                    session_bytes += len(data)
            except Exception as exc:
                # Type and directory name only: manifests contain key_ids, and
                # an exception string is not a safe place to risk one.
                _LOGGER.error(
                    "content.ship_upload_failed name=%s error=%s", session.name, type(exc).__name__
                )
                failed += 1
                continue
            try:
                shutil.rmtree(session)
            except Exception as exc:
                _LOGGER.error(
                    "content.ship_delete_failed name=%s error=%s", session.name, type(exc).__name__
                )
                failed += 1
                continue
            shipped += 1
            bytes_uploaded += session_bytes
            deleted += 1
        return ContentShipResult(
            shipped=shipped,
            skipped_incomplete=skipped_incomplete,
            failed=failed,
            bytes_uploaded=bytes_uploaded,
            deleted=deleted,
            expired=expired_count,
        )


def default_identity() -> tuple[datetime, str, int]:
    """Runtime values kept out of the deterministic shipping core."""
    return datetime.now(timezone.utc), socket.gethostname(), os.getpid()
