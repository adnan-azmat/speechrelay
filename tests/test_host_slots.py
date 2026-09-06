"""Fast checks for the shared host-wide session budget (issue #58)."""

from __future__ import annotations

import asyncio
import os
import re
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import dicon_serve
from dicon_serve.service.config import (
    ServiceConfig,
    host_slot_config_from_env,
    resolve_host_max_sessions,
)
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.errors import Overloaded
from dicon_serve.service.host_slots import HostSlotPool
from dicon_serve.service.metrics import Metrics
from dicon_serve.service.protocol import Mode, SessionCreate
from dicon_serve.service.scheduler import Scheduler


def _counter(metrics: Metrics, name: str) -> float:
    match = re.search(rf"^dicon_{name}_total (\S+)$", metrics.render(), re.M)
    return float(match.group(1)) if match else 0.0


def test_pool_claims_exactly_its_budget(tmp_path: Path):
    pool = HostSlotPool(str(tmp_path), 3)
    assert [pool.claim() for _ in range(4)] == [True, True, True, False]
    assert pool.held == 3
    pool.close()


def test_two_pools_share_the_same_host_budget(tmp_path: Path):
    first = HostSlotPool(str(tmp_path), 4)
    second = HostSlotPool(str(tmp_path), 4)
    assert all(first.claim() for _ in range(3))
    assert second.claim() is True
    assert second.claim() is False
    first.close()
    second.close()


def test_release_to_frees_capacity(tmp_path: Path):
    first = HostSlotPool(str(tmp_path), 3)
    second = HostSlotPool(str(tmp_path), 3)
    assert all(first.claim() for _ in range(3))
    first.release_to(1)
    assert second.claim() is True
    assert second.claim() is True
    first.close()
    second.close()


def test_close_releases_everything_for_another_pool(tmp_path: Path):
    first = HostSlotPool(str(tmp_path), 2)
    assert all(first.claim() for _ in range(2))
    first.close()
    second = HostSlotPool(str(tmp_path), 2)
    assert all(second.claim() for _ in range(2))
    second.close()


def test_killed_process_releases_its_slots(tmp_path: Path):
    repo_root = str(Path(dicon_serve.__file__).resolve().parent.parent)
    script = f"""import sys
sys.path.insert(0, {repo_root!r})
from dicon_serve.service.host_slots import HostSlotPool
pool = HostSlotPool({str(tmp_path)!r}, 1)
assert pool.claim()
print("claimed", flush=True)
sys.stdin.read()
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    pool = HostSlotPool(str(tmp_path), 1)
    try:
        readable, _, _ = select.select([proc.stdout], [], [], 5)
        assert readable, "child did not report its claimed slot within 5 seconds"
        assert proc.stdout.readline() == "claimed\n"
        assert pool.claim() is False
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if pool.claim():
                break
            time.sleep(0.01)
        else:
            pytest.fail("killed child slot did not become claimable within 5 seconds")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        pool.close()


def test_slot_files_are_reused(tmp_path: Path):
    pool = HostSlotPool(str(tmp_path), 3)
    for _ in range(30):
        assert all(pool.claim() for _ in range(3))
        pool.close()
    assert len(list(tmp_path.iterdir())) <= 3


def test_unwritable_slot_directory_fails_closed(tmp_path: Path):
    if os.geteuid() == 0:
        pytest.skip("root bypasses directory permission modes")
    slot_dir = tmp_path / "slots"
    slot_dir.mkdir()
    os.chmod(slot_dir, 0o500)
    try:
        with pytest.raises(OSError):
            HostSlotPool(str(slot_dir), 1).claim()
    finally:
        os.chmod(slot_dir, 0o700)


def test_resolve_host_max_sessions_uses_only_measured_layouts():
    assert resolve_host_max_sessions(2, 8, 2, None) == (4, None)
    assert resolve_host_max_sessions(9, 1, 4, 7) == (7, None)
    for workers in (3, None):
        budget, warning = resolve_host_max_sessions(workers, 8, 2, None)
        assert budget is None
        assert warning is not None


def test_host_slot_config_from_env_parses_only_an_explicit_shared_directory():
    assert host_slot_config_from_env({}, 8, 2) == ({}, None)
    assert host_slot_config_from_env(
        {"DICON_HOST_SLOT_DIR": "/slots", "DICON_WORKERS_PER_VM": "2"},
        8,
        2,
    ) == ({"host_slot_dir": "/slots", "host_max_sessions": 4}, None)
    assert host_slot_config_from_env(
        {"DICON_HOST_SLOT_DIR": "/slots", "DICON_HOST_MAX_SESSIONS": "6"},
        8,
        2,
    ) == ({"host_slot_dir": "/slots", "host_max_sessions": 6}, None)
    for name, value in (
        ("DICON_HOST_MAX_SESSIONS", "no"),
        ("DICON_HOST_MAX_SESSIONS", "0"),
        ("DICON_WORKERS_PER_VM", "no"),
        ("DICON_WORKERS_PER_VM", "0"),
    ):
        with pytest.raises(ValueError, match=name):
            host_slot_config_from_env({"DICON_HOST_SLOT_DIR": "/slots", name: value}, 8, 2)


def test_service_config_requires_both_host_slot_settings():
    with pytest.raises(ValueError, match="slot directory without a budget"):
        ServiceConfig(host_slot_dir="/slots")
    with pytest.raises(ValueError, match="budget with no shared directory"):
        ServiceConfig(host_max_sessions=2)


async def _create(scheduler: Scheduler) -> str:
    accepted = await scheduler.create(SessionCreate(mode=Mode.MT, expected_num_speakers=1))
    return accepted.session_id


def test_scheduler_host_budget_reconciles_after_cancellation(tmp_path: Path):
    async def scenario() -> None:
        metrics = Metrics()
        scheduler = Scheduler(
            EchoEngine,
            ServiceConfig(
                max_sessions=20,
                max_sortformer_sessions=20,
                max_asr_rows=20,
                max_asr_batch_rows=2,
                batch_wait_ms=1,
                host_slot_dir=str(tmp_path),
                host_max_sessions=2,
            ),
            metrics,
        )
        await scheduler.start()
        try:
            first = await _create(scheduler)
            await _create(scheduler)
            with pytest.raises(Overloaded, match="host session budget reached") as caught:
                await _create(scheduler)
            assert caught.value.code == "overload"
            assert caught.value.retryable is True
            assert _counter(metrics, "host_slot_rejections") == 1.0
            assert _counter(metrics, "session_rejections") == 1.0
            await scheduler.cancel(first)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                try:
                    await _create(scheduler)
                    break
                except Overloaded:
                    await asyncio.sleep(0.01)
            else:
                pytest.fail("host slot was not released within 5 seconds")
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_host_slot_feature_is_off_by_default():
    async def scenario() -> None:
        metrics = Metrics()
        scheduler = Scheduler(EchoEngine, ServiceConfig(), metrics)
        assert scheduler._host_slots is None
        await scheduler.start()
        try:
            for _ in range(scheduler.config.max_sessions):
                await _create(scheduler)
            assert "dicon_host_slot_budget 0.0" in metrics.render()
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())
