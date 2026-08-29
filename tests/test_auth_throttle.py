import asyncio

import pytest

from dicon_serve.service.app import _FailedAuthThrottle, _authorize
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
        throttle = _FailedAuthThrottle(burst=2, refill_per_second=1.0,
                                       source_cap=10, idle_seconds=60,
                                       clock=lambda: clock[0])
        config, store = ServiceConfig(), MissingKeyStore()
        for _ in range(2):
            with pytest.raises(Unauthorized, match="^authorization failed$"):
                await _authorize(config, "Bearer bad", store, throttle, "198.51.100.1")
        with pytest.raises(Unauthorized, match="^authorization failed$"):
            await _authorize(config, "Bearer another", store, throttle, "198.51.100.1")
        assert throttle.exhausted("198.51.100.1")
        with pytest.raises(Unauthorized, match="^authorization failed$"):
            await _authorize(config, "Bearer bad", store, throttle, "198.51.100.2")
        assert not throttle.exhausted("198.51.100.2")
    run(check())


def test_valid_static_credential_succeeds_from_a_throttled_source_and_uses_no_budget():
    async def check():
        clock = [0.0]
        throttle = _FailedAuthThrottle(burst=1, refill_per_second=1.0,
                                       source_cap=10, idle_seconds=60,
                                       clock=lambda: clock[0])
        config, store = ServiceConfig(auth_header="Bearer credential-long-enough"), MissingKeyStore()
        with pytest.raises(Unauthorized):
            await _authorize(config, "Bearer wrong", store, throttle, "198.51.100.1")
        assert throttle.exhausted("198.51.100.1")
        principal = await _authorize(config, "Bearer credential-long-enough", store,
                                     throttle, "198.51.100.1")
        assert principal.kind == "static"
        assert throttle.exhausted("198.51.100.1")
    run(check())


def test_throttled_failure_is_indistinguishable_and_budget_refills():
    async def check():
        clock = [0.0]
        throttle = _FailedAuthThrottle(burst=1, refill_per_second=0.5,
                                       source_cap=10, idle_seconds=60,
                                       clock=lambda: clock[0])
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
    throttle = _FailedAuthThrottle(burst=1, refill_per_second=1.0,
                                   source_cap=2, idle_seconds=60, clock=lambda: 0.0)
    for source in ("a", "b", "c"):
        throttle.record_failure(source)
    assert len(throttle._sources) == 2
    assert list(throttle._sources) == ["b", "c"]
