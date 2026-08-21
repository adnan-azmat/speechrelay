#!/bin/bash
#SBATCH --job-name=dicon-smoke
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/container_smoke/slurm-%j.bootstrap.out

# ---------------------------------------------------------------------------
# SR-004 (service smoke-test half), SR-085 (production run command), SR-014
# (portable CPU pinning) and SR-086 (baked cache env): start the SERVICE from
# the published container image and transcribe a real clip.
#
# `slurm/build_container.sbatch` proves the image BUILDS. This job proves the
# ENTRYPOINT RUNS: it restores the published OCI archive, starts
# `dicon-serve-api` inside it against a real int8 artifact and a real
# Sortformer checkpoint, waits for /ready, and drives one MT-ASR WebSocket
# session with `scripts/client.py` from OUTSIDE the container (`scripts/` is
# not in the production target, so the client cannot come from the image —
# which makes it the better proof).
#
# TWO GATED ARMS, both of which must pass:
#   arm 1  — the image with no container hardening. Answers "is the IMAGE
#            sound?" independently of the run command.
#   arm prod — deploy/azure/cloud-init.yaml's run-command flags: --read-only, a
#            /tmp tmpfs, and production's full DICON_MAX_* admission set.
#            Answers "is the RUN COMMAND sound?". This was a non-gating
#            diagnostic in job 2509, where it found a real production-blocking
#            defect (SR-085); it gates now that the fix is in.
#            SR-086 changed what this arm passes: the two cache redirections
#            (NUMBA_CACHE_DIR, MPLCONFIGDIR) are now baked into the image, so
#            the arm deliberately does NOT pass them. Coming up clean under
#            --read-only without them is the proof the ENV is there.
#
# BOTH arms also carry SR-014: `dicon-serve-api` is now
# dicon_serve.service.entrypoint:main, which selects whole physical cores from
# the container's OWN cgroup cpuset and pins to them BEFORE torch is imported.
# Two gates per arm cover it — `threads_match_pinned_cores` (the worker's
# reported thread count equals the whole-core count this job derived host-side)
# and `entrypoint_pinned_before_torch` (the entrypoint's decision line is in the
# server log). Neither arm can pass by accident: with no pinning at all the
# decision line is simply absent.
#
# WHAT THIS IS NOT. The clip is 32.79 s. CLAUDE.md's measurement discipline
# requires >= 120 s for ANY capacity claim, and DECISIONS.md SR-008 forbids
# quoting a capacity or price figure at all until that work lands. So this job
# records NO RTF, NO lag, NO sessions-per-host number. The timings it does
# write are labelled `diagnostics` and are startup/plumbing figures only. Do
# not promote one into a performance claim.
# ---------------------------------------------------------------------------

