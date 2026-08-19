#!/bin/bash
#SBATCH --job-name=dicon-count-eval
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/expected_count/slurm-%j.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_COUNT_ROOT:?set DICON_COUNT_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
START_CUT=${DICON_COUNT_START:-0}
MAX_CUTS=${DICON_COUNT_MAX:-6}
cd /home3/adnan/repos/SpeechRelay/dicon_serve
/home3/adnan/conda-envs/dicon-cpu/bin/python scripts/evaluate_expected_count.py \
  --artifact /home3/adnan/data/TS_ASR/cpu_eval_20260802/outputs/repo_readiness/prequant_current \
  --output "$OUTPUT_ROOT/results.json" --start-cut "$START_CUT" --max-cuts "$MAX_CUTS"
