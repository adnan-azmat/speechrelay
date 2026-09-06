import json
import os
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from dicon_serve.cli import _content_command
import dicon_serve.service.content_reap as reap
from dicon_serve.service.content_reap import ReapResult, reap_once, reap_spool


NOW = datetime(2026, 8, 2, tzinfo=timezone.utc)


def _manifest(
    session_id="session-a",
    *,
    project_id="project-a",
    ended="2026-08-01T00:00:00Z",
    retention_seconds=86400,
):
    return {
        "session_id": session_id,
        "project_id": project_id,
        "ended_utc": ended,
        "retention_seconds": retention_seconds,
        "key_id": "not-for-output",
    }


class FakeBlobStore:
    def __init__(self, manifests, *, pages=None, fail_session=None):
        self.manifests = manifests
        self.pages = pages or [list(manifests)]
        self.fail_session = fail_session
        self.list_calls = []
        self.deleted = []

    def list(self, prefix, marker=None):
        self.list_calls.append((prefix, marker))
        index = 0 if marker is None else int(marker)
        names = [name for name in self.pages[index] if name.startswith(prefix)]
        return names, str(index + 1) if index + 1 < len(self.pages) else None

    def get(self, name):
        return json.dumps(self.manifests[name]).encode()

    def delete(self, name):
        self.deleted.append(name)
        if self.fail_session and f"/{self.fail_session}/" in name:
            raise OSError("fixture failure")


def _name(manifest):
    project = manifest["project_id"] if manifest["project_id"] is not None else "_noproject"
    date = manifest["ended_utc"][:10]
    return f"content/v1/{project}/{date}/{manifest['session_id']}/manifest.json"


def test_expiry_boundary_and_manifest_retention(monkeypatch):
    manifest = _manifest(ended="2026-08-01T00:00:00Z", retention_seconds=86400)
    store = FakeBlobStore({_name(manifest): manifest})
    monkeypatch.setenv("DICON_USAGE_BLOB_PREFIX", "usage/v1")

    before = reap_once(store, store, prefix="content/v1", now=NOW - timedelta(seconds=1))
    after = reap_once(store, store, prefix="content/v1", now=NOW + timedelta(seconds=1))

    assert before.deleted_sessions == 0 and before.skipped_live == 1
    assert after.deleted_sessions == 1
    assert [name.rsplit("/", 1)[-1] for name in store.deleted] == [
        "manifest.json",
        "transcript.jsonl",
        "audio.pcm",
    ]
    monkeypatch.setenv("DICON_CONTENT_MAX_RETENTION_SECONDS", "604800")
    assert (
        reap_once(
            FakeBlobStore({_name(manifest): manifest}),
            FakeBlobStore({}),
            prefix="content/v1",
            now=NOW + timedelta(seconds=1),
        ).deleted_sessions
        == 1
    )


def test_pagination_and_404_are_idempotent(monkeypatch):
    first, second = _manifest("first", ended="2026-08-02T00:00:00Z"), _manifest("second")
    names = {_name(first): first, _name(second): second}
    store = FakeBlobStore(names, pages=[[_name(first)], [_name(second)]])
    original_delete = store.delete

    def absent_once(name):
        if name.endswith("first/manifest.json"):
            raise urllib.error.HTTPError("https://example.invalid", 404, "gone", {}, None)
        original_delete(name)

    store.delete = absent_once
    monkeypatch.setenv("DICON_USAGE_BLOB_PREFIX", "usage/v1")

    result = reap_once(store, store, prefix="content/v1", now=NOW + timedelta(days=2))

    assert result.deleted_sessions == 2 and result.failed == 0
    assert store.list_calls == [("content/v1", None), ("content/v1", "1")]
    assert any("/second/" in name for name in store.deleted)


def test_targeted_project_delete_leaves_other_project(monkeypatch):
    wanted, other = (
        _manifest("wanted", project_id="wanted", retention_seconds=999999),
        _manifest("other", project_id="other", retention_seconds=999999),
    )
    store = FakeBlobStore({_name(wanted): wanted, _name(other): other})
    monkeypatch.setenv("DICON_USAGE_BLOB_PREFIX", "usage/v1")

    result = reap_once(store, store, prefix="content/v1", now=NOW, project_id="wanted")

    assert result.deleted_sessions == 1
    assert all("/wanted/" in name for name in store.deleted)
    assert store.list_calls[0][0] == "content/v1/wanted"


