#!/bin/bash
# Same-node thread sweep. Running every arm inside one allocation prevents CPU
# generation and shared-storage state from being mistaken for a thread-count
# effect.
#SBATCH --job-name=dicon-threads
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260806/slurm-%j.threads.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_BENCH_ROOT:?set DICON_BENCH_ROOT}
PYTHON=${DICON_BENCH_PYTHON:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/venv/bin/python}
ARTIFACT=${DICON_BENCH_ARTIFACT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu}
SORTFORMER=${DICON_BENCH_SORTFORMER:-/home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo}
MT_WAV=${DICON_BENCH_MT_WAV:-/home3/adnan/repos/TS-ASR-Whisper/sess_01_LOTR_JANE_mixed_input.wav}
TS_WAV=${DICON_BENCH_TS_WAV:-/home3/adnan/DICOW/evaluation_ts_asr_methods/datasets/l2m/wav16k/max/test/mix_clean/1089-134686-0000_61-70968-0047.wav}
ENROLLMENT=${DICON_BENCH_ENROLLMENT:-/home3/adnan/data/TS_ASR/librimix_dicow/data/librispeech/LibriSpeech/test-clean/1089/134691/1089-134691-0009.flac}
THREAD_COUNTS=${DICON_BENCH_THREAD_COUNTS:-"16 8"}

mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false OMP_PROC_BIND=close OMP_PLACES=cores
cd /home3/adnan/repos/SpeechRelay/dicon_serve

run_arm() {
  local mode=$1 threads=$2 port=$3
  local wav=$MT_WAV
  local extra=()
  local loads=(1 2 4)
  local max_sessions=4
  if [ "$mode" = ts_asr ]; then
    wav=$TS_WAV
    extra=(--enrollment "$ENROLLMENT")
    loads=(1 2)
    max_sessions=2
  fi
  OMP_NUM_THREADS=$threads MKL_NUM_THREADS=$threads \
    "$PYTHON" scripts/benchmark_service.py \
      --artifact "$ARTIFACT" --sortformer "$SORTFORMER" --wav "$wav" \
      "${extra[@]}" --mode "$mode" --seconds 12 --threads "$threads" \
      --loads "${loads[@]}" --max-sessions "$max_sessions" --max-rows 16 \
      --core-arms-only --port "$port" --label "$mode ${threads} threads" \
      --output "$OUTPUT_ROOT/${mode}_${threads}.json"
}

port=18781
for mode in mt_asr ts_asr; do
  for threads in $THREAD_COUNTS; do
    run_arm "$mode" "$threads" "$port"
    port=$((port + 1))
  done
done
