#!/bin/bash
# Parameterised 4-speaker MT worker-layout sweep (issue #51, SR-071).
#
# Each benchmark_service.py process is both a driver and the parent of the
# service it starts. Reserve eight of the 24 allocated CPUs for those drivers:
# giving every core to saturating services starved the drivers until websocket
# keepalives timed out, closing sessions with 1011 in job 5722 (2026-08-30).
# The first 16 CPUs below are therefore exclusively model cores.
#SBATCH --job-name=dicon-mt-layouts
#SBATCH --partition=defq
#SBATCH --cpus-per-task=24
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=04:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/slurm-%j.layouts.out

set -euo pipefail

OUTPUT_ROOT=${DICON_BENCH_ROOT:?set DICON_BENCH_ROOT}
DEFAULT_ARTIFACT_ROOT=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805
DEFAULT_ARTIFACT_ROOT+=/cpu_artifact/run-617810
DEFAULT_SORTFORMER_ROOT=/home3/adnan/.cache/huggingface/hub
DEFAULT_SORTFORMER_ROOT+=/models--nvidia--diar_streaming_sortformer_4spk-v2.1
DEFAULT_SORTFORMER_ROOT+=/snapshots
DEFAULT_SORTFORMER_SNAPSHOT=fafaab5faa1617a0ca52d38dd3dc4bd636800d3d
DEFAULT_PYTHON=$DEFAULT_ARTIFACT_ROOT/venv/bin/python
DEFAULT_ARTIFACT=$DEFAULT_ARTIFACT_ROOT/prequant_cpu
DEFAULT_SORTFORMER=$DEFAULT_SORTFORMER_ROOT/$DEFAULT_SORTFORMER_SNAPSHOT
DEFAULT_SORTFORMER+=/diar_streaming_sortformer_4spk-v2.1.nemo
PYTHON=${DICON_BENCH_PYTHON:-$DEFAULT_PYTHON}
ARTIFACT=${DICON_BENCH_ARTIFACT:-$DEFAULT_ARTIFACT}
SORTFORMER=${DICON_BENCH_SORTFORMER:-$DEFAULT_SORTFORMER}
SECONDS_PER_SESSION=${DICON_BENCH_SECONDS:-150}
SPEAKERS=${DICON_BENCH_SPEAKERS:-4}
# `mt_asr` transcribes everyone and reserves one ASR row PER SPEAKER; `ts_asr`
# follows one enrolled voice and reserves exactly ONE row however many people
# are in the room (`scheduler.py:689`). The row budget below scales with that,
# so a TS arm is not handed an MT-sized budget it cannot use.
MODE=${DICON_BENCH_MODE:-mt_asr}
ENROLLMENT=${DICON_BENCH_ENROLLMENT:-}
if [ "$MODE" = ts_asr ] && [ -z "$ENROLLMENT" ]; then
  echo "ts_asr requires DICON_BENCH_ENROLLMENT (a 12 s enrollment wav)" >&2
  exit 1
fi
if [ -n "$ENROLLMENT" ] && [ ! -f "$ENROLLMENT" ]; then
  echo "DICON_BENCH_ENROLLMENT=$ENROLLMENT does not exist" >&2
  exit 1
fi
if [ "$MODE" = ts_asr ]; then ROWS_PER_SESSION=1; else ROWS_PER_SESSION=$SPEAKERS; fi
# `max_asr_batch_rows` is 2 and the config refuses to start when it exceeds
# `max_asr_rows`, so a TS arm of one session (1 row) must still be given a
# budget of 2. Never lower the batch ceiling to fit: 2 is the only value that
# passed the full paired accuracy gate.
MIN_ROWS=2
LAYOUTS=${DICON_BENCH_LAYOUTS:-"8x2:8 4x4:4 2x8:4 1x16:4"}
COST=${DICON_BENCH_COST:-}
# How many cores the MODEL may use, and how many must stay free for the
# drivers. On this cluster we ask Slurm for 24 and give the model 16. On a
# fixed 16-core host (the Azure dev VM) there is no spare allocation to ask
# for, so the split has to come out of the same 16 -- set
# DICON_BENCH_MODEL_CORES=16 DICON_BENCH_MIN_CPUS=16 there and accept that the
# drivers share the model's cores, which is what AZURE_VALIDATION.md §16 did.
# That is safe for the `8x2` shape (each driver is light and its worker uses
# only two cores) and NOT safe for `1x16`, where one saturating service starves
# the driver into missing websocket keepalives -- see job 5722.
MODEL_CORES=${DICON_BENCH_MODEL_CORES:-16}
MIN_CPUS=${DICON_BENCH_MIN_CPUS:-24}
PORT_BASE=19100
DRY_RUN=${DRY_RUN:-0}

