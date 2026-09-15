"""The one target-speaker evidence gate, shared by the engine and its harnesses.

The live engine and the offline TS scripts must apply the same admission rule.
#111 found three formulations in the field: a cumulative count in the accuracy
harness, a rolling ``12 in 24`` in the engine, and a rolling ``13 in 26`` in the
docs. The canonical rule is a hard :data:`THRESHOLD` on the primed slot's
activity, :func:`required_frames` active frames in a rolling double-length
window, and it is defined here once.

The frame rate is duplicated from ``dicon_serve.streaming.diarizer`` so this
module stays importable without torch; ``tests/test_target_evidence.py`` pins
the two together.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable

#: Sortformer emits one frame per 80 ms.
FRAME_HZ = 12.5

#: Slot activity is a hard threshold everywhere; soft masks only reach FDDT.
THRESHOLD = 0.5

#: Default configured minimum target evidence, in seconds.
DEFAULT_MIN_EVIDENCE_SECONDS = 1.0


def required_frames(
    min_evidence_seconds: float = DEFAULT_MIN_EVIDENCE_SECONDS,
    frame_hz: float = FRAME_HZ,
) -> int:
    """Active frames that satisfy ``min_evidence_seconds`` of target evidence.

    Ceiling, not truncation: 1.0 s at 12.5 frames/s is 12.5 frames and 12 frames
    cover only 0.96 s, so ``int`` would admit one frame below the configured
    minimum.  It also avoids ``round``'s half-to-even turning 12.5 into 12.
    """
    if min_evidence_seconds <= 0:
        raise ValueError("target evidence seconds must be positive")
    return math.ceil(min_evidence_seconds * frame_hz)


def window_frames(required: int) -> int:
    """Bounded rolling window; sparse leakage cannot accumulate indefinitely."""
    if required < 1:
        raise ValueError("required evidence frames must be positive")
    return max(required, 2 * required)


def first_active_frame(active: Iterable[bool], required: int) -> int | None:
    """First 0-based frame whose rolling window holds ``required`` active frames.

    Batch form of :func:`update_activity_window`, used by the offline harness,
    sweep and prefill screen.  Both compute the same boolean admission over a
    whole trace, so ``0.5 / 13`` reproduces the engine on a recorded dump.
    """
    window = window_frames(required)
    recent: deque[bool] = deque(maxlen=window)
    total = 0
    for index, value in enumerate(active):
        if len(recent) == window:
            total -= recent[0]
        value = bool(value)
        recent.append(value)
        total += value
        if total >= required:
            return index
    return None


def update_activity_window(activity: deque[bool], values: Iterable[bool], required: int) -> bool:
    """Streaming form of the gate: append frames, return whether it now admits.

    Evaluates after each frame, not once per call, so a chunked engine step
    cannot skip a transient window that the batch form would find.  The
    two forms must agree on a whole trace for ``0.5 / 13`` to reproduce the
    engine from a recorded dump.
    """
    window = window_frames(required)
    while len(activity) > window:
        activity.popleft()
    total = sum(activity)
    admitted = total >= required
    for value in values:
        if len(activity) == window:
            total -= activity.popleft()
        value = bool(value)
        activity.append(value)
        total += value
        if total >= required:
            admitted = True
    return admitted
