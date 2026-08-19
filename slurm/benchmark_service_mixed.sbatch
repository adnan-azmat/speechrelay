#!/bin/bash
# Mixed MT+TS traffic on one worker.
#
# `max_sessions_with_enrollment=1` ships because this had never been measured,
# not because it was shown unsafe. The concern is specific: enrollment setup is
# serialized by the sole model owner, and enrolled and unenrolled ASR rows run
# in separate batching cohorts, so one arriving TS session could stall live MT
# sessions. The arms report each mode's latency separately so that shows up
# instead of averaging away.
#SBATCH --job-name=dicon-net-mixed
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=02:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260806/slurm-%j.mixed.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_BENCH_ROOT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260806/mixed/run-${SLURM_JOB_ID}}
PYTHON=${DICON_BENCH_PYTHON:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/venv/bin/python}
ARTIFACT=${DICON_BENCH_ARTIFACT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu}
SORTFORMER=${DICON_BENCH_SORTFORMER:-/home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo}
WAV=${DICON_BENCH_WAV:-/home3/adnan/DICOW/evaluation_ts_asr_methods/datasets/l2m/wav16k/max/test/mix_clean/1089-134686-0000_61-70968-0047.wav}
ENROLLMENT=${DICON_BENCH_ENROLLMENT:-/home3/adnan/data/TS_ASR/librimix_dicow/data/librispeech/LibriSpeech/test-clean/1089/134691/1089-134691-0009.flac}
MIXED=${DICON_BENCH_MIXED:-"1+1,1+2,1+3,2+2"}
LOADS=${DICON_BENCH_LOADS:-"1 4"}
THREADS=${DICON_BENCH_THREADS:-16}

mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=${DICON_BENCH_THREADS:-16} MKL_NUM_THREADS=${DICON_BENCH_THREADS:-16}
export OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve
echo "host=$(hostname) commit=$(git rev-parse --short HEAD) mixed=${MIXED}"

# `--loads` provides same-node MT reference arms; the mixed arms are the point.
"$PYTHON" scripts/benchmark_service.py \
  --artifact "$ARTIFACT" --sortformer "$SORTFORMER" \
  --wav "$WAV" --enrollment "$ENROLLMENT" \
  --mode mt_asr --seconds 12 --threads "$THREADS" --loads $LOADS --mixed "$MIXED" \
  --max-sessions 8 --max-rows 16 \
  --label "mixed $(git rev-parse --short HEAD)" \
  --port 18773 --output "$OUTPUT_ROOT/results.json"
echo "wrote $OUTPUT_ROOT/results.json"
