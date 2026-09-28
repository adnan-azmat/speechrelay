"""FastAPI transport; model and session state remain behind ``Scheduler``."""

from __future__ import annotations

import asyncio
import io
import ipaddress
import json
import logging
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass

import numpy as np
from fastapi import FastAPI, Header, Query, Request, Response, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter, ValidationError
from starlette.websockets import WebSocketDisconnect

from dicon_serve import __version__
from dicon_serve.service.auth_throttle import (
    FAILED_AUTH_BURST as _FAILED_AUTH_BURST,
)
from dicon_serve.service.auth_throttle import (
    FAILED_AUTH_REFILL_PER_SECOND as _FAILED_AUTH_REFILL_PER_SECOND,
)
from dicon_serve.service.auth_throttle import (
    FAILED_AUTH_SOURCE_CAP as _FAILED_AUTH_SOURCE_CAP,
)
from dicon_serve.service.auth_throttle import (
    FAILED_AUTH_SOURCE_IDLE_SECONDS as _FAILED_AUTH_SOURCE_IDLE_SECONDS,
)
from dicon_serve.service.auth_throttle import (
    HostFailedAuthThrottle,
)
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import InferenceEngine
from dicon_serve.service.errors import (
    Forbidden,
    InvalidRequest,
    NotReady,
    Overloaded,
    QuotaExhausted,
    ServiceError,
    Unauthorized,
)
from dicon_serve.service.keystore import KeyStore
from dicon_serve.service.protocol import (
    AudioChunk,
    Cancel,
    ClientMessage,
    EnrollmentSubmit,
    HandshakeError,
    HealthResponse,
    HeatSessionCreate,
    HeatWebSocketSessionCreate,
    MetadataResponse,
    Mode,
    Ping,
    ReadyResponse,
    SessionCreate,
    StreamEnd,
    StreamStart,
    WebSocketSessionAccepted,
    WebSocketSessionCreate,
)
from dicon_serve.service.scheduler import (
    ResumeUnavailable,
    Scheduler,
    decode_audio_b64,
)

_CLIENT_MESSAGE = TypeAdapter(ClientMessage)
_WS_CREATE = TypeAdapter(WebSocketSessionCreate)
# Set by the ingress on the upgrades it can still send to another worker
# (deploy/azure/cloud-init-ingress.yaml).
UPSTREAM_RETRY_HEADER = "x-speechrelay-upstream-retry"


@dataclass
class _FailedAuthBucket:
    tokens: float
    touched_at: float


