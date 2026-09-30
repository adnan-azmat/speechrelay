"""Fair, bounded command scheduler and sole owner of mutable inference state."""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextlib
import itertools
import logging
import queue
import resource
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from enum import Enum
from typing import Any

import numpy as np

from dicon_serve.runtime import current_rss_gb
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.content import ContentRecorder
from dicon_serve.service.engine import AudioWork, EngineEvent, InferenceEngine
from dicon_serve.service.errors import (
    InvalidRequest,
    NotReady,
    Overloaded,
    ServiceError,
    SessionNotFound,
)
from dicon_serve.service.host_slots import HostSlotPool
from dicon_serve.service.metrics import Metrics
from dicon_serve.service.protocol import Mode, SessionAccepted, SessionCreate
from dicon_serve.service.session import Session, SessionState
from dicon_serve.service.turns import TurnLog
from dicon_serve.service.usage import UsageJournal


class _Kind(str, Enum):
    CREATE = "create"
    ENROLL = "enroll"
    START = "start"
    AUDIO = "audio"
    FINISH = "finish"
    CANCEL = "cancel"
    STATS = "stats"
    DRAIN = "drain"
    CANCEL_ALL = "cancel_all"
    FAIL = "fail"
    PING = "ping"
    DETACH = "detach"
    RESUME_ATTACH = "resume_attach"


@dataclass
class _Command:
    kind: _Kind
    session_id: str | None
    value: Any
    future: concurrent.futures.Future
    enqueued_monotonic: float = dataclass_field(default_factory=time.monotonic)


class _OutboundMailbox:
    """Bounded event queue that coalesces partials but preserves terminal data."""

    def __init__(self, loop: asyncio.AbstractEventLoop, limit: int):
        self._loop = loop
        self._limit = limit
        self._items: deque[dict] = deque()
        self._lock = threading.Lock()
        self._available = asyncio.Event()

    def put(self, event: dict) -> str:
        with self._lock:
            if len(self._items) < self._limit:
                outcome = "accepted"
                self._items.append(event)
            elif event["type"] == "transcript.partial":
                outcome = self._coalesce_partial(event)
            else:
                outcome = self._make_room_for(event)
            if self._items:
                self._loop.call_soon_threadsafe(self._available.set)
            return outcome

    def _coalesce_partial(self, event: dict) -> str:
        """Fold a new partial into the queued one for the same speaker.

        Partials are append-only deltas, so folding must concatenate rather
        than replace or the receiver silently loses committed words.
        """
        for index in range(len(self._items) - 1, -1, -1):
            old = self._items[index]
            if old["type"] != "transcript.partial" or old.get("speaker") != event.get("speaker"):
                continue
            if _partials_adjoin(old, event):
                _absorb_partial(event, old)
                self._items[index] = event
                return "coalesced"
            # This speaker already has a word gap. The newest text is more
            # useful than stale text, and the receiver detects the gap from
            # `stable_prefix_words` either way.
            self._items[index] = event
            return "dropped"
        return "dropped"

    def _make_room_for(self, event: dict) -> str:
        """Admit an essential event by reclaiming a replaceable one."""
        if self._reclaim_partial():
            self._items.append(event)
            return "accepted"
        if len(self._items) < self._limit + 8:
            self._items.append(event)
            return "accepted"
        if event["type"] == "session.completed":
            # The sender must receive closure even after model state is gone.
            for index, old in enumerate(self._items):
                if old["type"] != "session.completed":
                    del self._items[index]
                    self._items.append(event)
                    return "accepted"
        return "overflow"

    def _reclaim_partial(self) -> bool:
        """Drop one queued partial, merging it forward when that is lossless."""
        for index, old in enumerate(self._items):
            if old["type"] != "transcript.partial":
                continue
            for later in itertools.islice(self._items, index + 1, None):
                if (
                    later["type"] == "transcript.partial"
                    and later["speaker"] == old["speaker"]
                    and _partials_adjoin(old, later)
                ):
                    _absorb_partial(later, old)
                    break
            del self._items[index]
            return True
        return False

    async def get(self) -> dict:
        while True:
            with self._lock:
                if self._items:
                    item = self._items.popleft()
                    if not self._items:
                        self._available.clear()
                    return item
                # A previously scheduled call_soon(set) may run after the
                # consumer emptied the queue. Clear that stale wakeup while
                # holding the same lock used by producers.
                self._available.clear()
            await self._available.wait()

    def prepend(self, events: list[dict]) -> None:
        """Queue replayed events ahead of everything already waiting.

        Called by ``begin_resume`` while the scheduler's event lock is held, so
        a replay snapshot and its insertion into the mailbox are one atomic
        step: no event can be emitted between them, so nothing replays twice.
        The mailbox limit may be exceeded briefly by the replay; it is bounded
        by the resume ring's own count bound.
        """
        with self._lock:
            for event in reversed(events):
                self._items.appendleft(event)
            if self._items:
                self._loop.call_soon_threadsafe(self._available.set)


class ResumeUnavailable(Exception):
    """A reattach request cannot be satisfied.

    ``reason`` is one of ``unknown_session`` (no live session under that id —
    unknown, completed or cancelled), ``already_connected`` (another transport
    holds it), ``gap`` (the presented ``seq`` is older than the retained ring
    or beyond the newest event; the client must start a new session) and
    ``disabled`` (the worker has resume switched off). The message is safe to
    send to the client and says which of these it is, so a failed resume is
    never mistaken for a partial replay.
    """

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message


