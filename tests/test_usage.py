"""Fast checks for durable, replay-safe local usage accounting."""

import asyncio
import json
import re
import threading

import numpy as np

from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.metrics import Metrics
from dicon_serve.service.protocol import Mode, SessionCreate
from dicon_serve.service.scheduler import Scheduler
from dicon_serve.service.session import Session, SessionState
from dicon_serve.service.usage import UsageJournal


def _session() -> Session:
    return Session("session-a", "request-a", Mode.MT, "auto", key_id="key-a",
                   principal_kind="key", project_id="project-a")


def _records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def _counter(metrics: Metrics, name: str) -> float:
    match = re.search(rf"^dicon_{name}_total (\S+)$", metrics.render(), re.M)
    return float(match.group(1)) if match else 0.0


def test_usage_records_are_cumulative_and_replay_aggregates_by_max(tmp_path):
    path = tmp_path / "usage.jsonl"
    session = _session()
    session.state = SessionState.STREAMING
    journal = UsageJournal(str(path), Metrics())
    for samples in (16_000, 32_000):
        session.reserve_audio(16_000, max_total=10**9, max_queued=10**9)
        session.release_audio(16_000)
        journal.emit(session, sample_rate=16_000, terminal=False)
    session.reserve_audio(16_000, max_total=10**9, max_queued=10**9)
    session.release_audio(16_000)
    journal.emit(session, sample_rate=16_000, terminal=True, reason="completed")
    journal.close()

    records = _records(path)
    values = [record["cumulative_audio_seconds"] for record in records]
    assert values == sorted(values)
    assert records[-1]["terminal"] is True
    assert records[-1]["reason"] == "completed"
    assert values[-1] == 3.0
    assert {record["schema_version"] for record in records} == {2}
    assert {record["project_id"] for record in records} == {"project-a"}
    once = {record["session_id"]: record["cumulative_audio_seconds"] for record in records}
    replayed = {sid: max(record["cumulative_audio_seconds"] for record in records * 2
                         if record["session_id"] == sid) for sid in once}
    assert replayed == once


def test_disabled_journal_writes_nothing_and_a_failure_is_counted(tmp_path, monkeypatch):
    session = _session()
    session.state = SessionState.STREAMING
    session.reserve_audio(16_000, max_total=10**9, max_queued=10**9)
    session.release_audio(16_000)
    metrics = Metrics()
    disabled = UsageJournal(None, metrics)
    disabled.emit(session, sample_rate=16_000, terminal=False)
    assert not list(tmp_path.iterdir())

    journal = UsageJournal(str(tmp_path / "usage.jsonl"), metrics)
    monkeypatch.setattr(journal, "_write", lambda _line: (_ for _ in ()).throw(OSError()))
    journal.emit(session, sample_rate=16_000, terminal=True, reason="failed")
    journal.close()
    assert _counter(metrics, "usage_records_dropped") == 1.0


def test_metering_charges_processed_audio_not_merely_submitted(tmp_path):
    """Audio accepted but never consumed must not be billed.

    `reserve_audio` advances the accepted count at admission, so a session
    cancelled with audio still queued has submitted more than it processed.
    Billing the submitted figure would charge for work never done.
    """
    session = _session()
    session.state = SessionState.STREAMING
    session.reserve_audio(48_000, max_total=10**9, max_queued=10**9)
    session.release_audio(16_000)
    assert session.processed_audio_samples == 16_000
    assert session.audio_samples == 48_000

    path = tmp_path / "usage.jsonl"
    journal = UsageJournal(str(path), Metrics())
    journal.emit(session, sample_rate=16_000, terminal=True, reason="cancelled")
    journal.close()
    record = _records(path)[-1]
    assert record["cumulative_audio_seconds"] == 1.0
    assert record["cumulative_submitted_audio_seconds"] == 3.0


def test_static_principal_usage_is_unattributed(tmp_path):
    path = tmp_path / "usage.jsonl"
    async def scenario():
        scheduler = Scheduler(EchoEngine, ServiceConfig(
            batch_wait_ms=1, usage_journal_path=str(path)))
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT),
                                              principal_kind="static")
            await scheduler.cancel(accepted.session_id)
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())
    record = _records(path)[0]
    assert record["schema_version"] == 2
    assert record["project_id"] is None


def test_emit_never_blocks_on_a_stalled_writer(tmp_path):
    """The property the whole writer-thread design exists for.

    `emit` runs on the single model-owning scheduler thread. A stalled
    filesystem must cost dropped records, never a blocked caller — a blocked
    caller stalls inference for every session on the worker.
    """
    path = tmp_path / "usage.jsonl"
    metrics = Metrics()
    journal = UsageJournal(str(path), metrics, queue_size=2)
    released = threading.Event()
    real_write = journal._write
    journal._write = lambda line: (released.wait(), real_write(line))[1]

    session = _session()
    session.state = SessionState.STREAMING
    # Far more than the queue holds. If emit blocked, this never returns.
    for _ in range(40):
        session.reserve_audio(16_000, max_total=10**9, max_queued=10**9)
        session.release_audio(16_000)
        journal.emit(session, sample_rate=16_000, terminal=False)

    assert _counter(metrics, "usage_records_dropped") > 0
    # A dropped record must not consume a seq, so gaps are detectable but
    # record_ids never collide.
    assert session.usage_record_seq < 40
    released.set()
    journal.close()


