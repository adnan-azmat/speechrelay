"""Causal HEAT research routing, preserving speaker ownership and overflow.

Input is already committed binary diarizer activity, (frames, speakers).
This router never sees future utterance endpoints. It is not a diarizer, word
attributor, or a drop-in serving adapter. A trained ASR must learn changes of
speaker within a recognition stream, and overflow frames must not be hidden.
"""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class RoutedActivity:
    activity: np.ndarray  # (frames, streams), binary
    owners: np.ndarray  # (frames, streams), diarizer slot or -1 when inactive
    overflow: np.ndarray  # (frames, speakers), active speakers without a stream


class CausalActivityRouter:
    """Keep continuing speakers in place; reuse idle streams with continuity.

    Speaker slots must already have stable meaning across input chunks.
    Reset this object between meetings. Overflow has an explicit output rather
    than silently mixing two simultaneously active speakers into one target.
    """

    def __init__(self, num_speakers: int, num_streams: int, assignment="first_free"):
        if type(num_speakers) is not int or type(num_streams) is not int:
            raise ValueError("speaker and stream counts must be integers")
        if num_speakers < 1 or num_streams < 1:
            raise ValueError("speaker and stream counts must be positive")
        if assignment not in {"first_free", "least_recent"}:
            raise ValueError("unknown stream assignment policy")
        self.assignment = assignment
        self.num_speakers = num_speakers
        self.num_streams = num_streams
        self.reset()

    def reset(self):
        self._clock = 0
        self._last_used = np.full(self.num_streams, -1, dtype=np.int64)
        self._owners = np.full(self.num_streams, -1, dtype=np.int64)
        self._last_stream = np.full(self.num_speakers, -1, dtype=np.int64)

    def push(self, activity) -> RoutedActivity:
        activity = np.asarray(activity)
        if activity.ndim != 2 or activity.shape[1] != self.num_speakers:
            raise ValueError("expected (frames, num_speakers) activity")
        if not np.isin(activity, [0, 1]).all():
            raise ValueError("router requires committed binary activity")
        activity = activity.astype(bool, copy=False)
        owners = np.full((len(activity), self.num_streams), -1, dtype=np.int64)
        overflow = np.zeros_like(activity, dtype=bool)
        for t, active in enumerate(activity):
            # Release only speakers that have become inactive. Never displace
            # a continuing speaker because a lower-numbered speaker arrives.
            for stream, speaker in enumerate(self._owners):
                if speaker >= 0 and not active[speaker]:
                    self._owners[stream] = -1
            assigned = set(self._owners[self._owners >= 0].tolist())
            arrivals = [int(s) for s in np.flatnonzero(active) if int(s) not in assigned]
            free = set(np.flatnonzero(self._owners < 0).tolist())
            # Give returning speakers first use of their last stream when
            # available; simultaneous ties are deterministic by speaker slot.
            for speaker in arrivals:
                preferred = int(self._last_stream[speaker])
                if preferred in free:
                    self._owners[preferred] = speaker
                    free.remove(preferred)
                    assigned.add(speaker)
            for speaker in arrivals:
                if speaker in assigned:
                    continue
                if not free:
                    overflow[t, speaker] = True
                    continue
                stream = (
                    min(free, key=lambda s: (self._last_used[s], s))
                    if self.assignment == "least_recent"
                    else min(free)
                )
                free.remove(stream)
                self._owners[stream] = speaker
                self._last_stream[speaker] = stream
            self._last_used[self._owners >= 0] = self._clock
            self._clock += 1
            owners[t] = self._owners
        return RoutedActivity((owners >= 0).astype(np.float32), owners, overflow)
