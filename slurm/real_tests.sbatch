#!/bin/bash
#SBATCH --job-name=dicon-real-tests
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:30:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/real_tests/slurm-%j.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_TEST_ROOT:?set DICON_TEST_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false DICON_RUN_SLOW=1
export DICON_NEMO_PATH=/home3/adnan/exp/DiCoN/se_dicon/se_dicon.nemo
export DICON_TEST_WAV=/home3/adnan/repos/TS-ASR-Whisper/sess_01_LOTR_JANE_mixed_input.wav
cd /home3/adnan/repos/SpeechRelay/dicon_serve
/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q \
  --junitxml="$OUTPUT_ROOT/junit.xml"
