#!/bin/bash
#SBATCH --job-name=dicon-lock
#SBATCH --partition=defq
#SBATCH --cpus-per-task=4
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=00:45:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/dependency_lock/slurm-%j.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_LOCK_ROOT:?set DICON_LOCK_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
cd /home3/adnan/repos/SpeechRelay/dicon_serve
/home3/adnan/conda-envs/dicon-cpu/bin/python -m pip install \
  --dry-run --ignore-installed --report "$OUTPUT_ROOT/report.json" \
  --index-url https://download.pytorch.org/whl/cpu \
  --extra-index-url https://pypi.org/simple \
  --constraint constraints-linux-py310.txt \
  -r requirements.txt
