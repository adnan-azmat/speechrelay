#!/bin/bash
#SBATCH -J heat_serving
#SBATCH -p defq
#SBATCH --nodelist=node01
#SBATCH --cpus-per-task=16
#SBATCH --time=01:00:00
#SBATCH -o /home3/adnan/exp/DiCoN_multistream20260924/serving/%x_%j.log
set -euo pipefail
cd "$SLURM_SUBMIT_DIR"
export PYTHONPATH="$PWD"
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 HF_HUB_OFFLINE=1
exec /home3/adnan/data/TS_ASR/session_tail/artifact/run-13969/venv/bin/python scripts/heat/benchmark.py \
  --seconds "${HEAT_SECONDS:-120}" --sessions "${HEAT_SESSIONS:-1}" --arm "${HEAT_ARM:-heat4}" \
  --output "/home3/adnan/exp/DiCoN_multistream20260924/serving/result_${SLURM_JOB_ID}.json"