class _FailedAuthThrottle:
    """Bound failed credential attempts per configured throttle source."""

    def __init__(
        self,
        *,
        refill_per_second: float = _FAILED_AUTH_REFILL_PER_SECOND,
        burst: int = _FAILED_AUTH_BURST,
        source_cap: int = _FAILED_AUTH_SOURCE_CAP,
        idle_seconds: float = _FAILED_AUTH_SOURCE_IDLE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.refill_per_second = refill_per_second
        self.burst = burst
        self.source_cap = source_cap
        self.idle_seconds = idle_seconds
        self.clock = clock
        self._sources: OrderedDict[str, _FailedAuthBucket] = OrderedDict()

    def record_failure(self, source: str | None) -> bool:
        """Consume one failed attempt, returning whether the source had budget."""
        # ASGI connections normally provide a client host. If one does not,
        # sharing this bucket is safer than inventing trust in proxy headers.
        key = source or "<unknown-client>"
        now = self.clock()
        self._expire(now)
        bucket = self._sources.pop(key, None)
        if bucket is None:
            bucket = _FailedAuthBucket(float(self.burst), now)
        else:
            bucket.tokens = min(
                float(self.burst),
                bucket.tokens + (now - bucket.touched_at) * self.refill_per_second,
            )
            bucket.touched_at = now
        allowed = bucket.tokens >= 1.0
        if allowed:
            bucket.tokens -= 1.0
        self._sources[key] = bucket
        while len(self._sources) > self.source_cap:
            self._sources.popitem(last=False)
        return allowed

    def exhausted(self, source: str | None) -> bool:
        """Return whether a source has refilled enough for another failure."""
        key = source or "<unknown-client>"
        now = self.clock()
        self._expire(now)
        bucket = self._sources.pop(key, None)
        if bucket is None:
            return False
        bucket.tokens = min(
            float(self.burst), bucket.tokens + (now - bucket.touched_at) * self.refill_per_second
        )
        bucket.touched_at = now
        self._sources[key] = bucket
        return bucket.tokens < 1.0

    def _expire(self, now: float) -> None:
        while self._sources:
            key, bucket = next(iter(self._sources.items()))
            if now - bucket.touched_at < self.idle_seconds:
                return
            self._sources.pop(key)


@dataclass(frozen=True)
class Principal:
    kind: str
    key_id: str | None
    quota_audio_seconds: float | None = None
    consumed_audio_seconds: float = 0.0
    scopes: tuple[str, ...] = ()
    project_id: str | None = None


def create_app(
    engine_factory: Callable[[], InferenceEngine],
    config: ServiceConfig | None = None,
    key_store: KeyStore | None = None,
) -> FastAPI:
    cfg = config or ServiceConfig()
    auth_configured = bool(cfg.accepted_auth_headers) or key_store is not None
    scheduler = Scheduler(
        engine_factory, cfg, on_usage=key_store.add_consumption if key_store is not None else None
    )
    if key_store is not None:
        key_store.set_metrics(scheduler.metrics)
    # Externally observable security posture. 0 means `_authorize()` is a no-op
    # and every route below is open. It is a constant for the life of the
    # process; scraping it is how a fleet notices one worker running open.
    scheduler.metrics.set("auth_configured", 1.0 if auth_configured else 0.0)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await scheduler.start()
        try:
            yield
        finally:
            await scheduler.begin_drain()
            await scheduler.shutdown()
            if key_store is not None:
                await key_store.aclose()

    # The interactive docs and the OpenAPI schema are unauthenticated by
    # construction in FastAPI, and they publish the whole route surface
    # including /v1/admin/drain. This worker faces the NIC directly, so they
    # are off: /docs, /redoc, /openapi.json and /docs/oauth2-redirect all 404.
    app = FastAPI(
        title="dicon-serve",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.scheduler = scheduler
    if cfg.auth_throttle_dir:
        try:
            auth_throttle = HostFailedAuthThrottle(cfg.auth_throttle_dir)
        except OSError:
            logging.getLogger("dicon_serve.auth").error("auth_throttle.store_unavailable")
            auth_throttle = _FailedAuthThrottle()
    else:
        auth_throttle = _FailedAuthThrottle()
    app.state.auth_throttle = auth_throttle

    @app.exception_handler(ServiceError)
    async def service_error(_request: Request, exc: ServiceError) -> JSONResponse:
        status = (
            503
            if isinstance(exc, (Overloaded, NotReady))
            else 402
            if isinstance(exc, QuotaExhausted)
            else 403
            if isinstance(exc, Forbidden)
            else 401
            if isinstance(exc, Unauthorized)
            else 400
        )
        return JSONResponse(
            status_code=status,
            content={"error": {"code": exc.code, "message": str(exc), "retryable": exc.retryable}},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {key: item[key] for key in ("type", "loc", "msg") if key in item}
            for item in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation",
                    "message": "request validation failed",
                    "retryable": False,
                    "details": details,
                }
            },
        )

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse()

    @app.get("/ready", response_model=ReadyResponse, response_model_by_alias=True)
    async def ready(response: Response) -> ReadyResponse:
        if scheduler.ready:
            return ReadyResponse(ready=True)
        response.status_code = 503
        return ReadyResponse(ready=False, reason=(scheduler.failed_reason or "draining_or_loading"))

    @app.get("/v1/metadata", response_model=MetadataResponse)
    async def metadata(
        request: Request, authorization: str | None = Header(default=None)
    ) -> MetadataResponse:
        principal = await _authorize(
            cfg, authorization, key_store, auth_throttle, _client_source(request, cfg)
        )
        _enforce_scope(principal, "admin")
        return MetadataResponse(
            service="dicon-serve",
            service_version=__version__,
            protocol_version=cfg.protocol_version,
            ready=scheduler.ready,
            draining=scheduler.draining,
            auth_configured=auth_configured,
            model=scheduler.metadata,
            limits={
                "max_sessions": cfg.max_sessions,
                "max_sortformer_sessions": cfg.max_sortformer_sessions,
                "max_asr_rows": cfg.max_asr_rows,
                "max_asr_batch_rows": cfg.max_asr_batch_rows,
                "max_enrolled_asr_rows": cfg.max_enrolled_asr_rows,
                "max_sessions_with_enrollment": cfg.max_sessions_with_enrollment,
                "max_audio_seconds": cfg.max_audio_seconds,
                "max_enrollment_seconds": cfg.max_enrollment_seconds,
                "asr_engine": cfg.asr_engine,
                "expected_num_speakers": ["auto", *range(1, cfg.speaker_identity_limit + 1)],
                "recognition_stream_limit": 4,
                "max_speakers_per_session": cfg.max_speakers_per_session,
            },
        )

    @app.get("/metrics")
    async def metrics(
        request: Request, authorization: str | None = Header(default=None)
    ) -> Response:
        principal = await _authorize(
            cfg, authorization, key_store, auth_throttle, _client_source(request, cfg)
        )
        _enforce_scope(principal, "admin")
        return Response(scheduler.metrics.render(), media_type="text/plain; version=0.0.4")

    @app.post("/v1/admin/drain")
    async def drain(request: Request, authorization: str | None = Header(default=None)) -> dict:
        """Stop admission, then wait a bounded time for active streams."""
        # A configured credential is required from every origin, loopback
        # included: with a reverse proxy on the same host the peer address of
        # the whole Internet is 127.0.0.1. Without a credential, only a genuine
        # loopback peer may drain, and server.py does not enable proxy headers
        # unless DICON_FORWARDED_ALLOW_IPS names who may set them.
        peer = request.client.host if request.client is not None else ""
        if auth_configured:
            principal = await _authorize(
                cfg, authorization, key_store, auth_throttle, _client_source(request, cfg)
            )
            _enforce_scope(principal, "admin")
        elif peer not in {"127.0.0.1", "::1"}:
            raise Unauthorized("remote drain is disabled")
        await scheduler.begin_drain()
        deadline = asyncio.get_running_loop().time() + cfg.drain_timeout_seconds
        stats = await scheduler.stats()
        while stats["active_sessions"] and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.05)
            stats = await scheduler.stats()
        if stats["active_sessions"]:
            await scheduler.cancel_all("shutdown")
            stats = await scheduler.stats()
        return {"draining": True, "active_sessions": stats["active_sessions"]}

    async def create_session(
        connection: Request,
        request: SessionCreate,
        authorization: str | None = Header(default=None),
    ):
        principal = await _authorize(
            cfg, authorization, key_store, auth_throttle, _client_source(connection, cfg)
        )
        _enforce_quota(principal)
        _enforce_scope(principal, "asr")
        _enforce_entitlements(principal, request, scheduler)
        if not scheduler.ready:
            raise NotReady("worker is not ready")
        return await scheduler.create(
            request,
            key_id=principal.key_id,
            principal_kind=principal.kind,
            project_id=principal.project_id,
            quota_audio_seconds=principal.quota_audio_seconds,
            quota_consumed_at_admission=principal.consumed_audio_seconds,
            storage_surface=_storage_surface(principal),
        )

    create_model = HeatSessionCreate if cfg.asr_engine == "heat4" else SessionCreate
    ws_create = TypeAdapter(HeatWebSocketSessionCreate) if cfg.asr_engine == "heat4" else _WS_CREATE
    create_session.__annotations__["request"] = create_model
    app.post("/v1/sessions")(create_session)

    @app.websocket("/v1/sessions/{session_id}/stream")
    async def stream(
        websocket: WebSocket, session_id: str, last_seq: int | None = Query(default=None, ge=0)
    ) -> None:
        # Deliberately NOT quota-checked, unlike the three creation paths. This
        # endpoint attaches to a session that was already admitted under quota;
        # refusing here would kill an ESTABLISHED session mid-stream, which is
        # the opposite of the graceful-degradation property #58 wants, and it
        # would break SR-098 resume. The consequence, accepted: a caller who
        # goes over quota through other concurrent sessions can keep streaming
        # on one already-created session until its own idle/duration bounds
        # end it. Quota is admission-time by design; see `_enforce_quota`.
        try:
            principal = await _authorize(
                cfg,
                _websocket_credential(websocket),
                key_store,
                auth_throttle,
                _client_source(websocket, cfg),
            )
        except ServiceError as exc:
            await _deny_websocket(websocket, exc)
            return
        # Static and anonymous callers share their None key id, while a
        # customer key cannot attach to an operationally-created session.
        owner = (principal.kind, principal.key_id)
        if last_seq is not None:
            # SR-098 same-instance resume. Authorization above ran exactly as
            # it does for a fresh connection: the session id in the URL is a
            # public identifier, never a bearer token.
            await _stream_resumed(websocket, scheduler, session_id, last_seq, cfg, owner=owner)
            return
        if not scheduler.claim(session_id, owner):
            # Ownership denial must look exactly like an unknown session or an
            # attacker could use attach attempts to enumerate live session ids.
            await websocket.close(code=4409, reason="unknown or already connected session")
            return
        await _serve_claimed_websocket(websocket, scheduler, session_id, cfg)

    @app.websocket("/v1/stream")
    async def create_and_stream(websocket: WebSocket) -> None:
        """Create and stream on one connection; horizontal affinity is unnecessary."""
        try:
            principal = await _authorize(
                cfg,
                _websocket_credential(websocket),
                key_store,
                auth_throttle,
                _client_source(websocket, cfg),
            )
            _enforce_quota(principal)
            _enforce_scope(principal, "asr")
            _refuse_for_upstream_retry(websocket, scheduler)
        except ServiceError as exc:
            await _deny_websocket(websocket, exc)
            return
        await websocket.accept(subprotocol="dicon.v1")
        session_id = None
        try:
            raw = await asyncio.wait_for(websocket.receive_text(), timeout=cfg.idle_timeout_seconds)
            requested = ws_create.validate_json(raw)
            create = create_model.model_validate(requested.model_dump(exclude={"type"}))
            _enforce_entitlements(principal, create, scheduler)
            accepted = await scheduler.create(
                create,
                key_id=principal.key_id,
                principal_kind=principal.kind,
                project_id=principal.project_id,
                quota_audio_seconds=principal.quota_audio_seconds,
                quota_consumed_at_admission=principal.consumed_audio_seconds,
                storage_surface=_storage_surface(principal),
            )
            session_id = accepted.session_id
            if not scheduler.claim(session_id):
                raise RuntimeError("new session transport claim failed")
            await websocket.send_json(
                WebSocketSessionAccepted(**accepted.model_dump()).model_dump(mode="json")
            )
            await _serve_claimed_websocket(
                websocket, scheduler, session_id, cfg, already_accepted=True
            )
        except (ServiceError, ValidationError, json.JSONDecodeError, asyncio.TimeoutError) as exc:
            code = exc.code if isinstance(exc, ServiceError) else "validation"
            retryable = exc.retryable if isinstance(exc, ServiceError) else False
            _log_refusal("create", code, retryable)
            try:
                await websocket.send_json(
                    HandshakeError(
                        code=code, message="session creation failed", retryable=retryable
                    ).model_dump(mode="json")
                )
                await websocket.close(code=1013 if retryable else 4400)
            except RuntimeError:
                pass
        except Exception as exc:
            logging.getLogger("dicon_serve.transport").exception(
                "websocket.create_failed", extra={"fields": {"exception_type": type(exc).__name__}}
            )
            if session_id is not None:
                await _cancel_quietly(scheduler, session_id, "websocket disconnect")
            with suppress(RuntimeError):
                await websocket.close(code=1011, reason="internal service failure")
        finally:
            if session_id is not None:
                scheduler.release(session_id)

    @app.post("/v1/transcriptions")
    async def transcribe_file(
        request: Request,
        mode: Mode = Query(default=Mode.MT),
        expected_num_speakers: str = Query(default="auto"),
        authorization: str | None = Header(default=None),
    ) -> dict:
        """Compatibility endpoint; it feeds the same live scheduler in chunks."""
        principal = await _authorize(
            cfg, authorization, key_store, auth_throttle, _client_source(request, cfg)
        )
        _enforce_quota(principal)
        _enforce_scope(principal, "asr")
        try:
            expected = "auto" if expected_num_speakers == "auto" else int(expected_num_speakers)
            create = create_model(mode=mode, expected_num_speakers=expected)
        except (ValueError, ValidationError) as exc:
            raise InvalidRequest(
                f"expected_num_speakers must be auto or 1..{cfg.speaker_identity_limit}"
            ) from exc
        _enforce_entitlements(principal, create, scheduler)
        upload_limit = int(cfg.max_audio_seconds * cfg.sample_rate * 4) + 1_000_000
        body = await _read_limited_body(request, upload_limit)
        audio = _read_wav(body, cfg.sample_rate)
        if len(audio) > int(cfg.max_audio_seconds * cfg.sample_rate):
            raise InvalidRequest("audio-duration limit exceeded")
        if mode is Mode.TS:
            raise InvalidRequest("whole-file TS-ASR is not supported; use /v1/stream")
        accepted = await scheduler.create(
            create,
            key_id=principal.key_id,
            principal_kind=principal.kind,
            project_id=principal.project_id,
            quota_audio_seconds=principal.quota_audio_seconds,
            quota_consumed_at_admission=principal.consumed_audio_seconds,
            storage_surface=_storage_surface(principal),
        )
        completed = False
        try:
            await scheduler.start_stream(accepted.session_id)
            chunk = int(0.32 * cfg.sample_rate)
            pcm = np.clip(audio * 32768.0, -32768, 32767).astype("<i2")
            for offset in range(0, len(pcm), chunk):
                await scheduler.push_pcm(
                    accepted.session_id, pcm[offset : offset + chunk].tobytes()
                )
            await scheduler.finish(accepted.session_id)
            events = []
            while True:
                event = await scheduler.next_event(accepted.session_id)
                events.append(event)
                if event["type"] == "session.completed":
                    completed = True
                    break
            return {
                "session_id": accepted.session_id,
                "transcripts": [event for event in events if event["type"] == "transcript.final"],
                "events": events,
            }
        finally:
            if not completed:
                await _cancel_quietly(scheduler, accepted.session_id, "request aborted")
                scheduler.release(accepted.session_id)

    return app