set -euo pipefail
OUTPUT_ROOT=${DICON_SMOKE_ROOT:?set DICON_SMOKE_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
REPO=/home3/adnan/repos/SpeechRelay/dicon_serve
cd "$REPO"

# Nothing in slurm/ sources scripts/env.sh; every job inlines its exports so
# the record of what it ran is in the job file itself.
CLIENT_PYTHON=${DICON_SMOKE_PYTHON:-/home3/adnan/conda-envs/dicon-cpu/bin/python}

# THREADS is the worker width in WHOLE PHYSICAL CORES, derived from this step's
# own cgroup cpuset with the same module the container's entrypoint uses.
#
# NOT from SLURM_CPUS_PER_TASK: that counts allocated CPUs, i.e. hardware
# threads. On an SMT node 16 CPUs can be 8 physical cores, the container's
# entrypoint would compute 8, and passing DICON_THREADS=16 would then abort the
# worker on purpose ("requested 16 whole cores, allowance contains only 8").
# Deriving the same way both sides do keeps this job green on any node.
#
# This runs BEFORE the OMP_PROC_BIND export below on purpose: under
# OMP_PROC_BIND=close a python that imports torch loses its affinity mask, and
# although this particular call is torch-free, the ordering is the habit worth
# keeping (docs/DECISIONS.md, SR-014).
THREADS=$("$CLIENT_PYTHON" -c '
import os
from dicon_serve.service.cpuset import available_cores
print(len(available_cores(os.sched_getaffinity(0))))
') || { echo "FATAL: could not derive whole-core count"; exit 2; }
echo "step cpuset -> $THREADS whole physical cores (SLURM_CPUS_PER_TASK=${SLURM_CPUS_PER_TASK:-unset})"

export OMP_NUM_THREADS="$THREADS" MKL_NUM_THREADS="$THREADS"
export OMP_PROC_BIND=close OMP_PLACES=cores
export TOKENIZERS_PARALLELISM=false

# Defaults track the AUTHORITATIVE build. That is job 2733 (2026-08-21), which
# superseded 2457 when SR-014 repointed the console script and SR-086 added the
# cache ENV. Job 2457's archive is still on disk and can be run by overriding
# both variables, but its image predates both changes and its SR-014 gates
# would fail by design.
ARCHIVE=${DICON_SMOKE_ARCHIVE:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/image_build/sr014-20260821/dicon-serve-2733.oci.tar}
# The tag is baked into the archive's index.json; `podman load` restores it.
IMAGE_REF=${DICON_SMOKE_IMAGE:-localhost/dicon-serve:validation-2733}

# The INTEL artifact, deliberately. CLAUDE.md invariant 7: the int8 artifact is
# build-architecture-specific, and this cluster is Intel. The published Azure
# artifact is the AMD build and this cluster has no managed identity to fetch
# it with anyway. Its state file SHA-256 is asserted as a gate below, so the
# record says which bytes ran.
ARTIFACT_SRC=${DICON_SMOKE_ARTIFACT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu}
EXPECTED_STATE_SHA=${DICON_SMOKE_STATE_SHA:-60b2ea76330598212b5f534674e1a866b56f5470eba4e1bdfb269ab8d0bafdc6}
# The HF snapshot path is a symlink farm; the blob's filename IS its sha256.
SORTFORMER_SRC=${DICON_SMOKE_SORTFORMER:-/home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/blobs/8abd32832159c6ac1148c926b7276f35ba34582c444e559dce1f1253fea42ef8}
WAV=${DICON_SMOKE_WAV:-/home3/adnan/repos/TS-ASR-Whisper/sess_01_LOTR_JANE_mixed_input.wav}
WAV_SECONDS=${DICON_SMOKE_WAV_SECONDS:-32.79}
# CLIENT_PYTHON is set near the top of this file: the whole-core derivation
# needs it before any of these inputs are resolved.

for required in "$ARCHIVE" "$ARCHIVE.sha256" "$ARTIFACT_SRC/manifest.json" \
                "$SORTFORMER_SRC" "$WAV" "$CLIENT_PYTHON"; do
    [ -e "$required" ] || { echo "FATAL: missing input: $required"; exit 2; }
done

# Two jobs can land on one node, and --network=host means one port namespace
# for both. Derive the port from the job id so they cannot collide.
PORT=$(( 18000 + SLURM_JOB_ID % 20000 ))
PORT_ARM2=$(( PORT + 1 ))
BASE="http://127.0.0.1:${PORT}"

# ---------------------------------------------------------------------------
# Rootless-podman preflight, same reasoning as build_container.sbatch:17-46.
# Compute nodes have NO /etc/subuid entry for this user, so podman runs in
# rootless SINGLE MAPPING: only this UID is mapped, via unshare(2). That mode
# cannot start a container as the image's UID 1000 (`cannot setgid to unmapped
# gid 1000`), so the run below uses --user 0.
#
# Say this plainly wherever the result is quoted: this smoke test does NOT
# exercise the image's USER 1000, and therefore does not close the "never run
# as UID 1000" item under SR-004.
# ---------------------------------------------------------------------------
echo "=== preflight on $(hostname) ==="
RUN_AS=$(id -un)
PREFLIGHT_FATAL=0
command -v podman >/dev/null || { echo "FATAL: podman not on PATH on $(hostname)"; PREFLIGHT_FATAL=1; }

SUBID_MODE=mapped
if grep -q "^${RUN_AS}:" /etc/subuid 2>/dev/null && grep -q "^${RUN_AS}:" /etc/subgid 2>/dev/null; then
    echo "  subuid: $(grep "^${RUN_AS}:" /etc/subuid)"
    echo "  subgid: $(grep "^${RUN_AS}:" /etc/subgid)"
else
    SUBID_MODE=single
    echo "  no /etc/subuid or /etc/subgid range for $RUN_AS on $(hostname):"
    echo "  rootless SINGLE MAPPING. Needs overlay.ignore_chown_errors=true and"
    echo "  --user 0. The image's USER 1000 is NOT exercised by this job."
fi

# Test the CAPABILITY, not mere presence: getcap exits 0 while printing nothing
# for a file with no capabilities, so `|| echo none` can never fire.
IDMAP_PRIVILEGED=1
for tool in newuidmap newgidmap; do
    want=cap_setuid
    [ "$tool" = newgidmap ] && want=cap_setgid
    tool_path=$(command -v "$tool" 2>/dev/null || true)
    if [ -z "$tool_path" ]; then
        echo "  $tool: NOT ON PATH"
        IDMAP_PRIVILEGED=0
        continue
    fi
    tool_mode=$(stat -c '%A' "$tool_path")
    case "$tool_mode" in
        ???[sS]*) tool_setuid=yes ;;
        *)        tool_setuid=no  ;;
    esac
    # `|| true`: getcap may not be installed at all, and a bare failing command
    # substitution would kill the job under `set -e -o pipefail`.
    tool_caps=$( { getcap "$tool_path" 2>/dev/null || true; } | head -1 | cut -s -d' ' -f2- || true)
    [ -n "$tool_caps" ] || tool_caps='(none)'
    if [ "$tool_setuid" = yes ] || printf '%s' "$tool_caps" | grep -q "$want"; then
        tool_verdict="CAN map other IDs"
    else
        tool_verdict="CANNOT map other IDs (no setuid bit, no $want)"
        IDMAP_PRIVILEGED=0
    fi
    echo "  $tool: $tool_path mode=$tool_mode setuid=$tool_setuid caps=$tool_caps -> $tool_verdict"
done

if [ "$IDMAP_PRIVILEGED" -eq 1 ]; then
    echo "  id-mapping helpers: privileged on $(hostname)"
elif [ "$SUBID_MODE" = mapped ]; then
    echo "FATAL: $(hostname) has subordinate ID ranges but newuidmap/newgidmap"
    echo "       cannot apply them. Podman would fail mid-run rather than fall back."
    PREFLIGHT_FATAL=1
else
    echo "  id-mapping helpers: UNPRIVILEGED. Not fatal in single-mapping mode —"
    echo "  podman never calls them there."
fi

if ! unshare -U -r true 2>/dev/null; then
    echo "FATAL: unprivileged user namespaces are unavailable on $(hostname)."
    echo "       max_user_namespaces=$(cat /proc/sys/user/max_user_namespaces 2>/dev/null || echo '?')"
    PREFLIGHT_FATAL=1
fi

if [ "$PREFLIGHT_FATAL" -ne 0 ]; then
    echo "preflight failed; refusing to run. See messages above."
    exit 2
fi

