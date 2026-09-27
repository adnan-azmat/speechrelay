"""Issued API keys and storage backends.

Tokens contain 160 bits of uniformly random secret material.  SHA-256 with a
per-key random salt is consequently the appropriate verifier: a slow KDF only
protects low-entropy, human-chosen passwords, while its CPU cost here would be
taken directly from realtime transcription and an offline table thief still
cannot feasibly brute-force a 160-bit secret.  The entropy floor is therefore
an invariant, enforced by ``issue``.

The plaintext token is returned exactly once by ``issue`` and is never
recoverable.  Verification results are cached for at most five seconds by
default, so revocation takes effect within the cache TTL plus storage
propagation.  Last-used timestamps are deliberately coarse (about 60 seconds)
and can be disabled for read-only worker identities.

Quota admission is deliberately soft: a session is admitted from the balance
observed at its start and writes its processed duration only at its end. A key
with remaining credit can therefore overrun by one session, concurrent
admissions can each see the same remaining balance, and the verification cache
(five seconds by default) plus storage propagation can make that balance stale.
It bounds abuse rather than providing a hard spending limit.

``TableKeyStore`` is verified against real Azure Table Storage (SR-030, #27).
Its Azure imports remain lazy so this module imports on hosts without the SDK.
The SDK is hash-pinned into the serving image as of 5aa71b1 (#67), with all
196/196 constraint pins matched, so ``DICON_KEYSTORE=table`` runs there.  Imports
occur at construction and raise ``RuntimeError`` when the packages are absent,
so configuring this backend against an image that lacks them yields a worker
that does not start at all, rather than one that fails later on a request.

Verification cache misses can be guarded by a global token bucket.  Its default
of 100 storage lookups/second with a 200-lookup burst is a judgement call, not
a measured figure: no legitimate workload for this service was benchmarked
against it, and the reasoning is only that a worker serves a handful of
concurrent sessions rather than high request rates, so steady-state traffic
costs one storage read per key per cache TTL.  It is a
storage-read mitigation, not a request rate limiter: requests can still arrive
without bound.  A throttled miss is faster than a storage read and is therefore
externally distinguishable by timing; ``_authorize`` already has a documented
static-credential versus key-store timing distinction.  Set either lookup
limit to zero to disable this optional throttle explicitly.
"""

from __future__ import annotations

import abc
import asyncio
import fcntl
import hashlib
import json
import logging
import math
import os
import random
import re
import secrets
import tempfile
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable


_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"
_KEY_ID_LENGTH = 16
_SECRET_LENGTH = 32
_PARTITION = "apikey"
_CONSUMPTION_MAX_ATTEMPTS = 5


@dataclass(frozen=True)
class KeyRecord:
    key_id: str
    label: str
    created_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None
    quota_audio_seconds: float | None = None
    consumed_audio_seconds: float = 0.0
    expires_at: datetime | None = None
    # scopes == () means UNRESTRICTED so records issued before scopes existed keep working.
    scopes: tuple[str, ...] = ()
    # project_id == None means UNATTRIBUTED so records issued before it existed keep working.
    project_id: str | None = None


@dataclass(frozen=True)
class IssuedKey:
    record: KeyRecord
    token: str


@dataclass(frozen=True)
class _StoredKey:
    record: KeyRecord
    salt: bytes
    digest: bytes


