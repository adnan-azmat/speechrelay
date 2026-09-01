#!/bin/bash
#SBATCH --job-name=dicon-ts-accuracy
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=12:00:00
#SBATCH --output=/dev/null

# SR-091 / #59 — full, pairable TS accuracy; never submit a truncated gate run.
set -euo pipefail

: "${DICON_TS_ACCURACY_ROOT:?set DICON_TS_ACCURACY_ROOT to the dated evaluation directory}"
: "${DICON_TS_ACCURACY_ARTIFACT:?set DICON_TS_ACCURACY_ARTIFACT to the local int8 artifact}"
PYTHON=${DICON_TS_ACCURACY_PYTHON:-/home3/adnan/conda-envs/dicon-cpu/bin/python}
MANIFEST=${DICON_TS_ACCURACY_MANIFEST:-/home3/adnan/DICOW/evaluation_ts_asr_methods/datasets/l2m/wav16k/max/test/manifest.jsonl}
THREADS=${DICON_TS_ACCURACY_THREADS:-16}

mkdir -p "$DICON_TS_ACCURACY_ROOT"
exec >"$DICON_TS_ACCURACY_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$DICON_TS_ACCURACY_ROOT/slurm-${SLURM_JOB_ID}.err"

# Mirrors mt_accuracy.sbatch's serving environment inline.  scripts/env.sh
# documents these settings; inlining preserves the exact job-file provenance.
export OMP_NUM_THREADS="$THREADS" MKL_NUM_THREADS="$THREADS" OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false DICON_THREADS="$THREADS"
cd /home3/adnan/repos/SpeechRelay/dicon_serve

srun --cpus-per-task="$SLURM_CPUS_PER_TASK" --cpu-bind=none \
  "$PYTHON" scripts/evaluate_ts_accuracy.py \
  --artifact "$DICON_TS_ACCURACY_ARTIFACT" --manifest "$MANIFEST" \
  --output "$DICON_TS_ACCURACY_ROOT/result-${SLURM_JOB_ID}.json" \
  --threads "$THREADS" ${DICON_TS_ACCURACY_ARGS:-}