# ---------------------------------------------------------------------------
# Node-local podman store AND node-local model staging.
#
# Two separate reasons, both measured on this cluster:
#   * graphroot: with an NFS-backed graphroot, `podman info` and `podman
#     unshare` hang indefinitely on the compute nodes.
#   * models: prequant.py:378 loads the 1.1 GB state with mmap=True, and
#     /home3 is nfs4 from the compute nodes. Page-faulting a mmap'd file over
#     NFS for every weight read is exactly the wrong shape. Stage both models
#     onto node-local disk first (~1.6 GB sequential) and mount from there.
# $TMPDIR is not trusted blindly — resolve it and check what it actually is.
# ---------------------------------------------------------------------------
STORE_PARENT=$(readlink -f "${TMPDIR:-/tmp}")
if [ ! -d "$STORE_PARENT" ] || [ ! -w "$STORE_PARENT" ]; then
    echo "FATAL: node-local parent '$STORE_PARENT' (from TMPDIR=${TMPDIR:-unset})"
    echo "       is not a writable directory. Refusing to run."
    exit 2
fi
STORE_FSTYPE=$(stat -f -c '%T' "$STORE_PARENT" 2>/dev/null || echo unknown)
case "$STORE_FSTYPE" in
    nfs*|autofs|cifs|smb*|fuse*|lustre|gpfs|beegfs|gfs*|glusterfs|ceph*|afs|9p)
        echo "FATAL: '$STORE_PARENT' is on a shared/network filesystem (type"
        echo "       '$STORE_FSTYPE'). podman hangs there and mmap'd weights"
        echo "       would page-fault over the network. Set TMPDIR to node-local"
        echo "       disk and resubmit."
        exit 2
        ;;
