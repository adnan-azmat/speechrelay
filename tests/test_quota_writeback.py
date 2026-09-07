"""Deterministic durable quota write-back checks using the non-model EchoEngine."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable

import pytest

from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.metrics import Metrics
from dicon_serve.service.protocol import Mode, SessionCreate
from dicon_serve.service.scheduler import Scheduler


def _config(*, quota_writeback_seconds: float) -> ServiceConfig:
    return ServiceConfig(
        max_sessions=20,
        max_sortformer_sessions=20,
        max_asr_rows=20,
        max_asr_batch_rows=2,
        max_audio_seconds=100,
        max_chunk_seconds=20,
        max_queued_audio_seconds=20,
        idle_timeout_seconds=100,
        batch_wait_ms=1,
        quota_writeback_seconds=quota_writeback_seconds,
    )


async def _await(awaitable):
    return await asyncio.wait_for(awaitable, timeout=1)


async def _session(scheduler: Scheduler, *, key_id: str | None = "key") -> str:
    accepted = await _await(
        scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1), key_id=key_id)
    )
    await _await(scheduler.start_stream(accepted.session_id))
    await _await(scheduler.next_event(accepted.session_id, timeout=1))
    return accepted.session_id


async def _push_seconds(scheduler: Scheduler, session_id: str, seconds: float) -> None:
    await _await(scheduler.push_pcm(session_id, b"\0\0" * int(seconds * 16_000)))


async def _complete(scheduler: Scheduler, session_id: str) -> None:
    await _await(scheduler.finish(session_id))
    while True:
        event = await _await(scheduler.next_event(session_id, timeout=1))
        if event["type"] == "session.completed":
            return


def _counter(metrics: Metrics, name: str) -> float:
    match = re.search(rf"^dicon_{name}_total (\S+)$", metrics.render(), re.M)
    return float(match.group(1)) if match else 0.0


def _recorder(
    expected: int,
) -> tuple[list[tuple[str, float]], asyncio.Event, Callable[[str, float], Awaitable[None]]]:
    records: list[tuple[str, float]] = []
    recorded = asyncio.Event()

    async def on_usage(key_id: str, seconds: float) -> None:
        records.append((key_id, seconds))
        if len(records) >= expected:
            recorded.set()

    return records, recorded, on_usage


def test_audio_is_billed_before_session_ends():
    async def scenario() -> None:
        records, recorded, on_usage = _recorder(1)
        scheduler = Scheduler(EchoEngine, _config(quota_writeback_seconds=1.0), on_usage=on_usage)
        await scheduler.start()
        try:
            session_id = await _session(scheduler)
            await _push_seconds(scheduler, session_id, 3)
            await _await(recorded.wait())
            assert sum(seconds for _, seconds in records) == pytest.approx(3)
            assert (await scheduler.stats())["active_sessions"] == 1
            await _await(scheduler.cancel(session_id))
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_completion_does_not_bill_audio_twice():
    async def scenario() -> None:
        records, recorded, on_usage = _recorder(1)
        scheduler = Scheduler(EchoEngine, _config(quota_writeback_seconds=1.0), on_usage=on_usage)
        await scheduler.start()
        try:
            session_id = await _session(scheduler)
            await _push_seconds(scheduler, session_id, 3)
            await _await(recorded.wait())
            await _complete(scheduler, session_id)
            assert sum(seconds for _, seconds in records) == pytest.approx(3, abs=1 / 16_000)
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_completion_only_writeback_still_works():
    async def scenario() -> None:
        records, recorded, on_usage = _recorder(1)
        scheduler = Scheduler(EchoEngine, _config(quota_writeback_seconds=0.0), on_usage=on_usage)
        await scheduler.start()
        try:
            session_id = await _session(scheduler)
            await _push_seconds(scheduler, session_id, 3)
            assert records == []
            await _complete(scheduler, session_id)
            await _await(recorded.wait())
            assert records == [("key", 3)]
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_keyless_principal_is_never_billed():
    async def scenario() -> None:
        records, _, on_usage = _recorder(1)
        scheduler = Scheduler(EchoEngine, _config(quota_writeback_seconds=1.0), on_usage=on_usage)
        await scheduler.start()
        try:
            session_id = await _session(scheduler, key_id=None)
            await _push_seconds(scheduler, session_id, 3)
            await _complete(scheduler, session_id)
            assert records == []
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_cancelled_session_bills_processed_audio():
    async def scenario() -> None:
        records, recorded, on_usage = _recorder(1)
        scheduler = Scheduler(EchoEngine, _config(quota_writeback_seconds=1.0), on_usage=on_usage)
        await scheduler.start()
        try:
            session_id = await _session(scheduler)
            await _push_seconds(scheduler, session_id, 0.5)
            await _await(scheduler.cancel(session_id))
            await _await(recorded.wait())
            assert sum(seconds for _, seconds in records) == pytest.approx(0.5, abs=1 / 16_000)
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_quota_writeback_metric_counts_periodic_and_terminal_flushes():
    async def scenario() -> None:
        metrics = Metrics()
        _records, recorded, on_usage = _recorder(2)
        scheduler = Scheduler(
            EchoEngine, _config(quota_writeback_seconds=1.0), metrics, on_usage=on_usage
        )
        await scheduler.start()
        try:
            session_id = await _session(scheduler)
            await _push_seconds(scheduler, session_id, 1)
            await _push_seconds(scheduler, session_id, 0.5)
            await _complete(scheduler, session_id)
            await _await(recorded.wait())
            assert _counter(metrics, "quota_writebacks") > 1
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())
