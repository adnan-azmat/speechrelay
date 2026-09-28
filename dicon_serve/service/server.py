"""Production service entry point configured entirely through typed env vars."""

from __future__ import annotations

import ipaddress
import logging
import math
import os
from collections.abc import Mapping
from pathlib import Path

import uvicorn

from dicon_serve.pipeline import PipelineConfig
from dicon_serve.service.app import create_app
from dicon_serve.service.config import (
    HOST_SLOT_DIR_ENV,
    WORKERS_PER_VM_ENV,
    ServiceConfig,
    content_config_from_env,
    host_slot_config_from_env,
    resolve_max_asr_rows,
    resolve_max_sessions,
    resolve_max_speakers,
    validate_auth_credential,
)
from dicon_serve.service.heat_artifact import is_heat4_prequant
from dicon_serve.service.keystore import FileKeyStore, KeyStore, TableKeyStore
from dicon_serve.service.logging import configure_logging
from dicon_serve.service.real_engine import (
    RealEngineConfig,
    RealStreamingEngine,
)


def build_app_from_env():
    # HEAT4 is the served default (owner, 2026-09-27): N3 fp32 identities
    # routed onto four recognition rows, one session per worker, int8 ASR.
    asr_engine = os.environ.get("DICON_ASR_ENGINE", "heat4")
    if asr_engine not in {"dicon", "heat4"}:
        raise ValueError("DICON_ASR_ENGINE must be dicon or heat4")
    heat4_artifact = _required("DICON_HEAT4_ARTIFACT") if asr_engine == "heat4" else None
    artifact = _required("DICON_PREQUANT_ARTIFACT") if asr_engine == "dicon" else None
    threads = _int("DICON_THREADS", 16)
    max_speakers, speaker_warning = resolve_max_speakers(
        threads, _optional_int("DICON_MAX_SPEAKERS_PER_SESSION")
    )
    if asr_engine == "heat4":
        max_speakers = _int("DICON_MAX_SPEAKERS_PER_SESSION", 8)
        speaker_warning = None
    if speaker_warning is not None:
        logging.getLogger("dicon_serve.server").warning(
            "admission.speaker_width_unmeasured",
            extra={
                "fields": {
                    "threads": threads,
                    "max_speakers": max_speakers,
                    "detail": speaker_warning,
                }
            },
        )
    max_sessions, admission_warning = resolve_max_sessions(
        threads, _optional_int("DICON_MAX_SESSIONS"), max_speakers
    )
    heat4_workers = 1
    if asr_engine == "heat4":
        # One HEAT4 session per worker: two sessions sharing one 16-core
        # worker fell behind on the fleet (0.060 s/s with image cun, #259),
        # while one session on 8 cores keeps pace with 16 since #258/#259
        # (24 windows, Slurm 16242-16245). So a VM runs one worker, or two
        # workers of at most 8 threads each; anything else is refused.
        max_sessions = _int("DICON_MAX_SESSIONS", 1)
        admission_warning = None
        workers = os.environ.get(WORKERS_PER_VM_ENV, "").strip() or "1"
        if max_sessions != 1 or workers not in {"1", "2"} or (workers == "2" and threads > 8):
            raise ValueError(
                "HEAT4 serves one session per worker: DICON_MAX_SESSIONS=1 and one worker, "
                "or two workers of at most 8 threads"
            )
        heat4_workers = int(workers)
    if admission_warning is not None:
        logging.getLogger("dicon_serve.server").warning(
            "admission.width_unmeasured",
            extra={
                "fields": {
                    "threads": threads,
                    "speakers": max_speakers,
                    "max_sessions": max_sessions,
                    "detail": admission_warning,
                }
            },
        )
    max_asr_rows, rows_warning = resolve_max_asr_rows(
        threads, _optional_int("DICON_MAX_ASR_ROWS"), max_sessions, max_speakers
    )
    if asr_engine == "heat4":
        max_asr_rows = _int("DICON_MAX_ASR_ROWS", 4 * max_sessions)
        rows_warning = None
    if rows_warning is not None:
        logging.getLogger("dicon_serve.server").warning(
            "admission.rows_unreachable",
            extra={
                "fields": {
                    "threads": threads,
                    "max_sessions": max_sessions,
                    "max_speakers": max_speakers,
                    "max_asr_rows": max_asr_rows,
                    "detail": rows_warning,
                }
            },
        )
    host_slot_overrides, host_slot_warning = host_slot_config_from_env(
        os.environ, threads, max_speakers
    )
    if asr_engine == "heat4":
        # Hold the host to one session per worker, so an extra container
        # started on the shared slot directory is refused too.
        slot_dir = os.environ.get(HOST_SLOT_DIR_ENV, "").strip()
        host_slot_overrides = (
            {"host_slot_dir": slot_dir, "host_max_sessions": heat4_workers} if slot_dir else {}
        )
        host_slot_warning = None
    content_overrides = content_config_from_env(os.environ)
    if host_slot_warning is not None:
        logging.getLogger("dicon_serve.server").warning(
            "admission.host_budget_unmeasured",
            extra={
                "fields": {
                    "workers_per_vm": os.environ.get("DICON_WORKERS_PER_VM"),
                    "threads": threads,
                    "speakers": max_speakers,
                    "detail": host_slot_warning,
                }
            },
        )
    service = ServiceConfig(
        asr_engine=asr_engine,
        heat4_artifact=heat4_artifact,
        heat4_precision=(
            os.environ.get("DICON_HEAT4_PRECISION", "int8") if asr_engine == "heat4" else "fp32"
        ),
        max_sessions=max_sessions,
        max_sortformer_sessions=_int("DICON_MAX_SORTFORMER_SESSIONS", 4),
        max_speakers_per_session=max_speakers,
        max_asr_rows=max_asr_rows,
        max_asr_batch_rows=_int("DICON_MAX_ASR_BATCH_ROWS", 2),
        max_enrolled_asr_rows=_int("DICON_MAX_ENROLLED_ASR_ROWS", 1),
        max_sessions_with_enrollment=_int("DICON_MAX_SESSIONS_WITH_ENROLLMENT", 1),
        max_sessions_per_key=_optional_int("DICON_MAX_SESSIONS_PER_KEY"),
        quota_grace_multiplier=_float("DICON_QUOTA_GRACE_MULTIPLIER", 1.25),
        max_pending_sessions=_int("DICON_MAX_PENDING_SESSIONS", 8),
        max_audio_seconds=_float("DICON_MAX_AUDIO_SECONDS", 3600),
        max_enrollment_seconds=_float("DICON_MAX_ENROLLMENT_SECONDS", 12),
        max_chunk_seconds=_float("DICON_MAX_CHUNK_SECONDS", 2),
        max_queued_audio_seconds=_float("DICON_MAX_QUEUED_AUDIO_SECONDS", 8),
        idle_timeout_seconds=_float("DICON_IDLE_TIMEOUT_SECONDS", 30),
        drain_timeout_seconds=_float("DICON_DRAIN_TIMEOUT_SECONDS", 45),
        usage_checkpoint_seconds=_float("DICON_USAGE_CHECKPOINT_SECONDS", 60),
        quota_writeback_seconds=_float("DICON_QUOTA_WRITEBACK_SECONDS", 60),
        usage_journal_path=os.environ.get("DICON_USAGE_JOURNAL") or None,
        throttle_trusted_peers=os.environ.get("DICON_THROTTLE_TRUSTED_PEERS") or None,
        throttle_client_header=os.environ.get("DICON_THROTTLE_CLIENT_HEADER") or None,
        auth_throttle_dir=os.environ.get("DICON_AUTH_THROTTLE_DIR") or None,
        # One resolver for the fence and the app, so a worker can never bind
        # on one answer and authorize on another. Blank counts as unset, and an
        # empty credential file yields no credential rather than one nobody
        # can present.
        auth_headers=resolve_auth_credentials(os.environ),
        **host_slot_overrides,
        **content_overrides,
    )
    # A HEAT4 directory is the pre-quantized int8 build, loaded without the
    # .nemo restore that overflowed the serving container's /tmp (#251).
    heat4_prequant = asr_engine == "heat4" and is_heat4_prequant(heat4_artifact)
    if heat4_prequant and service.heat4_precision != "int8":
        raise ValueError("a pre-quantized HEAT4 artifact serves int8 only")
    pipeline = PipelineConfig(
        nemo_path=None if heat4_prequant else heat4_artifact,
        quantize_asr=(
            asr_engine == "heat4" and not heat4_prequant and service.heat4_precision == "int8"
        ),
        prequant_artifact=heat4_artifact if heat4_prequant else artifact,
        require_artifact_hashes=True,
        sortformer_nemo=os.environ.get("DICON_SORTFORMER_NEMO"),
        threads=threads,
        # Both measured production profiles use 0.5. Mask values remain
        # per-session: hard MT, soft enrolled TS.
        diar_mask_mode="hard",
        blank_bias=0.5,
        # HEAT4 keeps a 192-frame N3 FIFO (owner, 2026-09-28): N3 about 8%
        # cheaper, words within noise. With chunk 8 the update period clamps
        # to 200 anyway (fifo + chunk); it is stated rather than implied.
        **(
            {"diar_fifo_len": 192, "diar_spkcache_update_period": 200}
            if asr_engine == "heat4"
            else {}
        ),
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

    def build_engine():
        if service.asr_engine == "heat4":
            from dicon_serve.service.heat_engine import HeatStreamingEngine

            return HeatStreamingEngine(engine)
        return RealStreamingEngine(engine)

    return create_app(build_engine, service, build_key_store_from_env(os.environ))


def build_key_store_from_env(env: Mapping[str, str]) -> KeyStore | None:
    """Construct the optional additive issued-key store from service env vars."""
    kind = env.get("DICON_KEYSTORE", "").strip().lower()
    common = {
        "cache_seconds": _float_from(env, "DICON_KEYSTORE_CACHE_SECONDS", 5),
        "last_used_seconds": _float_from(env, "DICON_KEYSTORE_LAST_USED_SECONDS", 60),
        "track_last_used": not _is_false(env.get("DICON_KEYSTORE_TRACK_LAST_USED", "1")),
        "lookup_rate": _optional_positive_float_from(env, "DICON_KEYSTORE_LOOKUP_RATE", 100),
        "lookup_burst": _optional_positive_float_from(env, "DICON_KEYSTORE_LOOKUP_BURST", 200),
    }
    if not kind:
        return None
    if kind == "file":
        path = env.get("DICON_KEYSTORE_PATH")
        if not path:
            raise RuntimeError("DICON_KEYSTORE_PATH is required when DICON_KEYSTORE=file")
        return FileKeyStore(path, **common)
    if kind == "table":
        return TableKeyStore(
            env.get("DICON_KEYSTORE_TABLE_ENDPOINT"),
            env.get("DICON_KEYSTORE_TABLE_NAME", "apikeys"),
            **common,
        )
    raise RuntimeError("DICON_KEYSTORE must be unset, 'file', or 'table'")


AUTH_ENV = "DICON_AUTH_HEADER"
AUTH_FILE_ENV = "DICON_AUTH_HEADER_FILE"


def resolve_auth_credentials(env: Mapping[str, str]) -> tuple[str, ...]:
    """Return every credential this worker accepts, from the file or the env var.

    ``DICON_AUTH_HEADER_FILE`` is the deployed form: the value reaches the host
    in a file the container mounts read-only, so it never appears in the unit
    file, in ARM ``customData``, in ``docker inspect`` or in
    ``/proc/<pid>/environ``. ``DICON_AUTH_HEADER`` stays for development, where
    the value is typed by hand anyway.

    Setting **both** is refused rather than resolved by precedence: which one
    wins is exactly the thing an operator gets wrong during a rotation, and the
    wrong guess is a fleet that 401s every caller.

    The file holds one credential per line and *all* of them are accepted, so a
    rotation costs no 401s: add the new value, roll the fleet, move clients,
    remove the old value, roll again. Blank lines are skipped. There are **no
    comments** — every non-blank line is a credential, deliberately, so that no
    line can be silently discarded by a leading character an operator did not
    mean to type. An empty or all-blank file is *no credential at all*, not an
    empty one, so the startup fence in ``resolve_bind_host()`` still refuses a
    routable bind.

    Exactly one trailing newline is removed per line and nothing else, so a
    value written with a stray leading space still fails
    ``validate_auth_credential`` loudly instead of being silently trimmed into
    something that would then 401 every caller.
    """
    inline = env.get(AUTH_ENV) or None  # blank counts as unset, as before
    path = env.get(AUTH_FILE_ENV) or None
    if inline and path:
        raise RuntimeError(
            f"{AUTH_ENV} and {AUTH_FILE_ENV} are both set; use one. The file is "
            "the deployed form, the variable is for local development."
        )
    if path is not None:
        return _read_credential_file(path)
    if inline is None:
        return ()
    # A credential too short or unpresentable is not a credential. Checked here
    # so the fence, not a traceback three imports later, is what an operator
    # sees. ServiceConfig re-checks it at build time.
    validate_auth_credential(inline)
    return (inline,)


def _read_credential_file(path: str) -> tuple[str, ...]:
    """Parse a credential file. Errors name the path; never a byte of content."""
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise RuntimeError(f"{AUTH_FILE_ENV}={path!r} could not be read: {exc.strerror}") from None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        # Never re-raise the decode error itself: its message quotes the
        # offending bytes, which are part of the credential.
        raise RuntimeError(f"{AUTH_FILE_ENV}={path!r} is not valid UTF-8") from None
    credentials = []
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            validate_auth_credential(line)
        except ValueError as exc:
            # `exc` is guaranteed by config.py to name the problem and not the
            # value; the line NUMBER is safe to add and is what an operator
            # needs. `from None` keeps the original off the traceback too.
            raise ValueError(f"{AUTH_FILE_ENV}={path!r} line {number}: {exc}") from None
        credentials.append(line)
    return tuple(credentials)


def resolve_bind_host(env: Mapping[str, str]) -> str:
    """Return the bind address, refusing a reachable one without a credential.

    ``_authorize()`` is a no-op while no credential is configured, so binding
    anything but loopback without one publishes an open transcription service.
    The default is loopback; anything wider has to say so *and* carry a
    credential the worker could actually accept — from ``DICON_AUTH_HEADER_FILE``
    or ``DICON_AUTH_HEADER``.

    The error text names the two remedies that keep the worker closed and does
    **not** name the escape hatch. An error message that teaches its own bypass
    is the shortest path from "connection refused" to an open service; the hatch
    is documented for the people who need it, in ``docs/CONFIGURATION.md``.
    """
    host = env.get("DICON_HOST", "127.0.0.1")
    credentials = resolve_auth_credentials(env)  # validates, before any bind
    # The SR-020 fence intentionally considers only static credentials: an
    # empty, unreachable, or misconfigured additive key store must never make
    # a routable worker appear protected. Production has the fleet credential.
    if _is_loopback(host) or credentials:
        return host
    if _is_truthy(env.get("DICON_AUTH_DISABLED", "")):
        # An error-level event, on every start, for the one condition nothing
        # else in the system records. Names the condition; never the value.
        logging.getLogger("dicon_serve.server").error(
            "auth.disabled_on_routable_bind",
            extra={
                "fields": {
                    "auth_configured": False,
                    "bind_host": host,
                    "detail": "DICON_AUTH_DISABLED overrode the startup check: this "
                    "worker is serving UNAUTHENTICATED on a non-loopback "
                    "address. Every route except /health and /ready, "
                    "/v1/admin/drain included, is open to anyone who can "
                    "reach this address. Set DICON_AUTH_HEADER_FILE or "
                    "DICON_AUTH_HEADER, or bind 127.0.0.1.",
                }
            },
        )
        return host
    raise RuntimeError(  # names only; never the value itself
        f"refusing to serve unauthenticated on DICON_HOST={host!r}: it is not a "
        "loopback address and no credential is configured. Set "
        "DICON_AUTH_HEADER_FILE (or DICON_AUTH_HEADER), or bind 127.0.0.1."
    )


def _is_truthy(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _is_false(value: str) -> bool:
    return str(value).strip().lower() in {"0", "false", "no", "off"}


def _float_from(env: Mapping[str, str], name: str, default: float) -> float:
    try:
        value = float(env.get(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def _optional_positive_float_from(
    env: Mapping[str, str], name: str, default: float
) -> float | None:
    """Parse a positive limit; zero explicitly disables its associated guard."""
    try:
        value = float(env.get(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    # float() accepts "nan" and "inf". NaN compares false against every
    # threshold below, so it would disable the guard without using the
    # documented zero; inf refills the whole burst on the first tick and never
    # throttles. Both read as a configured limit and are not one.
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if value < 0:
        raise ValueError(f"{name} must be positive or zero to disable")
    return None if value == 0 else value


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
    host = resolve_bind_host(os.environ)  # before any model load
    app = build_app_from_env()
    # uvicorn defaults to trusting X-Forwarded-For from 127.0.0.1. No proxy runs
    # in front of this worker, and a same-host proxy would otherwise let any
    # caller present a loopback peer address. Trust nobody unless named.
    forwarded = os.environ.get("DICON_FORWARDED_ALLOW_IPS", "")
    uvicorn.run(
        app,
        host=host,
        port=_int("DICON_PORT", 8000),
        workers=1,  # one mutable model owner per process
        proxy_headers=bool(forwarded),
        forwarded_allow_ips=forwarded or None,
        # The default (sansio) implementation drops the TCP connection the
        # moment the server sends a close frame. While it did, refusal frames
        # and their 4400 close were lost on the public tunnel path and clients
        # saw only 1006 (#240). This implementation keeps the connection open
        # until the client answers the close (RFC 6455, section 7.1.1).
        # uvicorn marks it deprecated; re-check before upgrading uvicorn.
        ws="websockets",
        ws_max_size=_int("DICON_WS_MAX_BYTES", 1_048_576),
        ws_max_queue=_int("DICON_WS_MAX_QUEUE", 16),
        ws_ping_interval=_float("DICON_WS_PING_SECONDS", 20),
        # Uvicorn's 20 s default was never chosen; a worker whose event loop
        # blocks past it closes every session with hard 1011 rather than
        # retryable overload (#51, #58). 60 is chosen policy, not a measurement.
        ws_ping_timeout=_float("DICON_WS_PING_TIMEOUT_SECONDS", 60),
        timeout_graceful_shutdown=_int("DICON_DRAIN_TIMEOUT_SECONDS", 45),
        access_log=False,  # paths may contain session IDs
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


def _optional_int(name: str) -> int | None:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be numeric") from exc


if __name__ == "__main__":
    main()
