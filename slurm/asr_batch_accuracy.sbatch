#!/bin/bash
#SBATCH --job-name=dicon-asr-accuracy
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=08:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/slurm-%j.asr-accuracy.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_ASR_BATCH_ROOT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/asr_batch_accuracy}
PYTHON=${DICON_ASR_BATCH_PYTHON:-/home3/adnan/conda-envs/dicon-cpu/bin/python}
BATCH_ROWS=${DICON_ASR_BATCH_ROWS:-16}
ARTIFACT=${DICON_ASR_BATCH_ARTIFACT:-/home3/adnan/data/TS_ASR/cpu_eval_20260802/outputs/repo_readiness/prequant_current}
THREADS=${DICON_ASR_BATCH_THREADS:-16}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS="$THREADS" MKL_NUM_THREADS="$THREADS" OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve
# This site's task plugin binds `--cpu-bind=cores` to one core even when the
# step owns 16. `none` leaves libgomp free to pin its workers across exactly the
# step cgroup; the result JSON unions native-thread affinities and verifies 16.
srun --cpus-per-task="$SLURM_CPUS_PER_TASK" --cpu-bind=none \
  "$PYTHON" scripts/diagnose_asr_batch.py \
  --artifact "$ARTIFACT" \
  --cutset /home3/adnan/data/TS_ASR/librimix_dicow/manifests/librispeechmix/librispeechmix_cutset_test-clean-1mix.jsonl.gz \
  --output "$OUTPUT_ROOT/result-${SLURM_JOB_ID}.json" \
  --threads "$THREADS" --batch-rows "$BATCH_ROWS" --seed 20260805 \
  --bootstrap-samples 10000 --noninferiority-margin-pp 0.10
