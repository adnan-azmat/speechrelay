"""Host-wide session slots backed by advisory file locks.

The lock IS the slot: the kernel releases it when its holding process dies, so
there is no reaper and no pid check. The two co-tenant workers are separate PID
namespaces, so a pid-based design cannot work here.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os


class HostSlotPool:
    """A process-local collection of host-wide flock-backed session slots."""

    def __init__(self, slot_dir: str, budget: int) -> None:
        if budget <= 0:
            raise ValueError("host slot budget must be positive")
        os.makedirs(slot_dir, exist_ok=True)
        self._slot_dir = slot_dir
        self._key_dir = os.path.join(slot_dir, "keys")
        self._budget = budget
        # These are touched only by the scheduler's sole model-owner thread; do
        # not add a lock "for safety" and accidentally obscure that invariant.
        self._held: list[int] = []
        self._held_keys: dict[str, int] = {}

    @property
    def budget(self) -> int:
        return self._budget

    @property
    def held(self) -> int:
        return len(self._held)

    def claim(self) -> bool:
        for index in range(self._budget):
            fd = os.open(os.path.join(self._slot_dir, str(index)), os.O_RDWR | os.O_CREAT, 0o660)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                with contextlib.suppress(OSError):
                    os.close(fd)
                if isinstance(exc, BlockingIOError) or exc.errno in (errno.EACCES, errno.EAGAIN):
                    continue
                raise
            self._held.append(fd)
            return True
        return False

    def release_to(self, target: int) -> None:
        while len(self._held) > max(target, 0):
            with contextlib.suppress(OSError):
                os.close(self._held.pop())

    def claim_key(self, key_id: str) -> bool:
        """Hold the host-wide lock that lets one live session use ``key_id`` (#246)."""
        os.makedirs(self._key_dir, exist_ok=True)
        path = self._key_path(key_id)
        while True:
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o660)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                with contextlib.suppress(OSError):
                    os.close(fd)
                if isinstance(exc, BlockingIOError) or exc.errno in (errno.EACCES, errno.EAGAIN):
                    return False
                raise
            # A releasing holder unlinks the file before unlocking it, so a
            # lock taken on an inode that is no longer at `path` guards nothing.
            try:
                current = os.stat(path).st_ino
            except FileNotFoundError:
                current = None
            if current == os.fstat(fd).st_ino:
                self._held_keys[key_id] = fd
                return True
            os.close(fd)

    def release_keys_except(self, live: set[str]) -> None:
        for key_id in [key for key in self._held_keys if key not in live]:
            fd = self._held_keys.pop(key_id)
            # Unlinked while still locked, so per-key files do not accumulate.
            with contextlib.suppress(OSError):
                os.unlink(self._key_path(key_id))
            with contextlib.suppress(OSError):
                os.close(fd)

    def close(self) -> None:
        self.release_to(0)
        self.release_keys_except(set())

    def _key_path(self, key_id: str) -> str:
        # Hashed so a key id never names a file; the id is not secret, but
        # nothing else on the host needs to read it.
        return os.path.join(self._key_dir, hashlib.sha256(key_id.encode()).hexdigest())
