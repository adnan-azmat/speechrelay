#!/bin/bash
#SBATCH --job-name=dicon-count-l2m
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/slurm-%j.count-l2m.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_COUNT_L2M_ROOT:?set DICON_COUNT_L2M_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve
/home3/adnan/conda-envs/dicon-cpu/bin/python scripts/evaluate_expected_count_librimix.py \
  --source-manifest /home3/adnan/DICOW/evaluation_ts_asr_methods/datasets/l2m/wav16k/max/test/manifest.jsonl \
  --eval-root /home3/adnan/DICOW/evaluation_ts_asr_methods \
  --artifact /home3/adnan/data/TS_ASR/cpu_eval_20260802/outputs/repo_readiness/prequant_current \
  --sortformer /home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo \
  --output "$OUTPUT_ROOT/results.json" --max-items 10
