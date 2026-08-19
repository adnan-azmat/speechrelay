#!/bin/bash
#SBATCH --job-name=dicon-ts-e2e
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/slurm-%j.ts-e2e.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_TS_EVAL_ROOT:?set DICON_TS_EVAL_ROOT}
PREFILL_SECONDS=${DICON_PREFILL_SECONDS:-12}
PREFILL_GAP_SECONDS=${DICON_PREFILL_GAP_SECONDS:-1}
PREFILL_CHUNK_LEN=${DICON_PREFILL_CHUNK_LEN:-12}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve
/home3/adnan/conda-envs/dicon-cpu/bin/python scripts/evaluate_ts_prefill.py \
  --source-manifest /home3/adnan/DICOW/evaluation_ts_asr_methods/datasets/l2m/wav16k/max/test/manifest.jsonl \
  --eval-root /home3/adnan/DICOW/evaluation_ts_asr_methods \
  --enroll-index /home3/adnan/data/TS_ASR/dicon_manifests/enroll_librispeech_index.json \
  --artifact /home3/adnan/data/TS_ASR/cpu_eval_20260802/outputs/repo_readiness/prequant_current \
  --sortformer /home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo \
  --output "$OUTPUT_ROOT/results.json" --max-items 40 --absent-every 5 \
  --prefill-seconds "$PREFILL_SECONDS" \
  --prefill-gap-seconds "$PREFILL_GAP_SECONDS" \
  --prefill-chunk-len "$PREFILL_CHUNK_LEN"
