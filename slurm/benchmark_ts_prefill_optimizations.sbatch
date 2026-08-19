#!/bin/bash
# Same-node TS setup benchmark: current cadence, wider clean-enrollment cadence,
# then two identical calls with the exact-enrollment cache enabled.
#SBATCH --job-name=dicon-ts-prefill-opt
#SBATCH --partition=defq
#SBATCH --cpus-per-task=4
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260806/slurm-%j.ts-prefill-opt.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_BENCH_ROOT:?set DICON_BENCH_ROOT}
PYTHON=${DICON_BENCH_PYTHON:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/venv/bin/python}
ARTIFACT=${DICON_BENCH_ARTIFACT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu}
SORTFORMER=${DICON_BENCH_SORTFORMER:-/home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo}
WAV=${DICON_BENCH_WAV:-/home3/adnan/DICOW/evaluation_ts_asr_methods/datasets/l2m/wav16k/max/test/mix_clean/1089-134686-0000_61-70968-0047.wav}
ENROLLMENT=${DICON_BENCH_ENROLLMENT:-/home3/adnan/data/TS_ASR/librimix_dicow/data/librispeech/LibriSpeech/test-clean/1089/134691/1089-134691-0009.flac}

mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve

run_arm() {
  local name=$1 chunk=$2 cache=$3 port=$4
  shift 4
  DICON_TARGET_PREFILL_SECONDS=12 \
  DICON_TARGET_PREFILL_GAP_SECONDS=1 \
  DICON_TARGET_PREFILL_CHUNK_FRAMES=$chunk \
  DICON_ENROLLMENT_CACHE_ENTRIES=$cache \
    "$PYTHON" scripts/benchmark_service.py \
      --artifact "$ARTIFACT" --sortformer "$SORTFORMER" \
      --wav "$WAV" --enrollment "$ENROLLMENT" --mode ts_asr \
      --seconds 12 --threads 4 --loads "$@" --max-sessions 1 --max-rows 1 \
      --max-batch-rows 1 \
      --core-arms-only --port "$port" --label "$name" \
      --output "$OUTPUT_ROOT/$name.json"
}

run_arm baseline_chunk12 12 0 18840 1
run_arm treatment_chunk192 192 0 18841 1
run_arm treatment_chunk192_cache 192 8 18842 1 1