def test_overlap_refuses_and_failure_does_not_stop_tick(monkeypatch):
    one, two = _manifest("bad"), _manifest("good")
    store = FakeBlobStore({_name(one): one, _name(two): two}, fail_session="bad")
    monkeypatch.setenv("DICON_USAGE_BLOB_PREFIX", "content/v1/usage")
    with pytest.raises(ValueError):
        reap_once(store, store, prefix="content/v1", now=NOW + timedelta(days=2))
    monkeypatch.setenv("DICON_USAGE_BLOB_PREFIX", "usage/v1")

    result = reap_once(store, store, prefix="content/v1", now=NOW + timedelta(days=2))
    assert result.failed == 1 and result.deleted_sessions == 1
    assert any("/good/" in name for name in store.deleted)


def test_reap_spool_removes_only_old_orphan(tmp_path):
    orphan, complete, recent = tmp_path / "orphan", tmp_path / "complete", tmp_path / "recent"
    orphan.mkdir()
    complete.mkdir()
    recent.mkdir()
    (complete / "manifest.json").write_text("{}")
    old = (NOW - timedelta(days=2)).timestamp()
    os.utime(orphan, (old, old))
    os.utime(complete, (old, old))

    assert reap_spool(str(tmp_path), NOW, 86400) == 1
    assert not orphan.exists() and complete.exists() and recent.exists()


def test_content_delete_requires_selector_and_cli_scopes(monkeypatch, tmp_path):
    monkeypatch.setenv("DICON_CONTENT_SPOOL", str(tmp_path))
    monkeypatch.setenv("DICON_CONTENT_BLOB_ACCOUNT", "account")
    monkeypatch.setenv("DICON_USAGE_BLOB_PREFIX", "usage/v1")
    with pytest.raises(SystemExit, match="requires --project-id or --session-id"):
        _content_command(["delete"])
    monkeypatch.setenv("DICON_CONTENT_BLOB_CONTAINER", "usage")
    with pytest.raises(SystemExit, match="containers match"):
        _content_command(["delete", "--project-id", "wanted"])
    monkeypatch.delenv("DICON_CONTENT_BLOB_CONTAINER")

    calls = []
    monkeypatch.setattr("dicon_serve.service.content_reap.AzureBlobLister", lambda *args: object())
    monkeypatch.setattr(
        "dicon_serve.service.content_reap.reap_once",
        lambda *args, **kwargs: calls.append(kwargs) or ReapResult(),
    )
    assert _content_command(["delete", "--project-id", "wanted"]) == 0
    assert calls[0]["prefix"] == "content/v1"
    assert calls[0]["project_id"] == "wanted" and calls[0]["session_id"] is None


_LIST_XML_PAGE1 = b"""<?xml version="1.0" encoding="utf-8"?>
<EnumerationResults ServiceEndpoint="https://a.blob.core.windows.net/" ContainerName="content">
  <Prefix>content/v1/</Prefix>
  <Blobs>
    <Blob><Name>content/v1/p1/2026-08-30/s1/manifest.json</Name></Blob>
    <Blob><Name>content/v1/p1/2026-08-30/s1/audio.pcm</Name></Blob>
  </Blobs>
  <NextMarker>2!MTAy!MDAwMQ--</NextMarker>
</EnumerationResults>"""

_LIST_XML_LAST = b"""<?xml version="1.0" encoding="utf-8"?>
<EnumerationResults ServiceEndpoint="https://a.blob.core.windows.net/" ContainerName="content">
  <Prefix>content/v1/</Prefix>
  <Blobs>
    <Blob><Name>content/v1/p1/2026-08-30/s2/manifest.json</Name></Blob>
  </Blobs>
  <NextMarker />
</EnumerationResults>"""


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self.status = 200

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_azure_lister_parses_names_and_next_marker(monkeypatch):
    """The REAL lister's XML parse, not a fake.

    A wrong XPath or a dropped NextMarker here does not raise -- it silently
    truncates the listing, so every blob past the first page stays past its
    promised deletion date forever. The fake-lister tests cover reap_once's
    loop; only this covers the parse the loop is fed from.
    """
    lister = reap.AzureBlobLister("acct", "content")
    monkeypatch.setattr(lister, "_token", lambda: "t", raising=False)

    seen: list[str] = []

    def fake_urlopen(request, timeout=None):
        seen.append(request.full_url)
        return _FakeResponse(
            _LIST_XML_PAGE1 if "marker=" not in request.full_url else _LIST_XML_LAST
        )

    monkeypatch.setattr(reap.urllib.request, "urlopen", fake_urlopen)

    names, marker = lister.list("content/v1/")
    assert names == [
        "content/v1/p1/2026-08-30/s1/manifest.json",
        "content/v1/p1/2026-08-30/s1/audio.pcm",
    ]
    assert marker == "2!MTAy!MDAwMQ--"

    names2, marker2 = lister.list("content/v1/", marker)
    assert names2 == ["content/v1/p1/2026-08-30/s2/manifest.json"]
    # An empty <NextMarker /> is the end of the listing, not a marker of "".
    assert marker2 is None
    assert "marker=" in seen[1]