class Scheduler:
    """Async facade over one dedicated model-owner thread.

    HTTP/WebSocket tasks only submit immutable commands and consume bounded
    event queues. The worker thread owns every ``Session`` and every engine
    mutation. It collects commands briefly, coalesces audio per session, and
    calls ``engine.process`` once so the real engine can batch diarizer sessions
    and ASR rows across independent clients.
    """

    def __init__(
        self,
        engine_factory: Callable[[], InferenceEngine],
        config: ServiceConfig | None = None,
        metrics: Metrics | None = None,
        on_usage: Callable[[str, float], Awaitable[None]] | None = None,
    ):
        self.config = config or ServiceConfig()
        self.metrics = metrics or Metrics()
        # Disabled workers retain no journal object and pay only this branch at
        # each emit site; local durability is explicitly opt-in.
        self._usage_journal = (
            UsageJournal(self.config.usage_journal_path, self.metrics)
            if self.config.usage_journal_path is not None
            else None
        )
        self._content_recorder = (
            ContentRecorder(self.config.content_spool_path, self.metrics)
            if self.config.content_spool_path is not None
            else None
        )
        # PER-HOST admission budget shared with co-tenant worker processes
        # through advisory locks on a shared directory (issue #58). Both
        # settings must be present; the default is no pool at all, so an
        # undeployed worker behaves exactly as before.
        self._host_slots = (
            HostSlotPool(self.config.host_slot_dir, self.config.host_max_sessions)
            if self.config.host_slot_dir is not None and self.config.host_max_sessions is not None
            else None
        )
        self.metrics.set("host_slot_budget", float(self.config.host_max_sessions or 0))
        self.metrics.set("host_slots_held", 0.0)
        self._on_usage = on_usage
        # Strong references to in-flight quota writes. asyncio keeps only a
        # WEAK reference to a bare `create_task`, so an unreferenced task can
        # be garbage-collected mid-execution — here that would silently lose a
        # consumption write, i.e. unbilled audio. `_CachingKeyStore` already
        # holds its background flush task for the same reason.
        self._usage_tasks: set[asyncio.Task] = set()
        self._engine_factory = engine_factory
        self._commands: queue.Queue[_Command] = queue.Queue(
            maxsize=self.config.max_pending_sessions * 8
        )
        self._control: queue.Queue[_Command] = queue.Queue(
            maxsize=self.config.max_pending_sessions * 4 + 8
        )
        self._event_queues: dict[str, _OutboundMailbox] = {}
        # Keep owners exactly as long as mailboxes: either mismatch would leak
        # identity state or make a still-live session impossible to reattach.
        self._session_owners: dict[str, tuple[str, str | None]] = {}
        self._claimed_transports: set[str] = set()
        self._terminal_mailboxes: dict[str, float] = {}
        # SR-098: per-session bounded ring of recently emitted events, kept
        # only while resume is enabled. Empty dict otherwise, so the disabled
        # path retains nothing and behaves exactly as before.
        self._resume_buffers: dict[str, deque] = {}
        self._event_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop_requested = threading.Event()
        self._failed_reason: str | None = None
        self._draining = False
        self._metadata: dict = {}
        self._logger = logging.getLogger("dicon_serve.scheduler")

    @property
    def ready(self) -> bool:
        return self._ready.is_set() and self._failed_reason is None and not self._draining

    @property
    def draining(self) -> bool:
        return self._draining

    @property
    def failed_reason(self) -> str | None:
        return self._failed_reason

    @property
    def metadata(self) -> dict:
        return dict(self._metadata)

    async def start(self) -> None:
        if self._thread is not None:
            return
        self._loop = asyncio.get_running_loop()
        self._stop_requested.clear()
        self._thread = threading.Thread(target=self._run, name="dicon-model-owner", daemon=False)
        self._thread.start()
        while not self._ready.is_set() and self._failed_reason is None:
            if not self._thread.is_alive():
                raise RuntimeError("inference worker exited during startup")
            await asyncio.sleep(0.02)
        if self._failed_reason is not None:
            raise RuntimeError("inference worker failed during startup")

    async def create(
        self,
        request: SessionCreate,
        *,
        key_id: str | None = None,
        principal_kind: str = "anonymous",
        project_id: str | None = None,
        quota_audio_seconds: float | None = None,
        quota_consumed_at_admission: float = 0.0,
        storage_surface: str = "api",
    ) -> SessionAccepted:
        accepted = await self._submit(
            _Kind.CREATE,
            None,
            (
                request,
                key_id,
                principal_kind,
                project_id,
                quota_audio_seconds,
                quota_consumed_at_admission,
                storage_surface,
            ),
        )
        with self._event_lock:
            self._event_queues[accepted.session_id] = _OutboundMailbox(
                self._loop, self.config.max_pending_events
            )
            self._session_owners[accepted.session_id] = (principal_kind, key_id)
            if self.config.resume_enabled:
                self._resume_buffers[accepted.session_id] = deque(
                    maxlen=self.config.resume_buffer_events
                )
        return accepted

    async def enroll(self, session_id: str, pcm: bytes) -> None:
        await self._submit(_Kind.ENROLL, session_id, _pcm_to_float(pcm))

    async def start_stream(self, session_id: str) -> None:
        await self._submit(_Kind.START, session_id, None)

    async def push_pcm(self, session_id: str, pcm: bytes) -> None:
        if len(pcm) > self.config.max_chunk_samples * 2:
            raise InvalidRequest("audio chunk is larger than the configured limit")
        await self._submit(_Kind.AUDIO, session_id, _pcm_to_float(pcm))

    async def finish(self, session_id: str) -> None:
        await self._submit(_Kind.FINISH, session_id, None)

    async def cancel(self, session_id: str, reason: str = "cancelled") -> None:
        await self._submit(_Kind.CANCEL, session_id, reason)

    async def fail_protocol(
        self, session_id: str, *, code: str, message: str, retryable: bool
    ) -> None:
        await self._submit(_Kind.FAIL, session_id, (code, message, retryable))

    async def ping(self, session_id: str) -> None:
        await self._submit(_Kind.PING, session_id, None)

    async def next_event(self, session_id: str, timeout: float | None = None) -> dict:
        with self._event_lock:
            events = self._event_queues.get(session_id)
        if events is None:
            raise SessionNotFound("unknown session")
        try:
            if timeout is None:
                event = await events.get()
            else:
                event = await asyncio.wait_for(events.get(), timeout)
            if event["type"] == "session.completed":
                self.release(session_id)
            return event
        except asyncio.TimeoutError:
            raise

    def release(self, session_id: str) -> None:
        """Release transport-owned output state after completion/disconnect."""
        with self._event_lock:
            self._claimed_transports.discard(session_id)
            self._terminal_mailboxes.pop(session_id, None)
            self._event_queues.pop(session_id, None)
            self._session_owners.pop(session_id, None)
            self._resume_buffers.pop(session_id, None)

    def at_session_limit(self) -> bool:
        """Whether this worker's live sessions already fill ``max_sessions``.

        Read from the transport mailboxes without waiting for the model-owner
        thread, so it can miss a create still in flight; `_create` stays the
        binding check. It only lets the ingress try another worker (#82).
        """
        with self._event_lock:
            live = sum(1 for sid in self._event_queues if sid not in self._terminal_mailboxes)
        return live >= self.config.max_sessions

    def claim(self, session_id: str, owner: tuple[str, str | None] | None = None) -> bool:
        """Atomically grant one live transport ownership of a session mailbox."""
        with self._event_lock:
            if session_id not in self._event_queues or session_id in self._claimed_transports:
                return False
            if owner is not None and self._session_owners.get(session_id) != owner:
                self.metrics.inc("session_ownership_rejections")
                return False
            self._claimed_transports.add(session_id)
            return True

    async def begin_resume(
        self, session_id: str, last_seq: int, owner: tuple[str, str | None] | None = None
    ) -> int:
        """Attach a reattaching transport and queue the events it missed.

        Authentication is NOT handled here — the caller must have run the same
        check a fresh connection runs. When supplied, ``owner`` is checked
        atomically with the mailbox claim; a session id is a public identifier,
        not a credential. Atomically under the event lock: verifies the session
        is resumable, snapshots every buffered event with ``seq`` strictly
        greater than ``last_seq``, claims the transport and prepends that
        snapshot to the mailbox so the new transport's first reads deliver
        exactly the missed events, in order, before anything live. Returns the
        replay count.

        Raises :class:`ResumeUnavailable` — never silently replays a partial
        history — when the requested ``seq`` is older than the ring still holds
        or beyond the newest emitted event.
        """
        if not self.config.resume_enabled:
            raise ResumeUnavailable("disabled", "session resume is disabled on this worker")
        with self._event_lock:
            buffer_ = self._resume_buffers.get(session_id)
            events = self._event_queues.get(session_id)
            if buffer_ is None or events is None:
                raise ResumeUnavailable(
                    "unknown_session",
                    (
                        f"session {session_id} cannot be resumed: unknown, "
                        "completed or cancelled; start a new session"
                    ),
                )
            if owner is not None and self._session_owners.get(session_id) != owner:
                self.metrics.inc("session_ownership_rejections")
                raise ResumeUnavailable(
                    "unknown_session",
                    (
                        f"session {session_id} cannot be resumed: unknown, "
                        "completed or cancelled; start a new session"
                    ),
                )
            if session_id in self._claimed_transports:
                raise ResumeUnavailable(
                    "already_connected", "session is already attached to a live connection"
                )
            if not buffer_:
                raise ResumeUnavailable(
                    "gap",
                    (
                        f"cannot resume session {session_id} from seq {last_seq}: "
                        "no events are retained; start a new session"
                    ),
                )
            oldest, newest = buffer_[0]["seq"], buffer_[-1]["seq"]
            if last_seq + 1 < oldest or last_seq > newest:
                raise ResumeUnavailable(
                    "gap",
                    (
                        f"cannot resume session {session_id} from seq {last_seq}: "
                        f"only events from seq {oldest} (retained through {newest}) "
                        "are available; start a new session"
                    ),
                )
            replay = [event for event in buffer_ if event["seq"] > last_seq]
            self._claimed_transports.add(session_id)
            events.prepend(replay)
        # The worker clears the detached marker and emits the
        # `session.resumed` ack, which lands in the mailbox after the replayed
        # events and keeps seq order intact. A session that went terminal
        # between claim and here still delivers its retained terminal event;
        # the attach itself is then a no-op.
        with contextlib.suppress(ServiceError):
            await self._submit(_Kind.RESUME_ATTACH, session_id, len(replay))
        return len(replay)

    async def detach_transport(self, session_id: str) -> None:
        """Release the transport claim but let the session survive (resume on).

        The counterpart of an abrupt disconnect when resume is enabled: instead
        of cancelling, free the claim so a reattach can win it, and let the
        model owner start the bounded grace window. The model owner ignores
        this command when another transport has already won the claim, so an
        ATTACH-then-DETACH race can never mark a live, attached session as
        detached.
        """
        with self._event_lock:
            self._claimed_transports.discard(session_id)
        with contextlib.suppress(ServiceError):
            await self._submit(_Kind.DETACH, session_id, None)

    def _claim_holds(self, session_id: str) -> bool:
        with self._event_lock:
            return session_id in self._claimed_transports

    async def stats(self) -> dict:
        return await self._submit(_Kind.STATS, None, None)

    async def begin_drain(self) -> None:
        self._draining = True
        self._ready.clear()
        if self._thread is None or not self._thread.is_alive():
            return
        await self._submit(_Kind.DRAIN, None, None)

    async def cancel_all(self, reason: str = "shutdown") -> None:
        """Cancel all live sessions after a bounded drain deadline."""
        if self._thread is None or not self._thread.is_alive():
            return
        await self._submit(_Kind.CANCEL_ALL, None, reason)

    async def shutdown(self) -> None:
        if self._thread is None:
            return
        self._draining = True
        self._ready.clear()
        thread = self._thread
        try:
            if thread.is_alive():
                # This path is independent of bounded request queues, so
                # overload cannot hide or reject the only stop signal.
                self._stop_requested.set()
        finally:
            await asyncio.to_thread(thread.join, self.config.drain_timeout_seconds + 5)
            if thread.is_alive():
                raise RuntimeError("model-owner thread did not stop")
            self._thread = None
            # After the model owner has stopped, so every terminal record has
            # been enqueued. Bounded inside, so a stalled filesystem delays
            # shutdown rather than preventing it.
            if self._usage_journal is not None:
                await asyncio.to_thread(self._usage_journal.close)
            if self._content_recorder is not None:
                await asyncio.to_thread(self._content_recorder.shutdown)

    async def _submit(self, kind: _Kind, session_id: str | None, value: Any) -> Any:
        if self._thread is None or not self._thread.is_alive():
            raise NotReady("inference worker is not running")
        future: concurrent.futures.Future = concurrent.futures.Future()
        command = _Command(kind, session_id, value, future)
        try:
            if kind in {
                _Kind.CANCEL,
                _Kind.CANCEL_ALL,
                _Kind.FAIL,
                _Kind.DRAIN,
                _Kind.STATS,
                _Kind.DETACH,
                _Kind.RESUME_ATTACH,
            }:
                self._control.put_nowait(command)
            else:
                self._commands.put_nowait(command)
        except queue.Full as exc:
            self.metrics.inc("scheduler_rejections")
            raise Overloaded("worker command queue is full") from exc
        return await asyncio.wrap_future(future)

    def _run(self) -> None:
        sessions: OrderedDict[str, Session] = OrderedDict()
        engine: InferenceEngine | None = None
        try:
            engine = self._engine_factory()
            engine.warmup()
            if self._stop_requested.is_set():
                return
            self._metadata = engine.metadata()
            self._ready.set()
            self.metrics.set("worker_ready", 1)
            self._logger.info("worker.ready", extra={"fields": self._metadata})
            while True:
                if self._stop_requested.is_set():
                    self._stop_sessions(sessions, engine, {}, set(), {})
                    break
                self._sync_host_slots(sessions)
                commands = self._collect_commands(
                    {
                        sid
                        for sid, session in sessions.items()
                        if session.state is SessionState.STREAMING
                    }
                )
                if not commands:
                    self._expire_idle(sessions, engine)
                    self._enforce_quota_grace(sessions, engine)
                    self._update_metrics(sessions, engine)
                    continue
                audio: OrderedDict[str, list[np.ndarray]] = OrderedDict()
                final: set[str] = set()
                pending: dict[str, list[concurrent.futures.Future]] = {}
                for command in commands:
                    # Claim atomically before mutating state. Cancellation of
                    # an asyncio waiter can otherwise make set_result raise in
                    # this sole model-owner thread.
                    if not command.future.set_running_or_notify_cancel():
                        continue
                    self.metrics.observe_latency(
                        "command_queue_delay_seconds", time.monotonic() - command.enqueued_monotonic
                    )
                    try:
                        if command.kind is _Kind.CREATE:
                            command.future.set_result(
                                self._create(sessions, engine, *command.value)
                            )
                        elif command.kind is _Kind.ENROLL:
                            self._enroll(sessions, engine, command.session_id, command.value)
                            command.future.set_result(None)
                        elif command.kind is _Kind.START:
                            self._start_session(sessions, command.session_id)
                            command.future.set_result(None)
                        elif command.kind is _Kind.AUDIO:
                            session = self._session(sessions, command.session_id)
                            max_total = int(self.config.max_audio_seconds * self.config.sample_rate)
                            session.reserve_audio(
                                len(command.value),
                                max_total=max_total,
                                max_queued=self.config.max_queued_audio_samples,
                            )
                            audio.setdefault(session.session_id, []).append(command.value)
                            pending.setdefault(session.session_id, []).append(command.future)
                        elif command.kind is _Kind.FINISH:
                            session = self._session(sessions, command.session_id)
                            if session.state is not SessionState.STREAMING:
                                raise InvalidRequest(
                                    f"cannot finish a {session.state.value} session"
                                )
                            session.transition(SessionState.FLUSHING)
                            session.flush_started_monotonic = time.monotonic()
                            final.add(session.session_id)
                            pending.setdefault(session.session_id, []).append(command.future)
                        elif command.kind is _Kind.CANCEL:
                            self._discard_pending(command.session_id, audio, final, pending)
                            self._cancel(sessions, engine, command.session_id, command.value)
                            command.future.set_result(None)
                        elif command.kind is _Kind.FAIL:
                            self._discard_pending(command.session_id, audio, final, pending)
                            session = self._session(sessions, command.session_id)
                            code, message, retryable = command.value
                            self._emit(
                                session,
                                "error",
                                {"code": code, "message": message, "retryable": retryable},
                            )
                            self._cancel(sessions, engine, command.session_id, "protocol error")
                            command.future.set_result(None)
                        elif command.kind is _Kind.PING:
                            session = self._session(sessions, command.session_id)
                            session.touch()
                            self._emit(session, "pong", {})
                            command.future.set_result(None)
                        elif command.kind is _Kind.STATS:
                            command.future.set_result(self._stats(sessions))
                        elif command.kind is _Kind.DRAIN:
                            self._draining = True
                            # SR-098 Part 1: tell every live session a drain
                            # started, so a connected client can finish or
                            # reconnect deliberately instead of guessing from
                            # the eventual close code.
                            for session in sessions.values():
                                if not session.state.terminal:
                                    self._emit(session, "drain_notice", {})
                            command.future.set_result(None)
                        elif command.kind is _Kind.DETACH:
                            session = self._session(sessions, command.session_id)
                            # A reattach that won the claim between the old
                            # transport's discard and this command's processing
                            # must not be marked detached (ATTACH/DETACH race).
                            if (
                                not self._claim_holds(command.session_id)
                                and not session.state.terminal
                            ):
                                session.mark_detached(time.monotonic())
                            command.future.set_result(None)
                        elif command.kind is _Kind.RESUME_ATTACH:
                            session = self._session(sessions, command.session_id)
                            session.clear_detached()
                            session.touch()
                            self.metrics.inc("resume_attaches")
                            self._emit(session, "resumed", {"replayed_events": int(command.value)})
                            command.future.set_result(None)
                        elif command.kind is _Kind.CANCEL_ALL:
                            self._reject_queued_commands()
                            for sid in list(sessions):
                                self._discard_pending(sid, audio, final, pending)
                                if not sessions[sid].state.terminal:
                                    self._cancel(sessions, engine, sid, str(command.value))
                            command.future.set_result(None)
                    except Exception as exc:
                        command.future.set_exception(_safe_error(exc))
                if self._stop_requested.is_set():
                    self._stop_sessions(sessions, engine, audio, final, pending)
                    break
                if audio or final:
                    self._process_audio(sessions, engine, audio, final, pending)
                self._expire_idle(sessions, engine)
                self._enforce_quota_grace(sessions, engine)
                self._update_metrics(sessions, engine)
        except Exception as exc:
            self._failed_reason = type(exc).__name__
            self.metrics.inc("worker_failures")
            self._logger.exception(
                "worker.failed", extra={"fields": {"exception_type": type(exc).__name__}}
            )
            if engine is not None:
                for session in list(sessions.values()):
                    with contextlib.suppress(Exception):
                        engine.cancel(session.session_id)
                    if not session.state.terminal:
                        session.transition(SessionState.FAILED)
                        self._emit(
                            session,
                            "error",
                            {
                                "code": "internal",
                                "message": "inference worker failed",
                                "retryable": False,
                            },
                        )
                        self._emit(
                            session,
                            "completed",
                            {
                                "audio_seconds": session.audio_samples / self.config.sample_rate,
                                "reason": "failed",
                            },
                        )
                sessions.clear()
            for command_queue in (self._control, self._commands):
                while True:
                    try:
                        command = command_queue.get_nowait()
                    except queue.Empty:
                        break
                    if command.future.set_running_or_notify_cancel():
                        command.future.set_exception(NotReady("inference worker failed"))
        finally:
            self._ready.clear()
            self.metrics.set("worker_ready", 0)
            if engine is not None:
                engine.close()
            if self._host_slots is not None:
                self._host_slots.close()

    def _stop_sessions(
        self,
        sessions: OrderedDict[str, Session],
        engine: InferenceEngine,
        audio: OrderedDict[str, list[np.ndarray]],
        final: set[str],
        pending: dict[str, list[concurrent.futures.Future]],
    ) -> None:
        for sid in list(sessions):
            self._discard_pending(sid, audio, final, pending)
            if not sessions[sid].state.terminal:
                self._cancel(sessions, engine, sid, "shutdown")
        self._reject_queued_commands()

    def _collect_commands(
        self, streaming: frozenset[str] | set[str] = frozenset()
    ) -> list[_Command]:
        """The next batch of commands, controls first.

        A batch waits up to `batch_wait_ms` for more audio so sessions share
        model calls, but each connection has at most one audio push in flight
        (the WebSocket loop awaits it), so once every streaming session has
        supplied audio or a finish, waiting longer cannot grow the batch and
        only delays it (#259; workspace docs/planning/2026-09-28/n3-efficiency/
        review-3/REVIEW-3.md). Commands already queued are still taken.
        """
        controls: list[_Command] = []
        while True:
            try:
                controls.append(self._control.get_nowait())
            except queue.Empty:
                break
        if controls:
            return controls
        try:
            first = self._commands.get(timeout=0.1)
        except queue.Empty:
            return []
        commands = [first]
        missing = set(streaming)

        def supplied(command: _Command) -> None:
            if command.kind in (_Kind.AUDIO, _Kind.FINISH):
                missing.discard(command.session_id)

        supplied(first)
        deadline = time.monotonic() + self.config.batch_wait_ms / 1000.0
        while len(commands) < self.config.max_sessions * 4:
            try:
                commands.append(self._control.get_nowait())
                continue
            except queue.Empty:
                pass
            if streaming and not missing:
                try:
                    command = self._commands.get_nowait()
                except queue.Empty:
                    break
                commands.append(command)
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                command = self._commands.get(timeout=remaining)
            except queue.Empty:
                break
            commands.append(command)
            supplied(command)
        return commands

    def _create(
        self,
        sessions: OrderedDict[str, Session],
        engine: InferenceEngine,
        request: SessionCreate,
        key_id: str | None = None,
        principal_kind: str = "anonymous",
        project_id: str | None = None,
        quota_audio_seconds: float | None = None,
        quota_consumed_at_admission: float = 0.0,
        storage_surface: str = "api",
    ) -> SessionAccepted:
        if self._draining:
            raise NotReady("worker is draining")
        # Do not accept and silently ignore an advertised protocol field (#83).
        # Recording is deliberately disabled until its policy prerequisites land.
        if request.store_content is True and self._content_recorder is None:
            self.metrics.inc("content_unavailable_rejections")
            raise InvalidRequest("content retention is not enabled on this worker")
        active = [session for session in sessions.values() if not session.state.terminal]
        if len(active) >= self.config.max_sessions:
            self.metrics.inc("session_rejections")
            raise Overloaded("active-session limit reached")
        # A single customer key must not be able to occupy every slot on this
        # worker (issue #29, SR-032). `key_id is None` is an operational
        # principal -- an anonymous caller or the static fleet credential -- and
        # is deliberately never capped: the fleet's own health checks and drain
        # calls present that credential.
        if (
            key_id is not None
            and self.config.max_sessions_per_key is not None
            and sum(1 for session in active if session.key_id == key_id)
            >= self.config.max_sessions_per_key
        ):
            self.metrics.inc("session_rejections")
            self.metrics.inc("per_key_session_rejections")
            raise Overloaded("per-key session limit reached")
        # A quota-bearing key gets one live session (#246). Its balance is
        # checked at admission and charged later, so each concurrent session
        # would otherwise see the same balance and run to its own grace cutoff:
        # one 300 s playground grant opened on two sockets streamed 750 s.
        quota_key = key_id if principal_kind == "key" and quota_audio_seconds is not None else None
        if quota_key is not None and any(session.key_id == quota_key for session in active):
            self.metrics.inc("session_rejections")
            self.metrics.inc("per_key_session_rejections")
            raise Overloaded("per-key session limit reached")
        if len(active) >= self.config.max_sortformer_sessions:
            self.metrics.inc("session_rejections")
            raise Overloaded("Sortformer-session admission limit reached")
        # Auto needs the full identity grant: four normally, eight for HEAT4.
        # Recognition rows are a separate limit under HEAT4.
        declared = (
            self.config.speaker_identity_limit
            if request.expected_num_speakers == "auto"
            else int(request.expected_num_speakers)
        )
        if declared > self.config.max_speakers_per_session:
            self.metrics.inc("session_rejections")
            self.metrics.inc("speaker_width_rejections")
            raise Overloaded("declared speaker count exceeds this worker's measured capability")
        enrolled_mix = request.mode is Mode.TS or any(session.mode is Mode.TS for session in active)
        if enrolled_mix and len(active) + 1 > self.config.max_sessions_with_enrollment:
            self.metrics.inc("session_rejections")
            raise Overloaded("mixed enrolled-session limit reached")
        reserved_rows = (
            1
            if request.mode is Mode.TS
            else (
                4 if request.expected_num_speakers == "auto" else int(request.expected_num_speakers)
            )
        )
        if self.config.asr_engine == "heat4" and request.mode is Mode.MT:
            # Replacements can use every recognition stream even in a one-speaker session.
            reserved_rows = 4
        if (
            sum(session.active_rows for session in active) + reserved_rows
            > self.config.max_asr_rows
        ):
            self.metrics.inc("session_rejections")
            raise Overloaded("ASR-row admission limit reached")
        enrolled_rows = sum(session.active_rows for session in active if session.mode is Mode.TS)
        if request.mode is Mode.TS and enrolled_rows + 1 > self.config.max_enrolled_asr_rows:
            self.metrics.inc("session_rejections")
            raise Overloaded("enrolled ASR-row admission limit reached")
        # Claimed last, so a cheaper rejection never burns a host slot. These
        # are the only cross-process checks: every other limit above is per
        # worker. A lock or slot claimed for a session that is then refused or
        # never inserted is dropped by the next `_sync_host_slots`.
        if (
            self._host_slots is not None
            and quota_key is not None
            and not self._host_slots.claim_key(quota_key)
        ):
            self.metrics.inc("session_rejections")
            self.metrics.inc("per_key_session_rejections")
            raise Overloaded("per-key session limit reached")
        if self._host_slots is not None and not self._host_slots.claim():
            self.metrics.inc("session_rejections")
            self.metrics.inc("host_slot_rejections")
            raise Overloaded("host session budget reached")
        sid = uuid.uuid4().hex
        rid = request.client_request_id or uuid.uuid4().hex
        session = Session(
            sid,
            rid,
            request.mode,
            request.expected_num_speakers,
            active_rows=reserved_rows,
            key_id=key_id,
            principal_kind=principal_kind,
            project_id=project_id,
            quota_audio_seconds=quota_audio_seconds,
            quota_consumed_at_admission=quota_consumed_at_admission,
            storage_surface=storage_surface,
        )
        session.transition(
            SessionState.ENROLLING if request.mode is Mode.TS else SessionState.READY
        )
        try:
            engine.open(session)
        except Exception:
            # open() may have installed only part of the backend state.
            # The session is never inserted, so the next reconciliation drops
            # this claimed fd; there is deliberately no second release site.
            with contextlib.suppress(Exception):
                engine.cancel(sid)
            raise
        if self._content_recorder is not None and request.store_content is True:
            requested = request.retention_seconds
            if requested is None:
                retention = self.config.content_default_retention_seconds
            elif requested <= 0:
                retention = 0
            else:
                retention = min(requested, self.config.content_max_retention_seconds)
                if retention != requested:
                    self._logger.warning(
                        "content.retention_clamped",
                        extra={"fields": {"requested": requested, "resolved": retention}},
                    )
            if retention > 0:
                session.store_content = True
                session.content_retention_seconds = retention
                session.turns = TurnLog()
                self._content_recorder.open(session, sample_rate=self.config.sample_rate)
        sessions[sid] = session
        self.metrics.inc("sessions_created")
        self._logger.info(
            "session.created",
            extra={
                "fields": {
                    "session_id": sid,
                    "request_id": rid,
                    "mode": request.mode.value,
                    "expected_num_speakers": request.expected_num_speakers,
                }
            },
        )
        return SessionAccepted(
            session_id=sid,
            request_id=rid,
            state=session.state.value,
            websocket_url=f"/v1/sessions/{sid}/stream",
            enrollment_required=request.mode is Mode.TS,
        )

    def _sync_host_slots(self, sessions: OrderedDict[str, Session]) -> None:
        """Hold exactly one host slot per live session, and each live quota key's lock.

        Claiming happens in `_create`; releasing happens only here. Both run on
        the sole model-owner thread, so a claim and its session insertion are
        atomic with respect to this reconciliation and a slot can never be
        released out from under an admitted session.
        """
        if self._host_slots is None:
            return
        live = [session for session in sessions.values() if not session.state.terminal]
        self._host_slots.release_to(len(live))
        self._host_slots.release_keys_except(
            {
                session.key_id
                for session in live
                if session.principal_kind == "key"
                and session.quota_audio_seconds is not None
                and session.key_id is not None
            }
        )
        self.metrics.set("host_slots_held", float(self._host_slots.held))

    def _enroll(
        self,
        sessions: OrderedDict[str, Session],
        engine: InferenceEngine,
        session_id: str | None,
        audio: np.ndarray,
    ) -> None:
        session = self._session(sessions, session_id)
        if session.state is not SessionState.ENROLLING:
            raise InvalidRequest(
                f"enrollment is not accepted while session is {session.state.value}"
            )
        limit = int(self.config.max_enrollment_seconds * self.config.sample_rate)
        if len(audio) > limit:
            raise InvalidRequest("enrollment-duration limit exceeded")
        if len(audio) < int(0.5 * self.config.sample_rate):
            raise InvalidRequest("enrollment must contain at least 0.5 seconds")
        started = time.perf_counter()
        try:
            engine.enroll(session, audio)
        except Exception as exc:
            self._logger.exception(
                "enrollment.failed",
                extra={
                    "fields": {
                        "session_id": session.session_id,
                        "request_id": session.request_id,
                        "exception_type": type(exc).__name__,
                    }
                },
            )
            engine.cancel(session.session_id)
            session.transition(SessionState.FAILED)
            self._emit(
                session,
                "error",
                {"code": "internal", "message": "enrollment failed", "retryable": False},
            )
            self._emit(session, "completed", {"audio_seconds": 0.0, "reason": "failed"})
            sessions.pop(session.session_id, None)
            raise RuntimeError("enrollment inference failed") from exc
        self.metrics.observe_latency("enrollment_setup_seconds", time.perf_counter() - started)
        session.enrolled = True
        session.transition(SessionState.READY)
        self.metrics.observe_latency(
            "enrollment_audio_seconds", len(audio) / self.config.sample_rate
        )
        self._emit(session, "state", {"state": session.state.value})

    def _start_session(self, sessions: OrderedDict[str, Session], session_id: str | None) -> None:
        session = self._session(sessions, session_id)
        if session.mode is Mode.TS and not session.enrolled:
            raise InvalidRequest("TS-ASR requires enrollment before streaming")
        if session.state is not SessionState.READY:
            raise InvalidRequest(f"cannot start a {session.state.value} session")
        session.transition(SessionState.STREAMING)
        session.stream_started_monotonic = time.monotonic()
        self._emit(session, "state", {"state": session.state.value})

    def _process_audio(
        self,
        sessions: OrderedDict[str, Session],
        engine: InferenceEngine,
        audio: OrderedDict[str, list[np.ndarray]],
        final: set[str],
        pending: dict[str, list[concurrent.futures.Future]],
    ) -> None:
        work: list[AudioWork] = []
        for sid in OrderedDict.fromkeys((*audio.keys(), *final)):
            chunks = audio.get(sid, [])
            merged = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
            work.append(AudioWork(sid, merged, sid in final))
        started = time.perf_counter()
        try:
            produced = engine.process(work)
            elapsed = time.perf_counter() - started
            self.metrics.observe_batch("scheduler_batch_size", len(work))
            self.metrics.observe_latency("scheduler_batch_seconds", elapsed)
            for name, value in engine.metrics().items():
                self.metrics.set(name, value)
            for item in work:
                session = sessions.get(item.session_id)
                if session is not None:
                    session.release_audio(len(item.audio))
                    if session.store_content and self._content_recorder is not None:
                        self._content_recorder.audio(session, item.audio)
                    # Checkpoint here, not at admission: `reserve_audio`
                    # advances the accepted and queued counts together, so
                    # processed audio only moves forward once a batch is
                    # consumed. A hard kill then loses at most one interval,
                    # and it is lost in the customer's favour.
                    if (
                        self._usage_journal is not None
                        and session.processed_audio_samples - session.usage_last_checkpoint_samples
                        >= self.config.usage_checkpoint_seconds * self.config.sample_rate
                    ):
                        self._usage_journal.emit(
                            session, sample_rate=self.config.sample_rate, terminal=False
                        )
                    if (
                        self.config.quota_writeback_seconds > 0
                        and session.processed_audio_samples - session.usage_last_writeback_samples
                        >= self.config.quota_writeback_seconds * self.config.sample_rate
                    ):
                        self._flush_quota(session)
            # Bounded catch-up can progress a session that supplied no new
            # audio in this transport cohort. Deliver those events as well.
            for session_id, engine_events in produced.items():
                session = sessions.get(session_id)
                if session is None:
                    continue
                for event in engine_events:
                    self._engine_event(session, event)
                if session.state.terminal:
                    sessions.pop(session_id, None)
            for item in work:
                for future in pending.get(item.session_id, []):
                    if not future.done():
                        future.set_result(None)
        except Exception as exc:
            safe = _safe_error(exc)
            # Publish loss of readiness before resolving client futures.  A
            # caller awakened below must never race ahead and admit work to a
            # model owner whose fatal batch error is still unwinding.
            self._ready.clear()
            self.metrics.set("worker_ready", 0)
            self._logger.exception(
                "inference.batch_failed",
                extra={
                    "fields": {"exception_type": type(exc).__name__, "batch_sessions": len(work)}
                },
            )
            for item in work:
                with contextlib.suppress(Exception):
                    engine.cancel(item.session_id)
                session = sessions.get(item.session_id)
                if session is None:
                    for future in pending.get(item.session_id, []):
                        if not future.done():
                            future.set_exception(safe)
                    continue
                session.queued_audio_samples = 0
                if not session.state.terminal:
                    session.transition(SessionState.FAILED)
                    self._emit(
                        session,
                        "error",
                        {"code": "internal", "message": "inference failed", "retryable": False},
                    )
                    self._emit(
                        session,
                        "completed",
                        {
                            "audio_seconds": session.audio_samples / self.config.sample_rate,
                            "reason": "failed",
                        },
                    )
                sessions.pop(item.session_id, None)
                for future in pending.get(item.session_id, []):
                    if not future.done():
                        future.set_exception(safe)
            self.metrics.inc("inference_failures")
            # A model-batch exception is not proven session-local. Stop using
            # this mutable owner and let the process supervisor replace it.
            raise RuntimeError("batched inference failed") from exc

    def _engine_event(self, session: Session, event: EngineEvent) -> None:
        now = time.monotonic()
        if event.kind == "partial" and session.first_partial_monotonic is None:
            session.first_partial_monotonic = now
            origin = session.stream_started_monotonic or session.created_monotonic
            self.metrics.observe_latency("time_to_first_partial_seconds", now - origin)
        if event.kind == "partial":
            origin = session.stream_started_monotonic or session.created_monotonic
            audio_end = float(event.payload.get("audio_end_s", 0.0))
            self.metrics.observe_latency(
                "partial_latency_seconds", max(0.0, now - origin - audio_end)
            )
        if event.kind == "completed" and not session.state.terminal:
            if session.state is SessionState.STREAMING:
                session.transition(SessionState.FLUSHING)
            session.transition(SessionState.COMPLETED)
            if session.flush_started_monotonic is not None:
                self.metrics.observe_latency(
                    "finalization_latency_seconds", now - session.flush_started_monotonic
                )
            self.metrics.observe_latency(
                "session_lifetime_seconds", now - session.created_monotonic
            )
        elif event.kind == "final":
            self.metrics.inc("final_transcripts")
        elif event.kind == "partial":
            self.metrics.inc("partial_transcripts")
        self._emit(
            session,
            event.kind,
            {key: value for key, value in event.payload.items() if not key.startswith("_")},
            word_times=event.payload.get("_word_times"),
        )

    @staticmethod
    def _discard_pending(
        session_id: str | None,
        audio: OrderedDict[str, list[np.ndarray]],
        final: set[str],
        pending: dict[str, list[concurrent.futures.Future]],
    ) -> None:
        """Invalidate work collected before a same-cohort terminal command."""
        sid = str(session_id)
        audio.pop(sid, None)
        final.discard(sid)
        for future in pending.pop(sid, []):
            if not future.done():
                future.set_result(None)

    def _cancel(
        self,
        sessions: OrderedDict[str, Session],
        engine: InferenceEngine,
        session_id: str | None,
        reason: str,
    ) -> None:
        session = self._session(sessions, session_id)
        if session.state.terminal:
            return
        engine.cancel(session.session_id)
        session.transition(SessionState.CANCELLED)
        session.queued_audio_samples = 0
        # Publish engine-owned gauges before the terminal event can wake a
        # transport that immediately scrapes metrics.
        for name, value in engine.metrics().items():
            self.metrics.set(name, value)
        self.metrics.inc("sessions_cancelled")
        self._logger.info(
            "session.cancelled",
            extra={
                "fields": {
                    "session_id": session.session_id,
                    "request_id": session.request_id,
                    "reason": _reason_category(reason),
                }
            },
        )
        self._emit(
            session,
            "completed",
            {
                "audio_seconds": session.audio_samples / self.config.sample_rate,
                "reason": "timeout" if reason == "idle timeout" else "cancelled",
            },
        )
        sessions.pop(session.session_id, None)
        # A cancelled session can never be resumed; drop its ring immediately
        # so replay state cannot outlive the admission slot it consumed.
        with self._event_lock:
            self._resume_buffers.pop(session.session_id, None)

    def _expire_idle(self, sessions: OrderedDict[str, Session], engine: InferenceEngine) -> None:
        now = time.monotonic()
        for session in list(sessions.values()):
            if session.state.terminal:
                continue
            if session.slow_consumer:
                reason = "slow consumer"
            elif (
                session.detached_monotonic is not None
                and session.detached_beyond_grace(now, self.config.resume_grace_seconds)
                and not self._claim_holds(session.session_id)
            ):
                # SR-098: nobody reattached within the grace window; cancel
                # exactly as a disconnect would have without resume.
                reason = "resume grace expired"
            elif now - session.last_activity_monotonic > self.config.idle_timeout_seconds:
                reason = "idle timeout"
            else:
                continue
            self._cancel(sessions, engine, session.session_id, reason)
            self.metrics.inc(
                {
                    "slow consumer": "slow_consumer_cancellations",
                    "resume grace expired": "resume_grace_expirations",
                    "idle timeout": "sessions_timed_out",
                }[reason]
            )
        # A client may create a session and never connect. Preserve its terminal
        # event briefly for diagnostics, then bound transport-only tombstones.
        cutoff = now - max(60.0, self.config.idle_timeout_seconds)
        with self._event_lock:
            stale = [
                sid
                for sid, ended in self._terminal_mailboxes.items()
                if ended < cutoff and sid not in self._claimed_transports
            ]
            for sid in stale:
                self._terminal_mailboxes.pop(sid, None)
                self._event_queues.pop(sid, None)
                self._session_owners.pop(sid, None)
                self._resume_buffers.pop(sid, None)

    def _enforce_quota_grace(
        self, sessions: OrderedDict[str, Session], engine: InferenceEngine
    ) -> None:
        for session in list(sessions.values()):
            if (
                session.state.terminal
                or session.key_id is None
                or session.quota_audio_seconds is None
            ):
                continue
            quota = session.quota_audio_seconds
            total = (
                session.quota_consumed_at_admission
                + session.processed_audio_samples / self.config.sample_rate
            )
            grace = quota * self.config.quota_grace_multiplier
            if total >= quota and not session.quota_warned:
                session.quota_warned = True
                self.metrics.inc("quota_warnings")
                self._emit(
                    session,
                    "quota_warning",
                    {
                        "quota_audio_seconds": quota,
                        "consumed_audio_seconds": total,
                        "grace_audio_seconds": grace,
                    },
                )
            if total >= grace:
                self._cancel(sessions, engine, session.session_id, "quota exhausted")
                self.metrics.inc("quota_cancellations")

    def _flush_quota(self, session: Session) -> None:
        """Write whole-sample deltas, which telescope exactly to the session total.

        KeyStore.add_consumption is additive, so it expects deltas rather than
        a running total that would over-charge on every flush.
        """
        if session.key_id is None or self._on_usage is None:
            return
        delta = session.processed_audio_samples - session.usage_last_writeback_samples
        if delta <= 0:
            return
        session.usage_last_writeback_samples = session.processed_audio_samples
        self.metrics.inc("quota_writebacks")
        self._loop.call_soon_threadsafe(
            self._schedule_usage, session.key_id, delta / self.config.sample_rate
        )

    def _emit(
        self, session: Session, kind: str, payload: dict, word_times: list | None = None
    ) -> None:
        if kind == "completed" and session.store_content and self._content_recorder is not None:
            # Turns go last: a final can still extend or correct them (#268).
            for turn in session.turns.lines() if session.turns is not None else ():
                self._content_recorder.transcript(
                    session,
                    {"session_id": session.session_id, "request_id": session.request_id, **turn},
                )
            self._content_recorder.close(
                session, sample_rate=self.config.sample_rate, reason=payload.get("reason")
            )
        if kind == "completed" and self._usage_journal is not None:
            self._usage_journal.emit(
                session,
                sample_rate=self.config.sample_rate,
                terminal=True,
                reason=payload.get("reason"),
            )
        if kind == "completed":
            self._flush_quota(session)
            now = time.monotonic()
            # Container logs are the only record of a live session once the
            # client is gone (#233): say how it ended and whether the reader
            # fell behind.
            self._logger.info(
                "session.completed",
                extra={
                    "fields": {
                        "session_id": session.session_id,
                        "reason": payload.get("reason"),
                        "audio_seconds": payload.get("audio_seconds"),
                        "finalization_seconds": None
                        if session.flush_started_monotonic is None
                        else round(now - session.flush_started_monotonic, 3),
                        "partials_coalesced": session.partials_coalesced,
                        "slow_consumer": session.slow_consumer,
                    }
                },
            )
        type_map = {
            "state": "session.state",
            "partial": "transcript.partial",
            "final": "transcript.final",
            "speaker": "speaker.update",
            "completed": "session.completed",
            "error": "error",
            "pong": "pong",
            "drain_notice": "drain.notice",
            "resumed": "session.resumed",
            "quota_warning": "quota.warning",
        }
        event = {
            "type": type_map[kind],
            "session_id": session.session_id,
            "request_id": session.request_id,
            "seq": session.next_event_seq(),
            **payload,
        }
        if kind == "partial" and session.store_content and session.turns is not None:
            session.turns.partial(event, word_times)
        if kind == "final" and session.store_content and self._content_recorder is not None:
            # Store the wire event, not the payload: stored transcript readers
            # depend on `type` and the contracts/v1 stored_transcript_lines pin (#102).
            self._content_recorder.transcript(session, event)
            if session.turns is not None:
                session.turns.final(event)
        if self.config.resume_enabled:
            # The ring records every emitted event with its seq, whether or not
            # the mailbox later coalesces or drops it — a client that missed a
            # coalesced partial gets it back on replay. Buffer append and
            # mailbox enqueue share the event lock so `begin_resume` can never
            # snapshot an event that is not yet in (or already past) the
            # mailbox; otherwise one emission could be delivered twice.
            with self._event_lock:
                buffer_ = self._resume_buffers.get(session.session_id)
                if buffer_ is not None:
                    buffer_.append(dict(event))
                events = self._event_queues.get(session.session_id)
                if events is None:
                    return
                outcome = events.put(event)
        else:
            with self._event_lock:
                events = self._event_queues.get(session.session_id)
            if events is None:
                return
            outcome = events.put(event)
        if kind == "completed":
            with self._event_lock:
                self._terminal_mailboxes[session.session_id] = time.monotonic()
        if outcome in {"dropped", "coalesced"}:
            self.metrics.inc("partial_events_coalesced")
            session.partials_coalesced += 1
        elif outcome == "overflow":
            self.metrics.inc("event_queue_overflows")
            session.slow_consumer = True

    def _schedule_usage(self, key_id: str, seconds: float) -> None:
        """Run durable quota accounting on the asyncio loop, never this thread."""
        task = asyncio.create_task(self._write_usage(key_id, seconds))
        self._usage_tasks.add(task)
        task.add_done_callback(self._usage_tasks.discard)

    async def _write_usage(self, key_id: str, seconds: float) -> None:
        try:
            await self._on_usage(key_id, seconds)
        except Exception:
            # Accounting is useful after a session ends, but must never hold
            # the model-owner thread hostage or turn a completed session into
            # a failed one.
            self._logger.exception(
                "scheduler.usage_write_failed", extra={"fields": {"key_id": key_id}}
            )

    def _stats(self, sessions: OrderedDict[str, Session]) -> dict:
        active = [session for session in sessions.values() if not session.state.terminal]
        return {
            "ready": self.ready,
            "draining": self._draining,
            "active_sessions": len(active),
            "reserved_asr_rows": sum(session.active_rows for session in active),
            "queued_audio_samples": sum(session.queued_audio_samples for session in active),
            "states": {
                state.value: sum(s.state is state for s in sessions.values())
                for state in SessionState
            },
        }

    def _reject_queued_commands(self) -> None:
        for command_queue in (self._control, self._commands):
            while True:
                try:
                    queued = command_queue.get_nowait()
                except queue.Empty:
                    break
                if queued.future.set_running_or_notify_cancel():
                    queued.future.set_exception(NotReady("inference worker is stopping"))

    def _update_metrics(self, sessions: OrderedDict[str, Session], engine: InferenceEngine) -> None:
        stats = self._stats(sessions)
        self.metrics.set("active_sessions", stats["active_sessions"])
        self.metrics.set("reserved_asr_rows", stats["reserved_asr_rows"])
        self.metrics.set("queued_audio_samples", stats["queued_audio_samples"])
        self.metrics.set("command_queue_depth", self._commands.qsize())
        self.metrics.set("control_queue_depth", self._control.qsize())
        for name, value in engine.metrics().items():
            self.metrics.set(name, value)
        self.metrics.set("process_rss_bytes", int(current_rss_gb() * 1_000_000_000))
        self.metrics.set("process_peak_rss_bytes", _peak_rss_bytes())
        usage = resource.getrusage(resource.RUSAGE_SELF)
        self.metrics.set("process_cpu_seconds", usage.ru_utime + usage.ru_stime)

    @staticmethod
    def _session(sessions: OrderedDict[str, Session], session_id: str | None) -> Session:
        try:
            return sessions[str(session_id)]
        except KeyError as exc:
            raise SessionNotFound("unknown session") from exc


