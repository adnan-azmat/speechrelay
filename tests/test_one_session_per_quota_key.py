"""A quota-bearing key admits one live session per worker and per host (#246)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dicon_serve.service.app import create_app
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.errors import Overloaded
from dicon_serve.service.keystore import FileKeyStore, _replace, _StoredKey
from dicon_serve.service.protocol import Mode, SessionCreate
from dicon_serve.service.scheduler import Scheduler

_CREATE = {"type": "session.create", "mode": "mt_asr", "expected_num_speakers": 1}


def _config(**overrides) -> ServiceConfig:
    return ServiceConfig(
        max_sessions=4,
        max_sortformer_sessions=4,
        max_asr_rows=8,
        max_asr_batch_rows=2,
        batch_wait_ms=1,
        **overrides,
    )


def _issue(tmp_path: Path, quota: float | None):
    async def prepare():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        issued = await store.issue(label="grant")
        stored = await store._get(issued.record.key_id)
        await store._mutate(
            lambda keys: keys.__setitem__(
                stored.record.key_id,
                _StoredKey(
                    _replace(stored.record, quota_audio_seconds=quota), stored.salt, stored.digest
                ),
            )
        )
        return store, issued.token

    return asyncio.run(prepare())


def _open(client: TestClient, token: str):
    return client.websocket_connect("/v1/stream", subprotocols=["dicon.v1", f"bearer.{token}"])


def test_second_socket_on_one_grant_is_refused_before_audio(tmp_path):
    store, token = _issue(tmp_path, quota=300.0)
    app = create_app(EchoEngine, _config(), store)
    with TestClient(app) as client, _open(client, token) as first:
        first.send_json(_CREATE)
        assert first.receive_json()["type"] == "session.accepted"
        with _open(client, token) as second:
            second.send_json(_CREATE)
            refused = second.receive_json()
            assert refused["type"] == "error"
            assert refused["code"] == "overload"
        # The refusal takes nothing from the session already running.
        first.send_json({"type": "stream.start"})
        assert first.receive_json()["state"] == "streaming"


def test_a_key_without_a_quota_keeps_concurrent_sessions(tmp_path):
    store, token = _issue(tmp_path, quota=None)
    app = create_app(EchoEngine, _config(), store)
    with TestClient(app) as client, _open(client, token) as first, _open(client, token) as second:
        for ws in (first, second):
            ws.send_json(_CREATE)
            assert ws.receive_json()["type"] == "session.accepted"


async def _create(scheduler: Scheduler, key_id: str | None, *, kind: str = "key") -> str:
    accepted = await scheduler.create(
        SessionCreate(mode=Mode.MT, expected_num_speakers=1),
        key_id=key_id,
        principal_kind=kind,
        quota_audio_seconds=300.0,
    )
    return accepted.session_id


def test_two_workers_on_one_host_share_the_key_lock(tmp_path):
    # Two schedulers stand in for the two containers: neither can see the
    # other's sessions, so only the lock in the shared directory refuses.
    config = _config(host_slot_dir=str(tmp_path), host_max_sessions=4)

    async def scenario() -> None:
        first, second = Scheduler(EchoEngine, config), Scheduler(EchoEngine, config)
        await first.start()
        await second.start()
        try:
            session_id = await _create(first, "grant-a")
            with pytest.raises(Overloaded, match="per-key session limit reached"):
                await _create(second, "grant-a")
            await _create(second, "grant-b")
            await first.cancel(session_id)
            for _ in range(200):
                try:
                    await _create(second, "grant-a")
                    break
                except Overloaded:
                    await asyncio.sleep(0.01)
            else:
                pytest.fail("the ended session's key lock was never released")
        finally:
            await first.shutdown()
            await second.shutdown()
        # Released locks are unlinked, so one file per grant does not pile up.
        assert list((tmp_path / "keys").iterdir()) == []

    asyncio.run(scenario())


def test_operational_principals_are_never_limited_to_one_session(tmp_path):
    config = _config(host_slot_dir=str(tmp_path), host_max_sessions=4)

    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, config)
        await scheduler.start()
        try:
            for _ in range(2):
                await _create(scheduler, None, kind="static")
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())
