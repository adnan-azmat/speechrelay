"""Measured worker-width and speaker-cap admission defaults."""

import pytest

from dicon_serve.service import server
from dicon_serve.service.config import (
    MEASURED_MAX_SESSIONS,
    resolve_max_sessions,
    resolve_max_speakers,
)


@pytest.mark.parametrize(
    ("threads", "speakers", "expected"),
    [(*pair, value) for pair, value in MEASURED_MAX_SESSIONS.items()],
)
def test_measured_capacity_pairs_resolve_without_warning(threads, speakers, expected):
    assert resolve_max_sessions(threads, None, speakers) == (expected, None)


def test_unmeasured_capacity_pair_uses_legacy_default_with_warning():
    sessions, warning = resolve_max_sessions(16, None, 4)

    assert sessions == 4
    assert warning is not None
    assert "worker width 16" in warning
    assert "speaker cap 4" in warning


def test_explicit_max_sessions_wins_for_unmeasured_pair_without_warning():
    assert resolve_max_sessions(16, 7, 4) == (7, None)


def test_eight_core_capacity_depends_on_resolved_speaker_cap():
    assert resolve_max_sessions(8, None, 2) == (3, None)
    assert resolve_max_sessions(8, None, 4) == (1, None)


def test_eight_core_speaker_cap_is_measured():
    assert resolve_max_speakers(8, None) == (4, None)


def test_shipped_four_core_four_speaker_fleet_is_unchanged():
    assert resolve_max_sessions(4, None, 4) == (1, None)


def test_server_resolves_speakers_before_sessions(monkeypatch):
    captured = {}
    monkeypatch.setenv("DICON_ASR_ENGINE", "dicon")
    monkeypatch.setenv("DICON_PREQUANT_ARTIFACT", "/tmp/prequant.pt")
    monkeypatch.setenv("DICON_THREADS", "8")
    monkeypatch.setenv("DICON_MAX_SPEAKERS_PER_SESSION", "2")
    monkeypatch.delenv("DICON_MAX_SESSIONS", raising=False)
    monkeypatch.setattr(
        server,
        "create_app",
        lambda _engine_factory, config, _key_store: captured.setdefault("config", config),
    )

    server.build_app_from_env()

    assert captured["config"].max_speakers_per_session == 2
    assert captured["config"].max_sessions == 3
