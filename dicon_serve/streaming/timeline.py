"""Bounded absolute-offset audio and diarization frame rings."""

from __future__ import annotations

from collections import deque

import numpy as np


class FloatAudioRing:
    """Chunk deque indexed by absolute sample offsets."""

    def __init__(self) -> None:
        self._chunks: deque[np.ndarray] = deque()
        self.start = 0
        self.end = 0

    def append(self, audio: np.ndarray) -> None:
        value = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        if value.size:
            self._chunks.append(value)
            self.end += len(value)

    def slice(self, start: int, end: int) -> np.ndarray:
        if not self.start <= start <= end <= self.end:
            raise IndexError(f"audio [{start}:{end}] outside retained [{self.start}:{self.end}]")
        if start == end:
            return np.zeros(0, dtype=np.float32)
        pieces, cursor = [], self.start
        for chunk in self._chunks:
            chunk_end = cursor + len(chunk)
            if chunk_end > start and cursor < end:
                pieces.append(chunk[max(0, start - cursor) : min(len(chunk), end - cursor)])
            cursor = chunk_end
            if cursor >= end:
                break
        return pieces[0].copy() if len(pieces) == 1 else np.concatenate(pieces)

    def discard_before(self, offset: int) -> None:
        offset = min(max(offset, self.start), self.end)
        while self._chunks and self.start + len(self._chunks[0]) <= offset:
            self.start += len(self._chunks.popleft())
        if self._chunks and offset > self.start:
            drop = offset - self.start
            self._chunks[0] = self._chunks[0][drop:].copy()
            self.start = offset

    @property
    def samples(self) -> int:
        return self.end - self.start


class ProbabilityRing:
    """Sortformer probabilities indexed by absolute diarizer frame."""

    def __init__(self, slots: int = 4) -> None:
        self.slots = slots
        self._chunks: deque[np.ndarray] = deque()
        self.start = 0
        self.end = 0

    def append(self, probabilities: np.ndarray) -> tuple[int, int]:
        value = np.ascontiguousarray(probabilities, dtype=np.float32)
        if value.ndim != 2 or value.shape[1] != self.slots:
            raise ValueError(f"probabilities must be (T,{self.slots}), got {value.shape}")
        begin = self.end
        if len(value):
            self._chunks.append(value)
            self.end += len(value)
        return begin, self.end

    def slice(self, start: int, end: int) -> np.ndarray:
        if not self.start <= start <= end <= self.end:
            raise IndexError(f"frames [{start}:{end}] outside retained [{self.start}:{self.end}]")
        if start == end:
            return np.zeros((0, self.slots), dtype=np.float32)
        pieces, cursor = [], self.start
        for chunk in self._chunks:
            chunk_end = cursor + len(chunk)
            if chunk_end > start and cursor < end:
                pieces.append(chunk[max(0, start - cursor) : min(len(chunk), end - cursor)])
            cursor = chunk_end
            if cursor >= end:
                break
        return pieces[0].copy() if len(pieces) == 1 else np.concatenate(pieces)

    def discard_before(self, frame: int) -> None:
        frame = min(max(frame, self.start), self.end)
        while self._chunks and self.start + len(self._chunks[0]) <= frame:
            self.start += len(self._chunks.popleft())
        if self._chunks and frame > self.start:
            drop = frame - self.start
            self._chunks[0] = self._chunks[0][drop:].copy()
            self.start = frame
