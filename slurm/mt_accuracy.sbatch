#!/bin/bash
#SBATCH --job-name=dicon-mt-accuracy
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=12:00:00
#SBATCH --output=/dev/null

# SR-091 / #59 — MT accuracy against the REAL streaming diarizer.
#
# This is the arm scripts/diagnose_asr_batch.py structurally cannot run: that
# harness pins a constant all-target STNO mask and rejects multi-speaker cuts,
# so it never exercises Sortformer. This one drives the service's own chunked
# path and scores cpWER + DER on genuinely mixed audio.

set -euo pipefail

: "${DICON_MT_ACCURACY_ROOT:?set DICON_MT_ACCURACY_ROOT to the run-output directory}"
: "${DICON_MT_ACCURACY_ARTIFACT:?set DICON_MT_ACCURACY_ARTIFACT to the local int8 artifact}"
PYTHON=${DICON_MT_ACCURACY_PYTHON:-/home3/adnan/conda-envs/dicon-cpu/bin/python}
MANIFEST=${DICON_MT_ACCURACY_MANIFEST:-/home3/adnan/data/TS_ASR/librimix_dicow/manifests/librispeechmix/librispeechmix_cutset_test-clean-2mix.jsonl.gz}
THREADS=${DICON_MT_ACCURACY_THREADS:-16}

mkdir -p "$DICON_MT_ACCURACY_ROOT"
exec >"$DICON_MT_ACCURACY_ROOT/slurm-${SLURM_JOB_ID}.out" \
  2>"$DICON_MT_ACCURACY_ROOT/slurm-${SLURM_JOB_ID}.err"

# Exports are INLINED, not sourced from scripts/env.sh. slurm/smoke_container.sbatch:82
# records the reason: every job keeps the record of what it ran in the job file
# itself. Sourcing env.sh would also make this depend on the submit directory
# for a relative path.
export OMP_NUM_THREADS="$THREADS" MKL_NUM_THREADS="$THREADS" OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
export DICON_THREADS="$THREADS"
cd /home3/adnan/repos/SpeechRelay/dicon_serve

# --cpu-bind=none: this site's task plugin binds `--cpu-bind=cores` to a single
# core even when the step owns 16. Same reason as slurm/asr_batch_accuracy.sbatch.
srun --cpus-per-task="$SLURM_CPUS_PER_TASK" --cpu-bind=none \
  "$PYTHON" scripts/evaluate_mt_accuracy.py \
  --artifact "$DICON_MT_ACCURACY_ARTIFACT" \
  --manifest "$MANIFEST" \
  --output "$DICON_MT_ACCURACY_ROOT/result-${SLURM_JOB_ID}.json" \
  --threads "$THREADS" ${DICON_MT_ACCURACY_ARGS:-}
