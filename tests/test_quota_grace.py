"""Deterministic quota-grace checks using the non-model EchoEngine."""

from __future__ import annotations

import asyncio
import re

import pytest

from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.metrics import Metrics
from dicon_serve.service.protocol import Mode, SessionCreate
from dicon_serve.service.scheduler import Scheduler


def _config(*, multiplier: float = 1.25) -> ServiceConfig:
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
        quota_grace_multiplier=multiplier,
    )


async def _await(awaitable):
    return await asyncio.wait_for(awaitable, timeout=1)


async def _session(
    scheduler: Scheduler, *, quota: float | None, consumed: float = 0.0, key_id: str | None = "key"
) -> str:
    accepted = await _await(
        scheduler.create(
            SessionCreate(mode=Mode.MT, expected_num_speakers=1),
            key_id=key_id,
            quota_audio_seconds=quota,
            quota_consumed_at_admission=consumed,
        )
    )
    await _await(scheduler.start_stream(accepted.session_id))
    await scheduler.next_event(accepted.session_id, timeout=1)
    return accepted.session_id


async def _push_seconds(scheduler: Scheduler, session_id: str, seconds: float) -> None:
    await _await(scheduler.push_pcm(session_id, b"\0\0" * int(seconds * 16_000)))


async def _events(scheduler: Scheduler, session_id: str, count: int) -> list[dict]:
    return [await scheduler.next_event(session_id, timeout=1) for _ in range(count)]


def _counter(metrics: Metrics, name: str) -> float:
    match = re.search(rf"^dicon_{name}_total (\S+)$", metrics.render(), re.M)
    return float(match.group(1)) if match else 0.0


def test_unlimited_quota_is_never_warned_or_cancelled():
    async def scenario() -> None:
        metrics = Metrics()
        scheduler = Scheduler(EchoEngine, _config(), metrics)
        await scheduler.start()
        try:
            session_id = await _session(scheduler, quota=None)
            await _push_seconds(scheduler, session_id, 10)
            events = await _events(scheduler, session_id, 1)
            assert [event["type"] for event in events] == ["transcript.partial"]
            assert (await scheduler.stats())["active_sessions"] == 1
            assert _counter(metrics, "quota_warnings") == 0
            assert _counter(metrics, "quota_cancellations") == 0
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_keyless_operational_principal_is_never_cut():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config())
        await scheduler.start()
        try:
            session_id = await _session(scheduler, quota=1, key_id=None)
            await _push_seconds(scheduler, session_id, 2)
            assert (await scheduler.next_event(session_id, timeout=1))[
                "type"
            ] == "transcript.partial"
            assert (await scheduler.stats())["active_sessions"] == 1
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_warning_fires_once_with_cumulative_payload():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config())
        await scheduler.start()
        try:
            session_id = await _session(scheduler, quota=1)
            await _push_seconds(scheduler, session_id, 1)
            first = await _events(scheduler, session_id, 2)
            warning = next(event for event in first if event["type"] == "quota.warning")
            assert warning["quota_audio_seconds"] == 1
            assert warning["consumed_audio_seconds"] == 1
            assert warning["grace_audio_seconds"] == 1.25
            await _push_seconds(scheduler, session_id, 0.1)
            assert (await scheduler.next_event(session_id, timeout=1))[
                "type"
            ] == "transcript.partial"
            assert (await scheduler.stats())["active_sessions"] == 1
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_cut_happens_at_grace_multiple_not_quota():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config())
        await scheduler.start()
        try:
            session_id = await _session(scheduler, quota=1)
            await _push_seconds(scheduler, session_id, 1.1)
            await _events(scheduler, session_id, 2)
            assert (await scheduler.stats())["active_sessions"] == 1
            await _push_seconds(scheduler, session_id, 0.15)
            emitted = await _events(scheduler, session_id, 2)
            assert {event["type"] for event in emitted} == {
                "transcript.partial",
                "session.completed",
            }
            assert (await scheduler.stats())["active_sessions"] == 0
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_consumption_at_admission_counts_toward_warning():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config())
        await scheduler.start()
        try:
            session_id = await _session(scheduler, quota=1, consumed=0.9)
            await _push_seconds(scheduler, session_id, 0.1)
            events = await _events(scheduler, session_id, 2)
            warning = next(event for event in events if event["type"] == "quota.warning")
            assert warning["consumed_audio_seconds"] == 1
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_multiplier_one_cuts_as_soon_as_quota_is_crossed():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config(multiplier=1.0))
        await scheduler.start()
        try:
            session_id = await _session(scheduler, quota=1)
            await _push_seconds(scheduler, session_id, 1)
            emitted = await _events(scheduler, session_id, 3)
            assert [event["type"] for event in emitted] == [
                "transcript.partial",
                "quota.warning",
                "session.completed",
            ]
            assert (await scheduler.stats())["active_sessions"] == 0
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize("multiplier", (1.0, 1.25))
def test_service_config_accepts_legal_quota_grace_multipliers(multiplier: float):
    assert ServiceConfig(quota_grace_multiplier=multiplier).quota_grace_multiplier == multiplier


def test_service_config_rejects_small_quota_grace_multiplier():
    with pytest.raises(ValueError, match=r"quota_grace_multiplier must be at least 1\.0"):
        ServiceConfig(quota_grace_multiplier=0.5)