async def _serve_claimed_websocket(
    websocket: WebSocket,
    scheduler: Scheduler,
    session_id: str,
    cfg: ServiceConfig,
    *,
    already_accepted: bool = False,
) -> None:
    """Own one live transport until the session completes or the client leaves.

    SR-098 Part 1: terminal sessions close here with a real close frame: 1001
    (going away), reason ``server draining``, during an intentional drain;
    otherwise 1000, reason ``session completed``. A SIGKILL, a host that
    disappears, or a network partition can never deliver a close frame from
    this process, so those remain abrupt on the wire. Instance replacement is
    therefore not transparent to clients; see docs/API.md.

    With resume enabled (cfg.resume_enabled) an abrupt transport loss hands
    the session to the scheduler's grace window via ``detach_transport``
    instead of cancelling it, so the same worker may be reattached.
    """
    terminal = False
    lost_transport = False
    receiver = sender = None
    try:
        if not already_accepted:
            await websocket.accept(subprotocol="dicon.v1")
        receiver = asyncio.create_task(_receive_messages(websocket, scheduler, session_id, cfg))
        sender = asyncio.create_task(_send_events(websocket, scheduler, session_id))
        done, _ = await asyncio.wait((receiver, sender), return_when=asyncio.FIRST_COMPLETED)
        if sender in done:
            terminal = sender.result()
            # uvicorn closes the transport when this ASGI callable returns. Without
            # an explicit close frame, the peer measures that as 1006 and
            # cannot distinguish completed work from a network failure.
            if terminal:
                try:
                    if scheduler.draining:
                        await websocket.close(code=1001, reason="server draining")
                    else:
                        await websocket.close(code=1000, reason="session completed")
                # uvicorn's send raises
                # uvicorn.protocols.utils.ClientDisconnected (an OSError) when
                # the peer has already gone.
                except (RuntimeError, OSError):
                    pass
        else:
            receiver.result()
    except (WebSocketDisconnect, RuntimeError):
        if not terminal:
            if cfg.resume_enabled:
                # Decided BEFORE any await: if this task is cancelled while
                # the detach is in flight, falling through to release() below
                # would destroy mailbox/ring state a reattaching transport may
                # already own. Worst case nobody reattaches and the model
                # owner's idle timeout reaps the session.
                lost_transport = True
                # Kill the dying transport's sender BEFORE freeing the claim:
                # the claim means exclusive mailbox ownership, and a living
                # sender would otherwise drain events a resumed transport is
                # meant to receive.
                for task in (receiver, sender):
                    if task is not None and not task.done():
                        task.cancel()
                await asyncio.gather(
                    *(task for task in (receiver, sender) if task is not None),
                    return_exceptions=True,
                )
                await scheduler.detach_transport(session_id)
            else:
                await _cancel_quietly(scheduler, session_id, "websocket disconnect")
    except (ServiceError, ValidationError, json.JSONDecodeError) as exc:
        code = exc.code if isinstance(exc, ServiceError) else "validation"
        retryable = exc.retryable if isinstance(exc, ServiceError) else False
        try:
            await scheduler.fail_protocol(
                session_id, code=code, message=str(exc), retryable=retryable
            )
            if sender is not None:
                await asyncio.wait_for(sender, timeout=2.0)
        except (ServiceError, asyncio.TimeoutError, WebSocketDisconnect, RuntimeError):
            with suppress(RuntimeError):
                await websocket.send_json(
                    {
                        "type": "error",
                        "session_id": session_id,
                        "request_id": session_id,
                        "seq": 0,
                        "code": code,
                        "message": str(exc),
                        "retryable": retryable,
                    }
                )
        with suppress(RuntimeError, OSError):
            await websocket.close(code=1013 if retryable else 4400)
    except Exception as exc:
        logging.getLogger("dicon_serve.transport").exception(
            "websocket.failed",
            extra={"fields": {"session_id": session_id, "exception_type": type(exc).__name__}},
        )
        if not terminal:
            await _cancel_quietly(scheduler, session_id, "websocket disconnect")
        with suppress(RuntimeError):
            await websocket.close(code=1011, reason="internal service failure")
    finally:
        for task in (receiver, sender):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *(task for task in (receiver, sender) if task is not None), return_exceptions=True
        )
        if lost_transport:
            # The mailbox, ring buffer and admission slot survive for the
            # grace window; the model owner cancels the session if nobody
            # reattaches. Releasing here would destroy the resumable state.
            pass
        else:
            scheduler.release(session_id)


