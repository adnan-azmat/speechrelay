"""Versioned public protocol models.

Binary WebSocket messages are little-endian signed 16-bit mono PCM chunks.
JSON messages use the tagged models below. Server events carry a monotonically
increasing ``seq`` within a session. By default a dropped transport still loses
the session; when the operator enables same-instance resume (SR-098), a client
may reattach to the SAME worker and receive every event after the last ``seq``
it holds. Cross-instance resume does not exist.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    computed_field,
    field_validator,
)

PROTOCOL_VERSION = "1.0"

# The only periods stored content can have: each maps to a blob lifecycle tier
# (content_ship.TIERS) and is a choice control lists. Any other value would be
# recorded but never shipped, shown to its owner or expired by tier (#239).
RETENTION_TIERS_SECONDS = (604800, 2592000, 7776000)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Mode(str, Enum):
    MT = "mt_asr"
    TS = "ts_asr"


ExpectedSpeakerCount = Literal["auto", 1, 2, 3, 4]
LifecycleState = Literal[
    "created",
    "enrolling",
    "ready",
    "streaming",
    "flushing",
    "completed",
    "cancelled",
    "failed",
]


class AudioFormat(StrictModel):
    encoding: Literal["pcm_s16le"] = "pcm_s16le"
    sample_rate: Literal[16000] = 16000
    channels: Literal[1] = 1


class SessionCreate(StrictModel):
    protocol_version: Literal["1.0"] = PROTOCOL_VERSION
    mode: Mode
    audio_format: AudioFormat = Field(default_factory=AudioFormat)
    expected_num_speakers: ExpectedSpeakerCount = "auto"
    client_request_id: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$"
    )
    # Content retention is explicitly opt-in.  Absent (including malformed
    # input rejected by the strict model) must never enable recording.
    store_content: StrictBool | None = None
    retention_seconds: int | None = None

    @field_validator("retention_seconds")
    @classmethod
    def _known_retention(cls, value: int | None) -> int | None:
        # Zero or less keeps its meaning of "do not record".
        if value is not None and value > 0 and value not in RETENTION_TIERS_SECONDS:
            raise ValueError("retention_seconds must be 604800, 2592000 or 7776000")
        return value


class WebSocketSessionCreate(SessionCreate):
    type: Literal["session.create"] = "session.create"


class HeatSessionCreate(SessionCreate):
    expected_num_speakers: Literal["auto", 1, 2, 3, 4, 5, 6, 7, 8] = "auto"


class HeatWebSocketSessionCreate(HeatSessionCreate):
    type: Literal["session.create"] = "session.create"


class SessionAccepted(StrictModel):
    session_id: str
    request_id: str
    protocol_version: str = PROTOCOL_VERSION
    state: LifecycleState
    websocket_url: str
    enrollment_required: bool


class WebSocketSessionAccepted(SessionAccepted):
    type: Literal["session.accepted"] = "session.accepted"


class HandshakeError(StrictModel):
    type: Literal["error"] = "error"
    protocol_version: str = PROTOCOL_VERSION
    # `forbidden` joins the set with entitlement enforcement (#87): on
    # /v1/stream the mode and speaker count arrive in the first client
    # message, so an entitlement refusal can only be reported here. It is
    # already a published code in the cross-repo contract's
    # `public_error_codes`; the omission was this model's, not the API's.
    code: Literal["validation", "overload", "not_ready", "internal", "forbidden"]
    message: str
    retryable: bool = False


class EnrollmentSubmit(StrictModel):
    type: Literal["enrollment.submit"] = "enrollment.submit"
    audio_b64: str = Field(min_length=1)
    audio_format: AudioFormat = Field(default_factory=AudioFormat)


class StreamStart(StrictModel):
    type: Literal["stream.start"] = "stream.start"


class AudioChunk(StrictModel):
    type: Literal["audio.chunk"] = "audio.chunk"
    audio_b64: str = Field(min_length=1)


class StreamEnd(StrictModel):
    type: Literal["stream.end"] = "stream.end"


class Cancel(StrictModel):
    type: Literal["session.cancel"] = "session.cancel"
    reason: str | None = Field(default=None, max_length=256)


class Ping(StrictModel):
    type: Literal["ping"] = "ping"


ClientMessage = Annotated[
    EnrollmentSubmit | StreamStart | AudioChunk | StreamEnd | Cancel | Ping,
    Field(discriminator="type"),
]


class EventBase(StrictModel):
    type: str
    session_id: str
    request_id: str
    seq: int = Field(ge=0)


class StateEvent(EventBase):
    type: Literal["session.state"] = "session.state"
    state: LifecycleState


class PartialTranscript(EventBase):
    """An append-only delta, not the transcript so far.

    `stable_prefix_words` is how many committed words the receiver should
    already hold; `appended` extends that prefix and `open_word` replaces the
    previously advertised in-flight word. A receiver whose committed count does
    not equal `stable_prefix_words` has missed a partial under backpressure and
    should render a gap until `transcript.final` repairs it.
    """

    type: Literal["transcript.partial"] = "transcript.partial"
    speaker: str
    revision: int = Field(ge=0)
    stable_prefix_words: int = Field(ge=0)
    appended: list[str] = Field(default_factory=list)
    open_word: str = ""
    audio_end_s: float = Field(ge=0)


class FinalTranscript(EventBase):
    type: Literal["transcript.final"] = "transcript.final"
    speaker: str
    text: str
    start_s: float = Field(ge=0)
    end_s: float = Field(ge=0)
    target_confidence: float | None = Field(default=None, ge=-1, le=1)


class SpeakerUpdate(EventBase):
    type: Literal["speaker.update"] = "speaker.update"
    slot: int | None = Field(default=None, ge=0, le=7)
    speaker: str
    status: Literal["candidate", "admitted", "suppressed", "target_locked", "target_not_found"]
    confidence: float | None = Field(default=None, ge=-1, le=1)


class Completed(EventBase):
    type: Literal["session.completed"] = "session.completed"
    audio_seconds: float = Field(ge=0)
    reason: Literal["end_of_stream", "cancelled", "timeout", "failed"]


class ErrorEvent(EventBase):
    type: Literal["error"] = "error"
    # `conflict` (added SR-098) reports a resume refusal for a session another
    # live transport already holds. Additive; older clients treat it as any
    # other terminal error.
    code: Literal["validation", "overload", "not_ready", "not_found", "conflict", "internal"]
    message: str
    retryable: bool = False


class Pong(EventBase):
    type: Literal["pong"] = "pong"


class DrainNotice(EventBase):
    """Sent once per live session when the worker begins an intentional drain.

    A client that receives this knows the worker is rolling and can finish or
    reconnect deliberately; the transport is closed with WebSocket close code
    1001 at the end of the drain window. An abrupt teardown (SIGKILL, host
    loss) can never deliver this event or any close frame.
    """

    type: Literal["drain.notice"] = "drain.notice"


class SessionResumed(EventBase):
    """Acknowledge a successful reattach, sent after the replayed events.

    ``replayed_events`` is exactly how many buffered events with ``seq``
    strictly greater than the presented ``last_seq`` were delivered ahead of
    this event. The ack carries the next ``seq``, so delivery order remains
    monotonically increasing across the whole session.
    """

    type: Literal["session.resumed"] = "session.resumed"
    replayed_events: int = Field(ge=0)


class QuotaWarning(EventBase):
    type: Literal["quota.warning"] = "quota.warning"
    quota_audio_seconds: float = Field(ge=0)
    consumed_audio_seconds: float = Field(ge=0)
    grace_audio_seconds: float = Field(ge=0)


ServerEvent = (
    StateEvent
    | PartialTranscript
    | FinalTranscript
    | SpeakerUpdate
    | Completed
    | ErrorEvent
    | Pong
    | DrainNotice
    | SessionResumed
    | QuotaWarning
)


class MetadataResponse(StrictModel):
    service: str
    service_version: str
    protocol_version: str
    ready: bool
    draining: bool
    # Security posture, not an engine internal: false means `_authorize()` is a
    # no-op and every route here is open to whoever can reach this address.
    # The `dicon_auth_configured` gauge on /metrics carries the same fact.
    auth_configured: bool
    model: dict
    limits: dict


class HealthResponse(StrictModel):
    status: Literal["ok"] = "ok"


class ReadyResponse(StrictModel):
    ready: bool
    reason: str | None = None

    @computed_field(alias="ApplicationHealthState")
    @property
    def application_health_state(self) -> Literal["Healthy", "Unhealthy"]:
        return "Healthy" if self.ready else "Unhealthy"
