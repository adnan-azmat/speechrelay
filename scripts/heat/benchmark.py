"""Slurm-only incremental owner benchmark, including the local N3D worker."""

import argparse
import dataclasses
import json
import os
import resource
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

if not os.environ.get("SLURM_JOB_ID"):
    raise RuntimeError("run under Slurm")
p = argparse.ArgumentParser()
p.add_argument("--seconds", type=float, default=120)
p.add_argument("--sessions", type=int, default=1)
p.add_argument("--arm", choices=["baseline", "heat4"], default="heat4")
p.add_argument("--output", required=True)
p.add_argument(
    "--index", default="/home3/adnan/exp/DiCoN_multistream20260924/round2/full_test/index.json"
)
p.add_argument("--device", default="cpu")
p.add_argument("--cores", type=int, default=8)
p.add_argument("--core-offset", type=int, default=0)
p.add_argument("--meeting-offset", type=int, default=0)
p.add_argument("--barrier")
p.add_argument("--worker-id", default="0")
args = p.parse_args()

cores = {}
for cpu in sorted(os.sched_getaffinity(0)):
    p = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
    cores.setdefault(((p / "physical_package_id").read_text(), (p / "core_id").read_text()), cpu)
chosen = list(cores.values())[args.core_offset : args.core_offset + args.cores]
if len(chosen) != args.cores:
    raise RuntimeError("insufficient distinct physical cores")
os.sched_setaffinity(0, chosen)

import soundfile as sf

from dicon_serve.model.decode_bias import apply_blank_bias
from dicon_serve.pipeline import PipelineConfig
from dicon_serve.prequant import load_prequant_artifact
from dicon_serve.runtime import configure_threads
from dicon_serve.service.engine import AudioWork
from dicon_serve.service.heat_engine import HeatStreamingEngine
from dicon_serve.service.protocol import Mode
from dicon_serve.service.real_engine import RealEngineConfig
from dicon_serve.service.session import Session
from dicon_serve.streaming.nemotron_process import NemotronProcess

output = Path(args.output)
output.parent.mkdir(parents=True, exist_ok=True)
source_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
source_dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], text=True))
if source_dirty:
    raise RuntimeError("commit the experiment before measuring")
configure_threads(args.cores, 1)
model = load_prequant_artifact(
    "/home3/adnan/data/TS_ASR/session_tail/artifact/run-13969/prequant_cpu", require_hashes=True
)
apply_blank_bias(model, 0.5)
research = Path("/home3/adnan/DiCoN_NTU-worktrees/research20260924/multistream")
worker = NemotronProcess(
    python=research / "audit/n3d_venv/bin/python",
    nemo_source=research / "audit/nemo3_current",
    checkpoint="/home3/adnan/.cache/huggingface/hub/models--nvidia--Nemotron-3-Diarization/blobs/867c53f552998f772e5b5e5c082962ae85ee7ca5669c2bc17d7f615133d4e96d",
    device=args.device,
    threads=args.cores,
    log_path=output.with_suffix(".worker.log"),
)
cfg = PipelineConfig(prequant_artifact="local", blank_bias=0.5)
pipe = SimpleNamespace(model=model, aligner=model.aligner, cfg=cfg, algorithmic_latency_s=2.16)
engine = HeatStreamingEngine(
    RealEngineConfig(cfg),
    pipeline=pipe,
    diarizer=worker,
    streams=4 if args.arm == "heat4" else None,
)
rows = json.loads(Path(args.index).read_text())


def session(name):
    return Session(name, name, Mode.MT, "auto")


def decode(arrays, names):
    for name in names:
        engine.open(session(name))
    events = {name: [] for name in names}
    timeline = []
    virtual_end = 0.0
    n = max(map(len, arrays))
    for begin in range(0, n, 5120):
        end = min(n, begin + 5120)
        work = [
            AudioWork(name, audio[begin:end], final=end == n)
            for name, audio in zip(names, arrays, strict=True)
        ]
        start = time.perf_counter()
        result = engine.process(work)
        elapsed = time.perf_counter() - start
        arrival = end / 16000
        virtual_end = max(virtual_end, arrival) + elapsed
        timeline.append(
            {"audio_s": arrival, "step_s": elapsed, "queue_lag_s": virtual_end - arrival}
        )
        for name, value in result.items():
            events[name].extend(value)
    if engine.sessions:
        raise RuntimeError("sessions remain after final flush")
    return events, timeline


try:
    first, sr = sf.read(rows[0]["wav"], dtype="float32")
    assert sr == 16000
    decode([first[: 5 * 16000]], ["warmup"])
    arrays = []
    for i in range(args.sessions):
        audio, sr = sf.read(rows[(i + args.meeting_offset) % len(rows)]["wav"], dtype="float32")
        assert sr == 16000
        arrays.append(audio[: int(args.seconds * 16000)])
    # Equal lengths keep arrival/final policy explicit for synchronized cohorts.
    width = min(map(len, arrays))
    arrays = [a[:width] for a in arrays]
    engine.overflow_frames = engine.unknown_words = engine.max_rows_seen = 0
    engine.max_owner_frames = 0
    if args.barrier:
        barrier = Path(args.barrier)
        barrier.mkdir(parents=True, exist_ok=True)
        (barrier / f"ready_{args.worker_id}").touch()
        deadline = time.monotonic() + 600
        while not (barrier / "start").exists():
            if time.monotonic() > deadline:
                raise RuntimeError("worker cohort did not become ready")
            time.sleep(0.01)
    decode_started_monotonic = time.monotonic()
    before = worker.rpc("stats")
    started, cpu = time.perf_counter(), time.process_time()
    events, timeline = decode(arrays, [f"session_{i}" for i in range(args.sessions)])
    wall, asr_cpu = time.perf_counter() - started, time.process_time() - cpu
    after = worker.rpc("stats")
    serialized = {key: [dataclasses.asdict(e) for e in value] for key, value in events.items()}
    report = {
        "args": vars(args),
        "job_id": os.environ["SLURM_JOB_ID"],
        "host": os.uname().nodename,
        "decode_started_monotonic": decode_started_monotonic,
        "git_sha": source_sha,
        "git_dirty": source_dirty,
        "affinity": sorted(os.sched_getaffinity(0)),
        "wall_seconds": wall,
        "parent_cpu_seconds": asr_cpu,
        "diarizer_cpu_seconds": after["cpu"] - before["cpu"],
        "total_cpu_seconds": asr_cpu + after["cpu"] - before["cpu"],
        "parent_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "diarizer_peak_rss_kib": after["peak_rss_kib"],
        "max_rows": engine.max_rows_seen,
        "overflow_frames": engine.overflow_frames,
        "unknown_words": engine.unknown_words,
        "max_owner_frames": engine.max_owner_frames,
        "audio_seconds": width / 16000,
        "events": serialized,
        "timeline": timeline,
        "scope": "Incremental actual serving owner, live released N3D worker and int8 ASR. "
        "Synchronized 320ms arrival replay; queue lag simulated from measured service times. "
        "No HTTP, admission controller, network or public server integration.",
    }
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps({k: v for k, v in report.items() if k not in ("events", "timeline")}), flush=True
    )
finally:
    engine.close()
    worker.close()
