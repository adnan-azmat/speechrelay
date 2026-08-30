#!/bin/bash
# Admission-boundary benchmark: each arm starts its own service so the refusal
# path is unambiguous.  Arms 2 and 3 raise --max-sessions to 4 purely so the
# session cap cannot fire first. That is not a capacity claim and must never be
# read as one — those arms still run exactly ONE established session, and the
# thing being proven is that the SPEAKER cap refuses while that one session is
# unaffected.
#SBATCH --job-name=dicon-overload
#SBATCH --partition=defq
#SBATCH --cpus-per-task=8
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/slurm-%j.overload.out

set -euo pipefail

OUTPUT_ROOT=${DICON_BENCH_ROOT:?set DICON_BENCH_ROOT}
DEFAULT_ARTIFACT_ROOT=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805
DEFAULT_ARTIFACT_ROOT+=/cpu_artifact/run-617810
DEFAULT_SORTFORMER_ROOT=/home3/adnan/.cache/huggingface/hub
DEFAULT_SORTFORMER_ROOT+=/models--nvidia--diar_streaming_sortformer_4spk-v2.1
DEFAULT_SORTFORMER_ROOT+=/snapshots
DEFAULT_SORTFORMER_SNAPSHOT=fafaab5faa1617a0ca52d38dd3dc4bd636800d3d
PYTHON=${DICON_BENCH_PYTHON:-$DEFAULT_ARTIFACT_ROOT/venv/bin/python}
ARTIFACT=${DICON_BENCH_ARTIFACT:-$DEFAULT_ARTIFACT_ROOT/prequant_cpu}
SORTFORMER=${DICON_BENCH_SORTFORMER:-$DEFAULT_SORTFORMER_ROOT/$DEFAULT_SORTFORMER_SNAPSHOT/diar_streaming_sortformer_4spk-v2.1.nemo}
RUN_SECONDS=${DICON_BENCH_SECONDS:-300}
MODEL_CORES=${DICON_BENCH_MODEL_CORES:-4}
MIN_CPUS=${DICON_BENCH_MIN_CPUS:-8}
PORT=${DICON_BENCH_PORT:-19200}

if ! [[ $RUN_SECONDS =~ ^[0-9]+$ ]] || [ "$RUN_SECONDS" -lt 120 ]; then
  printf 'DICON_BENCH_SECONDS must be an integer of at least 120; got: %s\n' "$RUN_SECONDS" >&2
  exit 1
fi

mapfile -t ALLOCATED_CPUS < <("$PYTHON" - <<'PY'
import os
for cpu in sorted(os.sched_getaffinity(0)):
    print(cpu)
PY
)
if [ "${#ALLOCATED_CPUS[@]}" -lt "$MIN_CPUS" ]; then
  echo "expected at least $MIN_CPUS allocated CPUs, got ${#ALLOCATED_CPUS[@]}" >&2
  exit 1
fi
if [ "$MODEL_CORES" -gt "${#ALLOCATED_CPUS[@]}" ]; then
  echo "DICON_BENCH_MODEL_CORES=$MODEL_CORES exceeds the allocation" >&2
  exit 1
fi

cpu_group() {
  local offset=$1 count=$2 result= index=
  for ((index=offset; index<offset+count; index++)); do
    result=${result:+$result,}${ALLOCATED_CPUS[$index]}
  done
  printf '%s' "$result"
}

# Keep drivers on CPUs beyond the model mask.  If the allocation has no spare
# CPUs this is empty and the driver inherits the allocation, matching the
# fixed-host case in benchmark_mt_layouts.sbatch.
driver_group() {
  local index= result=
  for ((index=MODEL_CORES; index<${#ALLOCATED_CPUS[@]}; index++)); do
    result=${result:+$result,}${ALLOCATED_CPUS[$index]}
  done
  printf '%s' "$result"
}

MODEL_MASK=$(cpu_group 0 "$MODEL_CORES")
DRIVER_MASK=$(driver_group)
DRIVER_PREFIX=()
if [ -n "$DRIVER_MASK" ]; then DRIVER_PREFIX=(taskset -c "$DRIVER_MASK"); fi

mkdir -p "$OUTPUT_ROOT"
CLIP=${DICON_BENCH_CLIP:?set DICON_BENCH_CLIP to a 16 kHz mono benchmark wav}
if [ ! -f "$CLIP" ]; then
  echo "DICON_BENCH_CLIP=$CLIP does not exist" >&2
  exit 1
fi

cd /home3/adnan/repos/SpeechRelay/dicon_serve
"${DRIVER_PREFIX[@]}" env OMP_PROC_BIND=close OMP_PLACES=cores \
  "$PYTHON" scripts/benchmark_overload.py \
  --artifact "$ARTIFACT" --sortformer "$SORTFORMER" --wav "$CLIP" \
  --seconds "$RUN_SECONDS" --max-rows 2 --port "$PORT" \
  --service-cpus "$MODEL_MASK" --output "$OUTPUT_ROOT/overload.json"
