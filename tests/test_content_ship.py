import fcntl
import json
import os
from datetime import datetime, timezone

from dicon_serve.service.content_ship import ContentShipResult, complete_sessions, ship_once


class RecordingUploader:
    def __init__(self, fail_leaf=None):
        self.calls = []
        self.fail_leaf = fail_leaf

    def put(self, name, data):
        self.calls.append((name, data))
        if self.fail_leaf is not None and name.endswith(self.fail_leaf):
            raise OSError("fixture upload failure")


def _session(
    spool,
    name="20260801-a",
    *,
    project_id="project a",
    ended="2026-08-01T23:59:59Z",
    audio=b"audio",
    transcript=b'{"event":"transcript.final"}\n',
    complete=True,
):
    session = spool / name
    session.mkdir()
    if audio is not None:
        (session / "audio.pcm").write_bytes(audio)
    if transcript is not None:
        (session / "transcript.jsonl").write_bytes(transcript)
    if complete:
        (session / "manifest.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "session_id": name,
                    "request_id": "request",
                    "project_id": project_id,
                    "key_id": "key",
                    "principal_kind": "anonymous",
                    "mode": "mt_asr",
                    "sample_rate": 16000,
                    "retention_seconds": 604800,
                    "audio_bytes": len(audio or b""),
                    "transcript_lines": 1,
                    "audio_seconds": 0.0,
                    "started_utc": "2026-08-01T23:00:00Z",
                    "ended_utc": ended,
                    "reason": "completed",
                }
            )
        )
    return session


def _ship(spool, uploader):
    return ship_once(
        str(spool),
        uploader,
        prefix="content/v1",
        now=datetime(2026, 8, 2, tzinfo=timezone.utc),
        hostname="host",
        pid=1,
    )


def test_incomplete_session_is_never_uploaded_or_deleted(tmp_path):
    session = _session(tmp_path, complete=False)
    uploader = RecordingUploader()

    result = _ship(tmp_path, uploader)

    assert result == ContentShipResult(skipped_incomplete=1)
    assert uploader.calls == []
    assert session.exists()


def test_complete_session_uploads_manifest_last_then_deletes(tmp_path):
    session = _session(tmp_path)
    uploader = RecordingUploader()

    result = _ship(tmp_path, uploader)

    assert [name.rsplit("/", 1)[-1] for name, _ in uploader.calls] == [
        "audio.pcm",
        "transcript.jsonl",
        "manifest.json",
    ]
    assert result.shipped == result.deleted == 1
    assert not session.exists()


def test_transcript_failure_keeps_session_and_does_not_count_partial_success(tmp_path):
    session = _session(tmp_path)
    uploader = RecordingUploader("transcript.jsonl")

    result = _ship(tmp_path, uploader)

    assert [name.rsplit("/", 1)[-1] for name, _ in uploader.calls] == [
        "audio.pcm",
        "transcript.jsonl",
    ]
    assert result.failed == 1
    assert result.shipped == result.deleted == result.bytes_uploaded == 0
    assert session.exists()


def test_failing_session_does_not_stall_next_session(tmp_path):
    failed = _session(tmp_path, "20260801-a")
    good = _session(tmp_path, "20260801-b")
    uploader = RecordingUploader("20260801-a/transcript.jsonl")

    result = _ship(tmp_path, uploader)

    assert result.failed == 1 and result.shipped == 1
    assert failed.exists() and not good.exists()


def test_blob_date_comes_from_manifest_not_upload_clock(tmp_path):
    _session(tmp_path, ended="2026-01-03T00:01:00+00:00")
    uploader = RecordingUploader()

    _ship(tmp_path, uploader)

    assert all("content/v1/project%20a/2026-01-03/" in name for name, _ in uploader.calls)


def test_null_project_uses_noproject_partition(tmp_path):
    _session(tmp_path, project_id=None)
    uploader = RecordingUploader()

    _ship(tmp_path, uploader)

    assert all("content/v1/_noproject/" in name for name, _ in uploader.calls)


def test_missing_audio_is_uploaded_as_empty_content(tmp_path):
    _session(tmp_path, audio=None)
    uploader = RecordingUploader()

    result = _ship(tmp_path, uploader)

    assert result.failed == 0 and result.shipped == 1
    assert uploader.calls[0][0].endswith("audio.pcm") and uploader.calls[0][1] == b""


def test_second_shipper_returns_empty_result_while_lock_is_held(tmp_path):
    _session(tmp_path)
    lock_path = tmp_path / ".shiplock"
    lock_fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        uploader = RecordingUploader()
        assert _ship(tmp_path, uploader) == ContentShipResult()
        assert uploader.calls == []
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def test_complete_sessions_are_oldest_first_by_directory_name(tmp_path):
    _session(tmp_path, "20260803-c")
    _session(tmp_path, "20260801-a")
    _session(tmp_path, "20260802-b")
    _session(tmp_path, "writing", complete=False)

    assert [session.name for session in complete_sessions(str(tmp_path))] == [
        "20260801-a",
        "20260802-b",
        "20260803-c",
    ]
