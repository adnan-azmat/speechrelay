#!/bin/bash
#SBATCH --job-name=dicon-245
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=04:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/long_session_245/slurm-%j.bootstrap.out

# #245: rebuild the 3600 s two-speaker soak clip from its seed, then replay it
# through the serving engine and record where each speaker's words go.
set -euo pipefail
OUTPUT_ROOT=${DICON_245_ROOT:-/home3/adnan/data/TS_ASR/long_session_245/run-${SLURM_JOB_ID}}
CLIP_DIR=/home3/adnan/data/TS_ASR/long_session_245/clip
mkdir -p "$OUTPUT_ROOT" "$CLIP_DIR"
exec >"$OUTPUT_ROOT/slurm.out" 2>"$OUTPUT_ROOT/slurm.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
# DICON_245_SECONDS=120 is the smoke run.
CLIP_SECONDS=${DICON_245_SECONDS:-3600}
CLIP="$CLIP_DIR/mix_2spk_${CLIP_SECONDS}s"
PYTHON=${DICON_245_PYTHON:-/home3/adnan/conda-envs/dicon-cpu/bin/python}
cd "${DICON_245_REPO:-/home3/adnan/repos/SpeechRelay/dicon_serve}"
export PYTHONPATH=$PWD
if [ ! -s "$CLIP.wav" ]; then
  "$PYTHON" scripts/make_multitalker_clip.py --speakers 2 --seconds "$CLIP_SECONDS" \
    --overlap-ratio 0.2 --seed 20260830 --out "$CLIP.wav"
fi
"$PYTHON" scripts/diagnose_long_session.py \
  --artifact "${DICON_245_ARTIFACT:-/home3/adnan/data/TS_ASR/cpu_eval_20260802/outputs/repo_readiness/prequant_current}" \
  --sortformer /home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo \
  --wav "$CLIP.wav" --sidecar "$CLIP.json" \
  --threads 16 --output "$OUTPUT_ROOT/report.json"
