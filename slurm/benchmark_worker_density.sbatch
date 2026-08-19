#!/bin/bash
# Co-located worker density probe. Each service is pinned to a disjoint set of
# physical cores; workers in an arm load and run concurrently so shared memory
# bandwidth, LLC and artifact-loading contention are part of the measurement.
#SBATCH --job-name=dicon-density
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260806/slurm-%j.density.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_BENCH_ROOT:?set DICON_BENCH_ROOT}
PYTHON=${DICON_BENCH_PYTHON:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/venv/bin/python}
ARTIFACT=${DICON_BENCH_ARTIFACT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu}
SORTFORMER=${DICON_BENCH_SORTFORMER:-/home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo}
MT_WAV=${DICON_BENCH_MT_WAV:-/home3/adnan/repos/TS-ASR-Whisper/sess_01_LOTR_JANE_mixed_input.wav}
TS_WAV=${DICON_BENCH_TS_WAV:-/home3/adnan/DICOW/evaluation_ts_asr_methods/datasets/l2m/wav16k/max/test/mix_clean/1089-134686-0000_61-70968-0047.wav}
ENROLLMENT=${DICON_BENCH_ENROLLMENT:-/home3/adnan/data/TS_ASR/librimix_dicow/data/librispeech/LibriSpeech/test-clean/1089/134691/1089-134691-0009.flac}

mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve

mapfile -t ALLOCATED_CPUS < <("$PYTHON" - <<'PY'
import os
for cpu in sorted(os.sched_getaffinity(0)):
    print(cpu)
PY
)
if [ "${#ALLOCATED_CPUS[@]}" -ne 16 ]; then
  echo "expected 16 physical CPUs, got ${#ALLOCATED_CPUS[@]}" >&2
  exit 1
fi

cpu_group() {
  local offset=$1 count=$2 result= index
  for ((index=offset; index<offset+count; index++)); do
    result=${result:+$result,}${ALLOCATED_CPUS[$index]}
  done
  printf '%s' "$result"
}

run_density_arm() {
  local name=$1 mode=$2 threads=$3 workers=$4 sessions=$5 port_base=$6
  local arm_root="$OUTPUT_ROOT/$name"
  mkdir -p "$arm_root"
  local pids=() worker mask wav extra=()
  wav=$MT_WAV
  if [ "$mode" = ts_asr ]; then
    wav=$TS_WAV
    extra=(--enrollment "$ENROLLMENT")
  fi
  for ((worker=0; worker<workers; worker++)); do
    mask=$(cpu_group $((worker * threads)) "$threads")
    echo "$name worker=$worker cpus=$mask"
    taskset -c "$mask" env \
      OMP_NUM_THREADS="$threads" MKL_NUM_THREADS="$threads" \
      OMP_PROC_BIND=close OMP_PLACES=cores \
      "$PYTHON" scripts/benchmark_service.py \
        --artifact "$ARTIFACT" --sortformer "$SORTFORMER" --wav "$wav" \
        "${extra[@]}" --mode "$mode" --seconds 12 --threads "$threads" \
        --loads "$sessions" --max-sessions "$sessions" --max-rows 16 \
        --core-arms-only --port $((port_base + worker)) \
        --label "$name worker $worker" \
        --output "$arm_root/worker_${worker}.json" &
    pids+=("$!")
  done
  local failed=0 pid
  for pid in "${pids[@]}"; do
    wait "$pid" || failed=1
  done
  if [ "$failed" -ne 0 ]; then
    echo "$name failed" >&2
    exit 1
  fi
}

# Same total 16-core allocation, with real co-tenant model copies.
run_density_arm mt_2x8 mt_asr 8 2 4 18800
run_density_arm ts_2x8 ts_asr 8 2 1 18810
run_density_arm ts_4x4 ts_asr 4 4 1 18820
