"""Fast admission and keepalive checks for the worker speaker-width boundary."""

from __future__ import annotations

import asyncio
import re

import pytest

from dicon_serve.service import server
from dicon_serve.service.config import ServiceConfig, resolve_max_speakers
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.errors import Overloaded
from dicon_serve.service.metrics import Metrics
from dicon_serve.service.protocol import Mode, SessionCreate
from dicon_serve.service.scheduler import Scheduler


def _config(max_speakers_per_session: int) -> ServiceConfig:
    return ServiceConfig(
        max_sessions=20,
        max_sortformer_sessions=20,
        max_speakers_per_session=max_speakers_per_session,
        max_asr_rows=20,
        max_asr_batch_rows=2,
        batch_wait_ms=1,
    )


async def _create(scheduler: Scheduler, speakers: int | str, mode: Mode = Mode.MT):
    return await scheduler.create(SessionCreate(mode=mode, expected_num_speakers=speakers))


def _counter(metrics: Metrics, name: str) -> float:
    match = re.search(rf"^dicon_{name}_total (\S+)$", metrics.render(), re.M)
    return float(match.group(1)) if match else 0.0


def test_default_speaker_cap_admits_auto_and_four_speakers():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config(4))
        await scheduler.start()
        try:
            await _create(scheduler, "auto")
            await _create(scheduler, 4)
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_speaker_cap_refuses_counts_above_it_and_auto():
    async def scenario() -> None:
        metrics = Metrics()
        scheduler = Scheduler(EchoEngine, _config(2), metrics)
        await scheduler.start()
        try:
            await _create(scheduler, 1)
            await _create(scheduler, 2)
            for speakers in (3, 4, "auto"):
                with pytest.raises(Overloaded, match="declared speaker count exceeds"):
                    await _create(scheduler, speakers)
            assert _counter(metrics, "session_rejections") == 3.0
            assert _counter(metrics, "speaker_width_rejections") == 3.0
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_target_speaker_mode_is_not_exempt_from_speaker_cap():
    async def scenario() -> None:
        scheduler = Scheduler(EchoEngine, _config(2))
        await scheduler.start()
        try:
            with pytest.raises(Overloaded, match="declared speaker count exceeds"):
                await _create(scheduler, 4, Mode.TS)
        finally:
            await scheduler.shutdown()

    asyncio.run(scenario())


def test_resolve_max_speakers_uses_measurements_and_explicit_override():
    assert resolve_max_speakers(2, None) == (2, None)
    assert resolve_max_speakers(4, None) == (4, None)
    # Width 8 is measured now: §18 sustained a 4-speaker session on an 8-core
    # worker, so it resolves to 4 with no warning.
    assert resolve_max_speakers(8, None) == (4, None)
    max_speakers, warning = resolve_max_speakers(16, None)
    assert max_speakers == 4
    assert warning is not None
    assert resolve_max_speakers(2, 4) == (4, None)


@pytest.mark.parametrize("max_speakers_per_session", (1, 2, 3, 4))
def test_service_config_accepts_supported_speaker_caps(max_speakers_per_session: int):
    assert (
        ServiceConfig(max_speakers_per_session=max_speakers_per_session).max_speakers_per_session
        == max_speakers_per_session
    )


@pytest.mark.parametrize("max_speakers_per_session", (0, 5))
def test_service_config_rejects_unsupported_speaker_caps(max_speakers_per_session: int):
    with pytest.raises(ValueError, match="max_speakers_per_session must be between 1 and 4"):
        ServiceConfig(max_speakers_per_session=max_speakers_per_session)


@pytest.mark.parametrize(
    ("environment", "expected"),
    (
        ({}, 60.0),
        ({"DICON_WS_PING_TIMEOUT_SECONDS": "75"}, 75.0),
    ),
)
def test_main_passes_configured_websocket_ping_timeout(monkeypatch, environment, expected):
    called = {}

    monkeypatch.setattr(server, "configure_logging", lambda _level: None)
    monkeypatch.setattr(server, "resolve_bind_host", lambda _env: "127.0.0.1")
    monkeypatch.setattr(server, "build_app_from_env", lambda: object())
    monkeypatch.setattr(server.uvicorn, "run", lambda *_args, **kwargs: called.update(kwargs))
    monkeypatch.delenv("DICON_WS_PING_TIMEOUT_SECONDS", raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    server.main()

    assert called["ws_ping_timeout"] == expected
    # sansio closes TCP before the client can answer the close frame (#240).
    assert called["ws"] == "websockets"


def test_eight_diarizer_slots_keep_four_asr_limit_and_admit_late_slot():
    import numpy as np

    from dicon_serve.service.speaker import SpeakerCountSelector

    selector = SpeakerCountSelector(
        "auto",
        n_slots=8,
        max_speakers=4,
        min_evidence_frames=1,
        release_frames=2,
        replacement_margin_frames=2,
    )
    first = np.zeros((2, 8), dtype=np.float32)
    first[:, :4] = 1
    assert selector.update(first) == (0, 1, 2, 3)
    later = np.zeros((2, 8), dtype=np.float32)
    later[:, [1, 2, 3, 7]] = 1
    assert selector.update(later) == (1, 2, 3, 7)
    with pytest.raises(ValueError, match="slot probabilities"):
        selector.update(np.zeros((1, 4)))
