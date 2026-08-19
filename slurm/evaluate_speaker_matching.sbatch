#!/bin/bash
#SBATCH --job-name=dicon-match-eval
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/speaker_matching/slurm-eval-%j.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_MATCH_ROOT:?set DICON_MATCH_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-eval-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-eval-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
THRESHOLDS=${DICON_MATCH_THRESHOLDS:-.45,.50,.55,.60,.65,.70,.75}
MARGINS=${DICON_MATCH_MARGINS:-.00,.05,.10}
MIN_EVIDENCE=${DICON_MATCH_MIN_EVIDENCE:-2}
CONSECUTIVE=${DICON_MATCH_CONSECUTIVE:-2}
PYTHON=${DICON_MATCH_PYTHON:-/home3/adnan/conda-envs/dicon-cpu/bin/python}
BACKEND=${DICON_MATCH_BACKEND:-titanet}
CHECKPOINT=${DICON_MATCH_CHECKPOINT:-/home3/adnan/.cache/torch/NeMo/NeMo_2.8.0rc0/titanet-l/11ba0924fdf87c049e339adbf6899d48/titanet-l.nemo}
REDIMNET_SOURCE=${DICON_REDIMNET_SOURCE:-}
cd /home3/adnan/repos/SpeechRelay/dicon_serve
ARGS=(
  --manifest "$OUTPUT_ROOT/manifest.jsonl" --output "$OUTPUT_ROOT/results.json"
  --checkpoint "$CHECKPOINT" --backend "$BACKEND"
  --thresholds "$THRESHOLDS" --margins "$MARGINS"
  --min-evidence-s "$MIN_EVIDENCE" --consecutive-windows "$CONSECUTIVE" --threads 16
)
if [[ "$BACKEND" == redimnet2_* ]]; then
  [[ -n "$REDIMNET_SOURCE" ]]
  ARGS+=(--redimnet-source "$REDIMNET_SOURCE")
fi
"$PYTHON" scripts/evaluate_speaker_matching.py "${ARGS[@]}"
