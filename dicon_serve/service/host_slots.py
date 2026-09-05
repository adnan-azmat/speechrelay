"""Host-wide session slots backed by advisory file locks.

The lock IS the slot: the kernel releases it when its holding process dies, so
there is no reaper and no pid check. The two co-tenant workers are separate PID
namespaces, so a pid-based design cannot work here.
"""

from __future__ import annotations

import errno
import fcntl
import os


class HostSlotPool:
    """A process-local collection of host-wide flock-backed session slots."""

    def __init__(self, slot_dir: str, budget: int) -> None:
        if budget <= 0:
            raise ValueError("host slot budget must be positive")
        os.makedirs(slot_dir, exist_ok=True)
        self._slot_dir = slot_dir
        self._budget = budget
        # This is touched only by the scheduler's sole model-owner thread; do
        # not add a lock "for safety" and accidentally obscure that invariant.
        self._held: list[int] = []

    @property
    def budget(self) -> int:
        return self._budget

    @property
    def held(self) -> int:
        return len(self._held)

    def claim(self) -> bool:
        for index in range(self._budget):
            fd = os.open(os.path.join(self._slot_dir, str(index)),
                         os.O_RDWR | os.O_CREAT, 0o660)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                try:
                    os.close(fd)
                except OSError:
                    pass
                if isinstance(exc, BlockingIOError) or exc.errno in (errno.EACCES, errno.EAGAIN):
                    continue
                raise
            self._held.append(fd)
            return True
        return False

    def release_to(self, target: int) -> None:
        while len(self._held) > max(target, 0):
            try:
                os.close(self._held.pop())
            except OSError:
                pass

    def close(self) -> None:
        self.release_to(0)
