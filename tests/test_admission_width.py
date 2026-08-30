"""Measured worker-width admission defaults."""

import pytest

from dicon_serve.service.config import resolve_max_sessions


def test_explicit_max_sessions_wins_without_warning():
    assert resolve_max_sessions(2, 7, 2) == (7, None)


@pytest.mark.parametrize(("threads", "speakers", "expected"), [(2, 2, 1), (4, 4, 1)])
def test_measured_worker_width_resolves_without_warning(threads, speakers, expected):
    assert resolve_max_sessions(threads, None, speakers) == (expected, None)


def test_unmeasured_worker_width_uses_legacy_default_with_warning():
    sessions, warning = resolve_max_sessions(16, None, 4)

    assert sessions == 4
    assert warning is not None
