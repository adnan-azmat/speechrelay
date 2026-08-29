#!/bin/bash
# Genuine 4-speaker MT capacity (issue #51, SR-071).
#
# Every capacity number this project has published used a two-speaker clip and
# `expected_num_speakers` cycling 1..4, which averages 2.5 reserved ASR rows.
# A real 4-speaker session reserves 4 rows, and four of them reserve 16. This
# job builds a deterministic 4-speaker clip of at least 120 s from LibriSpeech
# test-clean, drives it through the service at a fixed 4 speakers per session,
# and hands the report to the flatness analyser.
#
# Nothing here may be quoted as an AMD number: this cluster is Intel and the
# deployment target is AMD EPYC. It measures the harness and this silicon.
#SBATCH --job-name=dicon-mt-4spk
#SBATCH --partition=defq
# 24 cores for 16 threads of model, deliberately. `benchmark_service.py` runs
# the driver in the SAME allocation as the service it starts, and the driver is
# a single asyncio process. Give the service every core and a saturating arm
# starves the driver until it misses the server's websocket keepalive; the
# server then closes every session with 1011 "keepalive ping timeout" and the
# whole campaign dies with no results file. That is exactly what job 5722 did
# at 4 concurrent 4-speaker sessions on 2026-08-30. The eight spare cores are
# the driver's headroom, not the model's -- DICON_BENCH_THREADS still governs
# what the service uses. §16 got the same effect by pinning workers with
# taskset to disjoint cores.
#SBATCH --cpus-per-task=24
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=02:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/mt_4speaker/slurm-%j.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_BENCH_ROOT:?set DICON_BENCH_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"

THREADS=${DICON_BENCH_THREADS:-16}
export OMP_NUM_THREADS=$THREADS MKL_NUM_THREADS=$THREADS
export OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve

PYTHON=${DICON_BENCH_PYTHON:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/venv/bin/python}
ARTIFACT=${DICON_BENCH_ARTIFACT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu}
SORTFORMER=${DICON_BENCH_SORTFORMER:-/home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo}
SECONDS_PER_SESSION=${DICON_BENCH_SECONDS:-150}
LOADS=${DICON_BENCH_LOADS:-1 2 4}
MAX_SESSIONS=${DICON_BENCH_MAX_SESSIONS:-8}
MAX_ROWS=${DICON_BENCH_MAX_ROWS:-48}
CLIP=$OUTPUT_ROOT/mix_4spk_${SECONDS_PER_SESSION}s.wav

# The clip is regenerated rather than copied: it is byte-deterministic from its
# seed, so the sidecar beside the report always describes the audio that ran.
"$PYTHON" scripts/make_multitalker_clip.py \
  --speakers 4 --seconds "$SECONDS_PER_SESSION" \
  --out "$CLIP" --sidecar "${CLIP%.wav}.json"

# One invocation PER LOAD, each writing its own report. A collapsing arm takes
# the whole driver process down with it -- job 5722 lost two good arms that way
# because the sweep only writes its results file at the very end. The cost is
# one model load per arm; the benefit is that an arm that dies costs only
# itself, and which arm died is then a recorded fact rather than an inference.
REPORTS=""
COLLAPSED=""
for load in $LOADS; do
  out="$OUTPUT_ROOT/results-n${load}.json"
  if "$PYTHON" scripts/benchmark_service.py \
      --artifact "$ARTIFACT" \
      --sortformer "$SORTFORMER" \
      --wav "$CLIP" \
      --mode mt_asr --expected-speakers 4 \
      --seconds "$SECONDS_PER_SESSION" --threads "$THREADS" --loads "$load" \
      --max-sessions "$MAX_SESSIONS" --max-rows "$MAX_ROWS" \
      --core-arms-only \
      --label "4-speaker MT, ${SECONDS_PER_SESSION}s sessions, ${THREADS} threads, n=${load}" \
      --output "$out"; then
    REPORTS="$REPORTS $out"
    echo "ARM n=${load}: completed"
  else
    COLLAPSED="$COLLAPSED $load"
    echo "ARM n=${load}: COLLAPSED (driver or service died; no report written)"
  fi
done

echo "collapsed arms:${COLLAPSED:- none}"

# The verdict, not just the numbers: sessions under 120 s are refused outright
# and a rising lag curve is named as such.
if [ -n "$REPORTS" ]; then
  "$PYTHON" scripts/analyze_capacity.py $REPORTS \
    --markdown --out "$OUTPUT_ROOT/verdict.md"
  "$PYTHON" scripts/analyze_capacity.py $REPORTS \
    --out "$OUTPUT_ROOT/verdict.json"
  cat "$OUTPUT_ROOT/verdict.md"
else
  echo "no arm produced a report" >&2
  exit 1
fi