def _partials_adjoin(older: dict, newer: dict) -> bool:
    """Whether `newer` continues exactly where `older` stopped."""
    return newer["stable_prefix_words"] == older["stable_prefix_words"] + len(older["appended"])


def _absorb_partial(newer: dict, older: dict) -> None:
    """Extend `newer` backwards so it also carries `older`'s committed words.

    Only the committed prefix merges. `open_word` is replaceable by definition,
    so the newer one wins outright.
    """
    newer["stable_prefix_words"] = older["stable_prefix_words"]
    newer["appended"] = list(older["appended"]) + list(newer["appended"])


def _pcm_to_float(pcm: bytes) -> np.ndarray:
    if not pcm or len(pcm) % 2:
        raise InvalidRequest("PCM payload must contain complete signed 16-bit samples")
    samples = np.frombuffer(pcm, dtype="<i2")
    return (samples.astype(np.float32) / 32768.0).copy()


def decode_audio_b64(value: str, *, max_bytes: int | None = None) -> bytes:
    if max_bytes is not None and len(value) > ((max_bytes + 2) // 3) * 4 + 4:
        raise InvalidRequest("audio_b64 is larger than the configured limit")
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, TypeError) as exc:
        raise InvalidRequest("audio_b64 is not valid base64") from exc
    if max_bytes is not None and len(decoded) > max_bytes:
        raise InvalidRequest("audio_b64 is larger than the configured limit")
    return decoded


def _reason_category(reason: str) -> str:
    if reason == "idle timeout":
        return "idle_timeout"
    if reason == "shutdown":
        return "shutdown"
    if reason == "protocol error":
        return "protocol_error"
    if reason == "websocket disconnect":
        return "disconnect"
    if reason == "slow consumer":
        return "slow_consumer"
    if reason == "resume grace expired":
        return "resume_grace_expired"
    return "client"


def _safe_error(exc: Exception) -> Exception:
    if isinstance(exc, (InvalidRequest, NotReady, Overloaded, SessionNotFound)):
        return exc
    if isinstance(exc, (ValueError, BufferError)):
        return InvalidRequest(str(exc))
    return RuntimeError("internal inference failure")


def _peak_rss_bytes() -> int:
    # Linux reports ru_maxrss in KiB. This service's supported deployment is Linux.
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)