esac
case "$STORE_PARENT" in
    /home3|/home3/*|/home|/home/*)
        echo "FATAL: '$STORE_PARENT' is under a shared home tree. It reports as"
        echo "       local on the login node and is NFS on the compute nodes."
        echo "       Set TMPDIR to node-local disk and resubmit."
        exit 2
        ;;
esac
echo "node-local parent: $STORE_PARENT (fstype $STORE_FSTYPE, ok)"

STORE_BASE=$(mktemp -d "$STORE_PARENT/dicon-smoke-${SLURM_JOB_ID}.XXXXXX")
export XDG_RUNTIME_DIR="$STORE_BASE/run"
MODELS="$STORE_BASE/models"
mkdir -p "$STORE_BASE/store" "$XDG_RUNTIME_DIR" "$MODELS"

PODMAN_ARGS=(--root "$STORE_BASE/store" --runroot "$XDG_RUNTIME_DIR" --storage-driver overlay)
if [ "$SUBID_MODE" = single ]; then
    PODMAN_ARGS+=(--storage-opt overlay.ignore_chown_errors=true)
    RUN_USER=(--user 0)
else
    RUN_USER=()
fi
PODMAN=(podman "${PODMAN_ARGS[@]}")

CONTAINER_A1="dicon-smoke-${SLURM_JOB_ID}-a1"
CONTAINER_A2="dicon-smoke-${SLURM_JOB_ID}-a2"

# A leaked container keeps its rootfs busy and makes `rm -rf` fail, which would
# leave a multi-GB store behind on the node. Tear containers down FIRST.
cleanup() {
    for name in "$CONTAINER_A1" "$CONTAINER_A2"; do
        "${PODMAN[@]}" rm -f -t 10 "$name" >/dev/null 2>&1 || true
    done
    chmod -R u+w "$STORE_BASE" 2>/dev/null || true
    rm -rf "$STORE_BASE" 2>/dev/null || true
}
trap cleanup EXIT

echo "podman store: $STORE_BASE/store  ($(df -h "$STORE_BASE" | tail -1 | awk '{print $4}') free)"
echo "port: $PORT (arm 1), $PORT_ARM2 (arm prod)"

# ---------------------------------------------------------------------------
# 1. Verify the archive BEFORE loading it. `podman load` is not a hash check.
# ---------------------------------------------------------------------------
echo "=== archive integrity ==="
ARCHIVE_SHA_OK=0
ARCHIVE_DIR=$(dirname "$ARCHIVE")
if ( cd "$ARCHIVE_DIR" && sha256sum -c "$(basename "$ARCHIVE").sha256" ); then
    ARCHIVE_SHA_OK=1
else
    echo "FATAL: $ARCHIVE does not match its recorded SHA-256. Not loading it."
    exit 2
fi

# ---------------------------------------------------------------------------
# 2. Load the image. The ID and digest that come back after a load are recorded
#    as diagnostics, not gated: the archive's OCI manifest digest
#    (sha256:920a789b…) legitimately differs from the docker-format in-store
#    digest recorded by build job 2457 (sha256:10b923ba…) — see
#    docs/OPEN_ITEMS.md. Only the architecture is gated, because invariant 8
#    makes it load-bearing.
# ---------------------------------------------------------------------------
echo "=== podman load ==="
LOAD_START=$SECONDS
"${PODMAN[@]}" load -i "$ARCHIVE" 2>&1 | tee "$OUTPUT_ROOT/podman-load.txt"
LOAD_SECONDS=$(( SECONDS - LOAD_START ))
echo "load took ${LOAD_SECONDS}s"

IMAGE_LOADED=0
if "${PODMAN[@]}" image exists "$IMAGE_REF"; then
    IMAGE_LOADED=1
    "${PODMAN[@]}" image inspect "$IMAGE_REF" >"$OUTPUT_ROOT/image-inspect.json"
    IMAGE_ID=$("${PODMAN[@]}" image inspect --format '{{.Id}}' "$IMAGE_REF")
    IMAGE_DIGEST=$("${PODMAN[@]}" image inspect --format '{{.Digest}}' "$IMAGE_REF")
    IMAGE_ARCH=$("${PODMAN[@]}" image inspect --format '{{.Architecture}}' "$IMAGE_REF")
    IMAGE_OS=$("${PODMAN[@]}" image inspect --format '{{.Os}}' "$IMAGE_REF")
else
    echo "FATAL: '$IMAGE_REF' is not present after load. Tags in the archive:"
    "${PODMAN[@]}" images --format '{{.Repository}}:{{.Tag}}' || true
    exit 2
fi
echo "image id=$IMAGE_ID digest=$IMAGE_DIGEST arch=$IMAGE_ARCH os=$IMAGE_OS"

# ---------------------------------------------------------------------------
# 3. Stage the models node-local (see the mmap note above). The artifact
#    loader (prequant.py:334-346) demands an EXACT set match between the
#    manifest's `files` and everything under the artifact root, so this copy
#    must be clean — no stray files, no editor droppings.
# ---------------------------------------------------------------------------
echo "=== stage models node-local ==="
STAGE_START=$SECONDS
cp -r "$ARTIFACT_SRC" "$MODELS/se_dicon_int8"
cp -L "$SORTFORMER_SRC" "$MODELS/sortformer.nemo"
chmod -R a+rX "$MODELS"
echo "staged in $(( SECONDS - STAGE_START ))s:"
find "$MODELS" -type f -printf '  %10s  %p\n' | sort -k2

# ---------------------------------------------------------------------------
# Helpers, written once rather than re-heredoc'd inside the poll loop.
# ---------------------------------------------------------------------------
cat >"$STORE_BASE/probe_ready.py" <<'PY'
"""Exit 0 only on HTTP 200 with a JSON body of exactly {"ready": true}."""
import json, sys, urllib.request

try:
    with urllib.request.urlopen(sys.argv[1], timeout=3) as response:
        if response.status == 200 and json.load(response).get("ready") is True:
            sys.exit(0)
except Exception:
    pass
sys.exit(1)
PY

cat >"$STORE_BASE/fetch_json.py" <<'PY'
"""Fetch a JSON endpoint to a file; exit non-zero on anything but a 200."""
import shutil, sys, urllib.request

with urllib.request.urlopen(sys.argv[1], timeout=10) as response:
    if response.status != 200:
        raise SystemExit(f"{sys.argv[1]} returned {response.status}")
    with open(sys.argv[2], "wb") as out:
        shutil.copyfileobj(response, out)
PY

# $1 = container name, $2 = base url, $3 = budget seconds, $4 = label.
# Sets READY_RESULT (0/1) and READY_ELAPSED. Aborts the wait the moment the
# container stops running rather than burning the whole budget on a corpse
# (same shape as scripts/benchmark_service.py:245-256).
wait_for_ready() {
    local name=$1 base=$2 budget=$3 label=$4
    local started=$SECONDS status
    READY_RESULT=0
    READY_ABORT_REASON=""
    while [ $(( SECONDS - started )) -lt "$budget" ]; do
        status=$("${PODMAN[@]}" inspect -f '{{.State.Status}}' "$name" 2>/dev/null || echo missing)
        if [ "$status" != "running" ]; then
            READY_ABORT_REASON="container is '$status'"
            echo "$label: $READY_ABORT_REASON after $(( SECONDS - started ))s — aborting the ready wait"
            break
        fi
        if "$CLIENT_PYTHON" "$STORE_BASE/probe_ready.py" "$base/ready"; then
            READY_RESULT=1
            break
        fi
        sleep 2
    done
    READY_ELAPSED=$(( SECONDS - started ))
    [ "$READY_RESULT" -eq 1 ] || [ -n "$READY_ABORT_REASON" ] || \
        READY_ABORT_REASON="timed out after ${budget}s"
    echo "$label: ready=$READY_RESULT elapsed=${READY_ELAPSED}s ${READY_ABORT_REASON}"
}

# The env both arms share. `--network=host` is what production uses, and
# DICON_HOST is pinned to 127.0.0.1 here so the listener is confined to this
# compute node's own loopback — _authorize() is a complete no-op with
# DICON_AUTH_HEADER unset. Since SR-020 that is also server.py's default, and a
# non-loopback DICON_HOST without a credential refuses to start outright, so
# this line is now explicit rather than corrective.
COMMON_ENV=(
    -e DICON_PREQUANT_ARTIFACT=/models/se_dicon_int8
    -e DICON_SORTFORMER_NEMO=/models/sortformer.nemo
    -e DICON_HOST=127.0.0.1
    -e DICON_THREADS="$THREADS"
    -e OMP_NUM_THREADS="$THREADS"
    -e MKL_NUM_THREADS="$THREADS"
    # Long enough that a first-ever run is never killed by a timer while the
    # 32.79 s clip drains. Not a latency claim of any kind.
    -e DICON_IDLE_TIMEOUT_SECONDS=120
    -e DICON_WS_PING_SECONDS=120
)

# NOT passed, deliberately: --cpuset-cpus, --memory, --cpus. This kernel is
# RHEL 8 with cgroup v1, where rootless podman cannot enforce any of them; they
# would be silently ignored and would make the record look like a pinned run
# that it is not. The Slurm step's own cpuset already confines the process tree
# to the allocated cores.
#
# --no-healthcheck: the image declares a HEALTHCHECK, and rootless podman on a
# compute node has no systemd session to register it with, so it emits a noisy
# non-fatal "unable to get systemd connection to add healthchecks".

# ---------------------------------------------------------------------------
# run_arm <label> <container> <port> [extra podman flags...]
#
# One complete arm: start the container, wait for /ready, fetch /v1/metadata,
# drive one MT-ASR WebSocket session with scripts/client.py from the HOST, stop
# the container and capture its log. Writes metadata-<label>.json,
# client-<label>.jsonl, client-<label>.err and server-<label>.log — EXCEPT for
# label `arm1`, which keeps the unsuffixed filenames (metadata.json,
# client.jsonl, server.log) that job 2509 wrote, so that record stays
# referenceable by the docs that cite it.
#
# Exports, read back out of the environment by the result.json builder:
#   ARM_<LABEL>_{READY,READY_SECONDS,READY_NOTE,METADATA_OK,
#                CLIENT_RC,CLIENT_SECONDS,STOP_RC,EXIT}
#
# Never fatal on its own: a failed arm must still produce a result.json naming
# the gate that failed, not an unexplained non-zero exit.
# ---------------------------------------------------------------------------
run_arm() {
    local label=$1 name=$2 port=$3
    shift 3
    local extra=("$@")
    local upper=${label^^}
    local suffix="-$label"
    [ "$label" = arm1 ] && suffix=""
    local base="http://127.0.0.1:${port}"

    local ready=0 ready_seconds=0 ready_note="" metadata_ok=0
    local client_rc=1 client_seconds=0 stop_rc=1 exit_code=-1
    local client_start

    echo "=== $label: start the service from the image ==="
    if ! "${PODMAN[@]}" run -d --name "$name" "${RUN_USER[@]}" \
            --network=host --no-healthcheck \
            -v "$MODELS":/models:ro \
            "${COMMON_ENV[@]}" \
            -e DICON_PORT="$port" \
            -e HF_HOME=/tmp/hf \
            ${extra[@]+"${extra[@]}"} \
            "$IMAGE_REF"; then
        echo "$label: podman run failed to start the container"
    fi

    wait_for_ready "$name" "$base" 240 "$label"
    ready=$READY_RESULT
    ready_seconds=$READY_ELAPSED
    ready_note=$READY_ABORT_REASON

    if [ "$ready" -eq 1 ]; then
        echo "=== $label: /v1/metadata ==="
        if "$CLIENT_PYTHON" "$STORE_BASE/fetch_json.py" "$base/v1/metadata" \
                "$OUTPUT_ROOT/metadata${suffix}.json"; then
            metadata_ok=1
        else
            echo "WARNING: $label /v1/metadata did not return 200"
        fi

        # The client runs on the HOST: scripts/ is excluded from the production
        # target, so it cannot come from the image. A real WebSocket crossing
        # the container boundary is the stronger proof anyway.
        echo "=== $label: one MT-ASR WebSocket session ==="
        client_start=$SECONDS
        set +e
        "$CLIENT_PYTHON" "$REPO/scripts/client.py" "$WAV" \
            --url "$base" --mode mt_asr \
            >"$OUTPUT_ROOT/client${suffix}.jsonl" 2>"$OUTPUT_ROOT/client${suffix}.err"
        client_rc=$?
        set -e
        client_seconds=$(( SECONDS - client_start ))
        echo "$label: client rc=$client_rc (wall ${client_seconds}s — DIAGNOSTIC ONLY, see the header)"
        tail -5 "$OUTPUT_ROOT/client${suffix}.err" || true
    fi

    echo "=== $label: shutdown ==="
    "${PODMAN[@]}" logs "$name" >"$OUTPUT_ROOT/server${suffix}.log" 2>&1 || true
    set +e
    "${PODMAN[@]}" stop -t 60 "$name" >/dev/null
    stop_rc=$?
    set -e
    exit_code=$("${PODMAN[@]}" inspect -f '{{.State.ExitCode}}' "$name" 2>/dev/null || echo -1)
    # Re-read after the stop: the graceful-shutdown lines only exist now.
    "${PODMAN[@]}" logs "$name" >"$OUTPUT_ROOT/server${suffix}.log" 2>&1 || true
    "${PODMAN[@]}" rm -f "$name" >/dev/null 2>&1 || true
    echo "$label: stop rc=$stop_rc container exit code=$exit_code"
    tail -20 "$OUTPUT_ROOT/server${suffix}.log" || true

    export "ARM_${upper}_READY=$ready"
    export "ARM_${upper}_READY_SECONDS=$ready_seconds"
    export "ARM_${upper}_READY_NOTE=$ready_note"
    export "ARM_${upper}_METADATA_OK=$metadata_ok"
    export "ARM_${upper}_CLIENT_RC=$client_rc"
    export "ARM_${upper}_CLIENT_SECONDS=$client_seconds"
    export "ARM_${upper}_STOP_RC=$stop_rc"
    export "ARM_${upper}_EXIT=$exit_code"
}

# ---------------------------------------------------------------------------
# 4. ARM 1 — the baseline arm: the image with no container hardening.
#    Isolates "is the IMAGE sound?" from "is the RUN COMMAND sound?", which is
#    exactly the distinction that made job 2509 diagnosable.
# ---------------------------------------------------------------------------
run_arm arm1 "$CONTAINER_A1" "$PORT"

# ---------------------------------------------------------------------------
# 5. ARM prod — the PRODUCTION run command, GATED (SR-085).
#
# This was a non-gating diagnostic in job 2509 and it found a real defect:
# under `--read-only` numba could not write its in-tree cache beside
# `librosa/core/notation.py`, so NeMo's mel preprocessor failed to instantiate
# and uvicorn exited before /ready. Now that a fix exists, the arm gates.
#
# What the flags below are, and why:
#   --read-only + --tmpfs /tmp   deploy/azure/cloud-init.yaml:106-107. Kept: it
#       is defence-in-depth and, with the two cache env vars, it costs nothing.
#   mode=1777                    insurance for the production USER 1000 path,
#       which no host has ever run. Harmless under this job's --user 0.
#   size=768m                    the extracted sortformer.nemo tree is
#       471,356,465 B = 449.5 MiB and NeMo's restore_from untars all of it into
#       TMPDIR. The archive itself streams from the :ro mount and is not copied
#       in. `size=` is a cap, not a reservation.
#   DICON_MAX_*                  COMMON_ENV carries none of production's
#       admission limits, so without these the arm would prove "production
#       hardening flags", not production flags.
#
# DELIBERATELY ABSENT, and that absence is the proof (SR-086):
#   NUMBA_CACHE_DIR and MPLCONFIGDIR used to be passed here with `-e`. The
#   IMAGE now supplies both (docker/Dockerfile's ENV block), so this arm no
#   longer passes them — and the arm still has to come up clean under
#   --read-only. That is exactly what tests the baked-in values; passing them
#   again would mask a missing ENV. Removing them from PROD_FLAGS and from the
#   prod_arm_flags record in result.json is the whole of SR-086's verification.
#   Why they are needed at all: numba/core/caching.py:376-382 tries locators in
#   order; UserProvidedCacheLocator is FIRST and its only gate is a non-empty
#   NUMBA_CACHE_DIR. The locators it would otherwise pick both write-probe their
#   directory, and site-packages and $HOME are read-only here, so with none
#   available numba RAISES instead of skipping the cache. A build-time
#   __pycache__ pre-warm does NOT help — the locator is chosen in
#   CacheImpl.__init__ before any read/write distinction exists. MPLCONFIGDIR is
#   cosmetic; matplotlib already falls back to a tempdir. The `no_error_events`
#   gate watches the server log for both signatures (WRITABILITY_MARKERS), so a
#   regression here fails the arm rather than passing quietly.
#
# Deliberately NOT matched to production, and recorded in does_not_prove:
#   * --cpuset-cpus / --memory 6g are not passed — RHEL 8 cgroup v1 rootless
#     cannot enforce them and would silently ignore them.
#   * DICON_HOST stays 127.0.0.1 (COMMON_ENV): a compute node must not carry an
#     unauthenticated listener on a routable address. Since SR-020 that is also
#     the default when production leaves it unset.
# ---------------------------------------------------------------------------
PROD_FLAGS=(
    --read-only
    --tmpfs /tmp:rw,noexec,nosuid,mode=1777,size=768m
    -e DICON_MAX_SESSIONS=4
    -e DICON_MAX_SORTFORMER_SESSIONS=4
    -e DICON_MAX_ASR_ROWS=16
    -e DICON_MAX_ASR_BATCH_ROWS=2
    -e DICON_MAX_ENROLLED_ASR_ROWS=1
    -e DICON_MAX_PENDING_SESSIONS=8
    -e DICON_MAX_SESSIONS_WITH_ENROLLMENT=1
    -e DICON_DRAIN_TIMEOUT_SECONDS=45
)
run_arm prod "$CONTAINER_A2" "$PORT_ARM2" "${PROD_FLAGS[@]}"

# ---------------------------------------------------------------------------
# 6. result.json. `complete` is DERIVED from the gates, never asserted — the
#    build job wrote it unconditionally once and a real drift would have
#    exited 0 (docs/OPEN_ITEMS.md). The job then re-reads the file and exits on
#    the same verdict, so exit status and recorded verdict cannot disagree.
#
#    Three gates are run-level (archive, load, architecture) and are not
#    duplicated per arm. The nine per-arm gates appear once bare for arm 1 and
#    once `prod_`-prefixed for the production arm, so failed_gates stays
#    readable at a glance. `complete` stays `all(gates.values())`: new gates are
#    added as keys, never as a second verdict.
# ---------------------------------------------------------------------------
export SMOKE_OUTPUT_ROOT="$OUTPUT_ROOT" SMOKE_IMAGE_REF="$IMAGE_REF" \
       SMOKE_IMAGE_ID="$IMAGE_ID" SMOKE_IMAGE_DIGEST="$IMAGE_DIGEST" \
       SMOKE_IMAGE_ARCH="$IMAGE_ARCH" SMOKE_IMAGE_OS="$IMAGE_OS" \
       SMOKE_ARCHIVE="$ARCHIVE" SMOKE_ARTIFACT_SRC="$ARTIFACT_SRC" \
       SMOKE_SORTFORMER_SRC="$SORTFORMER_SRC" SMOKE_WAV="$WAV" \
       SMOKE_STATE_SHA="$EXPECTED_STATE_SHA" SMOKE_SUBID_MODE="$SUBID_MODE"

"$CLIENT_PYTHON" - <<PY
import json, os, pathlib

root = pathlib.Path(os.environ["SMOKE_OUTPUT_ROOT"])
expected_seconds = float("$WAV_SECONDS")
# Whole physical cores in this step's cgroup cpuset, computed host-side at the
# top of this job. The container's entrypoint has to arrive at the same number
# from inside, where lscpu would not (job 2725).
expected_threads = int("$THREADS")

archive_sha_ok = int("$ARCHIVE_SHA_OK") == 1
image_loaded = int("$IMAGE_LOADED") == 1

# Signatures of the two SR-085 defects. Folded into the prod arm's
# no_error_events rather than given gate keys of their own: a numba locator
# failure or an ENOSPC on the /tmp tmpfs IS an error, whether or not it managed
# to reach the client as an event.
WRITABILITY_MARKERS = (
    "cannot cache function",
    "No space left on device",
    "Errno 28",
)


def evaluate(label, suffix, check_writability=False):
    """Read one arm's artefacts back and return (gates, diagnostics)."""

    def env(key):
        return os.environ.get("ARM_%s_%s" % (label.upper(), key), "")

    ready = env("READY") == "1"
    metadata_ok = env("METADATA_OK") == "1"
    ready_seconds = int(env("READY_SECONDS") or 0)
    client_rc = int(env("CLIENT_RC") or -1)
    client_seconds = int(env("CLIENT_SECONDS") or 0)
    stop_rc = int(env("STOP_RC") or -1)
    container_exit = int(env("EXIT") or -1)

    metadata = {}
    if metadata_ok:
        try:
            metadata = json.loads((root / ("metadata%s.json" % suffix)).read_text())
        except (OSError, ValueError):
            metadata = {}
            metadata_ok = False

    # client.py prints one JSON object per server event and then a plain-text
    # per-speaker summary, so parse only the JSON lines and keep the rest for
    # the [gap] check.
    events, summary = [], []
    client_path = root / ("client%s.jsonl" % suffix)
    if client_path.exists():
        for line in client_path.read_text().splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    events.append(json.loads(line))
                    continue
                except ValueError:
                    pass
            if line:
                summary.append(line)

    counts = {}
    for event in events:
        counts[event.get("type", "?")] = counts.get(event.get("type", "?"), 0) + 1

    finals = [e for e in events if e.get("type") == "transcript.final"]
    completed = [e for e in events if e.get("type") == "session.completed"]
    errors = [e for e in events if e.get("type") == "error"]
    gaps = [line for line in summary if "[gap]" in line]

    audio_seconds = completed[0].get("audio_seconds") if completed else None
    completed_ok = (
        len(completed) == 1
        and completed[0].get("reason") == "end_of_stream"
        and isinstance(audio_seconds, (int, float))
        and abs(float(audio_seconds) - expected_seconds) <= 0.5
    )

    log_path = root / ("server%s.log" % suffix)
    try:
        log = log_path.read_text(errors="replace")
    except OSError:
        log = ""
    found_markers = [m for m in WRITABILITY_MARKERS if m in log]

    gates = {
        "service_became_ready": ready,
        "metadata_protocol_1_0": (
            metadata_ok
            and metadata.get("protocol_version") == "1.0"
            and metadata.get("service_version") == "1.1.0"
        ),
        # The artifact path is deliberately stripped from /v1/metadata
        # (real_engine.py:737-744), but the manifest's per-file hashes survive,
        # so the served bytes are identifiable without leaking the build host.
        "metadata_names_expected_artifact": (
            metadata_ok and os.environ["SMOKE_STATE_SHA"] in json.dumps(metadata)
        ),
        "transcript_non_empty": any(e.get("text", "").strip() for e in finals),
        "session_completed_end_of_stream": completed_ok,
        "no_error_events": (
            not errors
            and not gaps
            and client_rc == 0
            and not (check_writability and found_markers)
        ),
        # SR-014. The worker must report the same width the host derived from
        # the step's cpuset. metadata.model.config.threads is the value actually
        # handed to torch.set_num_threads, so this catches both a pin that never
        # happened and a pin that silently landed narrow -- the failure mode that
        # matters, since a 1-core worker measured 28.36 s lag p99 with dropped
        # connections.
        "threads_match_pinned_cores": (
            metadata_ok
            and metadata.get("model", {}).get("config", {}).get("threads")
            == expected_threads
        ),
        # The entrypoint's single decision line. Its presence proves the pin ran
        # BEFORE torch was imported: `dicon-serve-api` is
        # dicon_serve.service.entrypoint:main, and nothing else writes this
        # event. Deliberately NOT a check on the union of /proc/*/task
        # affinities -- an idle process reads one thread and that check would
        # false-fail.
        "entrypoint_pinned_before_torch": '"event":"cpu_pin_applied"' in log,
        "clean_shutdown": stop_rc == 0 and container_exit == 0,
    }

    diagnostics = {
        "load_and_ready_seconds": ready_seconds,
        "ready_note": env("READY_NOTE"),
        "client_wall_seconds": client_seconds,
        "client_rc": client_rc,
        "stop_rc": stop_rc,
        "container_exit_code": container_exit,
        "event_counts": counts,
        "n_transcript_finals": len(finals),
        "audio_seconds_reported": audio_seconds,
        "gap_markers": gaps,
        "transcripts": summary,
        "writability_markers_in_log": found_markers,
        "cpu_pin_lines": [
            line for line in log.splitlines() if '"event":"cpu_pin_' in line
        ],
        "expected_threads_from_step_cpuset": expected_threads,
        "server_log": str(log_path),
        "metadata_model": metadata.get("model", {}),
        "metadata_limits": metadata.get("limits", {}),
    }
    return gates, diagnostics


