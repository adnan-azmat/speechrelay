"""Production service entry point configured entirely through typed env vars."""

from __future__ import annotations

import os

import uvicorn

from dicon_serve.pipeline import PipelineConfig
from dicon_serve.service.app import create_app
from dicon_serve.service.config import ServiceConfig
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
        auth_header=os.environ.get("DICON_AUTH_HEADER"),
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


def main() -> None:
    configure_logging(os.environ.get("DICON_LOG_LEVEL", "INFO"))
    app = build_app_from_env()
    uvicorn.run(
        app,
        host=os.environ.get("DICON_HOST", "0.0.0.0"),
        port=_int("DICON_PORT", 8000),
        workers=1,                         # one mutable model owner per process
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
