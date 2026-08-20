"""Console-script entry point: pin whole cores, THEN start the service (SR-014).

Why this module exists at all
-----------------------------
The image bakes `OMP_PROC_BIND=close` (`docker/Dockerfile`). Under that setting
**`import torch` collapses the process affinity mask to a single CPU, and the
mask cannot be widened afterwards.** Measured on the cluster login node:

    OMP_PROC_BIND=close OMP_PLACES=cores taskset -c 0-3 python
        sched_getaffinity before import torch -> {0,1,2,3}
        sched_getaffinity after  import torch -> {0}

    OMP_PROC_BIND unset                      taskset -c 0-3 python
        before -> {0,1,2,3}   after -> {0,1,2,3}

`dicon_serve/service/server.py` imports `dicon_serve.pipeline` (and therefore
torch) at module scope. So pinning logic placed inside `server.main()` would
read an allowance of `{0}`, select one core, and configure a 1-core worker —
which was measured at 28.36 s lag p99 with dropped connections
(`docs/AZURE_VALIDATION.md` §15). Hence a separate entry point whose imports are
torch-free until after the affinity is set.

`dicon_serve.service.server:main` still works when called directly (`python -m`
and the tests use it); it simply does no pinning of its own.

This deliberately does **not** `exec`. The process keeps its PID, so the
image's `STOPSIGNAL SIGTERM`, uvicorn's signal handlers and the 45 s drain all
behave exactly as they did before.
"""

from __future__ import annotations

import json
import os
import sys
import time

from dicon_serve.service.cpuset import CoreSelection, CpuSelectionError, select_cores

__all__ = ["main", "configure_cpu_affinity"]

#: Environment variables kept in lockstep with the pinned width. The rule that
#: `threads`, `OMP_NUM_THREADS` and `MKL_NUM_THREADS` must agree is documented
#: in docs/DEPLOYMENT.md; deriving all three from one selection enforces it.
_WIDTH_VARS = ("DICON_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")


def configure_cpu_affinity(environ: dict | None = None) -> CoreSelection | None:
    """Select whole cores, pin to them, and align the thread-count env vars.

    Returns the `CoreSelection` that was applied, or None when pinning was
    switched off with `DICON_CPU_PIN=off`. Raises `CpuSelectionError` when a
    safe pinning cannot be established — failing closed is the point.
    """
    env = os.environ if environ is None else environ

    mode = env.get("DICON_CPU_PIN", "auto").strip().lower()
    if mode == "off":
        _log(
            "cpu_pin_disabled",
            reason="DICON_CPU_PIN=off",
            allowed=sorted(os.sched_getaffinity(0)),
            threads=env.get("DICON_THREADS"),
        )
        return None
    if mode != "auto":
        raise CpuSelectionError(
            f"DICON_CPU_PIN must be 'auto' or 'off', got {mode!r}."
        )

    raw_width = env.get("DICON_THREADS")
    width: int | None
    if raw_width is None or raw_width.strip() == "":
        width = None
    else:
        try:
            width = int(raw_width)
        except ValueError as exc:
            raise CpuSelectionError(
                f"DICON_THREADS must be an integer number of whole physical "
                f"cores, got {raw_width!r}."
            ) from exc

    selection = select_cores(width)
    os.sched_setaffinity(0, set(selection.cpus))

    applied = sorted(os.sched_getaffinity(0))
    if applied != sorted(selection.cpus):
        raise CpuSelectionError(
            f"CPU affinity did not take effect: asked for {sorted(selection.cpus)}, "
            f"the kernel reports {applied}."
        )

    for name in _WIDTH_VARS:
        env[name] = str(selection.width)

    _log(
        "cpu_pin_applied",
        allowed=list(selection.allowed),
        available_cores=selection.available,
        selected_cpus=list(selection.cpus),
        selected_cores=[list(core) for core in selection.cores],
        width=selection.width,
        width_source="DICON_THREADS" if selection.requested else "derived",
    )
    return selection


def main() -> None:
    """Pin first, then hand off to the unchanged service entry point."""
    try:
        configure_cpu_affinity()
    except CpuSelectionError as exc:
        _log("cpu_pin_failed", error=str(exc), level="error")
        raise SystemExit(str(exc)) from exc

    # Imported only now: this is the first line that may pull in torch.
    from dicon_serve.service.server import main as serve

    serve()


def _log(event: str, *, level: str = "info", **fields) -> None:
    """One JSON line on stdout, matching `service/logging.py`'s shape.

    Written directly rather than through `configure_logging`, which lives
    behind an import that is not guaranteed to stay torch-free.
    """
    payload = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "level": level,
        "event": event,
    }
    payload.update(fields)
    print(json.dumps(payload, separators=(",", ":"), ensure_ascii=True), file=sys.stdout, flush=True)


if __name__ == "__main__":
    main()
