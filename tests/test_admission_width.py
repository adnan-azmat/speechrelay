"""Measured worker-width admission defaults."""

import pytest

from dicon_serve.service.config import resolve_max_asr_rows, resolve_max_sessions


def test_explicit_max_sessions_wins_without_warning():
    assert resolve_max_sessions(2, 7, 2) == (7, None)


@pytest.mark.parametrize(("threads", "speakers", "expected"), [(2, 2, 1), (4, 4, 1)])
def test_measured_worker_width_resolves_without_warning(threads, speakers, expected):
    assert resolve_max_sessions(threads, None, speakers) == (expected, None)


def test_unmeasured_worker_width_uses_legacy_default_with_warning():
    sessions, warning = resolve_max_sessions(16, None, 4)

    assert sessions == 4
    assert warning is not None


def test_asr_rows_derive_from_measured_admission_caps():
    assert resolve_max_asr_rows(8, None, 3, 2) == (6, None)


def test_asr_rows_preserve_legacy_default_on_unmeasured_width():
    assert resolve_max_asr_rows(16, None, 4, 4) == (16, None)


def test_unreachable_configured_asr_rows_warn_without_changing_the_cap():
    rows, warning = resolve_max_asr_rows(8, 16, 3, 2)

    assert rows == 16
    assert warning is not None
    assert "6" in warning


def test_deliberately_tighter_configured_asr_rows_do_not_warn():
    assert resolve_max_asr_rows(8, 4, 3, 2) == (4, None)
