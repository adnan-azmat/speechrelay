#!/bin/bash
# Paired TS-ASR capacity measurement for the enrollment key/value cache.
#
# Both arms run in ONE allocation on ONE node against the same artifact,
# corpus and enrollment, so the only difference is the commit under test.
# Anything else (a different node, a different day, a different artifact)
# would confound the change with hardware and cache state - which is how the
# earlier 45-vs-24-stream extrapolation error happened.
#
# The baseline is HEAD with ONLY the key/value commit reverted, and BOTH arms
# are driven by the same working-tree copy of `benchmark_service.py`. Checking
# out a historical copy of the harness would have made the harness part of the
# treatment.
#SBATCH --job-name=dicon-ts-kv
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=03:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260806/slurm-%j.kv.bootstrap.out

set -euo pipefail
REPO=/home3/adnan/repos/SpeechRelay/dicon_serve
OUTPUT_ROOT=${DICON_BENCH_ROOT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260806/ts_kv_cache/run-${SLURM_JOB_ID}}
PYTHON=${DICON_BENCH_PYTHON:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/venv/bin/python}
ARTIFACT=${DICON_BENCH_ARTIFACT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu}
SORTFORMER=${DICON_BENCH_SORTFORMER:-/home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo}
WAV=${DICON_BENCH_WAV:-/home3/adnan/DICOW/evaluation_ts_asr_methods/datasets/l2m/wav16k/max/test/mix_clean/1089-134686-0000_61-70968-0047.wav}
ENROLLMENT=${DICON_BENCH_ENROLLMENT:-/home3/adnan/data/TS_ASR/librimix_dicow/data/librispeech/LibriSpeech/test-clean/1089/134691/1089-134691-0009.flac}
TREATMENT_REF=${DICON_KV_TREATMENT_REF:?set DICON_KV_TREATMENT_REF to the commit under test}
KV_COMMIT=${DICON_KV_COMMIT:?set DICON_KV_COMMIT to the key/value commit to revert for the baseline}
LOADS=${DICON_BENCH_LOADS:-"1 2 4"}

mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
export GIT_AUTHOR_NAME=slurm GIT_AUTHOR_EMAIL=slurm@localhost
export GIT_COMMITTER_NAME=slurm GIT_COMMITTER_EMAIL=slurm@localhost

echo "host=$(hostname) treatment=${TREATMENT_REF} reverting=${KV_COMMIT}"
WORKTREES="${OUTPUT_ROOT}/worktrees"
mkdir -p "$WORKTREES"
cleanup() {
  for name in baseline treatment; do
    git -C "$REPO" worktree remove --force "$WORKTREES/$name" 2>/dev/null || true
  done
  rm -rf "$WORKTREES"
  git -C "$REPO" worktree prune || true
}
trap cleanup EXIT

# `project_memory` exists only with the key/value cache. Asserting on it in
# both directions is what makes a null result trustworthy: without it, a failed
# revert or a stale import path would report "no change" from two identical
# arms and look like a real measurement.
assert_marker() {
  local tree=$1 expected=$2
  if grep -q "def project_memory" "$tree/dicon_serve/model/enrollment.py"; then
    local found=present
  else
    local found=absent
  fi
  if [ "$found" != "$expected" ]; then
    echo "FATAL: $tree has project_memory $found, expected $expected" >&2
    exit 1
  fi
  echo "marker check ok: $tree project_memory $found"
}

run_arm() {
  local name=$1 port=$2 revert=$3
  local tree="$WORKTREES/$name"
  git -C "$REPO" worktree add --detach "$tree" "$TREATMENT_REF"
  if [ -n "$revert" ]; then
    # Apply the inverse patch, which leaves later unrelated commits to the same
    # files intact - the baseline must differ from the treatment in exactly one
    # thing. Tests do not run here and accumulate around the reverted commit,
    # so a conflict there is resolved by simply keeping the checked-out ones.
    git -C "$tree" revert -n "$revert" || true
    git -C "$tree" checkout HEAD -- tests/
    if ! git -C "$tree" diff --cached --name-only --diff-filter=U | head -1 | grep -q .; then
      echo "baseline reverted: $(git -C "$tree" diff --cached --name-only | tr '\n' ' ')"
    else
      echo "FATAL: unresolved conflict reverting $revert" >&2
      git -C "$tree" status --short >&2
      exit 1
    fi
    assert_marker "$tree" absent
  else
    assert_marker "$tree" present
  fi
  local sha
  sha=$(git -C "$tree" rev-parse --short HEAD)
  # An editable install or a stale PYTHONPATH would silently make both arms
  # run the same library and report a null result as a real one. This must run
  # from the same cwd as the benchmark: an interpreter puts cwd ahead of
  # PYTHONPATH, so checking from $REPO would resolve $REPO and prove nothing
  # about the run.
  (cd "$tree" && PYTHONPATH="$tree" "$PYTHON" - "$tree" <<'PY'
import os
import sys
import dicon_serve
resolved = os.path.realpath(os.path.dirname(dicon_serve.__file__))
expected = os.path.realpath(os.path.join(sys.argv[1], "dicon_serve"))
assert resolved == expected, f"dicon_serve resolved to {resolved}, not {expected}"
print("import check ok:", resolved)
PY
  )
  # cwd is the worktree so the spawned `python -m dicon_serve.service.server`
  # also loads that library; the harness itself comes from $REPO either way.
  (cd "$tree" && PYTHONPATH="$tree" "$PYTHON" "$REPO/scripts/benchmark_service.py" \
    --artifact "$ARTIFACT" --sortformer "$SORTFORMER" \
    --wav "$WAV" --enrollment "$ENROLLMENT" \
    --mode ts_asr --seconds 12 --loads $LOADS \
    --max-sessions 8 --max-rows 8 --port "$port" \
    --label "$name ${sha}" \
    --output "$OUTPUT_ROOT/${name}.json")
}

run_arm baseline 18771 "$KV_COMMIT"
run_arm treatment 18772 ""

"$PYTHON" "$REPO/scripts/compare_service_reports.py" \
  "$OUTPUT_ROOT/baseline.json" "$OUTPUT_ROOT/treatment.json" \
  --output "$OUTPUT_ROOT/comparison.txt"
echo "wrote $OUTPUT_ROOT/comparison.txt"
