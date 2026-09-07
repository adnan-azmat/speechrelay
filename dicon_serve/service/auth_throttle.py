"""Host-local failed-auth token buckets backed by advisory file locks."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import logging
import math
import os
import time
from collections.abc import Callable

# These deliberately generous defaults are a judgement call, not measured
# capacity figures. They protect Table lookups from one source without changing
# normal deployments' behaviour; operators needing a tighter policy must put a
# rate limiter in front of the service.
FAILED_AUTH_REFILL_PER_SECOND = 1.0
FAILED_AUTH_BURST = 120
FAILED_AUTH_SOURCE_CAP = 10_000
FAILED_AUTH_SOURCE_IDLE_SECONDS = 3_600.0


class HostFailedAuthThrottle:
    """Share failed-auth token buckets between worker processes on one host."""

    def __init__(
        self,
        state_dir: str,
        *,
        refill_per_second: float = FAILED_AUTH_REFILL_PER_SECOND,
        burst: int = FAILED_AUTH_BURST,
        source_cap: int = FAILED_AUTH_SOURCE_CAP,
        idle_seconds: float = FAILED_AUTH_SOURCE_IDLE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        reap_interval: float = 60.0,
    ) -> None:
        os.makedirs(state_dir, exist_ok=True)
        self._state_dir = state_dir
        self.refill_per_second = refill_per_second
        self.burst = burst
        self.source_cap = source_cap
        self.idle_seconds = idle_seconds
        self.clock = clock
        self._reap_interval = reap_interval
        self._last_reap: float | None = None
        self._store_unavailable_logged = False
        self._logger = logging.getLogger("dicon_serve.auth")
        # CLOCK_MONOTONIC is boot-relative and shared by host processes, unlike
        # wall time it cannot move backwards under NTP. Keep this directory on
        # tmpfs so a reboot does not retain timestamps from the previous boot.

    def record_failure(self, source: str | None) -> bool:
        try:
            now = self.clock()
            self._reap_if_due(now)
            fd = os.open(self._path_for(source), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                tokens, touched_at = self._read_bucket(fd, now)
                tokens = self._refill(tokens, touched_at, now)
                allowed = tokens >= 1.0
                if allowed:
                    tokens -= 1.0
                self._write_bucket(fd, tokens, now)
                return allowed
            finally:
                os.close(fd)
        except OSError:
            self._log_store_unavailable()
            # This bounds expensive verification but is not authorization: a
            # broken local store must retain today's unthrottled behaviour, not
            # turn a valid credential into an outage.
            return True

    def exhausted(self, source: str | None) -> bool:
        try:
            now = self.clock()
            self._reap_if_due(now)
            try:
                fd = os.open(self._path_for(source), os.O_RDWR)
            except FileNotFoundError:
                return False
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                tokens, touched_at = self._read_bucket(fd, now)
                tokens = self._refill(tokens, touched_at, now)
                self._write_bucket(fd, tokens, now)
                return tokens < 1.0
            finally:
                os.close(fd)
        except OSError:
            self._log_store_unavailable()
            return False

    def _path_for(self, source: str | None) -> str:
        key = source or "<unknown-client>"
        # The source can come from a trusted proxy header. Hash it so an
        # attacker-controlled value cannot become a path traversal or filename.
        filename = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return os.path.join(self._state_dir, filename)

    def _read_bucket(self, fd: int, now: float) -> tuple[float, float]:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            raw = os.read(fd, 200).decode("ascii")
        except UnicodeDecodeError:
            return float(self.burst), now
        parts = raw.split()
        if len(parts) != 2:
            return float(self.burst), now
        try:
            tokens, touched_at = float(parts[0]), float(parts[1])
        except ValueError:
            return float(self.burst), now
        if not math.isfinite(tokens) or not math.isfinite(touched_at):
            return float(self.burst), now
        return tokens, touched_at

    def _write_bucket(self, fd: int, tokens: float, touched_at: float) -> None:
        value = f"{tokens!r} {touched_at!r}\n".encode("ascii")
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, value)
        os.ftruncate(fd, len(value))

    def _refill(self, tokens: float, touched_at: float, now: float) -> float:
        elapsed = max(0.0, now - touched_at)
        return min(float(self.burst), tokens + elapsed * self.refill_per_second)

    def _reap_if_due(self, now: float) -> None:
        if self._last_reap is not None and now - self._last_reap < self._reap_interval:
            return
        self._last_reap = now
        cutoff = time.time() - self.idle_seconds
        entries = []
        with os.scandir(self._state_dir) as scan:
            for entry in scan:
                try:
                    mtime = entry.stat().st_mtime
                except FileNotFoundError:
                    continue
                if mtime < cutoff:
                    self._unlink(entry.path)
                else:
                    entries.append((mtime, entry.path))
        for _mtime, path in sorted(entries)[: max(0, len(entries) - self.source_cap)]:
            self._unlink(path)

    @staticmethod
    def _unlink(path: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)

    def _log_store_unavailable(self) -> None:
        if not self._store_unavailable_logged:
            self._store_unavailable_logged = True
            self._logger.error("auth_throttle.store_unavailable")
