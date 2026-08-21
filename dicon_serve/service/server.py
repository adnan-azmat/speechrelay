"""Production service entry point configured entirely through typed env vars."""

from __future__ import annotations

import ipaddress
import logging
import os
from collections.abc import Mapping

import uvicorn

from dicon_serve.pipeline import PipelineConfig
from dicon_serve.service.app import create_app
from dicon_serve.service.config import ServiceConfig, validate_auth_credential
from dicon_serve.service.logging import configure_logging
from dicon_serve.service.real_engine import (
    RealEngineConfig,
    RealStreamingEngine,
)


def build_app_from_env():
    artifact = _required("DICON_PREQUANT_ARTIFACT")
    threads = _int("DICON_THREADS", 16)
    service = ServiceConfig(
        max_sessions=_int("DICON_MAX_SESSIONS", 4),
        max_sortformer_sessions=_int("DICON_MAX_SORTFORMER_SESSIONS", 4),
        max_asr_rows=_int("DICON_MAX_ASR_ROWS", 16),
        max_asr_batch_rows=_int("DICON_MAX_ASR_BATCH_ROWS", 2),
        max_enrolled_asr_rows=_int("DICON_MAX_ENROLLED_ASR_ROWS", 1),
        max_sessions_with_enrollment=_int("DICON_MAX_SESSIONS_WITH_ENROLLMENT", 1),
        max_pending_sessions=_int("DICON_MAX_PENDING_SESSIONS", 8),
        max_audio_seconds=_float("DICON_MAX_AUDIO_SECONDS", 3600),
        max_enrollment_seconds=_float("DICON_MAX_ENROLLMENT_SECONDS", 12),
        max_chunk_seconds=_float("DICON_MAX_CHUNK_SECONDS", 2),
        max_queued_audio_seconds=_float("DICON_MAX_QUEUED_AUDIO_SECONDS", 8),
        idle_timeout_seconds=_float("DICON_IDLE_TIMEOUT_SECONDS", 30),
        drain_timeout_seconds=_float("DICON_DRAIN_TIMEOUT_SECONDS", 45),
        # Blank means unset, so this agrees with resolve_bind_host() below
        # rather than configuring an empty credential nobody can present.
        auth_header=os.environ.get("DICON_AUTH_HEADER") or None,
    )
    pipeline = PipelineConfig(
        prequant_artifact=artifact,
        require_artifact_hashes=True,
        sortformer_nemo=os.environ.get("DICON_SORTFORMER_NEMO"),
        threads=threads,
        # Both measured production profiles use 0.5. Mask values remain
        # per-session: hard MT, soft enrolled TS.
        diar_mask_mode="hard",
        blank_bias=0.5,
    )
    engine = RealEngineConfig(
        pipeline=pipeline,
        max_sortformer_sessions=service.max_sortformer_sessions,
        max_asr_rows=service.max_asr_rows,
        max_asr_batch_rows=service.max_asr_batch_rows,
        target_prefill_seconds=_float("DICON_TARGET_PREFILL_SECONDS", 12),
        target_prefill_gap_seconds=_float("DICON_TARGET_PREFILL_GAP_SECONDS", 1),
        target_prefill_chunk_frames=_int("DICON_TARGET_PREFILL_CHUNK_FRAMES", 192),
        enrollment_cache_entries=_int("DICON_ENROLLMENT_CACHE_ENTRIES", 0),
    )
    return create_app(lambda: RealStreamingEngine(engine), service)


def resolve_bind_host(env: Mapping[str, str]) -> str:
    """Return the bind address, refusing a reachable one without a credential.

    ``_authorize()`` is a no-op while ``DICON_AUTH_HEADER`` is unset, so binding
    anything but loopback without it publishes an open transcription service.
    The default is loopback; anything wider has to say so *and* carry a
    credential the worker could actually accept.

    The error text names the two remedies that keep the worker closed and does
    **not** name the escape hatch. An error message that teaches its own bypass
    is the shortest path from "connection refused" to an open service; the hatch
    is documented for the people who need it, in ``docs/CONFIGURATION.md``.
    """
    host = env.get("DICON_HOST", "127.0.0.1")
    credential = env.get("DICON_AUTH_HEADER")
    if credential:
        # A credential too short or unpresentable is not a credential. Checked
        # here so the fence, not a traceback three imports later, is what an
        # operator sees. ServiceConfig re-checks it at build time.
        validate_auth_credential(credential)
    if _is_loopback(host) or credential:
        return host
    if _is_truthy(env.get("DICON_AUTH_DISABLED", "")):
        # An error-level event, on every start, for the one condition nothing
        # else in the system records. Names the condition; never the value.
        logging.getLogger("dicon_serve.server").error(
            "auth.disabled_on_routable_bind", extra={"fields": {
                "auth_configured": False,
                "bind_host": host,
                "detail": "DICON_AUTH_DISABLED overrode the startup check: this "
                          "worker is serving UNAUTHENTICATED on a non-loopback "
                          "address. Every route except /health and /ready, "
                          "/v1/admin/drain included, is open to anyone who can "
                          "reach this address. Set DICON_AUTH_HEADER or bind "
                          "127.0.0.1.",
            }})
        return host
    raise RuntimeError(                    # names only; never the value itself
        f"refusing to serve unauthenticated on DICON_HOST={host!r}: it is not a "
        "loopback address and DICON_AUTH_HEADER is unset. Set DICON_AUTH_HEADER, "
        "or bind 127.0.0.1.")


def _is_truthy(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _is_loopback(host: str) -> bool:
    """Fail closed: anything unparseable counts as reachable."""
    if host in {"localhost", "localhost."}:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def main() -> None:
    configure_logging(os.environ.get("DICON_LOG_LEVEL", "INFO"))
    host = resolve_bind_host(os.environ)   # before any model load
    app = build_app_from_env()
    # uvicorn defaults to trusting X-Forwarded-For from 127.0.0.1. No proxy runs
    # in front of this worker, and a same-host proxy would otherwise let any
    # caller present a loopback peer address. Trust nobody unless named.
    forwarded = os.environ.get("DICON_FORWARDED_ALLOW_IPS", "")
    uvicorn.run(
        app,
        host=host,
        port=_int("DICON_PORT", 8000),
        workers=1,                         # one mutable model owner per process
        proxy_headers=bool(forwarded),
        forwarded_allow_ips=forwarded or None,
        ws_max_size=_int("DICON_WS_MAX_BYTES", 1_048_576),
        ws_max_queue=_int("DICON_WS_MAX_QUEUE", 16),
        ws_ping_interval=_float("DICON_WS_PING_SECONDS", 20),
        timeout_graceful_shutdown=_int("DICON_DRAIN_TIMEOUT_SECONDS", 45),
        access_log=False,                  # paths may contain session IDs
        log_level=os.environ.get("DICON_UVICORN_LOG_LEVEL", "warning"),
    )


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be numeric") from exc


if __name__ == "__main__":
    main()
