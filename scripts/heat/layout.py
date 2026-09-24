"""Run two synchronized four-core owners on eight physical cores under Slurm."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

if not os.environ.get("SLURM_JOB_ID"):
    raise RuntimeError("run under Slurm")
root = Path("/home3/adnan/exp/DiCoN_multistream20260924/serving")
job = os.environ["SLURM_JOB_ID"]
for arm in ["baseline", "heat4"]:
    barrier = root / f"barrier_{job}_{arm}"
    barrier.mkdir(exist_ok=False)
    children = []
    logs = []
    try:
        for i in range(2):
            output = root / f"result_{job}_{arm}_{i}.json"
            log = open(output.with_suffix(".log"), "w")  # noqa: SIM115 -- child lifetime
            logs.append(log)
            children.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "scripts/heat/benchmark.py",
                        "--seconds",
                        "240",
                        "--sessions",
                        "1",
                        "--arm",
                        arm,
                        "--cores",
                        "4",
                        "--core-offset",
                        str(i * 4),
                        "--meeting-offset",
                        str(i),
                        "--barrier",
                        str(barrier),
                        "--worker-id",
                        str(i),
                        "--output",
                        str(output),
                    ],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            )
        deadline = time.monotonic() + 600
        while not all((barrier / f"ready_{i}").exists() for i in range(2)):
            if any(c.poll() is not None for c in children) or time.monotonic() > deadline:
                raise RuntimeError("worker startup failed")
            time.sleep(0.1)
        (barrier / "start").write_text(str(time.monotonic()))
        codes = [c.wait(timeout=1200) for c in children]
        if any(codes):
            raise RuntimeError(f"worker failed: {codes}")
        print(
            json.dumps({"arm": arm, "workers": 2, "cores_per_worker": 4, "status": "completed"}),
            flush=True,
        )
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=30)
        for log in logs:
            log.close()
