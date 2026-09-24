"""Production slot admission plus an offline matching-screen policy."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from dicon_serve.service.protocol import ExpectedSpeakerCount


@dataclass
class SlotEvidence:
    speech_frames: int = 0
    consecutive_off: int = 0
    admitted: bool = False
    last_active_frame: int = -1


class SpeakerCountSelector:
    """Stable downstream slot selection; it does not constrain Sortformer.

    Slots earn admission through accumulated speech. At a fixed expected count,
    already admitted identities are retained unless an unadmitted slot exceeds
    the weakest admitted slot by ``replacement_margin_frames`` and the weakest
    slot has also been inactive long enough. This preserves short early turns
    while allowing a real late speaker to replace a spurious slot.
    """

    def __init__(
        self,
        expected: ExpectedSpeakerCount,
        *,
        min_evidence_frames: int = 13,
        release_frames: int = 125,
        replacement_margin_frames: int = 38,
        threshold: float = 0.5,
        slots: int = 4,
    ):
        self.expected = expected
        self.min_evidence_frames = min_evidence_frames
        self.release_frames = release_frames
        self.replacement_margin_frames = replacement_margin_frames
        self.threshold = threshold
        self.slots = [SlotEvidence() for _ in range(slots)]
        self.frame_index = 0

    def update(self, probabilities: np.ndarray) -> tuple[int, ...]:
        probs = np.asarray(probabilities, dtype=np.float32)
        if probs.ndim != 2 or probs.shape[1] != len(self.slots):
            raise ValueError(
                f"slot probabilities must have the configured slot count, got {probs.shape}"
            )
        for row in probs:
            for slot, value in enumerate(row):
                evidence = self.slots[slot]
                if value >= self.threshold:
                    evidence.speech_frames += 1
                    evidence.consecutive_off = 0
                    evidence.last_active_frame = self.frame_index
                else:
                    evidence.consecutive_off += 1
            self.frame_index += 1
        self._select()
        return self.selected

    @property
    def selected(self) -> tuple[int, ...]:
        return tuple(i for i, evidence in enumerate(self.slots) if evidence.admitted)

    def _select(self) -> None:
        eligible = [
            i for i, e in enumerate(self.slots) if e.speech_frames >= self.min_evidence_frames
        ]
        if self.expected == "auto":
            for i in eligible:
                self.slots[i].admitted = True
            return

        limit = int(self.expected)
        admitted = [i for i in eligible if self.slots[i].admitted]
        for i in sorted(
            (x for x in eligible if x not in admitted),
            key=lambda x: (-self.slots[x].speech_frames, x),
        ):
            if len(admitted) < limit:
                self.slots[i].admitted = True
                admitted.append(i)
                continue
            weakest = min(admitted, key=lambda x: (self.slots[x].speech_frames, -x))
            old, new = self.slots[weakest], self.slots[i]
            if (
                old.consecutive_off >= self.release_frames
                and new.speech_frames >= old.speech_frames + self.replacement_margin_frames
            ):
                old.admitted = False
                new.admitted = True
                admitted.remove(weakest)
                admitted.append(i)


@dataclass
class TargetMatch:
    slot: int | None = None
    confidence: float | None = None
    locked: bool = False
    updates: int = 0


class TargetSlotMatcher:
    """Offline cosine matcher used only by the rejected cache-profile screen.

    Production TS-ASR uses enrollment-prefilled arrival-order state, not this
    class. Keeping the small deterministic policy makes the rejected experiment
    reproducible without adding acoustic-profile work to the serving hot path.
    """

    def __init__(
        self,
        enrollment_embedding: np.ndarray,
        *,
        accept: float = 0.55,
        reject: float = 0.40,
        margin: float = 0.08,
        lock_updates: int = 2,
        rematch_updates: int = 3,
    ):
        vector = np.asarray(enrollment_embedding, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vector))
        if not np.isfinite(vector).all() or norm <= 0:
            raise ValueError("enrollment embedding must be finite and non-zero")
        if not -1 <= reject <= accept <= 1:
            raise ValueError("matching thresholds must satisfy -1 <= reject <= accept <= 1")
        self.enrollment = vector / norm
        self.accept = accept
        self.reject = reject
        self.margin = margin
        self.lock_updates = lock_updates
        self.rematch_updates = rematch_updates
        self.result = TargetMatch()
        self._candidate: int | None = None
        self._candidate_updates = 0
        self._bad_updates = 0

    def update(self, candidates: dict[int, np.ndarray]) -> TargetMatch:
        scores = {slot: self._cosine(embedding) for slot, embedding in candidates.items()}
        if not scores:
            return self.result
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        best_slot, best = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else -1.0

        if self.result.locked:
            current = scores.get(self.result.slot, -1.0)
            if current < self.reject or (
                best_slot != self.result.slot and best - current >= self.margin
            ):
                self._bad_updates += 1
            else:
                self._bad_updates = 0
                self.result.confidence = current
                self.result.updates += 1
            if self._bad_updates < self.rematch_updates:
                return self.result
            self.result = TargetMatch()
            self._candidate = None
            self._candidate_updates = 0
            self._bad_updates = 0

        acceptable = best >= self.accept and best - second >= self.margin
        if not acceptable:
            self._candidate = None
            self._candidate_updates = 0
            self.result.confidence = best
            self.result.updates += 1
            return self.result
        if best_slot == self._candidate:
            self._candidate_updates += 1
        else:
            self._candidate = best_slot
            self._candidate_updates = 1
        self.result = TargetMatch(
            slot=best_slot,
            confidence=best,
            locked=self._candidate_updates >= self.lock_updates,
            updates=self.result.updates + 1,
        )
        return self.result

    def _cosine(self, embedding: np.ndarray) -> float:
        vector = np.asarray(embedding, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vector))
        if not np.isfinite(vector).all() or norm <= 0 or vector.shape != self.enrollment.shape:
            return -1.0
        return float(np.dot(self.enrollment, vector / norm))