def test_close_flushes_records_that_are_still_queued(tmp_path):
    path = tmp_path / "usage.jsonl"
    journal = UsageJournal(str(path), Metrics())
    session = _session()
    session.state = SessionState.STREAMING
    for _ in range(3):
        session.reserve_audio(16_000, max_total=10**9, max_queued=10**9)
        session.release_audio(16_000)
        journal.emit(session, sample_rate=16_000, terminal=False)
    journal.close()
    assert len(_records(path)) == 3


def test_cancelling_a_streaming_session_writes_a_terminal_record(tmp_path):
    """The single `_emit` hook must cover the non-happy terminal paths.

    Cancellation and idle timeout share one emit site (scheduler `_cancel`),
    differing only in the `reason` string, so covering cancellation covers
    both. Failure paths route through the same `completed` event.
    """
    path = tmp_path / "usage.jsonl"

    async def scenario():
        scheduler = Scheduler(EchoEngine, ServiceConfig(
            batch_wait_ms=1, usage_journal_path=str(path)))
        await scheduler.start()
        try:
            accepted = await scheduler.create(
                SessionCreate(mode=Mode.MT, expected_num_speakers=1),
                key_id="key-a", principal_kind="key")
            await scheduler.start_stream(accepted.session_id)
            await scheduler.push_pcm(accepted.session_id,
                                     np.zeros(1600, dtype="<i2").tobytes())
            await scheduler.cancel(accepted.session_id)
            return accepted.session_id
        finally:
            await scheduler.shutdown()

    session_id = asyncio.run(scenario())
    records = _records(path)
    terminal = [r for r in records if r["terminal"]]
    assert len(terminal) == 1, records
    assert terminal[0]["session_id"] == session_id
    assert terminal[0]["reason"] == "cancelled"
    assert terminal[0]["key_id"] == "key-a"
    assert terminal[0]["principal_kind"] == "key"


def test_a_journal_write_failure_does_not_fail_the_session(tmp_path):
    """Billing must never take down inference.

    The journal raising is counted, logged and swallowed; the session still
    reaches a clean terminal state and the client still gets its event.
    """
    path = tmp_path / "usage.jsonl"

    async def scenario():
        scheduler = Scheduler(EchoEngine, ServiceConfig(
            batch_wait_ms=1, usage_journal_path=str(path)))
        await scheduler.start()
        try:
            def explode(_line):
                raise OSError("disk full")

            scheduler._usage_journal._write = explode
            accepted = await scheduler.create(
                SessionCreate(mode=Mode.MT, expected_num_speakers=1))
            await scheduler.start_stream(accepted.session_id)
            await scheduler.push_pcm(accepted.session_id,
                                     np.zeros(1600, dtype="<i2").tobytes())
            await scheduler.cancel(accepted.session_id)
            stats = await scheduler.stats()
        finally:
            # Metrics are read after shutdown: the writer thread is drained
            # there, so the dropped-record count is settled rather than racy.
            await scheduler.shutdown()
        return stats, scheduler.metrics

    stats, metrics = asyncio.run(scenario())
    assert stats["active_sessions"] == 0
    assert _counter(metrics, "usage_records_dropped") >= 1.0
    assert not path.exists() or path.read_text() == ""


def test_quota_usage_is_processed_seconds_without_a_journal_and_failures_are_safe():
    """Quota write-back shares the terminal hook, not the optional journal."""
    async def scenario():
        written = []
        seen = asyncio.Queue()

        async def record(key_id, seconds):
            written.append((key_id, seconds))
            seen.put_nowait(None)

        scheduler = Scheduler(EchoEngine, ServiceConfig(batch_wait_ms=1), on_usage=record)
        await scheduler.start()
        try:
            accepted = await scheduler.create(SessionCreate(mode=Mode.MT),
                                              key_id="key-a", principal_kind="key")
            await scheduler.start_stream(accepted.session_id)
            await scheduler.push_pcm(accepted.session_id,
                                     np.zeros(1600, dtype="<i2").tobytes())
            await scheduler.cancel(accepted.session_id)
            await asyncio.wait_for(seen.get(), timeout=1)
            assert written == [("key-a", 0.1)]

            # The terminal hook uses the same processed counter as the
            # journal: cancellation must not charge queued, unprocessed audio.
            queued = _session()
            queued.state = SessionState.STREAMING
            queued.reserve_audio(48_000, max_total=10**9, max_queued=10**9)
            queued.release_audio(16_000)
            scheduler._emit(queued, "completed", {"reason": "cancelled"})
            await asyncio.wait_for(seen.get(), timeout=1)
            assert written[-1] == ("key-a", 1.0)
            assert queued.audio_samples / 16_000 == 3.0

            async def explode(_key_id, _seconds):
                raise OSError("storage unavailable")

            scheduler._on_usage = explode
            failed = await scheduler.create(SessionCreate(mode=Mode.MT),
                                            key_id="key-b", principal_kind="key")
            await scheduler.start_stream(failed.session_id)
            await scheduler.cancel(failed.session_id)
            while (await scheduler.next_event(failed.session_id))["type"] != "session.completed":
                pass
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())
