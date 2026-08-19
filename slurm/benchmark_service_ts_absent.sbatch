#!/bin/bash
#SBATCH --job-name=dicon-net-tsabs
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/network_ts_absent/slurm-%j.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_BENCH_ROOT:?set DICON_BENCH_ROOT}
LOADS=${DICON_BENCH_LOADS:-"1 2 4 8 12 16"}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve
/home3/adnan/conda-envs/dicon-cpu/bin/python scripts/benchmark_service.py \
  --artifact /home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu \
  --sortformer /home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo \
  --wav /home3/adnan/repos/TS-ASR-Whisper/sess_01_LOTR_JANE_mixed_input.wav \
  --enrollment /home3/adnan/repos/TS-ASR-Whisper/adnan_jabra_tse.wav \
  --mode ts_asr --seconds 12 --loads $LOADS \
  --max-rows 20 --output "$OUTPUT_ROOT/results.json"
