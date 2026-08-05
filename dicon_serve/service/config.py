"""Typed operational limits for one inference worker."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ServiceConfig:
    protocol_version: str = "1.0"
    sample_rate: int = 16_000
    max_sessions: int = 4
    max_sortformer_sessions: int = 4
    max_asr_rows: int = 16
    # Dynamic-int8 activation scaling is cohort-dependent. Only a two-row
    # forward passed the full paired corpus gate; admission remains separate.
    max_asr_batch_rows: int = 2
    # Enrollment and prefill are serialized by the sole model owner. The
    # measured 16-core profile keeps only one TS session inside its latency SLO.
    max_enrolled_asr_rows: int = 1
    max_sessions_with_enrollment: int = 1
    max_pending_sessions: int = 8
    max_audio_seconds: float = 3_600.0
    max_enrollment_seconds: float = 12.0
    max_chunk_seconds: float = 2.0
    max_queued_audio_seconds: float = 8.0
    max_pending_events: int = 128
    idle_timeout_seconds: float = 30.0
    batch_wait_ms: float = 8.0
    drain_timeout_seconds: float = 45.0
    auth_header: str | None = None

    def __post_init__(self) -> None:
        positive = {
            "max_sessions": self.max_sessions,
            "max_sortformer_sessions": self.max_sortformer_sessions,
            "max_asr_rows": self.max_asr_rows,
            "max_asr_batch_rows": self.max_asr_batch_rows,
            "max_enrolled_asr_rows": self.max_enrolled_asr_rows,
            "max_sessions_with_enrollment": self.max_sessions_with_enrollment,
            "max_pending_sessions": self.max_pending_sessions,
            "max_audio_seconds": self.max_audio_seconds,
            "max_enrollment_seconds": self.max_enrollment_seconds,
            "max_chunk_seconds": self.max_chunk_seconds,
            "max_queued_audio_seconds": self.max_queued_audio_seconds,
            "max_pending_events": self.max_pending_events,
            "idle_timeout_seconds": self.idle_timeout_seconds,
            "batch_wait_ms": self.batch_wait_ms,
            "drain_timeout_seconds": self.drain_timeout_seconds,
        }
        bad = [name for name, value in positive.items() if value <= 0]
        if bad:
            raise ValueError(f"service limits must be positive: {', '.join(bad)}")
        if self.sample_rate != 16_000:
            raise ValueError("the loaded checkpoints require 16 kHz audio")
        if self.max_enrolled_asr_rows > self.max_asr_rows:
            raise ValueError("max_enrolled_asr_rows cannot exceed max_asr_rows")
        if self.max_asr_batch_rows > self.max_asr_rows:
            raise ValueError("max_asr_batch_rows cannot exceed max_asr_rows")

    @property
    def max_chunk_samples(self) -> int:
        return int(self.max_chunk_seconds * self.sample_rate)

    @property
    def max_queued_audio_samples(self) -> int:
        return int(self.max_queued_audio_seconds * self.sample_rate)
