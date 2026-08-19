#!/bin/bash
#SBATCH --job-name=dicon-net-mt
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/network_mt/slurm-%j.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_BENCH_ROOT:?set DICON_BENCH_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=${DICON_BENCH_THREADS:-16} MKL_NUM_THREADS=${DICON_BENCH_THREADS:-16}
export OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve
PYTHON=${DICON_BENCH_PYTHON:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/venv/bin/python}
ARTIFACT=${DICON_BENCH_ARTIFACT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu}
LOADS=${DICON_BENCH_LOADS:-1 2 4 8 12 16 20}
MAX_SESSIONS=${DICON_BENCH_MAX_SESSIONS:-20}
THREADS=${DICON_BENCH_THREADS:-16}
"$PYTHON" scripts/benchmark_service.py \
  --artifact "$ARTIFACT" \
  --sortformer /home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo \
  --wav /home3/adnan/repos/TS-ASR-Whisper/sess_01_LOTR_JANE_mixed_input.wav \
  --mode mt_asr --seconds 12 --threads "$THREADS" --loads $LOADS \
  --max-sessions "$MAX_SESSIONS" \
  --output "$OUTPUT_ROOT/results.json"