_RESUME_CLOSE_CODES = {
    "disabled": (4400, "validation"),
    "unknown_session": (4404, "not_found"),
    "already_connected": (4409, "conflict"),
    "gap": (4410, "validation"),
}


async def _stream_resumed(
    websocket: WebSocket,
    scheduler: Scheduler,
    session_id: str,
    last_seq: int,
    cfg: ServiceConfig,
    *,
    owner: tuple[str, str | None],
) -> None:
    """SR-098 reattach handshake: replay what the client missed, then serve.

    Every refusal accepts the socket first, says why with a normal error
    event, and then closes with the documented resume close code — closing
    before ``accept()`` would collapse into a bare HTTP rejection that discards
    the reason (see ``_deny_websocket``). A refused resume never replays a
    partial history: the client is told to start a new session.
    """
    try:
        await scheduler.begin_resume(session_id, last_seq, owner)
    except ResumeUnavailable as exc:
        close_code, event_code = _RESUME_CLOSE_CODES[exc.reason]
        try:
            await websocket.accept(subprotocol="dicon.v1")
            await websocket.send_json(
                {
                    "type": "error",
                    "session_id": session_id,
                    "request_id": session_id,
                    "seq": 0,
                    "code": event_code,
                    "message": exc.message,
                    "retryable": False,
                }
            )
            # Close reasons are bounded (123 bytes); the error event above
            # already carries the full message.
            await websocket.close(code=close_code, reason=exc.message[:120])
        except RuntimeError:
            pass
        return
    await websocket.accept(subprotocol="dicon.v1")
    await _serve_claimed_websocket(websocket, scheduler, session_id, cfg, already_accepted=True)


