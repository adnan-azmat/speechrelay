"""Fast unit tests for scripts/make_multitalker_clip.py.

Pure placement maths and synthetic numpy audio only: no corpus, no soundfile,
no network, no sleeps. The module is imported by path because scripts/ is not
a package.
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from make_multitalker_clip import (  # noqa: E402
    ENROLLMENT_SECONDS,
    PEAK_TARGET,
    Turn,
    build_enrollment,
    max_simultaneous_speakers,
    measured_overlap_ratio,
    plan_turns,
    render_mix,
    validate_speaker_count,
)


def _duration_pools(
    n_speakers: int = 4,
    n_utterances: int = 12,
    seed: int = 7,
) -> list[list[float]]:
    """Durations that stay within a factor of two of each other.

    The pairwise-overlap design keeps at most two turns active provided no
    utterance is more than ``(1 - r) / r`` times longer than the one before
    it; keeping the pools mild tests that design rather than its edge case.
    """
    rng = random.Random(seed)
    return [
        [rng.uniform(3.0, 6.0) for _ in range(n_utterances)]
        for _ in range(n_speakers)
    ]


def _max_active_by_interval(turns: list[Turn]) -> int:
    """Peak turn concurrency, re-derived by probing between boundaries."""
    bounds = sorted({turn.start_s for turn in turns} | {turn.end_s for turn in turns})
    peak = 0
    for lo, hi in zip(bounds, bounds[1:]):
        mid = (lo + hi) / 2
        peak = max(
            peak, sum(1 for turn in turns if turn.start_s <= mid < turn.end_s)
        )
    return peak


def test_plan_turns_is_deterministic():
    pools = _duration_pools()
    assert plan_turns(pools, 150.0, 0.2) == plan_turns(pools, 150.0, 0.2)


def test_timeline_reaches_requested_seconds():
    for seconds in (1.0, 150.0, 500.0):
        turns = plan_turns(_duration_pools(), seconds, 0.2)
        assert turns[0].start_s == 0.0
        assert turns[-1].end_s >= seconds


def test_speaker_lists_cycle_when_exhausted():
    turns = plan_turns([[2.0, 3.0]], 21.0, 0.0)
    assert [turn.utterance_index for turn in turns] == [0, 1, 0, 1, 0, 1, 0, 1, 0]
    assert all(turn.speaker_index == 0 for turn in turns)


def test_speakers_take_turns_in_round_robin():
    turns = plan_turns([[1.0], [2.0], [3.0], [4.0]], 25.0, 0.0)
    assert [turn.speaker_index for turn in turns] == [
        turn_index % 4 for turn_index in range(len(turns))
    ]


def test_zero_overlap_ratio_leaves_no_overlap():
    turns = plan_turns(_duration_pools(), 150.0, 0.0)
    for earlier, later in zip(turns, turns[1:]):
        assert earlier.end_s <= later.start_s + 1e-9
    assert measured_overlap_ratio(turns, 150.0) == 0.0


def test_default_overlap_ratio_is_partial():
    turns = plan_turns(_duration_pools(), 150.0, 0.2)
    ratio = measured_overlap_ratio(turns, 150.0)
    assert 0.0 < ratio < 0.5


def test_at_most_two_turns_active_at_any_instant():
    turns = plan_turns(_duration_pools(), 300.0, 0.2)
    assert _max_active_by_interval(turns) <= 2
    assert max_simultaneous_speakers(turns) <= 2


def test_sweep_sees_three_turns_when_a_duration_jumps():
    # Documented edge case: an utterance more than (1 - r) / r times longer
    # than the previous one (here 10x at r = 0.2) pulls its start back past
    # the turn two back, so the sidecar must record the measured value.
    turns = plan_turns([[5.0], [1.0], [10.0]], 12.0, 0.2)
    assert _max_active_by_interval(turns) == 3
    assert max_simultaneous_speakers(turns) == 3


def test_measured_overlap_ratio_counts_only_the_clipped_region():
    turns = [Turn(0, 0, 0.0, 10.0), Turn(1, 0, 8.0, 20.0)]
    assert measured_overlap_ratio(turns, 10.0) == pytest.approx(0.2)


def test_measured_overlap_ratio_treats_touching_turns_as_disjoint():
    turns = [Turn(0, 0, 0.0, 5.0), Turn(1, 0, 5.0, 10.0)]
    assert measured_overlap_ratio(turns, 10.0) == 0.0
    assert max_simultaneous_speakers(turns) == 1


def test_render_mix_length_and_peak():
    turns = plan_turns([[1.0], [1.0]], 3.0, 0.0)
    tracks = [np.full(16_000, 0.1) for _ in turns]
    mix = render_mix(tracks, turns, 3.0, 16_000)
    assert mix.shape == (int(round(3.0 * 16_000)),)
    assert mix.dtype == np.float64
    assert abs(float(np.max(np.abs(mix))) - 0.89) <= 1e-6


def test_render_mix_scales_each_track_to_the_rms_target():
    # Two disjoint tracks 500x apart in raw amplitude must land at the same
    # level once RMS-scaled: without scaling the quiet half would stay quiet.
    turns = [Turn(0, 0, 0.0, 1.0), Turn(1, 0, 1.0, 2.0)]
    tracks = [np.full(16_000, 0.5), np.full(16_000, 0.001)]
    mix = render_mix(tracks, turns, 2.0, 16_000)
    assert float(mix[:16_000].mean()) == pytest.approx(0.89)
    assert float(mix[16_000:].mean()) == pytest.approx(0.89)


def test_render_mix_rejects_an_all_silent_mix():
    turns = plan_turns([[1.0]], 1.0, 0.0)
    with pytest.raises(SystemExit) as excinfo:
        render_mix([np.zeros(16_000)], turns, 1.0, 16_000)
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit) as excinfo:
        render_mix([], [], 1.0, 16_000)
    assert excinfo.value.code == 2


def test_render_mix_skips_a_silent_track_but_keeps_the_rest():
    turns = [Turn(0, 0, 0.0, 1.0), Turn(1, 0, 1.0, 2.0)]
    tracks = [np.zeros(16_000), np.full(16_000, 0.2)]
    mix = render_mix(tracks, turns, 2.0, 16_000)
    assert float(np.max(np.abs(mix[:16_000]))) == 0.0
    assert float(np.max(np.abs(mix[16_000:]))) == pytest.approx(0.89)


def test_plan_turns_rejects_degenerate_inputs():
    with pytest.raises(ValueError):
        plan_turns([], 10.0, 0.2)
    with pytest.raises(ValueError):
        plan_turns([[]], 10.0, 0.2)
    with pytest.raises(ValueError):
        plan_turns([[0.0]], 10.0, 0.2)
    with pytest.raises(ValueError):
        plan_turns([[float("inf")]], 10.0, 0.2)
    with pytest.raises(ValueError):
        plan_turns([[1.0]], 0.0, 0.2)
    with pytest.raises(ValueError):
        plan_turns([[1.0]], 10.0, 1.0)


@pytest.mark.parametrize("bad", [0, 5, -1, 4.0, "4", True])
def test_speaker_count_outside_1_to_4_is_rejected(bad):
    with pytest.raises(ValueError):
        validate_speaker_count(bad)


def test_speaker_count_accepts_the_valid_range():
    assert [validate_speaker_count(n) for n in (1, 2, 3, 4)] == [1, 2, 3, 4]


def test_build_enrollment_length_long_input():
    # 12.0 s at 16 kHz is 192 000 samples; longer input must be truncated.
    long_tracks = [np.full(100_000, 0.3), np.full(100_000, 0.2)]
    out = build_enrollment(long_tracks, ENROLLMENT_SECONDS, 16_000)
    assert out.shape == (int(round(12.0 * 16_000)),)


def test_build_enrollment_length_short_input_cycles():
    # Much shorter than 12 s — must cycle, not zero-pad.
    short_track = np.full(8_000, 0.3)  # 0.5 s
    out = build_enrollment([short_track], ENROLLMENT_SECONDS, 16_000)
    assert out.shape == (int(round(12.0 * 16_000)),)
    # Zero-padding would leave silence beyond the first piece; cycling does
    # not — the second chunk must be non-zero and equal to the first.
    assert float(np.max(np.abs(out[8_000:16_000]))) > 1e-9
    # Single-track cycling repeats verbatim (up to peak scaling).
    assert np.allclose(out[:8_000], out[8_000:16_000])


def test_build_enrollment_peak_is_peak_target():
    tracks = [np.full(16_000, 0.15), np.full(16_000, 0.4)]
    out = build_enrollment(tracks, ENROLLMENT_SECONDS, 16_000)
    assert abs(float(np.max(np.abs(out))) - PEAK_TARGET) <= 1e-6


def test_build_enrollment_is_deterministic():
    tracks = [np.random.RandomState(0).randn(16_000) * 0.1]
    a = build_enrollment(tracks, ENROLLMENT_SECONDS, 16_000)
    b = build_enrollment(tracks, ENROLLMENT_SECONDS, 16_000)
    assert np.array_equal(a, b)


def test_build_enrollment_all_silent_raises():
    with pytest.raises((ValueError, SystemExit)):
        build_enrollment([np.zeros(16_000)], ENROLLMENT_SECONDS, 16_000)
    with pytest.raises((ValueError, SystemExit)):
        build_enrollment([np.zeros(100), np.zeros(200)], ENROLLMENT_SECONDS, 16_000)


def test_enrollment_seconds_pinned_to_twelve():
    # 12 s is the Sortformer 192-frame prefill gate; shorter misses it and
    # costs 3x on TS setup (0.251 s -> 0.750 s).
    assert ENROLLMENT_SECONDS == 12.0
