#!/bin/bash
#SBATCH --job-name=dicon-ts-meetings
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=12:00:00
#SBATCH --output=/dev/null

# Far-field TS admission, one corpus per invocation.  Never load the checkpoint
# on a login node; submit with sbatch and poll.
set -euo pipefail

: "${DICON_TS_MEETING_ROOT:?set DICON_TS_MEETING_ROOT to the dated evaluation directory}"
: "${DICON_TS_MEETING_MANIFEST:?set DICON_TS_MEETING_MANIFEST to the session JSONL}"
: "${DICON_TS_MEETING_CORPUS:?set DICON_TS_MEETING_CORPUS to the corpus label}"
PYTHON=${DICON_TS_MEETING_PYTHON:-/home3/adnan/conda-envs/dicon-cpu/bin/python}
ARTIFACT=${DICON_TS_MEETING_ARTIFACT:-/home3/adnan/data/TS_ASR/cpu_eval_20260802/outputs/repo_readiness/prequant_current}
SHARD_INDEX=${DICON_TS_MEETING_SHARD_INDEX:-0}
SHARD_COUNT=${DICON_TS_MEETING_SHARD_COUNT:-1}

mkdir -p "$DICON_TS_MEETING_ROOT"
exec >"$DICON_TS_MEETING_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$DICON_TS_MEETING_ROOT/slurm-${SLURM_JOB_ID}.err"

export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false DICON_THREADS=16
cd /home3/adnan/repos/SpeechRelay/dicon_serve

srun --cpus-per-task="$SLURM_CPUS_PER_TASK" --cpu-bind=none \
  "$PYTHON" scripts/evaluate_ts_admission_meetings.py \
  --artifact "$ARTIFACT" --manifest "$DICON_TS_MEETING_MANIFEST" \
  --corpus "$DICON_TS_MEETING_CORPUS" \
  --output "$DICON_TS_MEETING_ROOT/result-${DICON_TS_MEETING_CORPUS}-${SHARD_INDEX}-${SLURM_JOB_ID}.json" \
  --activity "$DICON_TS_MEETING_ROOT/slot-activity-${DICON_TS_MEETING_CORPUS}-${SHARD_INDEX}.jsonl" \
  --shard-index "$SHARD_INDEX" --shard-count "$SHARD_COUNT" \
  ${DICON_TS_MEETING_ARGS:-}
