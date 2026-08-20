"""Portable whole-core selection for one inference worker (SR-014).

This module is deliberately **torch-free** and does no I/O beyond reading
`/sys/devices/system/cpu/*/topology/`. It has to be importable, and callable,
*before* `import torch` happens in the process — see
`dicon_serve/service/entrypoint.py` for why that ordering is not negotiable.

What it replaces
----------------
`deploy/azure/cloud-init.yaml` selected the worker's CPUs on the **host** with

    lscpu -p=CPU,CORE,SOCKET | awk -F, '!/^#/ { k=$2":"$3; ... n++ < 16 ... }'

That picks the first CPU of each distinct (core, socket) pair — i.e. one
hardware thread per *physical* core — and it is correct on the host. It is
**wrong inside a container**: `lscpu` reports host topology and ignores the
cgroup cpuset (measured, Slurm job 2725: a 2-CPU cgroup still listed 56 rows and
the selector returned CPUs 0-15, fourteen of which the process may not touch).
So the allowance must come from `os.sched_getaffinity`, which is cgroup- and
`taskset`-aware, and only the *topology* from sysfs.

Definitions
-----------
A **physical core** is the pair `(physical_package_id, core_id)`. The pair, not
`core_id` alone: `core_id` is only unique within a package, so on a dual-socket
host `core_id` alone would fold two real cores into one and halve the worker.

An **available whole core** is a physical core with at least one allowed CPU.
Selection then takes the first CPU of each such core, ordered by
`(package_id, core_id, cpu)` — reproducing the `lscpu` selection exactly on a
single-socket host, and never pinning two threads onto SMT siblings of one
core. No NUMA policy is applied: `docs/DEPLOYMENT.md` records NUMA as untested,
and SR-014 is not the place to introduce an unmeasured behaviour change.

Everything here fails **closed**, by raising `CpuSelectionError` with the actual
numbers in the message. A worker that silently runs narrower than it was told to
is the failure mode this module exists to prevent: one core was measured at
28.36 s lag p99 with dropped connections (`docs/AZURE_VALIDATION.md` §15,
"1-core workers do not work").
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "CpuSelectionError",
    "CoreSelection",
    "DEFAULT_SYSFS_ROOT",
    "MIN_WHOLE_CORES",
    "available_cores",
    "select_cores",
]

DEFAULT_SYSFS_ROOT = "/sys/devices/system/cpu"

# Two whole cores is the measured worker floor. A single-core worker was
# measured at 28.36 s lag p99 with dropped connections; two 2-core workers on a
# 4-core host carried 2 MT sessions where one 4-core worker carried 1.
MIN_WHOLE_CORES = 2


class CpuSelectionError(RuntimeError):
    """Raised when a safe whole-core pinning cannot be established."""


@dataclass(frozen=True)
class CoreSelection:
    """The outcome of one selection, as a record for logging and gating."""

    cpus: tuple[int, ...]
    """CPUs to pass to `os.sched_setaffinity` — exactly one per physical core."""

    cores: tuple[tuple[int, int], ...]
    """The `(package_id, core_id)` pairs chosen, in the same order as `cpus`."""

    allowed: tuple[int, ...]
    """The full allowance the selection was made from, sorted."""

    available: int
    """How many whole cores the allowance contained."""

    requested: bool
    """True when the width came from `DICON_THREADS`, False when derived."""

    @property
    def width(self) -> int:
        return len(self.cpus)


def _read_topology(sysfs_root: str, cpu: int) -> tuple[int, int]:
    """Return `(physical_package_id, core_id)` for one CPU, or raise."""
    base = Path(sysfs_root) / f"cpu{cpu}" / "topology"
    values: list[int] = []
    for name in ("physical_package_id", "core_id"):
        path = base / name
        try:
            raw = path.read_text()
        except OSError as exc:
            raise CpuSelectionError(
                f"cannot read CPU topology for cpu{cpu}: {path} is unreadable "
                f"({exc.__class__.__name__}). Set DICON_CPU_PIN=off to skip "
                f"pinning entirely and reproduce the unpinned behaviour."
            ) from exc
        try:
            values.append(int(raw.strip()))
        except ValueError as exc:
            raise CpuSelectionError(
                f"cannot parse CPU topology for cpu{cpu}: {path} contains "
                f"{raw.strip()!r}, expected an integer."
            ) from exc
    return values[0], values[1]


def available_cores(
    allowed: set[int] | frozenset[int],
    sysfs_root: str = DEFAULT_SYSFS_ROOT,
) -> list[tuple[tuple[int, int], int]]:
    """Map an allowance onto whole cores.

    Returns `[((package_id, core_id), first_allowed_cpu), ...]` ordered by
    `(package_id, core_id, cpu)`. Two SMT siblings of one core collapse into a
    single entry; two cores that share a `core_id` across different packages
    stay distinct.
    """
    if not allowed:
        raise CpuSelectionError(
            "the process CPU allowance is empty; nothing can be pinned."
        )
    first_cpu: dict[tuple[int, int], int] = {}
    for cpu in sorted(allowed):
        core = _read_topology(sysfs_root, cpu)
        if core not in first_cpu:
            first_cpu[core] = cpu
    return sorted(first_cpu.items(), key=lambda item: (item[0], item[1]))


def select_cores(
    width: int | None = None,
    *,
    allowed: set[int] | frozenset[int] | None = None,
    sysfs_root: str = DEFAULT_SYSFS_ROOT,
) -> CoreSelection:
    """Choose the CPUs this worker should pin itself to.

    `width` is the worker width in whole physical cores — `DICON_THREADS` when
    it is set. When `width` is None it is derived from the allowance, and the
    caller is expected to log that it was derived.

    Raises `CpuSelectionError` when the allowance cannot support the width,
    when fewer than `MIN_WHOLE_CORES` whole cores are available, or when the
    topology cannot be read.
    """
    if allowed is None:
        allowed = os.sched_getaffinity(0)
    allowance = tuple(sorted(allowed))
    cores = available_cores(set(allowance), sysfs_root)

    if len(cores) < MIN_WHOLE_CORES:
        raise CpuSelectionError(
            f"only {len(cores)} whole core(s) available from CPU allowance "
            f"{_compact(allowance)}; the measured worker floor is "
            f"{MIN_WHOLE_CORES} (a 1-core worker measured 28.36 s lag p99 with "
            f"dropped connections). Widen the container CPU set, or set "
            f"DICON_CPU_PIN=off to run unpinned deliberately."
        )

    if width is None:
        chosen = cores
        requested = False
    else:
        if width < MIN_WHOLE_CORES:
            raise CpuSelectionError(
                f"requested worker width {width} is below the measured floor of "
                f"{MIN_WHOLE_CORES} whole cores (a 1-core worker measured "
                f"28.36 s lag p99 with dropped connections)."
            )
        if width > len(cores):
            raise CpuSelectionError(
                f"requested worker width {width} whole cores, but the CPU "
                f"allowance {_compact(allowance)} contains only {len(cores)}. "
                f"Either lower DICON_THREADS to {len(cores)} or widen the "
                f"container CPU set."
            )
        chosen = cores[:width]
        requested = True

    return CoreSelection(
        cpus=tuple(cpu for _, cpu in chosen),
        cores=tuple(core for core, _ in chosen),
        allowed=allowance,
        available=len(cores),
        requested=requested,
    )


def _compact(cpus: tuple[int, ...]) -> str:
    """Render a CPU list as compact ranges, e.g. `0-3,8`."""
    if not cpus:
        return "(empty)"
    parts: list[str] = []
    start = previous = cpus[0]
    for cpu in cpus[1:]:
        if cpu == previous + 1:
            previous = cpu
            continue
        parts.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = cpu
    parts.append(str(start) if start == previous else f"{start}-{previous}")
    return ",".join(parts)
