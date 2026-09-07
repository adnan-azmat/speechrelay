"""Model-owner interface used by the scheduler and lightweight test engine."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from dicon_serve.service.session import Session


@dataclass(frozen=True)
class AudioWork:
    session_id: str
    audio: np.ndarray
    final: bool = False


@dataclass(frozen=True)
class EngineEvent:
    kind: str
    payload: dict = field(default_factory=dict)


class InferenceEngine(Protocol):
    """All methods run on the scheduler's sole model-owner thread."""

    def metadata(self) -> dict: ...
    def warmup(self) -> None: ...
    def open(self, session: Session) -> None: ...
    def enroll(self, session: Session, audio: np.ndarray) -> None: ...
    def process(self, work: Sequence[AudioWork]) -> dict[str, list[EngineEvent]]: ...
    def metrics(self) -> dict[str, float]: ...
    def cancel(self, session_id: str) -> None: ...
    def close(self) -> None: ...


class EchoEngine:
    """Deterministic non-model engine for service and scheduler tests."""

    def __init__(self) -> None:
        self.sessions: dict[str, int] = {}
        self.batches: list[tuple[str, ...]] = []
        self.cancelled: set[str] = set()

    def metadata(self) -> dict:
        return {"backend": "echo", "model_loaded": True}

    def warmup(self) -> None:
        return None

    def open(self, session: Session) -> None:
        self.sessions[session.session_id] = 0

    def enroll(self, session: Session, audio: np.ndarray) -> None:
        if len(audio) < 1600:
            raise ValueError("enrollment must contain at least 0.1 seconds")

    def process(self, work: Sequence[AudioWork]) -> dict[str, list[EngineEvent]]:
        self.batches.append(tuple(item.session_id for item in work))
        result: dict[str, list[EngineEvent]] = {}
        for item in work:
            self.sessions[item.session_id] += len(item.audio)
            seconds = self.sessions[item.session_id] / 16_000
            events = [
                EngineEvent(
                    "partial",
                    {
                        "speaker": "target" if item.session_id.endswith("t") else "speaker_0",
                        "text": f"audio {seconds:.2f}s",
                        "revision": self.sessions[item.session_id],
                        "stable_prefix_words": 1,
                        "audio_end_s": seconds,
                        "_internal_probe": "must not cross the API boundary",
                    },
                )
            ]
            if item.final:
                events.extend(
                    (
                        EngineEvent(
                            "final",
                            {
                                "speaker": "target"
                                if item.session_id.endswith("t")
                                else "speaker_0",
                                "text": f"audio {seconds:.2f}s",
                                "start_s": 0.0,
                                "end_s": seconds,
                                "_internal_probe": object(),
                            },
                        ),
                        EngineEvent(
                            "completed", {"audio_seconds": seconds, "reason": "end_of_stream"}
                        ),
                    )
                )
            result[item.session_id] = events
        return result

    def metrics(self) -> dict[str, float]:
        return {"engine_sessions": float(len(self.sessions))}

    def cancel(self, session_id: str) -> None:
        self.cancelled.add(session_id)
        self.sessions.pop(session_id, None)

    def close(self) -> None:
        self.sessions.clear()
