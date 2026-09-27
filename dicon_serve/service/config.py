"""Typed operational limits for one inference worker."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from ipaddress import IPv4Network, IPv6Network, ip_network

# The credential is a shared secret presented verbatim as the `Authorization`
# header, and the worker rate-limits nothing: a rejected guess costs an attacker
# one TCP connection. So the *secret* — the header value minus an optional
# scheme word such as `Bearer ` — has to be long enough that online guessing is
# hopeless. Sixteen characters is the floor: drawn from a mixed 62-character
# alphabet that is ~95 bits, which is past any online-guessing horizon, while
# still being short enough to paste into a systemd unit by hand. It is a LENGTH
# floor and nothing more; a sixteen-character English phrase still makes a bad
# credential. Issued SR-021 keys have their own 160-bit entropy invariant in
# ``service.keystore``; this validation remains for static fleet credentials.
_MIN_AUTH_SECRET_CHARS = 16


# (worker cores, worker speaker cap) -> sustained concurrent sessions PER WORKER.
# ONLY measured points appear here; capacity is never extrapolated -- see
# CLAUDE.md "Measurement discipline".
#
# (2, 2) is not a proven general production point: a per-worker cap only holds
# at a measured FLEET layout. 8x2 put exactly one 2-speaker session on each
# worker and every worker fell below realtime (§23). 8x2 is not a measured fleet
# layout for this cap, and 2-core workers are not a supported production layout
# at 900 s. Keep this entry rather than falling through to the legacy 4.
MEASURED_MAX_SESSIONS: dict[tuple[int, int], int] = {
    (2, 2): 1,  # §16 at 120 s
    (4, 2): 1,  # §19, 4x4 with four 2-speaker sessions, FLAT, 61.0% host CPU
    (4, 4): 1,  # §18, 4x4 with four 4-speaker sessions, FLAT, 81.5% host CPU
    # (8, 2): 3 is measured by §25's production-path 600 s repeat: nginx split
    # four sessions 3+1 and the three-session worker was FLAT (p50 2.278 /
    # 2.267 / 2.267 s beside 1.718 s; combined slope -2.084e-04). §23's
    # separate six-session arm used an easier 0.243-overlap clip on a bare host
    # with no tunnel; it agrees on three per worker but is not this entry's basis.
    # This is per-worker; MEASURED_HOST_MAX_SESSIONS and #58's slot budget bound
    # the HOST total. It was briefly 2 as a proxy for four / two workers; a
    # (cores, speaker cap) key cannot express co-tenancy and under-admits uneven nginx splits.
    (8, 2): 3,
    (8, 4): 1,  # §18, 2x8 with two 4-speaker sessions, FLAT, 48.5% host CPU
}


def resolve_max_sessions(
    threads: int, configured: int | None, speakers: int
) -> tuple[int, str | None]:
    """Resolve admission capacity from an explicit setting or measured point."""
    if configured is not None:
        return configured, None
    if (threads, speakers) in MEASURED_MAX_SESSIONS:
        return MEASURED_MAX_SESSIONS[(threads, speakers)], None
    return 4, (
        f"worker width {threads} with speaker cap {speakers} has no measured "
        "capacity point; using the "
        "legacy DICON_MAX_SESSIONS default of 4, which may over-admit"
    )


# Measured 2026-09-05 on one F16als_v6 (instanceCount=1) through the production
# path: Cloudflare edge -> cloudflared -> nginx least_conn -> two 8-thread
# workers. 321.055 s of concatenated Libri2Mix 2-speaker audio.
# Four concurrent sessions were FLAT at 300 s (slope -2.598e-04, per-session
# p50 1.908 / 1.939 / 1.924 / 1.912 s) and FLAT again on a 600 s repeat (slope
# -2.084e-04). Five was marginal (+1.401e-03) and six was below realtime
# (+1.103e-02, p50 up to 4.35 s).
# On the 600 s repeat the four served sessions were distributed 3+1 by nginx and
# the worker carrying THREE was still FLAT. That is the reason this budget is
# per HOST and not per worker: three on one worker is fine, a host total above
# four is not. ONLY measured points appear here. Capacity in this project is
# never extrapolated.
MEASURED_HOST_MAX_SESSIONS: dict[tuple[int, int, int], int] = {
    (2, 8, 2): 4,
}


def resolve_host_max_sessions(
    workers_per_vm: int | None,
    threads: int,
    speakers: int,
    configured: int | None,
) -> tuple[int | None, str | None]:
    """Resolve a host ceiling only from an explicit setting or measured layout."""
    if configured is not None:
        return configured, None
    if (
        workers_per_vm is not None
        and (workers_per_vm, threads, speakers) in MEASURED_HOST_MAX_SESSIONS
    ):
        return MEASURED_HOST_MAX_SESSIONS[(workers_per_vm, threads, speakers)], None
    return None, (
        f"host layout workers_per_vm={workers_per_vm}, threads={threads}, "
        f"speakers={speakers} has no measured host capacity point; "
        "no host session budget is enforced"
    )


# A 2-core worker sustained a 2-speaker session and collapsed on 4-speaker
# audio (#51, AMD sr-mt-01, 2026-08-30); a 4-core worker served four 4-speaker
# sessions at MARGINAL. Three speakers is unmeasured at both widths. ONLY
# measured widths appear here because capacity in this project is never
# extrapolated.
MEASURED_MAX_SPEAKERS: dict[int, int] = {2: 2, 4: 4, 8: 4}


def resolve_max_speakers(threads: int, configured: int | None) -> tuple[int, str | None]:
    """Resolve speaker-width capacity from an explicit setting or measured width."""
    if configured is not None:
        return configured, None
    if threads in MEASURED_MAX_SPEAKERS:
        return MEASURED_MAX_SPEAKERS[threads], None
    return 4, (
        f"worker width {threads} has no measured speaker cap; using the "
        "legacy permissive cap of 4, which is unmeasured"
    )


def resolve_max_asr_rows(
    threads: int,
    configured: int | None,
    max_sessions: int,
    max_speakers: int,
) -> tuple[int, str | None]:
    """Resolve ASR rows from admission caps without inventing a capacity point.

    ``Scheduler._create`` reserves ``expected_num_speakers`` rows for an MT
    session and four for ``auto``; both are bounded by ``max_speakers``. A TS
    session reserves exactly one row, so no admissible session mix can reserve
    more than ``max_sessions * max_speakers`` rows. Where no measured width is
    available, the existing resolvers yield 4 * 4 = 16, preserving the legacy
    default; this only tightens the default at an already measured point.
    """
    reachable_ceiling = max_sessions * max_speakers
    if configured is None:
        return reachable_ceiling, None
    if configured > reachable_ceiling:
        warning = (
            f"worker width {threads} with session cap {max_sessions} and "
            f"speaker cap {max_speakers} has configured ASR-row cap {configured} "
            f"above reachable ceiling {reachable_ceiling}; "
            "the configured cap never binds"
        )
        return configured, warning
    return configured, None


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
        raise ValueError(
            "auth_header must not begin or end with whitespace: "
            "HTTP strips it around a field value, so such a "
            "credential can never be presented (DICON_AUTH_HEADER)"
        )
    if not value.isascii():
        raise ValueError(
            "auth_header must be ASCII: a non-ASCII credential can "
            "never be presented, because request headers arrive "
            "latin-1-decoded (DICON_AUTH_HEADER)"
        )
    if any(character < " " or character == "\x7f" for character in value):
        raise ValueError("auth_header must not contain control characters (DICON_AUTH_HEADER)")
    # "Bearer <token>" carries no secrecy in the scheme word, so measure only
    # what follows it. A value with no space is entirely secret.
    secret = value.rsplit(" ", 1)[-1]
    if len(secret) < _MIN_AUTH_SECRET_CHARS:
        raise ValueError(
            f"auth_header is too weak: the secret must be at least "
            f"{_MIN_AUTH_SECRET_CHARS} characters after any scheme prefix such "
            f'as "Bearer ". Nothing rate-limits a failed authorization '
            f"(DICON_AUTH_HEADER)"
        )


@dataclass(frozen=True)
class ServiceConfig:
    protocol_version: str = "1.0"
    sample_rate: int = 16_000
    max_sessions: int = 4
    max_sortformer_sessions: int = 4
    max_speakers_per_session: int = 4
    max_asr_rows: int = 16
    # Dynamic-int8 activation scaling is cohort-dependent. Only a two-row
    # forward passed the full paired corpus gate; admission remains separate.
    max_asr_batch_rows: int = 2
    # Enrollment and prefill are serialized by the sole model owner. The
    # measured 16-core profile keeps only one TS session inside its latency SLO.
    max_enrolled_asr_rows: int = 1
    max_sessions_with_enrollment: int = 1
    # Per-key admission ceiling (issue #29, SR-032). None means no per-key cap,
    # which is the historical behaviour and stays the default: a fleet running
    # one static credential must not start refusing itself. This is a
    # PER-WORKER cap -- a worker cannot see sessions held on other workers, so
    # it bounds what one key can occupy HERE, not across the fleet.
    max_sessions_per_key: int | None = None
    # PER-HOST budget shared by co-tenant worker processes through advisory
    # locks on a shared directory, distinct from per-process `max_sessions`.
    # BOTH must be set for it to do anything; default OFF preserves local and
    # undeployed workers exactly as before.
    host_max_sessions: int | None = None
    host_slot_dir: str | None = None
    # A chosen policy value, not a measurement: after a key crosses its quota,
    # one running session may process up to this multiple before cancellation.
    quota_grace_multiplier: float = 1.25
    max_pending_sessions: int = 8
    max_audio_seconds: float = 3_600.0
    max_enrollment_seconds: float = 12.0
    max_chunk_seconds: float = 2.0
    max_queued_audio_seconds: float = 8.0
    max_pending_events: int = 128
    idle_timeout_seconds: float = 30.0
    batch_wait_ms: float = 8.0
    drain_timeout_seconds: float = 45.0
    # Durable, local-only accounting is deliberately opt-in until a deployment
    # has provisioned a sensitive volume for key identifiers.
    #
    # Writes happen on a dedicated writer thread behind a bounded queue, so a
    # stalled filesystem costs dropped records rather than blocking the single
    # model-owning scheduler thread. Both failure modes are counted as
    # `usage_records_dropped`: a write error, and a queue too full to accept.
    #
    # The file is unbounded: no rotation, no size cap. Provision rotation
    # externally; the only in-process signal of a full disk is
    # `usage_records_dropped` incrementing after writes have already failed.
    usage_checkpoint_seconds: float = 60.0
    quota_writeback_seconds: float = 60.0
    usage_journal_path: str | None = None
    # Local content spooling is an explicit worker-level opt-in. The owner fixed
    # Off / 7 / 30 / 90 on 2026-09-07: a 90-day cap and 30-day default. These
    # numbers are published on live legal pages, so they cannot change here alone.
    content_spool_path: str | None = None
    content_max_retention_seconds: int = 7776000
    content_default_retention_seconds: int = 2592000
    # SR-098 same-instance resume. DEFAULT OFF deliberately: a session that
    # outlives its transport keeps holding its worker slot, and this repo's
    # capacity model is one session per two physical cores — a grace window
    # that is on by default would let dropped transports silently consume
    # admission capacity, and nothing in the fast tier can measure that (no
    # model, no audio). Enable after a slow-tier or real-host run.
    resume_enabled: bool = False
    # Bounded by COUNT, not bytes or seconds: replay state must have a hard
    # ceiling regardless of event size.
    resume_buffer_events: int = 256
    resume_grace_seconds: float = 10.0
    # One credential, the historical single-value form. `auth_headers` is the
    # multi-value form a credential FILE produces; set one or the other, never
    # both. Read `accepted_auth_headers` — never these two fields — when
    # deciding whether auth is configured or what a caller may present.
    auth_header: str | None = None
    auth_headers: tuple[str, ...] = ()
    # This deliberately exists beside, rather than within, uvicorn's proxy
    # header configuration. It selects a failed-auth throttle key only; it must
    # never rewrite the ASGI peer used by the unauthenticated drain exemption.
    throttle_trusted_peers: str | None = None
    throttle_client_header: str | None = None
    # Unset is per worker process; set is per host, never per fleet.
    auth_throttle_dir: str | None = None
    throttle_trusted_networks: tuple[IPv4Network | IPv6Network, ...] = field(init=False, repr=False)
    asr_engine: str = "dicon"
    heat4_artifact: str | None = None
    heat4_precision: str = "fp32"

    def __post_init__(self) -> None:
        if self.asr_engine not in {"dicon", "heat4"}:
            raise ValueError("asr_engine must be dicon or heat4")
        if self.asr_engine == "heat4" and not self.heat4_artifact:
            raise ValueError("heat4_artifact is required for heat4")
        if self.asr_engine == "heat4" and self.max_asr_batch_rows > 2:
            raise ValueError("heat4 supports at most two rows per ASR batch")
        if self.heat4_precision not in {"fp32", "int8"}:
            raise ValueError("heat4_precision must be fp32 or int8")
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
            "usage_checkpoint_seconds": self.usage_checkpoint_seconds,
            "content_max_retention_seconds": self.content_max_retention_seconds,
            "content_default_retention_seconds": self.content_default_retention_seconds,
            "resume_buffer_events": self.resume_buffer_events,
            "resume_grace_seconds": self.resume_grace_seconds,
        }
        bad = [name for name, value in positive.items() if value <= 0]
        if bad:
            raise ValueError(f"service limits must be positive: {', '.join(bad)}")
        if self.max_sessions_per_key is not None and self.max_sessions_per_key <= 0:
            raise ValueError("max_sessions_per_key must be positive when set")
        if self.host_max_sessions is not None and self.host_max_sessions <= 0:
            raise ValueError("host_max_sessions must be positive when set")
        if self.host_slot_dir is not None and self.host_max_sessions is None:
            raise ValueError("a host slot directory without a budget enforces nothing")
        if self.host_max_sessions is not None and self.host_slot_dir is None:
            raise ValueError(
                "a host budget with no shared directory cannot be shared with a co-tenant"
            )
        if self.quota_grace_multiplier < 1.0:
            raise ValueError("quota_grace_multiplier must be at least 1.0")
        if self.quota_writeback_seconds < 0:
            raise ValueError("quota_writeback_seconds must not be negative")
        if self.content_max_retention_seconds <= 0:
            raise ValueError("content_max_retention_seconds must be positive")
        if self.content_default_retention_seconds <= 0:
            raise ValueError("content_default_retention_seconds must be positive")
        if (
            type(self.max_speakers_per_session) is not int
            or not 1 <= self.max_speakers_per_session <= self.speaker_identity_limit
        ):
            raise ValueError(
                f"max_speakers_per_session must be between 1 and {self.speaker_identity_limit}"
            )
        if self.sample_rate != 16_000:
            raise ValueError("the loaded checkpoints require 16 kHz audio")
        if self.max_enrolled_asr_rows > self.max_asr_rows:
            raise ValueError("max_enrolled_asr_rows cannot exceed max_asr_rows")
        if self.max_asr_batch_rows > self.max_asr_rows:
            raise ValueError("max_asr_batch_rows cannot exceed max_asr_rows")
        if self.auth_header is not None and self.auth_headers:
            raise ValueError(
                "set auth_header or auth_headers, not both: two "
                "credential sources cannot both be authoritative"
            )
        if self.auth_header is not None:
            validate_auth_credential(self.auth_header)
        for credential in self.auth_headers:
            validate_auth_credential(credential)
        trusted_peers = (self.throttle_trusted_peers or "").strip()
        client_header = (self.throttle_client_header or "").strip()
        object.__setattr__(self, "throttle_trusted_peers", trusted_peers or None)
        object.__setattr__(self, "throttle_client_header", client_header or None)
        networks = []
        for entry in trusted_peers.split(",") if trusted_peers else ():
            try:
                networks.append(ip_network(entry.strip(), strict=False))
            except ValueError as exc:
                raise ValueError(
                    f"invalid DICON_THROTTLE_TRUSTED_PEERS entry: {entry.strip()!r}"
                ) from exc
        object.__setattr__(self, "throttle_trusted_networks", tuple(networks))

    @property
    def speaker_identity_limit(self) -> int:
        return 8 if self.asr_engine == "heat4" else 4

    @property
    def accepted_auth_headers(self) -> tuple[str, ...]:
        """Every credential this worker accepts; empty means auth is a no-op.

        Several are accepted at once so a credential can be rotated with no
        401s: add the new value, roll the fleet, move clients over, remove the
        old value, roll again. A single static value behind an L4 load balancer
        guarantees client-visible failures for the whole rotation window,
        because the two halves of the fleet disagree about what is valid.
        """
        if self.auth_headers:
            return self.auth_headers
        return () if self.auth_header is None else (self.auth_header,)

    @property
    def max_chunk_samples(self) -> int:
        return int(self.max_chunk_seconds * self.sample_rate)

    @property
    def max_queued_audio_samples(self) -> int:
        return int(self.max_queued_audio_seconds * self.sample_rate)


RESUME_ENV = "DICON_SESSION_RESUME"
RESUME_BUFFER_ENV = "DICON_RESUME_BUFFER_EVENTS"
RESUME_GRACE_ENV = "DICON_RESUME_GRACE_SECONDS"


def _env_truthy(value: str | None) -> bool:
    return value is not None and value.strip().lower() in {"1", "true", "yes", "on"}


def resume_config_from_env(env: Mapping[str, str]) -> dict:
    """Parse the SR-098 resume env knobs into ``ServiceConfig`` keyword args.

    Everything defaults to the off switch: an unset or falsy
    ``DICON_SESSION_RESUME`` yields an empty dict, so a worker built from this
    mapping behaves byte-for-byte like a pre-resume worker. Invalid numbers
    raise ``ValueError`` naming the variable and never a value an operator did
    not type itself.

    Wiring note: resume remains deliberately unwired under issue #81 because a
    detached session costs a scarce worker slot. ``tests/test_config_env_reachability.py``
    declares and guards that disposition.
    """
    if not _env_truthy(env.get(RESUME_ENV)):
        return {}
    overrides: dict = {"resume_enabled": True}
    raw_buffer = env.get(RESUME_BUFFER_ENV)
    if raw_buffer:
        try:
            overrides["resume_buffer_events"] = int(raw_buffer)
        except ValueError as exc:
            raise ValueError(f"{RESUME_BUFFER_ENV} must be an integer") from exc
        if overrides["resume_buffer_events"] <= 0:
            raise ValueError(f"{RESUME_BUFFER_ENV} must be positive")
    raw_grace = env.get(RESUME_GRACE_ENV)
    if raw_grace:
        try:
            overrides["resume_grace_seconds"] = float(raw_grace)
        except ValueError as exc:
            raise ValueError(f"{RESUME_GRACE_ENV} must be a number") from exc
        if overrides["resume_grace_seconds"] <= 0:
            raise ValueError(f"{RESUME_GRACE_ENV} must be positive")
    return overrides


CONTENT_SPOOL_ENV = "DICON_CONTENT_SPOOL"


def content_config_from_env(env: Mapping[str, str]) -> dict:
    """Return the optional content-spool override, absent when unset or empty."""
    path = env.get(CONTENT_SPOOL_ENV)
    return {} if not path else {"content_spool_path": path}


HOST_SLOT_DIR_ENV = "DICON_HOST_SLOT_DIR"
HOST_MAX_SESSIONS_ENV = "DICON_HOST_MAX_SESSIONS"
WORKERS_PER_VM_ENV = "DICON_WORKERS_PER_VM"


def host_slot_config_from_env(
    env: Mapping[str, str], threads: int, speakers: int
) -> tuple[dict, str | None]:
    """Parse the opt-in shared host-slot budget without guessing a ceiling."""
    slot_dir = env.get(HOST_SLOT_DIR_ENV, "").strip()
    if not slot_dir:
        return {}, None

    def positive_int(name: str) -> int | None:
        raw = env.get(name, "").strip()
        if not raw:
            return None
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValueError(f"{name} must be an integer") from exc
        if value <= 0:
            raise ValueError(f"{name} must be positive")
        return value

    configured = positive_int(HOST_MAX_SESSIONS_ENV)
    workers_per_vm = positive_int(WORKERS_PER_VM_ENV)
    budget, warning = resolve_host_max_sessions(workers_per_vm, threads, speakers, configured)
    if budget is None:
        return {}, warning
    return {"host_slot_dir": slot_dir, "host_max_sessions": budget}, warning
