"""Typed operational limits for one inference worker."""

from __future__ import annotations

from dataclasses import dataclass


# The credential is a shared secret presented verbatim as the `Authorization`
# header, and the worker rate-limits nothing: a rejected guess costs an attacker
# one TCP connection. So the *secret* — the header value minus an optional
# scheme word such as `Bearer ` — has to be long enough that online guessing is
# hopeless. Sixteen characters is the floor: drawn from a mixed 62-character
# alphabet that is ~95 bits, which is past any online-guessing horizon, while
# still being short enough to paste into a systemd unit by hand. It is a LENGTH
# floor and nothing more; a sixteen-character English phrase still makes a bad
# credential, and issuance that guarantees entropy is SR-021.
_MIN_AUTH_SECRET_CHARS = 16


def validate_auth_credential(value: str) -> None:
    """Reject a credential the worker could never accept, or one too weak to hold.

    Two failure modes, both cheap to catch at configuration time and expensive
    to diagnose against a running worker:

    * **Unpresentable.** Starlette decodes request headers as latin-1 while the
      configured value arrives from the environment already decoded as a
      ``str``. The two maps differ above 0x7F, so a credential containing any
      non-ASCII character can never be presented: the worker would reject 100%
      of callers while looking correctly configured. Control characters and
      surrounding whitespace are unpresentable for the same reason — HTTP
      forbids CR/LF inside a field value and strips the optional whitespace
      around it. All of these fail *closed*, so they are availability bugs
      rather than holes, but there is no reason to ship one.
    * **Too weak.** See ``_MIN_AUTH_SECRET_CHARS`` above.

    Raises ``ValueError`` naming the problem and never the value.
    """
    if value != value.strip():
        raise ValueError("auth_header must not begin or end with whitespace: "
                         "HTTP strips it around a field value, so such a "
                         "credential can never be presented (DICON_AUTH_HEADER)")
    if not value.isascii():
        raise ValueError("auth_header must be ASCII: a non-ASCII credential can "
                         "never be presented, because request headers arrive "
                         "latin-1-decoded (DICON_AUTH_HEADER)")
    if any(character < " " or character == "\x7f" for character in value):
        raise ValueError("auth_header must not contain control characters "
                         "(DICON_AUTH_HEADER)")
    # "Bearer <token>" carries no secrecy in the scheme word, so measure only
    # what follows it. A value with no space is entirely secret.
    secret = value.rsplit(" ", 1)[-1]
    if len(secret) < _MIN_AUTH_SECRET_CHARS:
        raise ValueError(
            f"auth_header is too weak: the secret must be at least "
            f"{_MIN_AUTH_SECRET_CHARS} characters after any scheme prefix such "
            f'as "Bearer ". Nothing rate-limits a failed authorization '
            f"(DICON_AUTH_HEADER)")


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
        if self.auth_header is not None:
            validate_auth_credential(self.auth_header)

    @property
    def max_chunk_samples(self) -> int:
        return int(self.max_chunk_seconds * self.sample_rate)

    @property
    def max_queued_audio_samples(self) -> int:
        return int(self.max_queued_audio_seconds * self.sample_rate)
