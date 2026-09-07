import asyncio
import hashlib
import os
import time

import pytest

from dicon_serve.service.app import _authorize, _FailedAuthThrottle, create_app
from dicon_serve.service.auth_throttle import HostFailedAuthThrottle
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.errors import Unauthorized


def run(coro):
    return asyncio.run(coro)


class MissingKeyStore:
    async def verify(self, _authorization):
        return None


def test_failures_from_one_source_eventually_throttle_without_affecting_another():
    async def check():
        clock = [0.0]
        throttle = _FailedAuthThrottle(
            burst=2, refill_per_second=1.0, source_cap=10, idle_seconds=60, clock=lambda: clock[0]
        )
        config, store = ServiceConfig(), MissingKeyStore()
        for _ in range(2):
            with pytest.raises(Unauthorized, match=r"^authorization failed$"):
                await _authorize(config, "Bearer bad", store, throttle, "198.51.100.1")
        with pytest.raises(Unauthorized, match=r"^authorization failed$"):
            await _authorize(config, "Bearer another", store, throttle, "198.51.100.1")
        assert throttle.exhausted("198.51.100.1")
        with pytest.raises(Unauthorized, match=r"^authorization failed$"):
            await _authorize(config, "Bearer bad", store, throttle, "198.51.100.2")
        assert not throttle.exhausted("198.51.100.2")

    run(check())


def test_valid_static_credential_succeeds_from_a_throttled_source_and_uses_no_budget():
    async def check():
        clock = [0.0]
        throttle = _FailedAuthThrottle(
            burst=1, refill_per_second=1.0, source_cap=10, idle_seconds=60, clock=lambda: clock[0]
        )
        config, store = (
            ServiceConfig(auth_header="Bearer credential-long-enough"),
            MissingKeyStore(),
        )
        with pytest.raises(Unauthorized):
            await _authorize(config, "Bearer wrong", store, throttle, "198.51.100.1")
        assert throttle.exhausted("198.51.100.1")
        principal = await _authorize(
            config, "Bearer credential-long-enough", store, throttle, "198.51.100.1"
        )
        assert principal.kind == "static"
        assert throttle.exhausted("198.51.100.1")

    run(check())


def test_throttled_failure_is_indistinguishable_and_budget_refills():
    async def check():
        clock = [0.0]
        throttle = _FailedAuthThrottle(
            burst=1, refill_per_second=0.5, source_cap=10, idle_seconds=60, clock=lambda: clock[0]
        )
        config, store = ServiceConfig(), MissingKeyStore()
        messages = []
        for _ in range(2):
            with pytest.raises(Unauthorized) as excinfo:
                await _authorize(config, "Bearer bad", store, throttle, "198.51.100.1")
            messages.append(str(excinfo.value))
        assert messages == ["authorization failed", "authorization failed"]
        clock[0] = 2.0
        assert not throttle.exhausted("198.51.100.1")
        with pytest.raises(Unauthorized):
            await _authorize(config, "Bearer bad", store, throttle, "198.51.100.1")
        assert throttle.exhausted("198.51.100.1")

    run(check())


def test_tracked_sources_are_lru_bounded():
    throttle = _FailedAuthThrottle(
        burst=1, refill_per_second=1.0, source_cap=2, idle_seconds=60, clock=lambda: 0.0
    )
    for source in ("a", "b", "c"):
        throttle.record_failure(source)
    assert len(throttle._sources) == 2
    assert list(throttle._sources) == ["b", "c"]


def test_host_throttle_allows_exactly_the_burst_then_refuses(tmp_path):
    throttle = HostFailedAuthThrottle(str(tmp_path), burst=2, clock=lambda: 0.0)
    assert throttle.record_failure("source")
    assert throttle.record_failure("source")
    assert not throttle.record_failure("source")


def test_host_throttle_is_shared_by_separate_instances(tmp_path):
    first = HostFailedAuthThrottle(str(tmp_path), burst=2, clock=lambda: 0.0)
    second = HostFailedAuthThrottle(str(tmp_path), burst=2, clock=lambda: 0.0)
    assert first.record_failure("source")
    assert first.record_failure("source")
    assert second.exhausted("source")


def test_host_throttle_refills_and_never_exceeds_burst(tmp_path):
    clock = [0.0]
    throttle = HostFailedAuthThrottle(
        str(tmp_path), burst=2, refill_per_second=0.5, clock=lambda: clock[0]
    )
    assert throttle.record_failure("source")
    assert throttle.record_failure("source")
    clock[0] = 2.0
    assert throttle.record_failure("source")
    assert throttle.exhausted("source")
    clock[0] = 20.0
    assert throttle.record_failure("source")
    assert throttle.record_failure("source")
    assert not throttle.record_failure("source")


