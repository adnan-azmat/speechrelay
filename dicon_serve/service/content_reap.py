"""Reap expired uploaded recordings while leaving usage data untouched."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import shutil
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from dicon_serve.service.content_ship import (
    TIERS,
    UPLOADS,
    expire_spool,
    expired,
    session_blob_prefix,
)

_IMDS_URL = (
    "http://169.254.169.254/metadata/identity/oauth2/token?"
    "api-version=2018-02-01&resource=https://storage.azure.com/"
)
_LOGGER = logging.getLogger("dicon_serve.content_reap")


class BlobLister(Protocol):
    """Network boundary for listing and reading content manifests."""

    def list(self, prefix: str, marker: str | None = None) -> tuple[list[str], str | None]: ...

    def get(self, name: str) -> bytes: ...


class BlobDeleter(Protocol):
    """Network boundary for idempotent blob deletion."""

    def delete(self, name: str) -> None: ...


class AzureBlobLister:
    """Azure Blob list/read/delete client using IMDS and only the standard library."""

    def __init__(self, account: str, container: str) -> None:
        self._account = account
        self._container = container

    def _token(self) -> str:
        request = urllib.request.Request(_IMDS_URL, headers={"Metadata": "true"})
        with urllib.request.urlopen(request, timeout=10) as response:
            if not 200 <= response.status < 300:
                raise OSError(f"IMDS returned HTTP {response.status}")
            return str(json.load(response)["access_token"])

    def _url(self, name: str = "") -> str:
        parts = (self._container, *name.split("/")) if name else (self._container,)
        return "https://{}.blob.core.windows.net/{}".format(
            self._account, "/".join(urllib.parse.quote(part, safe="") for part in parts)
        )

    def _request(self, url: str, *, method: str = "GET") -> urllib.request.Request:
        return urllib.request.Request(
            url,
            method=method,
            headers={"Authorization": f"Bearer {self._token()}", "x-ms-version": "2021-08-06"},
        )

    def list(self, prefix: str, marker: str | None = None) -> tuple[list[str], str | None]:
        query = {"restype": "container", "comp": "list", "prefix": prefix}
        if marker:
            query["marker"] = marker
        request = self._request(f"{self._url()}?{urllib.parse.urlencode(query)}")
        with urllib.request.urlopen(request, timeout=60) as response:
            if not 200 <= response.status < 300:
                raise OSError(f"Blob list returned HTTP {response.status}")
            root = ElementTree.fromstring(response.read())
        names = [element.text or "" for element in root.findall(".//Blobs/Blob/Name")]
        next_marker = root.findtext(".//NextMarker") or None
        return names, next_marker

    def get(self, name: str) -> bytes:
        with urllib.request.urlopen(self._request(self._url(name)), timeout=60) as response:
            if not 200 <= response.status < 300:
                raise OSError(f"Blob read returned HTTP {response.status}")
            return response.read()

    def delete(self, name: str) -> None:
        try:
            with urllib.request.urlopen(
                self._request(self._url(name), method="DELETE"), timeout=60
            ) as response:
                if not 200 <= response.status < 300:
                    raise OSError(f"Blob delete returned HTTP {response.status}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise


@dataclass(frozen=True)
class ReapResult:
    scanned: int = 0
    deleted_sessions: int = 0
    deleted_blobs: int = 0
    skipped_live: int = 0
    failed: int = 0


@contextmanager
def single_reaper(spool_path: str) -> Iterator[bool]:
    """Serialize timer ticks using the protected local content spool."""
    spool = Path(spool_path)
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(spool / ".reaplock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _LOGGER.info("content.reap_locked")
            yield False
            return
        yield True
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _prefixes_overlap(left: str, right: str) -> bool:
    left_parts, right_parts = (
        tuple(part for part in left.strip("/").split("/") if part),
        tuple(part for part in right.strip("/").split("/") if part),
    )
    return (
        left_parts[: len(right_parts)] == right_parts
        or right_parts[: len(left_parts)] == left_parts
    )


def _assert_usage_isolation(prefix: str) -> None:
    usage_prefix = os.environ.get("DICON_USAGE_BLOB_PREFIX", "usage/v1")
    if _prefixes_overlap(prefix, usage_prefix):
        raise ValueError("content and usage blob prefixes overlap; refusing to reap content")


def _blob_names(lister: BlobLister, prefix: str) -> list[str]:
    names: list[str] = []
    marker: str | None = None
    while True:
        page, marker = lister.list(prefix, marker)
        names.extend(page)
        if marker is None:
            return names


def _orphan_bases(
    names: list[str], root: str, project_id: str | None, session_id: str | None
) -> list[str]:
    """Selected session locations holding content leaves but no manifest.

    Deletion removes the manifest first, so a recording whose later leaves failed to
    delete is left without one, and only its location can say whose it is (#288). That
    location is trusted only in the exact <tier>/<owner>/<session> shape the shipper
    writes and only for an explicit selection: a scan cannot tell such leaves from an
    upload still in progress, and the tier lifecycle rule expires them anyway.
    """
    if project_id is None and session_id is None:
        return []
    content_leaves = {leaf for _, leaf in UPLOADS if leaf != "manifest.json"}
    manifests, bases = set(), set()
    for name in names:
        base, _, leaf = name.rpartition("/")
        if leaf == "manifest.json":
            manifests.add(base)
            continue
        parts = base.removeprefix(f"{root}/").split("/")
        if (
            leaf in content_leaves
            and base.startswith(f"{root}/")
            and len(parts) == 3
            and parts[0] in TIERS.values()
            and (project_id is None or parts[1] == urllib.parse.quote(project_id, safe=""))
            and (session_id is None or parts[2] == urllib.parse.quote(session_id, safe=""))
        ):
            bases.add(base)
    return sorted(bases - manifests)


def _delete_leaves(deleter: BlobDeleter, base: str) -> int:
    # Reverse upload order: manifest first makes a partial delete look
    # incomplete, never like intact content promised by a manifest.
    for _, leaf in reversed(UPLOADS):
        try:
            deleter.delete(f"{base}/{leaf}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
    return len(UPLOADS)


def reap_once(
    lister: BlobLister,
    deleter: BlobDeleter,
    *,
    prefix: str,
    now: datetime,
    project_id: str | None = None,
    session_id: str | None = None,
) -> ReapResult:
    """Delete expired content, or selected content regardless of its retention age."""
    _assert_usage_isolation(prefix)
    scanned = deleted_sessions = deleted_blobs = skipped_live = failed = 0
    root = prefix.strip("/")
    # Content is laid out <prefix>/<tier>/<owner>/<session>/ by the shipper. A
    # project's content sits under its id in each tier; anything else is a scan.
    list_prefixes = (
        [f"{root}/{tier}/{urllib.parse.quote(project_id, safe='')}/" for tier in TIERS.values()]
        if project_id is not None
        else [f"{root}/"]
    )
    names = [name for p in list_prefixes for name in _blob_names(lister, p)]
    for base in _orphan_bases(names, root, project_id, session_id):
        scanned += 1
        try:
            deleted_blobs += _delete_leaves(deleter, base)
        except Exception as exc:
            _LOGGER.error("content.reap_failed name=%s error=%s", base, type(exc).__name__)
            failed += 1
            continue
        deleted_sessions += 1
    for manifest_name in (name for name in names if name.endswith("/manifest.json")):
        scanned += 1
        try:
            manifest = json.loads(lister.get(manifest_name))
            selected = (project_id is None or manifest.get("project_id") == project_id) and (
                session_id is None or manifest.get("session_id") == session_id
            )
            if not selected or (
                project_id is None and session_id is None and not expired(manifest, now)
            ):
                skipped_live += 1
                continue
            base = manifest_name.removesuffix("/manifest.json")
            # Delete only where this manifest's own fields place it. A manifest
            # anywhere else is not trusted to name what may be deleted.
            if base != session_blob_prefix(prefix, manifest):
                raise ValueError("manifest is not at its own blob location")
            deleted_blobs += _delete_leaves(deleter, base)
        except Exception as exc:
            _LOGGER.error("content.reap_failed name=%s error=%s", manifest_name, type(exc).__name__)
            failed += 1
            continue
        deleted_sessions += 1
    return ReapResult(scanned, deleted_sessions, deleted_blobs, skipped_live, failed)


def reap_spool(spool_path: str, now: datetime, max_age_seconds: int) -> int:
    """Remove expired completed recordings and stale incomplete session directories.

    A completed recording normally leaves through shipping; one stuck here past its
    retention (an upload outage) is deleted by its own manifest's expiry (#282).
    """
    now_timestamp = now.astimezone(timezone.utc).timestamp()
    spool = Path(spool_path)
    if not spool.exists():
        return 0
    deleted = expire_spool(spool_path, now)
    for path in spool.iterdir():
        if (
            not path.is_dir()
            or (path / "manifest.json").exists()
            or now_timestamp - path.stat().st_mtime < max_age_seconds
        ):
            continue
        try:
            shutil.rmtree(path)
        except Exception as exc:
            _LOGGER.error(
                "content.reap_spool_failed name=%s error=%s", path.name, type(exc).__name__
            )
            continue
        deleted += 1
    return deleted