async def _read_limited_body(request: Request, limit: int) -> bytes:
    """Bound upload memory even when Content-Length is absent or dishonest."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > limit:
                raise InvalidRequest("uploaded audio is larger than the configured limit")
        except ValueError as exc:
            raise InvalidRequest("invalid Content-Length") from exc
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise InvalidRequest("uploaded audio is larger than the configured limit")
        body.extend(chunk)
    return bytes(body)


async def _receive_messages(
    websocket: WebSocket, scheduler: Scheduler, session_id: str, config: ServiceConfig
) -> None:
    """Read client frames serially; a receive is never cancelled to send an event."""
    while True:
        message = await websocket.receive()
        kind = message["type"]
        if kind == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code", 1000))
        if message.get("bytes") is not None:
            await scheduler.push_pcm(session_id, message["bytes"])
        elif message.get("text") is not None:
            await _handle_client_message(scheduler, session_id, message["text"], config)


async def _send_events(websocket: WebSocket, scheduler: Scheduler, session_id: str) -> bool:
    while True:
        payload = await scheduler.next_event(session_id)
        await websocket.send_json(payload)
        if payload["type"] == "session.completed":
            return True


async def _handle_client_message(
    scheduler: Scheduler, session_id: str, raw: str, config: ServiceConfig
) -> None:
    message = _CLIENT_MESSAGE.validate_json(raw)
    if isinstance(message, EnrollmentSubmit):
        await scheduler.enroll(
            session_id,
            decode_audio_b64(
                message.audio_b64,
                max_bytes=int(config.max_enrollment_seconds * config.sample_rate * 2),
            ),
        )
    elif isinstance(message, StreamStart):
        await scheduler.start_stream(session_id)
    elif isinstance(message, AudioChunk):
        await scheduler.push_pcm(
            session_id,
            decode_audio_b64(message.audio_b64, max_bytes=config.max_chunk_samples * 2),
        )
    elif isinstance(message, StreamEnd):
        await scheduler.finish(session_id)
    elif isinstance(message, Cancel):
        await scheduler.cancel(session_id, message.reason or "client cancellation")
    elif isinstance(message, Ping):
        await scheduler.ping(session_id)


async def _cancel_quietly(scheduler: Scheduler, session_id: str, reason: str) -> None:
    with suppress(ServiceError):
        await scheduler.cancel(session_id, reason)


def _log_refusal(stage: str, code: str, retryable: bool) -> None:
    # A refusal is otherwise only a metric, so a live refusal could not be
    # told apart from a lost frame (#240). Never log the key id.
    logging.getLogger("dicon_serve.transport").info(
        "websocket.refused",
        extra={"fields": {"stage": stage, "code": code, "retryable": retryable}},
    )


async def _deny_websocket(websocket: WebSocket, exc: ServiceError) -> None:
    """Reject the handshake so a real client sees the rejection.

    Closing before ``accept()`` is not a WebSocket close at all: uvicorn turns
    it into a bare HTTP 403 handshake response and discards the code and
    reason, so a 4401 close code never reaches any real client (only Starlette's
    in-process TestClient ever saw it). The denial-response ASGI extension is
    carried verbatim by both uvicorn WebSocket implementations, so the status
    and body below are what the client actually reads.
    """
    if isinstance(exc, (Overloaded, NotReady)):
        # nginx retries another worker on a 503 upgrade; it cannot retry once
        # a worker has answered 101.
        status = 503
    else:
        status = (
            403 if isinstance(exc, Forbidden) else 402 if isinstance(exc, QuotaExhausted) else 401
        )
    _log_refusal("upgrade", exc.code, exc.retryable)
    body = json.dumps(
        {"error": {"code": exc.code, "message": str(exc), "retryable": exc.retryable}}
    ).encode("utf-8")
    response = Response(content=body, status_code=status, media_type="application/json")
    # Send NO headers of our own. uvicorn's sansio WebSocket path builds this
    # denial with `self.conn.reject(status, body)`, which already sets
    # Content-Length and Content-Type, and then does
    # `response.headers.update(our_headers)`. websockets' `Headers.update`
    # APPENDS rather than replaces, because a header may legitimately repeat —
    # so anything we set here arrives as a SECOND Content-Length and a second,
    # contradicting Content-Type. A strict client (the `websockets` library,
    # and any browser) then refuses to parse the response at all, which
    # silently broke the documented "treat a 401 on the upgrade as an auth
    # failure" contract for every real client. Starlette's in-process
    # TestClient is lenient and never saw it; only a real client did.
    #
    # The cost of staying silent here is that the body is labelled
    # text/plain; charset=utf-8 by uvicorn even though it is JSON. The status
    # code is what clients act on, and a readable response beats a
    # correctly-typed unparseable one.
    response.raw_headers = []
    try:
        await websocket.send_denial_response(response)
    except RuntimeError:  # server without the extension
        await websocket.close(code=4401, reason="unauthorized")


def _refuse_for_upstream_retry(websocket: WebSocket, scheduler: Scheduler) -> None:
    """Refuse the upgrade of a worker that cannot take a session, so the ingress retries.

    Only the ingress's first tries carry the header; its last try omits it, so
    a client still gets the `overload` frame when every worker is full (#82).
    """
    if websocket.headers.get(UPSTREAM_RETRY_HEADER) != "1":
        return
    if not scheduler.ready:
        scheduler.metrics.inc("upstream_retry_refusals")
        raise NotReady("worker is not ready")
    if scheduler.at_session_limit():
        scheduler.metrics.inc("upstream_retry_refusals")
        raise Overloaded("active-session limit reached")


def _websocket_credential(websocket: WebSocket) -> str | None:
    """Return the header credential or the browser-safe subprotocol fallback."""
    authorization = websocket.headers.get("authorization")
    if authorization:
        return authorization
    protocols = websocket.headers.get("sec-websocket-protocol", "")
    for protocol in protocols.split(","):
        protocol = protocol.strip()
        if protocol.lower().startswith("bearer."):
            return "Bearer " + protocol[len("bearer.") :]
    return None


def _client_source(connection: Request | WebSocket, config: ServiceConfig) -> str | None:
    """Return the failed-auth throttle key without changing the ASGI peer.

    This helper must never be used for `/v1/admin/drain`: that endpoint's
    loopback exemption intentionally reads the raw ASGI peer directly.
    """
    peer = connection.client.host if connection.client is not None else None
    if (
        peer is None
        or config.throttle_client_header is None
        or not config.throttle_trusted_networks
    ):
        return peer
    try:
        peer_address = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    if not any(peer_address in network for network in config.throttle_trusted_networks):
        return peer
    forwarded = connection.headers.get(config.throttle_client_header)
    if forwarded is None:
        return peer
    candidate = forwarded.split(",", 1)[0].strip()
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return peer


async def _authorize(
    config: ServiceConfig,
    authorization: str | None,
    key_store: KeyStore | None = None,
    failed_throttle: _FailedAuthThrottle | None = None,
    source: str | None = None,
) -> Principal:
    """Compare the whole header value in constant time, against every credential.

    Starlette decodes request headers as latin-1, so a single byte >= 0x80
    yields a `str` that ``compare_digest`` rejects with ``TypeError``. Comparing
    the encoded forms keeps every input on the 401 path.

    More than one credential may be accepted at once (see
    ``ServiceConfig.accepted_auth_headers``), and the loop below deliberately
    does **not** short-circuit on the first match: an early ``return`` would
    make the response time depend on *which* credential the caller presented,
    handing an attacker a way to learn the ordering, and would make a match
    measurably cheaper than a miss. Every entry is compared on every request,
    and the results are accumulated. A static credential match now returns
    before a key-store lookup, so an observer can distinguish those credential
    classes. That deliberate trade does not reveal which static credential (or
    which key) matched within either class.
    """
    expected = config.accepted_auth_headers
    presented = b"" if authorization is None else authorization.encode("utf-8", "surrogateescape")
    matched = False
    for candidate in expected:
        matched |= secrets.compare_digest(presented, candidate.encode("utf-8", "surrogateescape"))
    if matched:
        return Principal("static", None)
    # This check follows the complete constant-time static comparison, so a
    # legitimate static credential is never throttled. Its source defaults to
    # the ASGI peer; a configured header is used only after `_client_source`
    # has verified that same peer against the explicit trusted-network list.
    if key_store is not None and failed_throttle is not None and failed_throttle.exhausted(source):
        # Deliberately record a client network address on failed authorization
        # only; successful requests are never logged this way.
        logging.getLogger("dicon_serve.auth").warning(
            "auth.failed",
            extra={
                "fields": {
                    "throttle_source": source or "<unknown-client>",
                    "throttle_exhausted": True,
                }
            },
        )
        raise Unauthorized("authorization failed")
    store_failed = False
    if key_store is not None:
        try:
            record = await key_store.verify(authorization)
            if record:
                return Principal(
                    "key",
                    record.key_id,
                    record.quota_audio_seconds,
                    record.consumed_audio_seconds,
                    record.scopes,
                    record.project_id,
                )
        except Exception:
            # Static fleet credentials were compared above and remain available
            # during key-store outages; all key-store failures fail closed.
            logging.getLogger("dicon_serve.auth").error("keystore.verify_failed")
            store_failed = True
    # Preserve the historical no-credentials no-op only when no additive key
    # store is configured.
    if not expected and key_store is None:
        return Principal("anonymous", None)
    # A store that RAISED never compared the credential, so this attempt is not
    # evidence of guessing and must not spend the source's budget. Charging it
    # would let a Table outage lock out legitimate clients whose SDK retries:
    # the bucket empties during the outage and refills at one token a second
    # after it. This opens no bypass -- an attacker who can force a raise still
    # has nothing validated, and so learns nothing.
    if failed_throttle is not None and not store_failed:
        had_budget = failed_throttle.record_failure(source)
        logging.getLogger("dicon_serve.auth").warning(
            "auth.failed",
            extra={
                "fields": {
                    "throttle_source": source or "<unknown-client>",
                    "throttle_exhausted": False,
                    # A bool: whether the source still had a token, not a count.
                    "budget_available": had_budget,
                }
            },
        )
    raise Unauthorized("authorization failed")


def _enforce_quota(principal: Principal) -> None:
    """Refuse exhausted keys at admission; running sessions are grace-bounded.

    Consumption is written only when a session ends, so one admitted session
    can overrun its remaining credit until the in-stream grace cutoff cancels
    it. Concurrent admissions would all observe the same balance, so the
    scheduler admits one live session per quota-bearing key on a host (#246);
    sessions on different hosts, the key-store verification cache (five
    seconds by default) and storage propagation can still leave the observed
    balance stale. This bounds abuse; it is not a hard spending limit.
    """
    # Fleet and unauthenticated operational principals never represent a
    # customer balance, even when a key store is configured beside them.
    if (
        principal.kind == "key"
        and principal.quota_audio_seconds is not None
        and principal.consumed_audio_seconds >= principal.quota_audio_seconds
    ):
        raise QuotaExhausted("audio quota exhausted")


def _storage_surface(principal: Principal) -> str:
    """Return where this principal's recorded content is owned.

    Only the control plane issues ``surface_playground``, on playground grants,
    and it is read from the verified key record. Nothing the client sends can
    select it (#103).
    """
    if principal.kind == "key" and "surface_playground" in principal.scopes:
        return "playground"
    return "api"


def _enforce_scope(principal: Principal, required: str) -> None:
    """Refuse restricted keys missing ``required``; empty scopes are unrestricted.

    Empty means unrestricted for backward compatibility: records issued before
    scope support decode with no scopes field and must keep working.
    """
    if principal.scopes and required not in principal.scopes:
        raise Forbidden("token lacks required scope")


def _enforce_entitlements(
    principal: Principal, request: SessionCreate, scheduler: Scheduler
) -> None:
    """Refuse keys beyond their grants; empty scopes remain unrestricted except content.

    Empty scopes mean records issued before entitlement support retain their
    established unrestricted behavior for pre-existing capabilities, just as
    they do for route scopes. Content retention remains fail-closed.
    """
    if scheduler.config.asr_engine == "heat4" and request.mode is not Mode.MT:
        raise InvalidRequest("heat4 supports mt_asr only")
    # Content retention did not exist when unscoped keys were issued, so an
    # empty scope list cannot grant it. This follows the fail-closed direction
    # for malformed `speakers_*` scopes below. It applies only to issued keys:
    # anonymous and static principals have no key record to entitle.
    if (
        request.store_content
        and principal.key_id is not None
        and "store_content" not in principal.scopes
    ):
        scheduler.metrics.inc("entitlement_rejections")
        raise Forbidden("token is not entitled to content retention")
    if not principal.scopes:
        return
    mode_scope = "mode_mt" if request.mode is Mode.MT else "mode_ts"
    if (
        any(scope.startswith("mode_") for scope in principal.scopes)
        and mode_scope not in principal.scopes
    ):
        scheduler.metrics.inc("entitlement_rejections")
        raise Forbidden("token is not entitled to this mode")
    # A `speakers_*` scope not supported by the configured engine is a
    # malformed grant, and it must fail CLOSED. Ignoring it would silently
    # leave the key unrestricted on speaker count -- an issuance typo such as
    # `speakers_10` would widen the grant instead of narrowing it, which is the
    # wrong direction for a security control.
    speaker_scopes = [scope for scope in principal.scopes if scope.startswith("speakers_")]
    limit = scheduler.config.speaker_identity_limit
    valid = {f"speakers_{i}": i for i in range(1, limit + 1)}
    if any(scope not in valid for scope in speaker_scopes):
        scheduler.metrics.inc("entitlement_rejections")
        raise Forbidden("token carries a malformed speaker entitlement")
    speaker_limits = [valid[scope] for scope in speaker_scopes]
    declared_speakers = (
        limit if request.expected_num_speakers == "auto" else int(request.expected_num_speakers)
    )
    if speaker_limits and declared_speakers > min(speaker_limits):
        scheduler.metrics.inc("entitlement_rejections")
        raise Forbidden("token is not entitled to this speaker count")


def _read_wav(payload: bytes, sample_rate: int) -> np.ndarray:
    import soundfile as sf

    try:
        audio, rate = sf.read(io.BytesIO(payload), dtype="float32")
    except Exception as exc:
        raise InvalidRequest("body must be a supported audio file") from exc
    if rate != sample_rate:
        raise InvalidRequest(f"audio must be {sample_rate} Hz; got {rate}")
    if audio.ndim == 2:
        if audio.shape[1] != 1:
            raise InvalidRequest("audio must be mono")
        audio = audio[:, 0]
    if audio.ndim != 1 or len(audio) == 0 or not np.isfinite(audio).all():
        raise InvalidRequest("audio must be non-empty, mono, and finite")
    return np.asarray(audio, dtype=np.float32)
