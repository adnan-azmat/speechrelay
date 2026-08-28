from __future__ import annotations

import fcntl
import os
import stat
from datetime import datetime, timezone
from pathlib import Path

import pytest

from dicon_serve.cli import _usage_command
from dicon_serve.service.usage_ship import ShipResult, ship_once


NOW = datetime(2026, 8, 28, 23, 59, 58, tzinfo=timezone.utc)


class FakeUploader:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, bytes]] = []
        self.fail = fail

    def put(self, name: str, data: bytes) -> None:
        self.calls.append((name, data))
        if self.fail:
            raise RuntimeError("upload failed")


def _ship(journal: Path, uploader: FakeUploader) -> ShipResult:
    return ship_once(str(journal), uploader, prefix="usage/v1", now=NOW,
                     hostname="test-host", pid=42)


def _append_like_usage_journal(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def test_rotation_claims_records_without_losing_next_worker_write(tmp_path: Path) -> None:
    journal = tmp_path / "usage.jsonl"
    old = b'{"record":"old"}\n'
    new = b'{"record":"new"}\n'
    journal.write_bytes(old)
    uploader = FakeUploader()

    result = _ship(journal, uploader)
    _append_like_usage_journal(journal, new)

    assert result.rotated == 1
    assert uploader.calls == [("usage/v1/2026-08-28/usage.jsonl.20260828T235958.000000Z-test-host-42.pending", old)]
    assert journal.read_bytes() == new
    assert old not in journal.read_bytes()


def test_backlog_is_uploaded_oldest_first_and_deleted(tmp_path: Path) -> None:
    journal = tmp_path / "usage.jsonl"
    first = tmp_path / "usage.jsonl.20260827T000000.000000Z-host-1.pending"
    second = tmp_path / "usage.jsonl.20260828T000000.000000Z-host-2.pending"
    first.write_bytes(b"first\n")
    second.write_bytes(b"second\n")
    uploader = FakeUploader()

    result = _ship(journal, uploader)

    assert result == ShipResult(uploaded=2, bytes_uploaded=len(b"first\nsecond\n"))
    assert [name for name, _ in uploader.calls] == [
        "usage/v1/2026-08-27/usage.jsonl.20260827T000000.000000Z-host-1.pending",
        "usage/v1/2026-08-28/usage.jsonl.20260828T000000.000000Z-host-2.pending",
    ]
    assert not first.exists()
    assert not second.exists()


def test_failed_upload_keeps_pending_and_cli_reports_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    journal = tmp_path / "usage.jsonl"
    pending = tmp_path / "usage.jsonl.20260828T000000.000000Z-host-1.pending"
    pending.write_bytes(b"record\n")
    uploader = FakeUploader(fail=True)

    result = _ship(journal, uploader)

    assert result.failed == 1
    assert pending.exists()
    assert stat.S_IMODE(pending.stat().st_mode) == 0o600
    monkeypatch.setenv("DICON_USAGE_JOURNAL", str(journal))
    monkeypatch.setenv("DICON_USAGE_BLOB_ACCOUNT", "account")
    monkeypatch.setattr("dicon_serve.service.usage_ship.ship_once",
                        lambda *args, **kwargs: ShipResult(failed=1))
    assert _usage_command(["ship"]) == 1


def test_reupload_uses_the_same_blob_name(tmp_path: Path) -> None:
    journal = tmp_path / "usage.jsonl"
    pending = tmp_path / "usage.jsonl.20260828T000000.000000Z-host-1.pending"
    pending.write_bytes(b"record\n")
    failed = FakeUploader(fail=True)
    succeeded = FakeUploader()

    _ship(journal, failed)
    _ship(journal, succeeded)

    assert failed.calls[0][0] == succeeded.calls[0][0]
    assert not pending.exists()


def test_lock_serializes_ticks(tmp_path: Path) -> None:
    journal = tmp_path / "usage.jsonl"
    journal.write_bytes(b"record\n")
    lock = journal.with_name("usage.jsonl.shiplock")
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        result = _ship(journal, FakeUploader())
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert result == ShipResult()
    assert journal.read_bytes() == b"record\n"


@pytest.mark.parametrize("content", [None, b""])
def test_empty_or_missing_journal_is_a_clean_noop(tmp_path: Path, content: bytes | None) -> None:
    journal = tmp_path / "usage.jsonl"
    if content is not None:
        journal.write_bytes(content)
    assert _ship(journal, FakeUploader()) == ShipResult()


def test_dry_run_does_not_change_files_or_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    journal = tmp_path / "usage.jsonl"
    pending = tmp_path / "usage.jsonl.20260828T000000.000000Z-host-1.pending"
    journal.write_bytes(b"current\n")
    pending.write_bytes(b"pending\n")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    monkeypatch.setenv("DICON_USAGE_JOURNAL", str(journal))
    monkeypatch.setenv("DICON_USAGE_BLOB_ACCOUNT", "account")
    assert _usage_command(["ship", "--dry-run"]) == 0
    after = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert after == before
    output = capsys.readouterr().out
    assert pending.name in output
    assert "8" in output


def test_key_id_never_reaches_output_or_logs(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                              caplog: pytest.LogCaptureFixture) -> None:
    journal = tmp_path / "usage.jsonl"
    key_id = "distinctive-key-id-must-not-leak"
    journal.write_bytes(f'{{"key_id":"{key_id}"}}\n'.encode())
    uploader = FakeUploader()

    _ship(journal, uploader)

    captured = capsys.readouterr()
    assert key_id in uploader.calls[0][1].decode()
    assert key_id not in captured.out
    assert key_id not in captured.err
    assert key_id not in caplog.text
