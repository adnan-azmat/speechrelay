"""Conservative ownership lookup for words decoded from reused HEAT streams."""

import math

import numpy as np


def word_owner(owners, start, end, frame_seconds=0.08, lookback_seconds=0.0, first_frame=0):
    """Most common owner in word interval, optionally bridge a preceding gap.

    A tie is ambiguous and stays unknown. Gap fallback only looks backwards,
    is bounded, and never replaces a conflicting owner observed within a word.
    first_frame is the global frame index of owners[0]; times stay global.
    This does not validate ASR timestamps or diarizer speaker identities.
    """
    if not all(math.isfinite(v) for v in (start, end, frame_seconds, lookback_seconds)):
        raise ValueError("non-finite attribution time")
    if end < start or frame_seconds <= 0 or lookback_seconds < 0:
        raise ValueError("invalid attribution interval")
    if type(first_frame) is not int or first_frame < 0:
        raise ValueError("invalid ownership timeline origin")
    owners = np.asarray(owners)
    if owners.ndim != 1:
        raise ValueError("expected one ownership timeline")
    a = max(0, math.floor(start / frame_seconds) - first_frame)
    b = max(a + 1, math.ceil(end / frame_seconds) - first_frame)
    present = owners[a:b]
    present = present[present >= 0]
    if len(present):
        values, counts = np.unique(present, return_counts=True)
        winners = values[counts == counts.max()]
        return int(winners[0]) if len(winners) == 1 else -1
    if lookback_seconds:
        first = max(0, math.ceil((start - lookback_seconds) / frame_seconds) - first_frame)
        previous = owners[first : min(a, len(owners))]
        previous = previous[previous >= 0]
        if len(previous):
            return int(previous[-1])
    return -1
