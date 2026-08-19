#!/bin/bash
#SBATCH --job-name=dicon-asr-diag
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=00:30:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/asr_diagnostic/slurm-%j.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_DIAG_ROOT:?set DICON_DIAG_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve
/home3/adnan/conda-envs/dicon-cpu/bin/python scripts/diagnose_asr_batch.py \
  --artifact /home3/adnan/data/TS_ASR/cpu_eval_20260802/outputs/repo_readiness/prequant_current \
  --wav /home3/adnan/repos/TS-ASR-Whisper/sess_01_LOTR_JANE_mixed_input.wav \
  --output "$OUTPUT_ROOT/result.json" --seconds 12