def test_host_throttle_does_not_create_state_for_unseen_source(tmp_path):
    throttle = HostFailedAuthThrottle(str(tmp_path))
    assert not throttle.exhausted("unseen")
    assert list(tmp_path.iterdir()) == []


def test_host_throttle_sources_have_separate_budgets(tmp_path):
    throttle = HostFailedAuthThrottle(str(tmp_path), burst=1, clock=lambda: 0.0)
    assert throttle.record_failure("one")
    assert throttle.exhausted("one")
    assert not throttle.exhausted("two")
    assert throttle.record_failure("two")


def test_host_throttle_future_timestamp_does_not_refill(tmp_path):
    throttle = HostFailedAuthThrottle(str(tmp_path), burst=2, clock=lambda: 5.0)
    path = tmp_path / hashlib.sha256(b"source").hexdigest()
    path.write_text("1.0 10.0\n", encoding="ascii")
    assert throttle.record_failure("source")
    assert not throttle.record_failure("source")


@pytest.mark.parametrize("contents", [b"", b"not a bucket"])
def test_host_throttle_recovers_from_corrupt_file(tmp_path, contents):
    throttle = HostFailedAuthThrottle(str(tmp_path), burst=1, clock=lambda: 0.0)
    path = tmp_path / hashlib.sha256(b"source").hexdigest()
    path.write_bytes(contents)
    assert throttle.record_failure("source")
    assert not throttle.record_failure("source")


def test_host_throttle_reaps_idle_files_and_caps_directory(tmp_path):
    clock = [0.0]
    throttle = HostFailedAuthThrottle(
        str(tmp_path), source_cap=2, idle_seconds=1.0, reap_interval=0.0, clock=lambda: clock[0]
    )
    assert throttle.record_failure("stale")
    stale = tmp_path / hashlib.sha256(b"stale").hexdigest()
    os.utime(stale, (time.time() - 2.0, time.time() - 2.0))
    assert throttle.record_failure("fresh")
    assert not stale.exists()
    assert throttle.record_failure("two")
    assert throttle.record_failure("three")
    throttle.exhausted("fresh")
    assert len(list(tmp_path.iterdir())) <= 2


def test_host_throttle_fails_open_when_store_is_unavailable(tmp_path, monkeypatch):
    throttle = HostFailedAuthThrottle(str(tmp_path))

    def unavailable(*_args, **_kwargs):
        raise OSError("unavailable")

    monkeypatch.setattr("dicon_serve.service.auth_throttle.os.open", unavailable)
    assert throttle.record_failure("source")
    assert not throttle.exhausted("source")


def test_create_app_selects_host_throttle_only_when_configured(tmp_path):
    shared = create_app(lambda: None, ServiceConfig(auth_throttle_dir=str(tmp_path)))
    local = create_app(lambda: None, ServiceConfig())
    assert isinstance(shared.state.auth_throttle, HostFailedAuthThrottle)
    assert isinstance(local.state.auth_throttle, _FailedAuthThrottle)


class RaisingKeyStore:
    """A key store that is down, not one that rejected a credential."""

    def __init__(self):
        self.calls = 0

    async def verify(self, _authorization):
        self.calls += 1
        raise RuntimeError("table unavailable")


def test_keystore_outage_does_not_spend_the_source_budget():
    """A store that raised never compared the credential, so it is not guessing.

    Charging these attempts let a Table outage lock out legitimate clients whose
    SDK retries: the bucket emptied during the outage and refilled at one token
    a second afterwards. Refusal is still immediate -- only the accounting is
    different.
    """

    async def check():
        clock = [0.0]
        throttle = _FailedAuthThrottle(
            burst=2, refill_per_second=1.0, source_cap=10, idle_seconds=60, clock=lambda: clock[0]
        )
        config, store = ServiceConfig(), RaisingKeyStore()
        for _ in range(5):
            with pytest.raises(Unauthorized, match=r"^authorization failed$"):
                await _authorize(config, "Bearer good", store, throttle, "198.51.100.9")
        # Five refusals, five verify attempts, and the bucket is untouched: a
        # burst of 2 would otherwise have been exhausted after the second.
        assert store.calls == 5
        assert not throttle.exhausted("198.51.100.9")

        # A store that merely returns None is a real failed credential and is
        # still charged, so this is not a blanket exemption.
        for _ in range(2):
            with pytest.raises(Unauthorized, match=r"^authorization failed$"):
                await _authorize(config, "Bearer bad", MissingKeyStore(), throttle, "198.51.100.9")
        assert throttle.exhausted("198.51.100.9")

    asyncio.run(check())