class KeyStore(abc.ABC):
    @abc.abstractmethod
    async def verify(self, presented: str) -> KeyRecord | None: ...

    @abc.abstractmethod
    async def issue(self, *, label: str, ttl_seconds: float | None = None,
                    scopes: tuple[str, ...] = (),
                    project_id: str | None = None) -> IssuedKey: ...

    @abc.abstractmethod
    async def revoke(self, key_id: str) -> bool: ...

    @abc.abstractmethod
    async def list_keys(self) -> list[KeyRecord]: ...

    @abc.abstractmethod
    async def add_consumption(self, key_id: str, seconds: float) -> None: ...

    def set_metrics(self, metrics: Any) -> None:
        """Attach optional service metrics; backends without metrics are no-ops."""

    async def aclose(self) -> None:
        """Release optional background resources."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_token(presented: object) -> tuple[str, str] | None:
    """Return key id and secret only for the exact fixed-width token format."""
    if not isinstance(presented, str):
        return None
    token = presented.rsplit(" ", 1)[-1]
    # Reject length before indexes or character work; malformed values never
    # reach storage and thus cannot turn into a lookup oracle.
    if len(token) != 4 + _KEY_ID_LENGTH + 1 + _SECRET_LENGTH:
        return None
    if not token.startswith("srk_") or token[20] != "_":
        return None
    key_id, secret = token[4:20], token[21:]
    if any(char not in _ALPHABET for char in key_id + secret):
        return None
    return key_id, secret


class _CachingKeyStore(KeyStore):
    def __init__(self, *, cache_seconds: float = 5.0, cache_size: int = 4096,
                 last_used_seconds: float = 60.0, track_last_used: bool = True,
                 clock: Callable[[], float] | None = None,
                 lookup_rate: float | None = 100.0,
                 lookup_burst: float | None = 200.0) -> None:
        self.cache_seconds = cache_seconds
        self.cache_size = cache_size
        self.last_used_seconds = last_used_seconds
        self.track_last_used = track_last_used
        self._clock = clock or __import__("time").monotonic
        self._cache: OrderedDict[str, tuple[float, _StoredKey | None]] = OrderedDict()
        self._pending_last_used: dict[str, datetime] = {}
        self._last_flushed: dict[str, float] = {}
        self._flush_task: asyncio.Task[None] | None = None
        self._flush_lock = asyncio.Lock()
        self._logger = logging.getLogger("dicon_serve.keystore")
        self._metrics: Any = None
        self._lookup_rate = _validated_limit(lookup_rate, "lookup_rate")
        self._lookup_burst = _validated_limit(lookup_burst, "lookup_burst")
        # A burst below one token can never reach the >= 1.0 grant threshold, so
        # the bucket would refuse every storage lookup forever while still
        # reporting itself enabled: every issued key would 401 permanently while
        # static credentials kept working. Refuse it loudly instead -- an
        # operator who wants the throttle off has an explicit zero for that.
        if (self._lookup_enabled and self._lookup_burst is not None
                and self._lookup_burst < 1.0):
            raise ValueError(
                "lookup_burst must be >= 1 to grant any lookup, or 0 to disable "
                f"the throttle; got {self._lookup_burst}")
        self._lookup_tokens = self._lookup_burst if self._lookup_enabled else 0.0
        self._lookup_refilled_at = self._clock()
        self._lookup_lock = asyncio.Lock()
        self._lookup_throttle_drained = False

    @property
    def _lookup_enabled(self) -> bool:
        return (self._lookup_rate is not None and self._lookup_rate > 0
                and self._lookup_burst is not None and self._lookup_burst > 0)

    def set_metrics(self, metrics: Any) -> None:
        self._metrics = metrics

    async def verify(self, presented: str) -> KeyRecord | None:
        parsed = _parse_token(presented)
        if parsed is None:
            return None
        key_id, secret = parsed
        now = self._clock()
        cached = self._cache.get(key_id)
        used_lookup_token = False
        if cached is not None and cached[0] > now:
            stored = cached[1]
            self._cache.move_to_end(key_id)
        else:
            if not await self._take_lookup_token():
                return None
            used_lookup_token = True
            stored = await self._get(key_id)
            self._cache[key_id] = (now + self.cache_seconds, stored)
            self._cache.move_to_end(key_id)
            while len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)
        if (stored is None or stored.record.revoked_at is not None
                or (stored.record.expires_at is not None
                    and stored.record.expires_at <= _utcnow())):
            return None
        if not secrets.compare_digest(stored.digest, hashlib.sha256(
                stored.salt + secret.encode("ascii")).digest()):
            return None
        await self._refund_lookup_token(used_lookup_token)
        self._note_last_used(key_id)
        return stored.record

    async def _take_lookup_token(self) -> bool:
        """Take one storage-read token without waiting; false means skip now.

        The clock is read *under the lock* and the refill point only ever moves
        forward.  ``verify`` samples its own ``now`` before awaiting, so a
        concurrent caller can reach this point holding a timestamp older than
        one already recorded.  Honouring that older value would credit time
        that had already been spent: measured before this was fixed, one stale
        timestamp replenished a full burst with zero real time elapsed, which
        left the sustained rate unbounded under exactly the concurrent load
        this guard exists to bound.
        """
        if not self._lookup_enabled:
            return True
        async with self._lookup_lock:
            now = self._clock()
            if now > self._lookup_refilled_at:
                self._lookup_tokens = min(
                    self._lookup_burst,
                    self._lookup_tokens
                    + (now - self._lookup_refilled_at) * self._lookup_rate)
                self._lookup_refilled_at = now
            if self._lookup_tokens < 1.0:
                # Re-armed on recovery rather than latched for the life of the
                # process: a latched flag reports a sustained, worsening drain
                # exactly as loudly as a one-off blip. Still one line per
                # episode, not per skipped lookup -- a log flood is the attack's
                # payoff. The counter below moves on every skipped lookup.
                if not self._lookup_throttle_drained:
                    self._lookup_throttle_drained = True
                    self._logger.warning("keystore.lookup_throttled")
                if self._metrics is not None:
                    self._metrics.inc("keystore_lookup_throttled")
                return False
            self._lookup_throttle_drained = False
            self._lookup_tokens -= 1.0
            return True

    async def _refund_lookup_token(self, used_lookup_token: bool) -> None:
        if not used_lookup_token or not self._lookup_enabled:
            return
        async with self._lookup_lock:
            self._lookup_tokens = min(self._lookup_burst, self._lookup_tokens + 1.0)

    def _note_last_used(self, key_id: str) -> None:
        if not self.track_last_used:
            return
        self._pending_last_used[key_id] = _utcnow()
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = asyncio.create_task(self._flush_background())

    async def _flush_background(self) -> None:
        await asyncio.sleep(0)
        await self.flush_last_used()

    async def flush_last_used(self, *, force: bool = False) -> None:
        """Best-effort coalesced flush; never let observability fail a request."""
        async with self._flush_lock:
            now = self._clock()
            due = [(key_id, used_at) for key_id, used_at in self._pending_last_used.items()
                   if force or now - self._last_flushed.get(key_id, float("-inf")) >= self.last_used_seconds]
            for key_id, used_at in due:
                try:
                    await self._set_last_used(key_id, used_at)
                except Exception:
                    self._logger.exception("keystore.last_used_flush_failed",
                                           extra={"fields": {"key_id": key_id}})
                else:
                    self._pending_last_used.pop(key_id, None)
                    self._last_flushed[key_id] = now

    async def aclose(self) -> None:
        """Finish pending best-effort observability work before shutdown."""
        task = self._flush_task
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self.flush_last_used(force=True)

    async def issue(self, *, label: str, ttl_seconds: float | None = None,
                    scopes: tuple[str, ...] = (),
                    project_id: str | None = None) -> IssuedKey:
        ttl_seconds = _validated_limit(ttl_seconds, "ttl_seconds")
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError(f"ttl_seconds must be positive; got {ttl_seconds}")
        if any(not isinstance(scope, str) or re.fullmatch(r"[a-z0-9_]+", scope) is None
               for scope in scopes):
            raise ValueError("scopes must contain only [a-z0-9_]+ names")
        if (project_id is not None and (not isinstance(project_id, str)
                                       or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", project_id) is None)):
            raise ValueError("project_id must be [A-Za-z0-9_-]{1,64} or None")
        key_id = "".join(secrets.choice(_ALPHABET) for _ in range(_KEY_ID_LENGTH))
        secret = "".join(secrets.choice(_ALPHABET) for _ in range(_SECRET_LENGTH))
        created_at = _utcnow()
        record = KeyRecord(key_id, label, created_at, None, None,
                           expires_at=(None if ttl_seconds is None
                                       else created_at + timedelta(seconds=ttl_seconds)),
                           scopes=tuple(scopes), project_id=project_id)
        stored = _StoredKey(record, secrets.token_bytes(16), b"")
        stored = _StoredKey(record, stored.salt, hashlib.sha256(
            stored.salt + secret.encode("ascii")).digest())
        await self._put(stored)
        self._cache.pop(key_id, None)
        return IssuedKey(record, f"srk_{key_id}_{secret}")

    async def revoke(self, key_id: str) -> bool:
        revoked = await self._revoke(key_id, _utcnow())
        self._cache.pop(key_id, None)
        return revoked

    async def add_consumption(self, key_id: str, seconds: float) -> None:
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError(f"seconds must be a finite non-negative number; got {seconds}")
        await self._add_consumption(key_id, seconds)

    @abc.abstractmethod
    async def _get(self, key_id: str) -> _StoredKey | None: ...
    @abc.abstractmethod
    async def _put(self, stored: _StoredKey) -> None: ...
    @abc.abstractmethod
    async def _revoke(self, key_id: str, when: datetime) -> bool: ...
    @abc.abstractmethod
    async def _set_last_used(self, key_id: str, when: datetime) -> None: ...
    @abc.abstractmethod
    async def _add_consumption(self, key_id: str, seconds: float) -> None: ...


class FileKeyStore(_CachingKeyStore):
    """Stdlib JSON key store for local development and tests (POSIX-only lock)."""
    def __init__(self, path: str | Path, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.path = Path(path)
        self._lock = asyncio.Lock()

    async def _read(self) -> dict[str, _StoredKey]:
        if not self.path.exists():
            return {}
        raw = json.loads(await asyncio.to_thread(self.path.read_text, encoding="utf-8"))
        return {stored.record.key_id: stored for stored in map(_decode, raw) if stored is not None}

    async def _write(self, keys: dict[str, _StoredKey]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps([_encode(item) for item in keys.values()], separators=(",", ":"))
        def write() -> None:
            fd, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".keystore-", text=True)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(data)
                os.replace(temp, self.path)
                os.chmod(self.path, 0o600)
            except BaseException:
                try: os.unlink(temp)
                except FileNotFoundError: pass
                raise
        await asyncio.to_thread(write)

    async def _mutate(self, change: Callable[[dict[str, _StoredKey]], Any],
                      *, new_key_id: str | None = None) -> Any:
        """Hold a process-wide POSIX lock across read, modify, and replace."""
        def mutate() -> Any:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = self.path.with_suffix(self.path.suffix + ".lock")
            with lock_path.open("a+") as lock_file:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else []
                    if new_key_id is not None and any(
                            item.get("key_id") == new_key_id for item in raw):
                        raise ValueError("key id already exists")
                    keys = {stored.record.key_id: stored
                            for stored in map(_decode, raw) if stored is not None}
                    # Revocation-only entries are written back untouched: they
                    # are the control plane's fence against a late create (#217).
                    fences = [item for item in raw if _decode(item) is None]
                    result = change(keys)
                    if result is not False:
                        data = json.dumps(
                            fences + [_encode(item) for item in keys.values()],
                            separators=(",", ":"))
                        fd, temp = tempfile.mkstemp(
                            dir=self.path.parent, prefix=".keystore-", text=True)
                        try:
                            os.fchmod(fd, 0o600)
                            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                                handle.write(data)
                            os.replace(temp, self.path)
                            os.chmod(self.path, 0o600)
                        except BaseException:
                            try:
                                os.unlink(temp)
                            except FileNotFoundError:
                                pass
                            raise
                    return result
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        return await asyncio.to_thread(mutate)

    async def _get(self, key_id: str) -> _StoredKey | None:
        async with self._lock:
            return (await self._read()).get(key_id)

    async def _put(self, stored: _StoredKey) -> None:
        async with self._lock:
            await self._mutate(
                lambda keys: keys.__setitem__(stored.record.key_id, stored),
                new_key_id=stored.record.key_id)

    async def _revoke(self, key_id: str, when: datetime) -> bool:
        def revoke(keys: dict[str, _StoredKey]) -> bool:
            stored = keys.get(key_id)
            if stored is None or stored.record.revoked_at is not None:
                return False
            keys[key_id] = _StoredKey(
                _replace(stored.record, revoked_at=when), stored.salt, stored.digest)
            return True
        async with self._lock:
            return await self._mutate(revoke)

    async def _set_last_used(self, key_id: str, when: datetime) -> None:
        def set_last_used(keys: dict[str, _StoredKey]) -> bool:
            stored = keys.get(key_id)
            if stored is None:
                return False
            keys[key_id] = _StoredKey(
                _replace(stored.record, last_used_at=when), stored.salt, stored.digest)
            return True
        async with self._lock:
            await self._mutate(set_last_used)

    async def _add_consumption(self, key_id: str, seconds: float) -> None:
        def add_consumption(keys: dict[str, _StoredKey]) -> bool:
            stored = keys.get(key_id)
            if stored is None:
                return False
            keys[key_id] = _StoredKey(
                _replace(stored.record,
                         consumed_audio_seconds=stored.record.consumed_audio_seconds + seconds),
                stored.salt, stored.digest)
            return True
        async with self._lock:
            await self._mutate(add_consumption)

    async def list_keys(self) -> list[KeyRecord]:
        async with self._lock:
            return [item.record for item in (await self._read()).values()]


class TableKeyStore(_CachingKeyStore):
    """Azure Table backend; unverified against real Azure Table Storage."""
    def __init__(self, endpoint: str | None = None, table_name: str = "apikeys", *,
                 table_client: Any = None, consumption_backoff: float = 0.02,
                 **kwargs: Any) -> None:
        super().__init__(**kwargs)
        consumption_backoff = _validated_limit(consumption_backoff, "consumption_backoff")
        if consumption_backoff < 0:
            raise ValueError("consumption_backoff must be non-negative")
        self._consumption_backoff = consumption_backoff
        if table_client is None:
            try:
                from azure.data.tables import TableServiceClient, UpdateMode
                from azure.core import MatchConditions
                from azure.identity import DefaultAzureCredential
            except ImportError as exc:
                raise RuntimeError(
                    "TableKeyStore requires the azure-data-tables and azure-identity packages") from exc
            if not endpoint:
                raise ValueError("DICON_KEYSTORE_TABLE_ENDPOINT is required for table storage")
            table_client = TableServiceClient(endpoint, credential=DefaultAzureCredential()).get_table_client(table_name)
            self._update_mode = UpdateMode.MERGE
            self._match_condition = MatchConditions.IfNotModified
        else:
            # The in-memory fake accepts the SDK's wire spelling without Azure.
            self._update_mode = "merge"
            self._match_condition = "if-not-modified"
        self._table = table_client

    async def _get(self, key_id: str) -> _StoredKey | None:
        try:
            entity = await asyncio.to_thread(
                self._table.get_entity, partition_key=_PARTITION, row_key=key_id)
        except Exception as exc:
            if getattr(exc, "status_code", None) == 404:
                return None
            raise
        return _decode(entity)

    async def _get_with_etag(self, key_id: str) -> tuple[_StoredKey, str | None] | None:
        try:
            entity = await asyncio.to_thread(
                self._table.get_entity, partition_key=_PARTITION, row_key=key_id)
        except Exception as exc:
            if getattr(exc, "status_code", None) == 404:
                return None
            raise
        stored = _decode(entity)
        return None if stored is None else (stored, _entity_etag(entity))

    async def _put(self, stored: _StoredKey) -> None:
        # Insert, never replace: a Replace upsert would overwrite a revocation
        # row the control plane left for this key id, and un-revoke it (#217).
        # An existing row fails the call with 409.
        await asyncio.to_thread(self._table.create_entity, _entity(stored))

    async def _revoke(self, key_id: str, when: datetime) -> bool:
        stored = await self._get(key_id)
        if stored is None or stored.record.revoked_at is not None:
            return False
        entity = {"PartitionKey": _PARTITION, "RowKey": key_id, "revoked_at": _stamp(when)}
        await asyncio.to_thread(self._table.update_entity, entity, mode=self._update_mode)
        return True

    async def _set_last_used(self, key_id: str, when: datetime) -> None:
        entity = {"PartitionKey": _PARTITION, "RowKey": key_id, "last_used_at": _stamp(when)}
        try:
            await asyncio.to_thread(self._table.update_entity, entity, mode=self._update_mode)
        except Exception as exc:
            if getattr(exc, "status_code", None) != 404:
                raise

    async def _add_consumption(self, key_id: str, seconds: float) -> None:
        # The update is conditional on the ETag read in the same attempt.
        # Collisions retry a bounded number of times; exhaustion raises rather
        # than silently dropping billed audio. The soft quota's documented
        # one-session overrun is unchanged: it comes from admission-time
        # balance checks, not this accounting write.
        for attempt in range(_CONSUMPTION_MAX_ATTEMPTS):
            found = await self._get_with_etag(key_id)
            if found is None:
                return
            stored, etag = found
            if etag is None:
                raise RuntimeError(f"TableKeyStore key {key_id} has no ETag")
            entity = {"PartitionKey": _PARTITION, "RowKey": key_id,
                      "consumed_audio_seconds": stored.record.consumed_audio_seconds + seconds}
            try:
                await asyncio.to_thread(
                    self._table.update_entity, entity, mode=self._update_mode, etag=etag,
                    match_condition=self._match_condition)
                return
            except Exception as exc:
                status_code = getattr(exc, "status_code", None)
                if status_code == 404:
                    return
                if status_code != 412:
                    raise
            await asyncio.sleep(self._consumption_backoff * (2 ** attempt) * random.random())
        raise RuntimeError(
            f"TableKeyStore consumption update for {key_id} collided after "
            f"{_CONSUMPTION_MAX_ATTEMPTS} attempts")

    async def list_keys(self) -> list[KeyRecord]:
        # ``query_filter`` belongs to ``query_entities``; ``list_entities``
        # hands unknown keywords to the HTTP transport, which rejects them.
        entities = await asyncio.to_thread(lambda: list(self._table.query_entities(
            query_filter="PartitionKey eq 'apikey'")))
        return [stored.record for stored in map(_decode, entities) if stored is not None]


def _validated_limit(value: float | None, name: str) -> float | None:
    """Reject non-finite limits: ``float()`` accepts "nan" and "inf" happily.

    A NaN limit compares false against every threshold, so it would disable the
    throttle without going through the documented zero; an infinite one refills
    the whole burst on the first tick and never throttles at all. Both look
    like a configured guard and are not one.
    """
    if value is None:
        return None
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number; got {value}")
    return value


def _entity_etag(entity: Any) -> str | None:
    """Azure returns the ETag in entity metadata; the in-memory fakes use a plain key."""
    metadata = getattr(entity, "metadata", None)
    if isinstance(metadata, dict) and metadata.get("etag"):
        return metadata["etag"]
    if isinstance(entity, dict):
        return entity.get("odata.etag") or entity.get("etag")
    return None


def _replace(record: KeyRecord, **changes: Any) -> KeyRecord:
    return KeyRecord(record.key_id, record.label, record.created_at,
                     changes.get("revoked_at", record.revoked_at),
                     changes.get("last_used_at", record.last_used_at),
                     changes.get("quota_audio_seconds", record.quota_audio_seconds),
                     changes.get("consumed_audio_seconds", record.consumed_audio_seconds),
                     changes.get("expires_at", record.expires_at),
                     changes.get("scopes", record.scopes),
                     changes.get("project_id", record.project_id))


def _stamp(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _unstamp(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _encode(stored: _StoredKey) -> dict[str, Any]:
    record = stored.record
    return {
        "key_id": record.key_id,
        "label": record.label,
        "created_at": _stamp(record.created_at),
        "revoked_at": _stamp(record.revoked_at),
        "last_used_at": _stamp(record.last_used_at),
        "quota_audio_seconds": record.quota_audio_seconds,
        "consumed_audio_seconds": record.consumed_audio_seconds,
        "expires_at": _stamp(record.expires_at),
        "scopes": ",".join(record.scopes),
        "project_id": record.project_id,
        "salt": stored.salt.hex(),
        "digest": stored.digest.hex(),
    }


def _entity(stored: _StoredKey) -> dict[str, Any]:
    return {"PartitionKey": _PARTITION, "RowKey": stored.record.key_id, **_encode(stored)}


def _decode(value: dict[str, Any]) -> _StoredKey | None:
    """Decode a stored key, or None for a row that holds no key material.

    The control plane revokes a key it never managed to publish by merging
    only ``revoked_at`` (#217), so such a row is a fence against a late create,
    not a key, and must read as no usable key rather than raise.
    """
    if value.get("salt") is None and value.get("digest") is None:
        return None
    record = KeyRecord(
        value["key_id"], value["label"], _unstamp(value["created_at"]),
        _unstamp(value.get("revoked_at")), _unstamp(value.get("last_used_at")),
        value.get("quota_audio_seconds"), value.get("consumed_audio_seconds", 0.0),
        _unstamp(value.get("expires_at")),
        tuple(value.get("scopes", "").split(",")) if value.get("scopes", "") else (),
        value.get("project_id"))
    return _StoredKey(record, bytes.fromhex(value["salt"]), bytes.fromhex(value["digest"]))