if ! [[ $SECONDS_PER_SESSION =~ ^[0-9]+$ ]] ||
    [ "$SECONDS_PER_SESSION" -lt 120 ]; then
  printf 'DICON_BENCH_SECONDS must be an integer of at least 120; got: %s\n' \
    "$SECONDS_PER_SESSION" >&2
  exit 1
fi
if ! [[ $SPEAKERS =~ ^[0-9]+$ ]] || [ "$SPEAKERS" -lt 1 ]; then
  echo "DICON_BENCH_SPEAKERS must be a positive integer, got: $SPEAKERS" >&2
  exit 1
fi
if [ "$SPEAKERS" -gt 4 ]; then
  echo "DICON_BENCH_SPEAKERS=$SPEAKERS exceeds Sortformer's 4 slots; clamping to 4" >&2
  SPEAKERS=4
fi

mapfile -t ALLOCATED_CPUS < <("$PYTHON" - <<'PY'
import os
for cpu in sorted(os.sched_getaffinity(0)):
    print(cpu)
PY
)
if [ "${#ALLOCATED_CPUS[@]}" -lt "$MIN_CPUS" ]; then
  echo "expected at least $MIN_CPUS allocated CPUs, got ${#ALLOCATED_CPUS[@]}" >&2
  exit 1
fi
if [ "$MODEL_CORES" -gt "${#ALLOCATED_CPUS[@]}" ]; then
  echo "DICON_BENCH_MODEL_CORES=$MODEL_CORES exceeds the ${#ALLOCATED_CPUS[@]} allocated CPUs" >&2
  exit 1
fi
if [ "$MODEL_CORES" -eq "${#ALLOCATED_CPUS[@]}" ]; then
  echo "NOTE: model cores == allocated CPUs, so drivers share the model's cores." >&2
  echo "      Safe for narrow workers (8x2); a saturating 1x16 arm can starve a" >&2
  echo "      driver into a websocket keepalive timeout -- see job 5722." >&2
fi

cpu_group() {
  local offset=$1 count=$2 result= index=
  for ((index=offset; index<offset+count; index++)); do
    result=${result:+$result,}${ALLOCATED_CPUS[$index]}
  done
  printf '%s' "$result"
}

