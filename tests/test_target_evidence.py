"""The single target-speaker evidence gate and its cross-module invariants."""

from collections import deque

import numpy as np
import pytest

from dicon_serve.service import target_evidence
from dicon_serve.service.real_engine import RealEngineConfig
from dicon_serve.service.target_evidence import (
    first_active_frame,
    required_frames,
    update_activity_window,
    window_frames,
)


def test_required_frames_ceils_a_half_frame_up():
    assert required_frames(1.0) == 13
    assert required_frames(0.5) == 7
    assert required_frames(2.0) == 25


def test_required_frames_rejects_a_nonpositive_minimum():
    with pytest.raises(ValueError, match="positive"):
        required_frames(0.0)


def test_window_is_double_length_and_never_shorter_than_required():
    assert window_frames(13) == 26
    assert window_frames(1) == 2
    with pytest.raises(ValueError, match="positive"):
        window_frames(0)


def test_batch_and_streaming_forms_agree_frame_by_frame():
    generator = np.random.default_rng(20260915)
    for _ in range(200):
        active = generator.random(generator.integers(1, 80)) >= 0.5
        for required in (1, 5, 13, 25):
            activity: deque[bool] = deque()
            for index, value in enumerate(active):
                admitted = update_activity_window(activity, [value], required)
                assert admitted == (first_active_frame(active, required) == index)
                if admitted:
                    break


def test_chunked_streaming_matches_batch_admission():
    generator = np.random.default_rng(7)
    for _ in range(100):
        active = generator.random(generator.integers(1, 60)) >= 0.5
        required = int(generator.integers(1, 20))
        activity: deque[bool] = deque()
        admitted = False
        cursor = 0
        while cursor < len(active) and not admitted:
            width = int(generator.integers(1, 6))
            admitted = update_activity_window(activity, active[cursor : cursor + width], required)
            cursor += width
        assert admitted == (first_active_frame(active, required) is not None)


def test_frame_rate_matches_the_streaming_diarizer():
    from dicon_serve.streaming.diarizer import SORTFORMER_FRAME_HZ

    assert target_evidence.FRAME_HZ == SORTFORMER_FRAME_HZ


def test_engine_default_is_the_shared_minimum():
    field = RealEngineConfig.__dataclass_fields__["target_min_evidence_seconds"]
    assert field.default == target_evidence.DEFAULT_MIN_EVIDENCE_SECONDS
    assert required_frames(field.default) == 13
