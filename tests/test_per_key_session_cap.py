"""Fast scheduler checks for the per-worker per-key admission ceiling."""

from __future__ import annotations

import asyncio
import re

import pytest

from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.errors import Overloaded
from dicon_serve.service.metrics import Metrics
from dicon_serve.service.protocol import Mode, SessionCreate
from dicon_serve.service.scheduler import Scheduler


def _config(*, max_sessions_per_key: int | None) -> ServiceConfig:
    return ServiceConfig(
        max_sessions=20,
        max_sortformer_sessions=20,
        max_asr_rows=20,
        max_asr_batch_rows=2,
        max_sessions_per_key=max_sessions_per_key,
        batch_wait_ms=1,
    )


async def _create(scheduler: Scheduler, key_id: str | None) -> str:
    accepted = await scheduler.create(
        SessionCreate(mode=Mode.MT, expected_num_speakers=1), key_id=key_id)
    return accepted.session_id


def _counter(metrics: Metrics, name: str) -> float:
    match = re.search(rf"^dicon_{name}_total (\S+)$", metrics.render(), re.M)
    return float(match.group(1)) if match else 0.0


def test_same_key_is_refused_with_retryable_overload_at_its_cap():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config(max_sessions_per_key=2))
        await scheduler.start()
        try:
            await _create(scheduler, "key-a")
            await _create(scheduler, "key-a")
            with pytest.raises(
                    Overloaded, match="per-key session limit reached") as caught:
                await _create(scheduler, "key-a")
            assert caught.value.code == "overload"
            assert caught.value.retryable is True
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_each_key_has_its_own_session_allowance():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config(max_sessions_per_key=2))
        await scheduler.start()
        try:
            await _create(scheduler, "key-a")
            await _create(scheduler, "key-a")
            with pytest.raises(Overloaded, match="per-key session limit reached"):
                await _create(scheduler, "key-a")
            await _create(scheduler, "key-b")
            await _create(scheduler, "key-b")
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_anonymous_and_static_principals_are_never_per_key_capped():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config(max_sessions_per_key=2))
        await scheduler.start()
        try:
            for _ in range(3):
                await _create(scheduler, None)
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_unset_per_key_cap_preserves_unlimited_per_key_admission():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config(max_sessions_per_key=None))
        await scheduler.start()
        try:
            for _ in range(3):
                await _create(scheduler, "key-a")
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_terminal_session_no_longer_counts_against_its_key_cap():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config(max_sessions_per_key=1))
        await scheduler.start()
        try:
            session_id = await _create(scheduler, "key-a")
            await scheduler.cancel(session_id)
            await _create(scheduler, "key-a")
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_per_key_rejection_increments_both_rejection_counters():
    async def scenario() -> None:
        metrics = Metrics()
        scheduler = Scheduler(EchoEngine, _config(max_sessions_per_key=1), metrics)
        await scheduler.start()
        try:
            await _create(scheduler, "key-a")
            with pytest.raises(Overloaded, match="per-key session limit reached"):
                await _create(scheduler, "key-a")
            assert _counter(metrics, "per_key_session_rejections") == 1.0
            assert _counter(metrics, "session_rejections") == 1.0
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_per_key_cap_must_be_positive_when_set():
    with pytest.raises(ValueError, match="max_sessions_per_key must be positive"):
        ServiceConfig(max_sessions_per_key=0)
    assert ServiceConfig(max_sessions_per_key=None).max_sessions_per_key is None