arm1_gates, arm1_diag = evaluate("arm1", "")
prod_gates, prod_diag = evaluate("prod", "-prod", check_writability=True)

gates = {
    "archive_sha256_verified": archive_sha_ok,
    "image_loaded": image_loaded,
    "image_architecture_amd64": os.environ["SMOKE_IMAGE_ARCH"] == "amd64",
}
gates.update(arm1_gates)
gates.update(dict(("prod_" + name, ok) for name, ok in prod_gates.items()))
complete = all(gates.values())

# Keep arm 1's diagnostic keys where job 2509 put them; the production arm gets
# its own sub-object.
arm1_diag["arm1_ready_note"] = arm1_diag.pop("ready_note")

result = {
    "complete": complete,
    "gates": gates,
    "failed_gates": sorted(name for name, ok in gates.items() if not ok),
    "ticket": (
        "SR-004 (service smoke-test half) + SR-085 (production run command) "
        "+ SR-014 (portable CPU pinning) + SR-086 (baked cache env)"
    ),
    "proves": (
        "the published image's entrypoint starts the service, loads both "
        "models, serves /ready and /v1/metadata, and returns a transcript over "
        "a real WebSocket — both bare (arm 1) and under the production run "
        "command's --read-only /tmp-tmpfs hardening with production's "
        "DICON_MAX_* admission limits (arm prod, SR-085). SR-086: neither arm "
        "passes NUMBA_CACHE_DIR or MPLCONFIGDIR any more, so a clean "
        "--read-only prod arm proves the image's own ENV supplies them. "
        "SR-014: the entrypoint selected and pinned whole physical cores from "
        "INSIDE the container before importing torch, and arrived at the same "
        "width the host derived from the step's cpuset. The mask source here "
        "is the Slurm step's cgroup cpuset rather than docker --cpuset-cpus, "
        "but it is the identical code path — sched_getaffinity plus sysfs "
        "topology — reading a differently-imposed mask"
    ),
    "does_not_prove": [
        "nothing about capacity, throughput, RTF or lag: the clip is "
        f"{expected_seconds} s and CLAUDE.md requires >= 120 s for any capacity "
        "claim (SR-008)",
        "nothing about transcript ACCURACY: no reference, no cpWER (SR-070)",
        "nothing about the image's USER 1000: this cluster has no subuid range "
        "so BOTH arms ran as --user 0",
        "nothing about `docker --cpuset-cpus` on cgroup v2: neither arm passes "
        "--cpuset-cpus or --memory, because RHEL 8 cgroup v1 rootless podman "
        "cannot enforce them and would silently ignore them. The entrypoint's "
        "narrowing IS exercised, but by the Slurm step's cgroup cpuset. "
        "--cpuset-cpus under docker on sr-mt-01, and --memory 6g, stay "
        "unexercised",
        "nothing about the SMT branch of the core selector: every defq node is "
        "SMT-off and the AMD Fasv6/Fasv7 SKUs ship SMT-disabled, so the "
        "sibling-collapsing path is covered by tests/test_cpuset.py alone",
        "nothing about the LATENCY cost of pinning: a 32.79 s clip cannot "
        "confirm the latency profile is intact (CLAUDE.md invariant 4 — "
        "isolated and short measurements lie). That belongs to SR-008's "
        ">= 120 s arms, run with this entrypoint in place",
        "nothing about a non-loopback listener: both arms set "
        "DICON_HOST=127.0.0.1, which is also server.py's default since "
        "SR-020, so no arm exercises an externally reachable bind or the "
        "credential such a bind now requires",
        "nothing about deploy/azure/cloud-init.yaml as a whole: the prod arm "
        "reproduces its docker run FLAGS only. The surrounding script is still "
        "unexecuted on any host",
        "nothing about CI, registry push or a digest-pinned deploy",
    ],
    "slurm_job_id": os.environ["SLURM_JOB_ID"],
    "node": os.uname().nodename,
    "subid_mode": os.environ["SMOKE_SUBID_MODE"],
    "ran_as_user": "0 (rootless single mapping; image USER 1000 NOT exercised)",
    "image_ref": os.environ["SMOKE_IMAGE_REF"],
    "oci_archive": os.environ["SMOKE_ARCHIVE"],
    "artifact_source": os.environ["SMOKE_ARTIFACT_SRC"],
    "artifact_state_sha256": os.environ["SMOKE_STATE_SHA"],
    "sortformer_source": os.environ["SMOKE_SORTFORMER_SRC"],
    "wav": os.environ["SMOKE_WAV"],
    "wav_seconds": expected_seconds,
    "prod_arm_flags": [
        "--read-only",
        "--tmpfs /tmp:rw,noexec,nosuid,mode=1777,size=768m",
        "-e DICON_MAX_SESSIONS=4",
        "-e DICON_MAX_SORTFORMER_SESSIONS=4",
        "-e DICON_MAX_ASR_ROWS=16",
        "-e DICON_MAX_ASR_BATCH_ROWS=2",
        "-e DICON_MAX_ENROLLED_ASR_ROWS=1",
        "-e DICON_MAX_PENDING_SESSIONS=8",
        "-e DICON_MAX_SESSIONS_WITH_ENROLLMENT=1",
        "-e DICON_DRAIN_TIMEOUT_SECONDS=45",
    ],
    "prod_arm_flags_deliberately_not_passed": [
        "-e NUMBA_CACHE_DIR=/tmp/numba-cache",
        "-e MPLCONFIGDIR=/tmp/matplotlib",
        "(SR-086: the image's ENV supplies both. Passing them here would mask "
        "a missing ENV, so their ABSENCE under --read-only is the proof.)",
    ],
    "diagnostics": {
        "note": (
            "Startup and plumbing timings from a single 32.79 s session per arm "
            "on an unpinned 16-core Slurm step. NOT a capacity, RTF or latency "
            "measurement and must never be quoted as one."
        ),
        "image_id": os.environ["SMOKE_IMAGE_ID"],
        "image_digest_as_loaded": os.environ["SMOKE_IMAGE_DIGEST"],
        "image_architecture": os.environ["SMOKE_IMAGE_ARCH"],
        "image_os": os.environ["SMOKE_IMAGE_OS"],
        "podman_load_seconds": int("$LOAD_SECONDS"),
        "prod": prod_diag,
        **arm1_diag,
    },
}
(root / "result.json").write_text(json.dumps(result, indent=2) + "\n")
print("wrote", root / "result.json")
PY

echo "=== done ==="
cat "$OUTPUT_ROOT/result.json"

FAILED_GATES=$("$CLIENT_PYTHON" -c '
import json, sys
print(" ".join(json.load(open(sys.argv[1]))["failed_gates"]))
' "$OUTPUT_ROOT/result.json")
if [ -n "$FAILED_GATES" ]; then
    echo "FAILED GATES: $FAILED_GATES"
    echo "The service smoke test did NOT pass."
    echo "  bare gate names   -> arm 1, the image itself: SR-004 stays open on this point."
    echo "  prod_* gate names -> the production run command: SR-085 stays open."
    exit 1
fi
echo "all gates passed; the entrypoint runs and returns a transcript, bare and"
echo "under the production run command's --read-only hardening"
