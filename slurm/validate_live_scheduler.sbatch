#!/bin/bash
#SBATCH --job-name=dicon-live-valid
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/live_validation/slurm-%j.bootstrap.out

set -euo pipefail

OUTPUT_ROOT=${DICON_VALIDATION_ROOT:?set DICON_VALIDATION_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"

export OMP_NUM_THREADS=16
export MKL_NUM_THREADS=16
export OMP_PROC_BIND=close
export OMP_PLACES=cores
export KMP_BLOCKTIME=1
export HF_HUB_OFFLINE=1
export TOKENIZERS_PARALLELISM=false

cd /home3/adnan/repos/SpeechRelay/dicon_serve
/home3/adnan/conda-envs/dicon-cpu/bin/python scripts/validate_live_scheduler.py \
  --artifact /home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu \
  --wav /home3/adnan/repos/TS-ASR-Whisper/sess_01_LOTR_JANE_mixed_input.wav \
  --output "$OUTPUT_ROOT/live_scheduler.json" --threads 16 --seconds 20
