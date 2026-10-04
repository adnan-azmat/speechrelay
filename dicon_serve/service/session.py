"""Session lifecycle with explicit legal transitions and bounded event state."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from dicon_serve.service.protocol import ExpectedSpeakerCount, Mode
from dicon_serve.service.turns import TurnLog


class SessionState(str, Enum):
    CREATED = "created"
    ENROLLING = "enrolling"
    READY = "ready"
    STREAMING = "streaming"
    FLUSHING = "flushing"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"

    @property
    def terminal(self) -> bool:
        return self in {self.COMPLETED, self.CANCELLED, self.FAILED}


_ALLOWED = {
    SessionState.CREATED: {
        SessionState.ENROLLING,
        SessionState.READY,
        SessionState.CANCELLED,
        SessionState.FAILED,
    },
    SessionState.ENROLLING: {SessionState.READY, SessionState.CANCELLED, SessionState.FAILED},
    SessionState.READY: {SessionState.STREAMING, SessionState.CANCELLED, SessionState.FAILED},
    SessionState.STREAMING: {SessionState.FLUSHING, SessionState.CANCELLED, SessionState.FAILED},
    SessionState.FLUSHING: {SessionState.COMPLETED, SessionState.CANCELLED, SessionState.FAILED},
    SessionState.COMPLETED: set(),
    SessionState.CANCELLED: set(),
    SessionState.FAILED: set(),
}


@dataclass
class Session:
    session_id: str
    request_id: str
    mode: Mode
    expected_num_speakers: ExpectedSpeakerCount
    state: SessionState = SessionState.CREATED
    created_monotonic: float = field(default_factory=time.monotonic)
    last_activity_monotonic: float = field(default_factory=time.monotonic)
    stream_started_monotonic: float | None = None
    flush_started_monotonic: float | None = None
    first_partial_monotonic: float | None = None
    audio_samples: int = 0
    queued_audio_samples: int = 0
    # Audio the engine actually consumed; only `release_audio` advances it.
    # Billing and quota charge this, never `audio_samples`, which counts audio
    # ACCEPTED at admission. It is its own counter rather than accepted minus
    # queued because a cancel, a shutdown or a failed batch zeroes the queue,
    # and the difference would then charge the dropped audio as processed (#281).
    # Non-decreasing, which keeps the usage journal's max-per-session
    # aggregation idempotent.
    processed_audio_samples: int = 0
    active_rows: int = 0
    enrolled: bool = False
    event_seq: int = 0
    slow_consumer: bool = False
    partials_coalesced: int = 0
    backend_state: Any = None
    # SR-098 same-instance resume. Set while the transport is gone and nobody
    # has reattached yet; the session survives the grace window instead of
    # being cancelled at disconnect. Not a lifecycle state on purpose: it is
    # transport bookkeeping, never visible in the client-facing protocol.
    detached_monotonic: float | None = None
    key_id: str | None = None
    project_id: str | None = None
    principal_kind: str = "anonymous"
    # "playground" or "api". Decides whose storage prefix recorded content
    # lands in; project_id cannot, because playground keys carry the
    # organization's Playground project for usage attribution (#103).
    storage_surface: str = "api"
    quota_audio_seconds: float | None = None
    quota_consumed_at_admission: float = 0.0
    quota_warned: bool = False
    # Default-off content capture. These are set only after engine.open()
    # succeeds and all worker-side gates have been resolved.
    store_content: bool = False
    content_retention_seconds: int = 0
    # The conversation stored beside the finals (#268); set with store_content.
    turns: TurnLog | None = None
    # Same-instance reattach retains this accumulating total. Cross-instance
    # resume (#66) is not solved here, so it is outside this dedupe guarantee.
    usage_record_seq: int = 0
    usage_last_checkpoint_samples: int = 0
    usage_last_writeback_samples: int = 0

    def transition(self, target: SessionState) -> None:
        if target not in _ALLOWED[self.state]:
            raise ValueError(f"illegal session transition {self.state.value} -> {target.value}")
        self.state = target
        self.last_activity_monotonic = time.monotonic()

    def touch(self) -> None:
        self.last_activity_monotonic = time.monotonic()

    def mark_detached(self, now: float) -> None:
        """Record that the transport is gone and the grace window has begun."""
        self.detached_monotonic = now

    def clear_detached(self) -> None:
        self.detached_monotonic = None

    def detached_beyond_grace(self, now: float, grace_seconds: float) -> bool:
        """Whether an unreattached, detached session may now be cancelled."""
        return self.detached_monotonic is not None and now - self.detached_monotonic > grace_seconds

    def next_event_seq(self) -> int:
        seq = self.event_seq
        self.event_seq += 1
        return seq

    def reserve_audio(self, samples: int, *, max_total: int, max_queued: int) -> None:
        if self.state is not SessionState.STREAMING:
            raise ValueError(f"audio is not accepted while session is {self.state.value}")
        if samples <= 0:
            raise ValueError("audio chunks must not be empty")
        if self.audio_samples + samples > max_total:
            raise ValueError("session audio-duration limit exceeded")
        if self.queued_audio_samples + samples > max_queued:
            raise BufferError("session audio queue is full")
        self.audio_samples += samples
        self.queued_audio_samples += samples
        self.touch()

    def release_audio(self, samples: int) -> None:
        if not 0 <= samples <= self.queued_audio_samples:
            raise RuntimeError("audio queue accounting underflow")
        self.queued_audio_samples -= samples
        self.processed_audio_samples += samples
