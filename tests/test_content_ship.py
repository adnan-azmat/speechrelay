import fcntl
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from dicon_serve.service.content_ship import (
    ContentShipResult,
    complete_sessions,
    expire_spool,
    ship_once,
)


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
    key_id="key",
    surface=None,
    ended="2026-08-01T23:59:59Z",
    audio=b"audio",
    transcript=b'{"event":"transcript.final"}\n',
    sample_rate=16000,
    retention_seconds=604800,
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
                    "key_id": key_id,
                    "principal_kind": "anonymous",
                    "mode": "mt_asr",
                    "sample_rate": sample_rate,
                    "retention_seconds": retention_seconds,
                    "audio_bytes": len(audio or b""),
                    "transcript_lines": 1,
                    "audio_seconds": 0.0,
                    "started_utc": "2026-08-01T23:00:00Z",
                    "ended_utc": ended,
                    "reason": "completed",
                    **({} if surface is None else {"surface": surface}),
                }
            )
        )
    return session


def _ship(spool, uploader, **options):
    return ship_once(
        str(spool),
        uploader,
        prefix="content/v1",
        now=datetime(2026, 8, 2, tzinfo=timezone.utc),
        hostname="host",
        pid=1,
        **options,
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
        "audio.wav",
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
        "audio.wav",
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


def test_blob_retention_values_select_tier_prefix(tmp_path):
    _session(tmp_path, "seven", retention_seconds=604800)
    _session(tmp_path, "thirty", retention_seconds=2592000)
    _session(tmp_path, "ninety", retention_seconds=7776000)
    uploader = RecordingUploader()

    _ship(tmp_path, uploader)

    assert {name.split("/")[2] for name, _ in uploader.calls} == {"7d", "30d", "90d"}


def test_null_project_uses_key_or_anonymous_owner_partition(tmp_path):
    _session(tmp_path, "key-owner", project_id=None, key_id="key a")
    _session(tmp_path, "anonymous-owner", project_id=None, key_id=None)
    uploader = RecordingUploader()

    _ship(tmp_path, uploader)

    assert {name.split("/")[3] for name, _ in uploader.calls} == {"key%20a", "_anonymous"}


def test_playground_surface_uses_key_owner_even_with_a_project(tmp_path):
    # Playground keys carry their organization's Playground project for usage
    # attribution. Partitioning by it would put one member's history under a
    # prefix every member of the organization lists (#103).
    _session(
        tmp_path,
        "playground",
        project_id="playground-project",
        key_id="key-a",
        surface="playground",
    )
    _session(tmp_path, "api", project_id="api-project", key_id="key-b", surface="api")
    uploader = RecordingUploader()

    _ship(tmp_path, uploader)

    owners = {name.split("/")[4]: name.split("/")[3] for name, _ in uploader.calls}
    assert owners == {"playground": "key-a", "api": "api-project"}


def test_playground_surface_without_key_is_not_shipped(tmp_path):
    session = _session(tmp_path, "keyless", project_id="project", key_id=None, surface="playground")
    uploader = RecordingUploader()

    result = _ship(tmp_path, uploader)

    assert uploader.calls == []
    assert result.failed == 1
    assert (session / "manifest.json").exists()


def test_zero_retention_is_deleted_and_never_uploaded(tmp_path):
    # Zero retention has already expired by its manifest; it is never a tier.
    session = _session(tmp_path, "zero", retention_seconds=0)
    uploader = RecordingUploader()

    result = _ship(tmp_path, uploader)

    assert result == ContentShipResult(expired=1)
    assert not session.exists() and uploader.calls == []


def test_missing_retention_keeps_session_and_uploads_nothing(tmp_path):
    session = _session(tmp_path, "missing")
    manifest_path = session / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    del manifest["retention_seconds"]
    manifest_path.write_text(json.dumps(manifest))
    uploader = RecordingUploader()

    result = _ship(tmp_path, uploader)

    assert result.shipped == 0 and result.failed == 1
    assert session.exists() and uploader.calls == []


def test_missing_audio_is_uploaded_as_empty_content(tmp_path):
    _session(tmp_path, audio=None)
    uploader = RecordingUploader()

    result = _ship(tmp_path, uploader)

    assert result.failed == 0 and result.shipped == 1
    assert uploader.calls[0][0].endswith("audio.wav") and uploader.calls[0][1][44:] == b""


def test_audio_upload_is_wav_with_spool_pcm_and_manifest_sample_rate(tmp_path):
    pcm = b"\x01\x02\x03\x04"
    _session(tmp_path, audio=pcm, sample_rate=8000)
    uploader = RecordingUploader()

    _ship(tmp_path, uploader)

    audio_name, wav = uploader.calls[0]
    assert audio_name.endswith("audio.wav")
    assert wav[:4] == b"RIFF" and wav[8:16] == b"WAVEfmt "
    assert int.from_bytes(wav[24:28], "little") == 8000
    assert int.from_bytes(wav[28:32], "little") == 16000
    assert wav[44:] == pcm
    assert all(not name.endswith("audio.pcm") for name, _ in uploader.calls)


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


def test_shutdown_ship_waits_for_a_running_ship_instead_of_skipping(tmp_path, monkeypatch):
    # The ship on the host's stop path is the last one before a scale-in deletes the
    # disk (#275), so it must not return empty just because a timer run holds the lock.
    _session(tmp_path)
    held = os.open(tmp_path / ".shiplock", os.O_WRONLY | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    real_flock = fcntl.flock
    blocking_calls = []

    def flock(fd, operation):
        if fd != held and operation == fcntl.LOCK_EX:
            # A blocking request while the other ship still holds the lock: that ship
            # finishes now, and the real call must then succeed.
            blocking_calls.append(fd)
            real_flock(held, fcntl.LOCK_UN)
            os.close(held)
        return real_flock(fd, operation)

    monkeypatch.setattr(fcntl, "flock", flock)
    uploader = RecordingUploader()
    assert _ship(tmp_path, uploader, wait=True).shipped == 1
    assert len(blocking_calls) == 1
    assert [name.rsplit("/", 1)[-1] for name, _ in uploader.calls][-1] == "manifest.json"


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


ENDED = datetime(2026, 8, 1, 23, 59, 59, tzinfo=timezone.utc)


@pytest.mark.parametrize("retention_seconds", [604800, 2592000, 7776000])
@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_a_recording_past_its_retention_is_deleted_never_uploaded(
    tmp_path, retention_seconds, offset
):
    """#282: a recording held back by an upload outage must not ship after its promise ends.

    Expiry is the manifest's `ended_utc + retention_seconds`, the moment the
    blob reaper uses; one second earlier the recording still ships.
    """
    session = _session(tmp_path, retention_seconds=retention_seconds)
    uploader = RecordingUploader()
    now = ENDED + timedelta(seconds=retention_seconds + offset)

    result = ship_once(str(tmp_path), uploader, prefix="content/v1", now=now, hostname="h", pid=1)

    if offset < 0:
        assert len(uploader.calls) == 3 and result.shipped == 1 and result.expired == 0
    else:
        assert uploader.calls == [] and result == ContentShipResult(expired=1)
    assert not session.exists()


@pytest.mark.parametrize("wait", [False, True])
def test_an_outage_that_outlasts_retention_ends_in_deletion(tmp_path, wait):
    session = _session(tmp_path)
    before = ENDED + timedelta(days=6)
    failing = RecordingUploader(fail_leaf="audio.wav")
    ship_once(str(tmp_path), failing, prefix="content/v1", now=before, hostname="h", pid=1)
    assert session.exists()

    recovered = RecordingUploader()
    after = ENDED + timedelta(days=8)
    result = ship_once(
        str(tmp_path), recovered, prefix="content/v1", now=after, hostname="h", pid=1, wait=wait
    )

    assert recovered.calls == [] and result.expired == 1 and not session.exists()


def test_an_unreadable_manifest_is_neither_uploaded_nor_deleted(tmp_path):
    session = _session(tmp_path)
    (session / "manifest.json").write_text("{not json")
    uploader = RecordingUploader()
    late = ENDED + timedelta(days=365)

    result = ship_once(str(tmp_path), uploader, prefix="content/v1", now=late, hostname="h", pid=1)

    assert uploader.calls == [] and result.failed == 1
    assert expire_spool(str(tmp_path), late) == 0
    assert session.exists()


def test_local_expiry_waits_for_no_ship_and_spares_active_recordings_and_usage(tmp_path):
    """Expiry outside a ship takes the ship lock, so it never deletes mid-upload."""
    expired = _session(tmp_path, "20260801-expired")
    live = _session(tmp_path, "20260801-live", retention_seconds=7776000)
    active = _session(tmp_path, "20260801-active", complete=False)
    usage = tmp_path / "usage.jsonl"
    usage.write_text("{}\n")
    later = ENDED + timedelta(days=8)

    lock_fd = os.open(tmp_path / ".shiplock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        assert expire_spool(str(tmp_path), later) == 0
        assert expired.exists()
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)

    assert expire_spool(str(tmp_path), later) == 1
    assert not expired.exists()
    assert live.exists() and active.exists() and usage.exists()
