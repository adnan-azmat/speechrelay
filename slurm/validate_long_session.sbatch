#!/bin/bash
#SBATCH --job-name=dicon-long-live
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=02:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260806/long_session/slurm-%j.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_LONG_ROOT:?set DICON_LONG_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
# NOT `SECONDS`: bash resets that special variable to the assigned
# value and then increments it, so it would drift before use.
LONG_SECONDS=${DICON_LONG_SECONDS:-3600}
cd /home3/adnan/repos/SpeechRelay/dicon_serve
"${DICON_BENCH_PYTHON:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/venv/bin/python}" scripts/validate_long_session.py \
  --artifact /home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu \
  --sortformer /home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo \
  --wav /home3/adnan/repos/TS-ASR-Whisper/sess_01_LOTR_JANE_mixed_input.wav \
  --seconds "$LONG_SECONDS" --output "$OUTPUT_ROOT/results.json"