# The CPUs beyond the model cores, as a taskset list. The drivers run HERE and
# the services run on the model cores, which is the whole point of allocating
# more CPUs than the model uses. Wrapping the DRIVER in `taskset -c $mask` --
# what this script did until 2026-08-30 -- put driver and service on the SAME
# cores and left these idle: measured 0.0% busy on all eight of them in job
# 5764 while every driver fought a 97%-saturated service and sessions died with
# `1011 keepalive ping timeout`. Empty when the allocation has no spare CPUs
# (the fixed 16-core Azure VM), in which case drivers share the model's cores
# and every result from that host must say so.
driver_group() {
  local index= result=
  for ((index=MODEL_CORES; index<${#ALLOCATED_CPUS[@]}; index++)); do
    result=${result:+$result,}${ALLOCATED_CPUS[$index]}
  done
  printf '%s' "$result"
}

print_command() {
  local mask=$1 threads=$2 sessions=$3 port=$4 output=$5
  local drivers; drivers=$(driver_group)
  if [ -n "$drivers" ]; then printf 'taskset -c %q ' "$drivers"; fi
  printf 'env OMP_NUM_THREADS=%q MKL_NUM_THREADS=%q ' "$threads" "$threads"
  printf 'OMP_PROC_BIND=close OMP_PLACES=cores %q scripts/benchmark_service.py ' \
    "$PYTHON"
  local enroll_args=()
  if [ -n "$ENROLLMENT" ]; then enroll_args=(--enrollment "$ENROLLMENT"); fi
  printf '%q ' \
    --artifact "$ARTIFACT" --sortformer "$SORTFORMER" --wav "$CLIP" \
    "${enroll_args[@]}" \
    --mode "$MODE" --expected-speakers "$SPEAKERS" \
    --seconds "$SECONDS_PER_SESSION" --threads "$threads" \
    --loads "$sessions" --max-sessions "$sessions" \
    --max-rows "$(( ROWS_PER_SESSION * sessions > MIN_ROWS ? ROWS_PER_SESSION * sessions : MIN_ROWS ))" --max-batch-rows 2 --core-arms-only \
    --service-cpus "$mask" \
    --port "$port" --output "$output"
  printf '\n'
}

mkdir -p "$OUTPUT_ROOT"
# A host without the LibriSpeech corpus -- the Azure dev VM, for one -- cannot
# build the clip, so it may be supplied instead. The generator is
# byte-deterministic from its seed, so a clip copied from a host that DOES have
# the corpus is the same audio; check its sha256 against the sidecar if it
# matters.
CLIP=${DICON_BENCH_CLIP:-$OUTPUT_ROOT/mix_${SPEAKERS}spk_${SECONDS_PER_SESSION}s.wav}
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve

# The clip is regenerated rather than copied: it is byte-deterministic from its
# seed, so the sidecar beside every layout report describes the audio that ran.
if [ "$DRY_RUN" != 1 ]; then
  if [ -n "${DICON_BENCH_CLIP:-}" ]; then
    if [ ! -f "$CLIP" ]; then
      echo "DICON_BENCH_CLIP=$CLIP does not exist" >&2
      exit 1
    fi
    echo "using supplied clip $CLIP ($(sha256sum "$CLIP" | cut -c1-16)…)"
  else
    "$PYTHON" scripts/make_multitalker_clip.py \
      --speakers "$SPEAKERS" --seconds "$SECONDS_PER_SESSION" \
      --out "$CLIP" --sidecar "${CLIP%.wav}.json"
  fi
fi

declare -a SUMMARY_NAMES=() SUMMARY_STATUS=() VERDICTS=()
for layout in $LAYOUTS; do
  if ! [[ $layout =~ ^([0-9]+)x([0-9]+):([0-9]+)$ ]]; then
    echo "LAYOUT $layout: skipped (expected WORKERSxTHREADS:TOTAL_SESSIONS)" >&2
    SUMMARY_NAMES+=("$layout")
    SUMMARY_STATUS+=("skipped")
    continue
  fi
  workers=${BASH_REMATCH[1]}
  threads=${BASH_REMATCH[2]}
  total_sessions=${BASH_REMATCH[3]}
  if [ "$workers" -eq 0 ] || [ "$threads" -eq 0 ] ||
      [ "$total_sessions" -eq 0 ]; then
    echo "LAYOUT $layout: skipped (workers, threads, and sessions must be positive)" >&2
    SUMMARY_NAMES+=("$layout")
    SUMMARY_STATUS+=("skipped")
    continue
  fi
  if [ $((workers * threads)) -ne "$MODEL_CORES" ]; then
    echo "LAYOUT $layout: skipped (workers * threads must equal $MODEL_CORES)" >&2
    SUMMARY_NAMES+=("$layout")
    SUMMARY_STATUS+=("skipped")
    continue
  fi
  if [ $((total_sessions % workers)) -ne 0 ]; then
    echo "LAYOUT $layout: skipped (total sessions must divide evenly by workers)" >&2
    SUMMARY_NAMES+=("$layout")
    SUMMARY_STATUS+=("skipped")
    continue
  fi

  sessions_per_worker=$((total_sessions / workers))
  # `8x2:8` -> `8x2_n8`. A colon is legal in a Linux path but reads as a
  # separator to plenty of tools (scp, rsync, anything PATH-shaped), and these
  # directories get copied off the cluster.
  arm_root=$OUTPUT_ROOT/${workers}x${threads}_n${total_sessions}
  if [ "$DRY_RUN" = 1 ]; then
    printf 'LAYOUT %s: workers=%s threads=%s sessions_per_worker=%s\n' \
      "$layout" "$workers" "$threads" "$sessions_per_worker"
    for ((worker=0; worker<workers; worker++)); do
      mask=$(cpu_group $((worker * threads)) "$threads")
      echo "  worker=$worker cpus=$mask"
      printf '  would run: '
      print_command "$mask" "$threads" "$sessions_per_worker" \
        "$((PORT_BASE + worker))" "$arm_root/worker_${worker}.json"
    done
    SUMMARY_NAMES+=("$layout")
    SUMMARY_STATUS+=("dry run")
    continue
  fi

  mkdir -p "$arm_root"
  pids=()
  for ((worker=0; worker<workers; worker++)); do
    mask=$(cpu_group $((worker * threads)) "$threads")
    echo "LAYOUT $layout worker=$worker cpus=$mask"
    driver_mask=$(driver_group)
    driver_prefix=()
    if [ -n "$driver_mask" ]; then driver_prefix=(taskset -c "$driver_mask"); fi
    "${driver_prefix[@]}" env \
      OMP_NUM_THREADS="$threads" MKL_NUM_THREADS="$threads" \
      OMP_PROC_BIND=close OMP_PLACES=cores \
      "$PYTHON" scripts/benchmark_service.py \
        --artifact "$ARTIFACT" --sortformer "$SORTFORMER" --wav "$CLIP" \
        ${ENROLLMENT:+--enrollment "$ENROLLMENT"} \
        --mode "$MODE" --expected-speakers "$SPEAKERS" \
        --seconds "$SECONDS_PER_SESSION" --threads "$threads" \
        --loads "$sessions_per_worker" --max-sessions "$sessions_per_worker" \
        --max-rows "$(( ROWS_PER_SESSION * sessions_per_worker > MIN_ROWS ? ROWS_PER_SESSION * sessions_per_worker : MIN_ROWS ))" --max-batch-rows 2 \
        --core-arms-only --service-cpus "$mask" \
        --port "$((PORT_BASE + worker))" \
        --output "$arm_root/worker_${worker}.json" &
    pids+=("$!")
  done

  failed=0
  for pid in "${pids[@]}"; do
    if ! wait "$pid"; then
      failed=$((failed + 1))
    fi
  done
  # COLLAPSED must mean "ran under load and died", never "never started".
  # A misconfiguration fails every worker in under a second and writes no
  # report at all; calling that a collapse invites reading a setup error as a
  # capacity result. It nearly did on 2026-08-30, when every layout of the
  # first AMD sweep "collapsed" because `benchmark_service.py` refuses to run
  # outside Slurm without DICON_ALLOW_NON_SLURM=1.
  shopt -s nullglob
  produced=("$arm_root"/worker_*.json)
  shopt -u nullglob
  if [ "$failed" -eq 0 ]; then
    echo "LAYOUT $layout: completed"
    SUMMARY_STATUS+=("completed")
  elif [ "${#produced[@]}" -eq 0 ]; then
    echo "LAYOUT $layout: FAILED TO START ($failed of $workers workers, no report written)"
    echo "  first error: $(grep -m1 -iE 'error|Traceback' "$arm_root"/../*.log 2>/dev/null | head -1)"
    SUMMARY_STATUS+=("FAILED TO START -- not a capacity result")
  else
    echo "LAYOUT $layout: COLLAPSED ($failed of $workers workers failed)"
    SUMMARY_STATUS+=("COLLAPSED ($failed of $workers workers failed)")
  fi
  SUMMARY_NAMES+=("$layout")

  shopt -s nullglob
  reports=("$arm_root"/worker_*.json)
  shopt -u nullglob
  if [ "${#reports[@]}" -gt 0 ]; then
    cost_args=()
    if [ -n "$COST" ]; then
      cost_args=(--host-cost-per-hour "$COST")
    fi
    "$PYTHON" scripts/analyze_capacity.py "${reports[@]}" --pool \
      "${cost_args[@]}" --out "$arm_root/verdict.json"
    "$PYTHON" scripts/analyze_capacity.py "${reports[@]}" --pool --markdown \
      "${cost_args[@]}" --out "$arm_root/verdict.md"
    VERDICTS+=("$arm_root/verdict.md")
  fi
done

echo "layout summary:"
for ((index=0; index<${#SUMMARY_NAMES[@]}; index++)); do
  echo "  ${SUMMARY_NAMES[$index]}: ${SUMMARY_STATUS[$index]}"
done
for verdict in "${VERDICTS[@]}"; do
  cat "$verdict"
done
