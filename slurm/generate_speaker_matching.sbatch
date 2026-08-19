#!/bin/bash
#SBATCH --job-name=dicon-match-gen
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/speaker_matching/slurm-gen-%j.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_MATCH_ROOT:?set DICON_MATCH_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-gen-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-gen-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
TARGET_THRESHOLD=${DICON_TARGET_THRESHOLD:-.75}
MAX_OTHER=${DICON_MAX_OTHER:-.25}
MIN_MARGIN=${DICON_MIN_MARGIN:-0}
EVIDENCE_MODE=${DICON_EVIDENCE_MODE:-concat}
OTHER_ARGS=()
if [[ "$MAX_OTHER" != "none" ]]; then
  OTHER_ARGS=(--max-other "$MAX_OTHER")
fi
cd /home3/adnan/repos/SpeechRelay/dicon_serve
/home3/adnan/conda-envs/dicon-cpu/bin/python scripts/generate_speaker_matching_manifest.py \
  --source-manifest /home3/adnan/DICOW/evaluation_ts_asr_methods/datasets/l2m/wav16k/max/test/manifest.jsonl \
  --eval-root /home3/adnan/DICOW/evaluation_ts_asr_methods \
  --enroll-index /home3/adnan/data/TS_ASR/dicon_manifests/enroll_librispeech_index.json \
  --sortformer /home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo \
  --output "$OUTPUT_ROOT/manifest.jsonl" --evidence-root "$OUTPUT_ROOT/evidence" \
  --max-items 40 --absent-every 5 --target-threshold "$TARGET_THRESHOLD" \
  --min-margin "$MIN_MARGIN" --evidence-mode "$EVIDENCE_MODE" "${OTHER_ARGS[@]}"
