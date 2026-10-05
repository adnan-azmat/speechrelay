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
# FOUR GATED ARMS, all of which must pass (except uid1000, which is conditional
# on its id-mapping probe):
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
#   arm uid1000 — the production run command AGAIN, but as the image's real
#            USER 1000. Answers "does this image run as a NON-ROOT user at
#            all?" — which --user 0 can never answer, because container root
#            holds CAP_DAC_OVERRIDE and walks straight through every
#            permission check this arm exists to impose. It is CONDITIONAL on
#            a cheap probe after `podman load`: on a node that cannot map the
#            ids the arm is recorded as a skip with NO gate keys and SR-004's
#            uid-1000 item stays open. See the preflight note below for why
#            single mapping does not make uid 1000 unreachable, and
#            result.json's does_not_prove for the half of production this arm
#            still cannot reach.
#            It also mounts a credential directory and sets
#            DICON_AUTH_HEADER_FILE, which is what production does (SR-092) —
#            but those three gates ARM THEMSELVES only against an image that
#            supports it. Measured, job 2874: the authoritative image (build
#            2733, Created 2026-08-20T18:42:37Z) PREDATES both SR-020
#            (2026-08-21T13:40Z) and SR-092 (2026-08-22T03:35Z). Its
#            /v1/metadata carries no `auth_configured` key and its server
#            ignores DICON_AUTH_HEADER_FILE entirely, so an unauthenticated
#            /v1/metadata returns 200. SR-092's file delivery therefore cannot
#            be tested until the image is rebuilt, and this job says so in
#            result.json rather than failing a gate over code that is not in
#            the artefact under test.
#   arm keystore — the production run command with a mounted static credential
#            and DICON_KEYSTORE=table. Its deliberately unresolvable endpoint
#            proves the image constructs the SDK-carrying table backend, that
#            an unreachable lookup fails closed as 401, and that static fleet
#            credentials still work during that outage. It cannot prove a real
#            Azure Table read, a managed-identity token, or playground-token
#            authentication against a deployed table.
#
# ALL FOUR arms also carry SR-014: `dicon-serve-api` is now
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
PORT_ARM3=$(( PORT + 2 ))
PORT_ARM4=$(( PORT + 3 ))
BASE="http://127.0.0.1:${PORT}"

# ---------------------------------------------------------------------------
# Rootless-podman preflight, same reasoning as build_container.sbatch:17-46.
# Compute nodes have NO /etc/subuid entry for this user, so podman runs in
# rootless SINGLE MAPPING: only this UID is mapped, via unshare(2). A plain
# `--user 1000` therefore fails (`cannot setgid to unmapped gid 1000`), which
# is why arms 1 and prod use --user 0.
#
# What that does NOT mean — and what this file, docker/README.md,
# OPEN_ITEMS.md, HANDOFF.md, DECISIONS.md, DEPLOYMENT.md and cloud-init.yaml
# all asserted until 2026-08-22 — is that uid 1000 is unreachable here. Single
# mapping supplies exactly ONE id; it does not dictate WHICH container id that
# one gets spent on. An explicit `--uidmap 1000:0:1 --gidmap 2000:0:1 --user
# 1000:2000` spends it on container 1000/2000 instead of on container root.
# Measured 2026-08-22 against this image: `uid=1000(serve) gid=2000(2000)`. The
# capability sets are read back out of PID 1 by the arm itself and gated
# (uid1000_no_capabilities); a mode-0000 file was separately confirmed refused
# with "Permission denied" during the 2026-08-22 investigation on the login
# node — neither of which --user 0 can ever demonstrate.
# It requires crun: runc refuses any mapping that leaves container
# uid 0 unmapped ("user namespaces enabled, but no mapping found for uid 0").
#
# The uid1000 arm below does exactly that, behind a probe, so a node without
# crun records a skip instead of turning a working image red.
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
    echo "  rootless SINGLE MAPPING. Needs overlay.ignore_chown_errors=true, and"
    echo "  a plain --user 1000 fails, so arms 1 and prod use --user 0. That does"
    echo "  NOT put uid 1000 out of reach: the uid1000 arm spends the single"
    echo "  mapped id on container 1000/2000 with an explicit --uidmap/--gidmap"
    echo "  under crun. The probe after 'podman load' settles whether it works."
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
# The uid1000 arm's credential fixture. Node-local, mode 0750, generated per
# job, never echoed, never written to $OUTPUT_ROOT (which is on /home3 and
# persists) and never near the repo. The cleanup trap removes it with the store.
CRED_DIR="$STORE_BASE/etc-dicon"
KS_CRED_DIR="$STORE_BASE/etc-dicon-keystore"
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
CONTAINER_A3="dicon-smoke-${SLURM_JOB_ID}-a3"
CONTAINER_A4="dicon-smoke-${SLURM_JOB_ID}-a4"

# A leaked container keeps its rootfs busy and makes `rm -rf` fail, which would
# leave a multi-GB store behind on the node. Tear containers down FIRST.
cleanup() {
    for name in "$CONTAINER_A1" "$CONTAINER_A2" "$CONTAINER_A3" "$CONTAINER_A4"; do
        "${PODMAN[@]}" rm -f -t 10 "$name" >/dev/null 2>&1 || true
    done
    chmod -R u+w "$STORE_BASE" 2>/dev/null || true
    rm -rf "$STORE_BASE" 2>/dev/null || true
}
trap cleanup EXIT

echo "podman store: $STORE_BASE/store  ($(df -h "$STORE_BASE" | tail -1 | awk '{print $4}') free)"
echo "port: $PORT (arm 1), $PORT_ARM2 (arm prod), $PORT_ARM3 (arm uid1000), $PORT_ARM4 (arm keystore)"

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
# 2b. Can this node run the image as uid 1000? PROBE, do not assume.
#
# This runs `id` in the image and nothing else: no model, no service, seconds.
# It exists so that a node lacking crun produces a recorded SKIP rather than a
# red job — the cluster's id-mapping capability is not what SR-004 is asking
# about; the IMAGE is. Two things it settles that were argued rather than
# measured: whether podman's single-mapping fallback honours a custom --uidmap
# at all (the login node, where the mapping was first measured, is in `mapped`
# mode), and whether crun is even installed on this compute node.
#
# If it succeeds every uid1000 gate below is HARD. If it fails the arm does not
# run, emits no gate keys, and SR-004's uid-1000 item stays open.
# ---------------------------------------------------------------------------
echo "=== uid 1000 capability probe ==="
UID1000_SUPPORTED=0
UID1000_PROBE_OUT=""
if command -v crun >/dev/null; then
    set +e
    UID1000_PROBE_OUT=$("${PODMAN[@]}" run --rm --runtime crun --network=host \
        --uidmap 1000:0:1 --gidmap 2000:0:1 --user 1000:2000 \
        --entrypoint '["/usr/bin/id"]' "$IMAGE_REF" 2>&1)
    set -e
    case "$UID1000_PROBE_OUT" in *"uid=1000(serve)"*) UID1000_SUPPORTED=1 ;; esac
else
    UID1000_PROBE_OUT="crun not on PATH on $(hostname)"
fi
echo "uid1000 probe: supported=$UID1000_SUPPORTED  [$UID1000_PROBE_OUT]"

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
"""Fetch a JSON endpoint to a file; exit non-zero on anything but a 200.

DICON_AUTHORIZATION is sent when set. It is unset for arms 1 and prod, which
configure no credential, so their behaviour is byte-for-byte what it was; the
uid1000 and keystore arms set it because /v1/metadata is an authenticated route.
"""
import os, shutil, sys, urllib.request

request = urllib.request.Request(sys.argv[1])
token = os.environ.get("DICON_AUTHORIZATION")
if token:
    request.add_header("Authorization", token)

with urllib.request.urlopen(request, timeout=10) as response:
    if response.status != 200:
        raise SystemExit(f"{sys.argv[1]} returned {response.status}")
    with open(sys.argv[2], "wb") as out:
        shutil.copyfileobj(response, out)
PY

cat >"$STORE_BASE/expect_status.py" <<'PY'
"""Print the HTTP status a URL returns. Sends DICON_AUTHORIZATION when set.

Used by the uid1000 and keystore arms to check _authorize() from the HOST
against a real listener. uid1000 checks no-header 401 and its SECOND credential
line 200; keystore checks an unknown token's fail-closed 401 and its SECOND
static credential line's 200 (SR-092's rotation property).
"""
import os, sys, urllib.error, urllib.request

request = urllib.request.Request(sys.argv[1])
token = os.environ.get("DICON_AUTHORIZATION")
if token:
    request.add_header("Authorization", token)
try:
    with urllib.request.urlopen(request, timeout=10) as response:
        print(response.status)
except urllib.error.HTTPError as error:
    print(error.code)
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

# The env all arms share. `--network=host` is what production uses, and
# DICON_HOST is pinned to 127.0.0.1 here so the listener is confined to this
# compute node's own loopback — _authorize() is a complete no-op with
# DICON_AUTH_HEADER unset. Since SR-020 that is also server.py's default, and a
# non-loopback DICON_HOST without a credential refuses to start outright, so
# this line is now explicit rather than corrective.
COMMON_ENV=(
    # The old engine is what this smoke test starts; HEAT4, the service
    # default, refuses to start without its own artifact (#318).
    -e DICON_ASR_ENGINE=dicon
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
# 6. ARM uid1000 — the production run command as the image's REAL USER 1000,
#    reading its credential from a mounted file. GATED, but only if the probe
#    above said this node can map the ids.
#
# Why --user 0 could never have proved this: container root holds
# CAP_DAC_OVERRIDE and therefore passes every DAC check the read-only rootfs
# and the credential mount are supposed to impose. Under this mapping CapEff
# and CapPrm are read back out of PID 1 in the live container and gated
# (uid1000_no_capabilities), so a failure in this arm is a real failure and not
# a check that container root would have satisfied vacuously.
#
# The flags, and why each one is there:
#   --runtime crun            runc refuses a mapping that leaves container uid
#                             0 unmapped; crun accepts it.
#   --uidmap/--gidmap 1:1     rootless single mapping supplies exactly ONE id.
#                             This spends it on container 1000/2000 rather than
#                             on container root.
#   --user 1000:2000          podman 4.9.4 is last-wins for --user, and run_arm
#                             appends these flags AFTER "${RUN_USER[@]}", so
#                             this overrides the --user 0 the other three arms
#                             carry with no change to run_arm at all.
#   --read-only-tmpfs=false   REQUIRED, and measured. Plain --read-only makes
#                             podman mount a rw tmpfs on /run, and crun then
#                             chowns /run/utmp to an unmapped id and dies with
#                             "chown run/utmp: Invalid argument". Adding
#                             --tmpfs /run:... does NOT help. Bonus: docker's
#                             --read-only does not auto-mount /run either, so
#                             this moves the arm CLOSER to production, which
#                             has never been exercised with /run read-only.
#   --tmpfs /dev/shm          the flag above also drops podman's /dev/shm
#                             tmpfs, which docker WOULD supply. Restore it, so
#                             the arm is not stricter than production by
#                             accident.
#   -v "$CRED_DIR":/etc/dicon the DIRECTORY, never the file. Production
#                             publishes the credential by rename and a
#                             single-file bind mount is inode-bound
#                             (docs/DECISIONS.md, SR-092).
#
# THE CREDENTIAL HALF IS IMAGE-DEPENDENT. The mount and
# DICON_AUTH_HEADER_FILE are passed unconditionally, because that is what
# production does and it costs nothing — but the three gates that check the
# credential was READ arm themselves only if the image's /v1/metadata carries
# an `auth_configured` key, i.e. only if the image postdates SR-020. Job 2874
# measured the current authoritative image (build 2733, Created
# 2026-08-20T18:42:37Z) as predating SR-020 (2026-08-21T13:40Z) and SR-092
# (2026-08-22T03:35Z): it ignores the variable and answers an unauthenticated
# /v1/metadata with 200. Failing a gate over code that is not in the artefact
# would be testing the wrong thing; the gap is recorded instead, and the gates
# arm themselves the moment a rebuilt image lands.
#
# DICON_HOST stays 127.0.0.1, from COMMON_ENV. Holding a credential does not
# make a routable listener on a shared compute node acceptable.
#
# WHAT THIS ARM CANNOT PROVE, which is the important half: under single mapping
# exactly one host uid is mapped, so every host file the container sees is
# owned by the SAME container uid the process runs as. The credential read
# below therefore succeeds through OWNER bits and never through group bits —
# POSIX checks owner first and stops there. Production's 0640 root:dicon file
# read by a member of supplementary group 2000 is a different check and stays
# unproven; --group-add with an unmapped gid is refused outright here
# ("crun: setgroups: Invalid argument"). This is recorded in does_not_prove and
# must be repeated wherever the result is quoted.
# ---------------------------------------------------------------------------
UID1000_RAN=0
if [ "$UID1000_SUPPORTED" -eq 1 ]; then
    echo "=== uid1000: credential fixture ==="
    # Two lines, so the arm exercises SR-092's multi-credential rotation
    # property and not merely "a file was read". "Bearer " + 32 hex characters
    # satisfies validate_auth_credential (dicon_serve/service/config.py:20-58).
    # The values are never echoed, never recorded in result.json, and never
    # passed as -e DICON_AUTH_HEADER, where docker inspect would expose them.
    install -d -m 0750 "$CRED_DIR"
    ( umask 077; "$CLIENT_PYTHON" - >"$CRED_DIR/credential" <<'PY'
import secrets
print("Bearer " + secrets.token_hex(16))
print("Bearer " + secrets.token_hex(16))
PY
    )
    chmod 0640 "$CRED_DIR/credential"
    CRED_1=$(head -1 "$CRED_DIR/credential")
    CRED_2=$(sed -n 2p "$CRED_DIR/credential")
    echo "  $CRED_DIR/credential: $(wc -l <"$CRED_DIR/credential") credentials," \
         "mode $(stat -c '%a' "$CRED_DIR/credential") (values deliberately not printed)"

    UID1000_FLAGS=(
        "${PROD_FLAGS[@]}"
        --runtime crun
        --read-only-tmpfs=false
        --tmpfs /dev/shm:rw,nosuid,nodev,noexec,size=64m
        --uidmap 1000:0:1
        --gidmap 2000:0:1
        --user 1000:2000
        -v "$CRED_DIR":/etc/dicon:ro
        -e DICON_AUTH_HEADER_FILE=/etc/dicon/credential
    )

    # run_arm stops AND removes the container before it returns, so the three
    # observations that only exist while it is alive are taken by a watcher
    # running alongside it. The watcher waits on the same /ready the arm waits
    # on and gives up as soon as a container it once saw running is gone, so it
    # cannot outlive the arm. run_arm itself is untouched.
    : >"$STORE_BASE/uid1000_exec_id"
    : >"$STORE_BASE/uid1000_pid1_status"
    : >"$STORE_BASE/uid1000_noauth_status"
    : >"$STORE_BASE/uid1000_cred2_status"
    uid1000_side_checks() {
        local base="http://127.0.0.1:${PORT_ARM3}" waited=0 status seen=0
        while [ "$waited" -lt 260 ]; do
            status=$("${PODMAN[@]}" inspect -f '{{.State.Status}}' "$CONTAINER_A3" 2>/dev/null || echo missing)
            if [ "$status" = running ]; then
                seen=1
                if "$CLIENT_PYTHON" "$STORE_BASE/probe_ready.py" "$base/ready"; then
                    break
                fi
            elif [ "$seen" -eq 1 ]; then
                echo "uid1000 side checks: container is '$status'; nothing left to observe"
                return 0
            fi
            sleep 2
            waited=$(( waited + 2 ))
        done
        # --runtime is a GLOBAL podman flag, so it goes before the subcommand.
        # Named explicitly rather than relying on the runtime podman recorded
        # for the container, which the other three arms' teardown does rely on.
        podman "${PODMAN_ARGS[@]}" --runtime crun exec "$CONTAINER_A3" id -u \
            >"$STORE_BASE/uid1000_exec_id" 2>/dev/null || true
        # PID 1 is the entrypoint, i.e. the server itself. Its capability sets
        # are the whole reason this arm can prove anything --user 0 cannot:
        # container root would hold CAP_DAC_OVERRIDE and pass every permission
        # check regardless of the mode bits.
        podman "${PODMAN_ARGS[@]}" --runtime crun exec "$CONTAINER_A3" \
            cat /proc/1/status >"$STORE_BASE/uid1000_pid1_status" 2>/dev/null || true
        ( unset DICON_AUTHORIZATION
          "$CLIENT_PYTHON" "$STORE_BASE/expect_status.py" "$base/v1/metadata" ) \
            >"$STORE_BASE/uid1000_noauth_status" 2>/dev/null || true
        DICON_AUTHORIZATION="$CRED_2" "$CLIENT_PYTHON" "$STORE_BASE/expect_status.py" \
            "$base/v1/metadata" >"$STORE_BASE/uid1000_cred2_status" 2>/dev/null || true
        echo "uid1000 side checks: container uid=$(tr -d '[:space:]' <"$STORE_BASE/uid1000_exec_id")" \
             "CapEff=$(awk '/^CapEff:/{print $2}' "$STORE_BASE/uid1000_pid1_status")" \
             "CapPrm=$(awk '/^CapPrm:/{print $2}' "$STORE_BASE/uid1000_pid1_status")" \
             "no-credential=$(tr -d '[:space:]' <"$STORE_BASE/uid1000_noauth_status")" \
             "second-credential=$(tr -d '[:space:]' <"$STORE_BASE/uid1000_cred2_status")"
    }

    # scripts/client.py:99-100 and the patched fetch_json.py both read this.
    export DICON_AUTHORIZATION="$CRED_1"
    uid1000_side_checks &
    UID1000_SIDE_PID=$!
    run_arm uid1000 "$CONTAINER_A3" "$PORT_ARM3" "${UID1000_FLAGS[@]}"
    wait "$UID1000_SIDE_PID" || true
    unset DICON_AUTHORIZATION

    UID1000_EXEC_ID=$(tr -d '[:space:]' <"$STORE_BASE/uid1000_exec_id")
    UID1000_CAPEFF=$(awk '/^CapEff:/{print $2}' "$STORE_BASE/uid1000_pid1_status")
    UID1000_CAPPRM=$(awk '/^CapPrm:/{print $2}' "$STORE_BASE/uid1000_pid1_status")
    UID1000_NOAUTH_STATUS=$(tr -d '[:space:]' <"$STORE_BASE/uid1000_noauth_status")
    UID1000_CRED2_STATUS=$(tr -d '[:space:]' <"$STORE_BASE/uid1000_cred2_status")
    export UID1000_EXEC_ID UID1000_CAPEFF UID1000_CAPPRM \
           UID1000_NOAUTH_STATUS UID1000_CRED2_STATUS
    UID1000_RAN=1
else
    echo "=== uid1000: SKIPPED on $(hostname) ==="
    echo "  probe said: $UID1000_PROBE_OUT"
    echo "  No uid1000_* gate keys are emitted, and SR-004's uid-1000 item"
    echo "  ('the image has never run as a non-root user') stays OPEN."
fi

# ---------------------------------------------------------------------------
# 7. ARM keystore — construct the Azure Table backend and exercise its
#    unreachable failure path. This arm is unconditional and runs as the
#    default user: it is an image/SDK check, not an id-mapping check.
#
# The endpoint hostname deliberately does not resolve and never will. This arm
# asserts the UNREACHABLE case on purpose: this cluster has no outbound network,
# so it cannot contact Azure Table Storage, obtain a managed-identity token, or
# complete a table read. /ready proves TableKeyStore constructed and therefore
# imported azure.data.tables, azure.core and azure.identity. The side checks
# then prove a failed lookup returns 401 while the second static credential
# remains accepted before that lookup is attempted.
# ---------------------------------------------------------------------------
echo "=== keystore: credential fixture ==="
# Like uid1000, use two independently generated valid static credentials. They
# are never echoed, passed as -e DICON_AUTH_HEADER, or recorded in result.json.
install -d -m 0750 "$KS_CRED_DIR"
( umask 077; "$CLIENT_PYTHON" - >"$KS_CRED_DIR/credential" <<'PY'
import secrets
print("Bearer " + secrets.token_hex(16))
print("Bearer " + secrets.token_hex(16))
PY
)
chmod 0640 "$KS_CRED_DIR/credential"
KS_CRED_1=$(head -1 "$KS_CRED_DIR/credential")
KS_CRED_2=$(sed -n 2p "$KS_CRED_DIR/credential")
# This must be well-formed: dicon_serve/service/keystore.py:130-144 rejects a
# malformed token before any lookup, so it never reaches the table, raises, or
# logs keystore.verify_failed — making the gate false while code is correct.
# Its lowercase-base32 alphabet is defined at dicon_serve/service/keystore.py:65.
KS_CRED_UNKNOWN=$("$CLIENT_PYTHON" - "$KS_CRED_DIR/credential" <<'PY'
import secrets
import sys

credentials = set(open(sys.argv[1]).read().splitlines())
alphabet = "abcdefghijklmnopqrstuvwxyz234567"
while True:
    key_id = "".join(secrets.choice(alphabet) for _ in range(16))
    secret = "".join(secrets.choice(alphabet) for _ in range(32))
    credential = f"Bearer srk_{key_id}_{secret}"
    if credential not in credentials:
        print(credential)
        break
PY
)
echo "  $KS_CRED_DIR/credential: $(wc -l <"$KS_CRED_DIR/credential") credentials," \
     "mode $(stat -c '%a' "$KS_CRED_DIR/credential") (values deliberately not printed)"

KEYSTORE_FLAGS=(
    "${PROD_FLAGS[@]}"
    -v "$KS_CRED_DIR":/etc/dicon:ro
    -e DICON_AUTH_HEADER_FILE=/etc/dicon/credential
    -e DICON_KEYSTORE=table
    -e DICON_KEYSTORE_TABLE_ENDPOINT=https://srsmokenoexist.table.core.windows.net
    -e DICON_KEYSTORE_TABLE_NAME=apikeys
)

# run_arm removes its container before it returns, so these observations must
# be made by a watcher. As with uid1000_side_checks, once it has seen the
# container alive it gives up immediately if it disappears and cannot outlive
# the arm.
: >"$STORE_BASE/keystore_unknown_token_status"
: >"$STORE_BASE/keystore_static_status"
keystore_side_checks() {
    local base="http://127.0.0.1:${PORT_ARM4}" waited=0 status seen=0
    while [ "$waited" -lt 260 ]; do
        status=$("${PODMAN[@]}" inspect -f '{{.State.Status}}' "$CONTAINER_A4" 2>/dev/null || echo missing)
        if [ "$status" = running ]; then
            seen=1
            if "$CLIENT_PYTHON" "$STORE_BASE/probe_ready.py" "$base/ready"; then
                break
            fi
        elif [ "$seen" -eq 1 ]; then
            echo "keystore side checks: container is '$status'; nothing left to observe"
            return 0
        fi
        sleep 2
        waited=$(( waited + 2 ))
    done
    DICON_AUTHORIZATION="$KS_CRED_UNKNOWN" "$CLIENT_PYTHON" "$STORE_BASE/expect_status.py" \
        "$base/v1/metadata" >"$STORE_BASE/keystore_unknown_token_status" 2>/dev/null || true
    DICON_AUTHORIZATION="$KS_CRED_2" "$CLIENT_PYTHON" "$STORE_BASE/expect_status.py" \
        "$base/v1/metadata" >"$STORE_BASE/keystore_static_status" 2>/dev/null || true
    echo "keystore side checks: unknown-token=$(tr -d '[:space:]' <"$STORE_BASE/keystore_unknown_token_status")" \
         "static-credential=$(tr -d '[:space:]' <"$STORE_BASE/keystore_static_status")"
}

export DICON_AUTHORIZATION="$KS_CRED_1"
keystore_side_checks &
KEYSTORE_SIDE_PID=$!
run_arm keystore "$CONTAINER_A4" "$PORT_ARM4" "${KEYSTORE_FLAGS[@]}"
wait "$KEYSTORE_SIDE_PID" || true
unset DICON_AUTHORIZATION

KEYSTORE_UNKNOWN_TOKEN_STATUS=$(tr -d '[:space:]' <"$STORE_BASE/keystore_unknown_token_status")
KEYSTORE_STATIC_STATUS=$(tr -d '[:space:]' <"$STORE_BASE/keystore_static_status")
export KEYSTORE_UNKNOWN_TOKEN_STATUS KEYSTORE_STATIC_STATUS

# ---------------------------------------------------------------------------
# 8. result.json. `complete` is DERIVED from the gates, never asserted — the
#    build job wrote it unconditionally once and a real drift would have
#    exited 0 (docs/OPEN_ITEMS.md). The job then re-reads the file and exits on
#    the same verdict, so exit status and recorded verdict cannot disagree.
#
#    Three gates are run-level (archive, load, architecture) and are not
#    duplicated per arm. The nine per-arm gates appear once bare for arm 1,
#    once prod_-prefixed, once uid1000_-prefixed when its probe permits it,
#    and once keystore_-prefixed. The keystore arm adds three gates of its own:
#    3 + 9 + 9 + 12 = 33 when uid1000 is skipped, 3 + 9 + 9 + 9 + 3 + 12 = 45
#    against an image that predates SR-092, and 3 + 9 + 9 + 9 + 6 + 12 = 48
#    against one that supports it. complete stays all(gates.values()): new
#    gates are added as keys, never as a second verdict.
# ---------------------------------------------------------------------------
export SMOKE_OUTPUT_ROOT="$OUTPUT_ROOT" SMOKE_IMAGE_REF="$IMAGE_REF" \
       SMOKE_IMAGE_ID="$IMAGE_ID" SMOKE_IMAGE_DIGEST="$IMAGE_DIGEST" \
       SMOKE_IMAGE_ARCH="$IMAGE_ARCH" SMOKE_IMAGE_OS="$IMAGE_OS" \
       SMOKE_ARCHIVE="$ARCHIVE" SMOKE_ARTIFACT_SRC="$ARTIFACT_SRC" \
       SMOKE_SORTFORMER_SRC="$SORTFORMER_SRC" SMOKE_WAV="$WAV" \
       SMOKE_STATE_SHA="$EXPECTED_STATE_SHA" SMOKE_SUBID_MODE="$SUBID_MODE" \
       SMOKE_UID1000_RAN="$UID1000_RAN" SMOKE_UID1000_PROBE="$UID1000_PROBE_OUT"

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

# DAC failures, which only the uid1000 arm can meaningfully detect: --user 0
# holds CAP_DAC_OVERRIDE and never sees them. Deliberately a SEPARATE tuple.
# Folding these into WRITABILITY_MARKERS would silently tighten the prod arm's
# no_error_events gate and could newly fail an arm this ticket did not touch.
UID1000_PERMISSION_MARKERS = (
    "Permission denied",
    "Read-only file system",
    "Errno 13",
    "Errno 30",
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
        # BEFORE torch was imported: \`dicon-serve-api\` is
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
# check_writability remains false here: WRITABILITY_MARKERS documents the
# SR-085 cache/tmpfs regressions for prod and uid1000, while this arm's new
# assertion is the unreachable table lookup itself.
keystore_gates, keystore_diag = evaluate("keystore", "-keystore")
try:
    keystore_log = (root / "server-keystore.log").read_text(errors="replace")
except OSError:
    keystore_log = ""
keystore_unknown_token_status = os.environ.get("KEYSTORE_UNKNOWN_TOKEN_STATUS", "")
keystore_static_status = os.environ.get("KEYSTORE_STATIC_STATUS", "")
keystore_extra = {
    "keystore_unknown_token_401": keystore_unknown_token_status == "401",
    "keystore_static_credential_accepted": keystore_static_status == "200",
    "keystore_lookup_attempted": "keystore.verify_failed" in keystore_log,
}
keystore_diag["unknown_token_metadata_status"] = keystore_unknown_token_status
keystore_diag["static_credential_metadata_status"] = keystore_static_status
keystore_diag["keystore_verify_failed_in_log"] = (
    "keystore.verify_failed" in keystore_log)

# The uid1000 arm runs only where the probe said the node can map the ids. When
# it did not run it contributes NO gate keys at all, so a node without crun
# reports 33 gates and a recorded skip rather than a red job.
uid1000_ran = os.environ.get("SMOKE_UID1000_RAN") == "1"
uid1000_diag = None
uid1000_gates = {}
uid1000_extra = {}
if uid1000_ran:
    uid1000_gates, uid1000_diag = evaluate(
        "uid1000", "-uid1000", check_writability=True)
    try:
        uid1000_metadata = json.loads(
            (root / "metadata-uid1000.json").read_text())
    except (OSError, ValueError):
        uid1000_metadata = {}
    try:
        uid1000_log = (root / "server-uid1000.log").read_text(errors="replace")
    except OSError:
        uid1000_log = ""
    permission_markers = [
        m for m in UID1000_PERMISSION_MARKERS if m in uid1000_log]
    exec_uid = os.environ.get("UID1000_EXEC_ID", "")
    noauth_status = os.environ.get("UID1000_NOAUTH_STATUS", "")
    cred2_status = os.environ.get("UID1000_CRED2_STATUS", "")
    cap_eff = os.environ.get("UID1000_CAPEFF", "")
    cap_prm = os.environ.get("UID1000_CAPPRM", "")
    uid1000_extra = {
        # podman exec into the LIVE container, so this is the uid the server
        # process actually has, not the uid the run command asked for.
        "uid1000_container_uid_is_1000": exec_uid == "1000",
        # PID 1's capability sets, read out of the LIVE container. Empty sets
        # are what make uid1000_no_permission_errors mean anything: container
        # root holds CAP_DAC_OVERRIDE and would satisfy that gate vacuously.
        "uid1000_no_capabilities": (
            cap_eff == "0000000000000000" and cap_prm == "0000000000000000"),
        "uid1000_no_permission_errors": not permission_markers,
    }
    # Does this IMAGE know about authentication at all? The key was added by
    # SR-020; SR-092 added the file delivery a day later. An image built before
    # them ignores DICON_AUTH_HEADER_FILE and answers 200 unauthenticated, so
    # the three credential gates below would be measuring the absence of a
    # feature rather than a defect. metadata_protocol_1_0 is a hard gate on the
    # same fetch, so a failed fetch cannot masquerade as an old image here.
    auth_file_supported = "auth_configured" in uid1000_metadata
    if auth_file_supported:
        uid1000_extra.update({
            # True only if resolve_auth_credentials() read at least one
            # credential out of the mounted file. As uid 1000 with no
            # CAP_DAC_OVERRIDE an unreadable mount would have aborted startup.
            "uid1000_credential_file_read": (
                uid1000_metadata.get("auth_configured") is True),
            "uid1000_unauthenticated_401": noauth_status == "401",
            # The SECOND line of the file. SR-092's rotation property: every
            # line is accepted, not just the first.
            "uid1000_second_credential_ok": cred2_status == "200",
        })
    uid1000_diag["pid1_cap_eff"] = cap_eff
    uid1000_diag["pid1_cap_prm"] = cap_prm
    uid1000_diag["image_supports_auth_header_file"] = auth_file_supported
    uid1000_diag["permission_markers_in_log"] = permission_markers
    uid1000_diag["container_uid_from_exec"] = exec_uid
    uid1000_diag["metadata_status_without_credential"] = noauth_status
    uid1000_diag["metadata_status_with_second_credential"] = cred2_status
    uid1000_diag["auth_configured"] = uid1000_metadata.get("auth_configured")

gates = {
    "archive_sha256_verified": archive_sha_ok,
    "image_loaded": image_loaded,
    "image_architecture_amd64": os.environ["SMOKE_IMAGE_ARCH"] == "amd64",
}
gates.update(arm1_gates)
gates.update(dict(("prod_" + name, ok) for name, ok in prod_gates.items()))
gates.update(dict(("keystore_" + name, ok)
                  for name, ok in keystore_gates.items()))
gates.update(keystore_extra)
if uid1000_ran:
    gates.update(dict(("uid1000_" + name, ok)
                      for name, ok in uid1000_gates.items()))
    gates.update(uid1000_extra)
complete = all(gates.values())

# Keep arm 1's diagnostic keys where job 2509 put them; the production arm gets
# its own sub-object.
arm1_diag["arm1_ready_note"] = arm1_diag.pop("ready_note")

# does_not_prove is BUILT, not literal, because the uid1000 arm changes what is
# honest to say. When it ran, the old blanket "nothing about USER 1000" is
# false and is replaced by the much narrower thing this cluster can actually
# demonstrate; when it was skipped, the old sentence is restored verbatim.
does_not_prove = [
    "nothing about capacity, throughput, RTF or lag: the clip is "
    f"{expected_seconds} s and CLAUDE.md requires >= 120 s for any capacity "
    "claim (SR-008)",
    "nothing about transcript ACCURACY: no reference, no cpWER (SR-070)",
    "no table read ever succeeded: no row was written or fetched",
    "no managed-identity token was ever obtained; DefaultAzureCredential was "
    "never successfully exercised",
    "no real Azure Table Storage endpoint was contacted: the endpoint hostname "
    "does not resolve, by design",
    "the keystore arm proves the image can construct and run the table backend "
    "and fails closed when the table is unreachable; it does not prove that a "
    "playground token can authenticate against a real table. That remains open "
    "and needs a deployed worker (#72)",
    f"the keystore arm's {expected_seconds} s clip is far under the 120 s CLAUDE.md requires "
    "for a capacity claim, so it supports no capacity, RTF or accuracy claim",
]
if uid1000_ran:
    does_not_prove += [
        "nothing about the --group-add 2000 read path production actually "
        "uses. Under rootless SINGLE MAPPING exactly one host uid is mapped, "
        "so every host file the container sees is owned by the SAME container "
        "uid the process runs as: this arm's credential read succeeds through "
        "OWNER bits and never through group bits, because POSIX checks owner "
        "first and stops there. A 0640 root:dicon file read by a member of "
        "supplementary group 2000 can only be proven on a host with more than "
        "one mapped id. --group-add with an unmapped gid is refused outright "
        "here (measured: crun: setgroups: Invalid argument). This arm does NOT "
        "replace the real deployment",
        "nothing about /srv/dicon/models being readable by uid 1000 through "
        "group or other bits, for the same reason: under a single mapped id "
        "the mount appears owned by the container's own uid",
        "nothing about the Key Vault fetch, install -d -m 0750 -o root -g "
        "dicon /etc/dicon, the chown root:dicon, the atomic mv, or "
        "deploy/azure/cloud-init.yaml as a whole. The arm mounts a credential "
        "file this job generated, in the shape SR-092 defined",
        ("nothing about credential ROTATION at runtime: "
         "resolve_auth_credentials() runs ONCE at startup, before any model "
         "load, so a rename under the mount is picked up only on restart. The "
         "arm proves the multi-line file is read and that BOTH lines are "
         "accepted, not that a live worker notices a change")
        if uid1000_extra.get("uid1000_credential_file_read") is not None else
        ("nothing about SR-092's credential file AT ALL. The image under test "
         "was built before SR-020 and SR-092 landed, so it has no "
         "auth_configured key and ignores DICON_AUTH_HEADER_FILE; an "
         "unauthenticated /v1/metadata returned 200. The arm mounted the "
         "directory and started clean under it as uid 1000, and nothing more. "
         "Testing the read needs a rebuilt image, which supersedes the "
         "authoritative build and is a separate decision"),
        "the id mapping is a cluster-specific --uidmap workaround for rootless "
        "single mapping. Production runs rootful docker, where uid 1000 is a "
        "real host uid and no mapping is involved",
    ]
else:
    does_not_prove.append(
        "nothing about the image's USER 1000: the uid1000 arm did not run on "
        "this node, so arms 1, prod and keystore were --user 0. Probe said: "
        + os.environ.get("SMOKE_UID1000_PROBE", "(no probe output)"))
does_not_prove += [
    "nothing about \`docker --cpuset-cpus\` on cgroup v2: no arm passes "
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
    "nothing about a non-loopback listener: every arm sets "
    "DICON_HOST=127.0.0.1, which is also server.py's default since SR-020, "
    "so no arm exercises an externally reachable bind"
    + (". The uid1000 arm does configure a credential, so _authorize() is "
       "exercised for real — but on loopback" if uid1000_ran else
       ", or the credential such a bind now requires"),
    "nothing about deploy/azure/cloud-init.yaml as a whole: the prod, uid1000 "
    "and keystore arms reproduce its docker run FLAGS only. The surrounding script "
    "is still unexecuted on any host",
    "nothing about CI, registry push or a digest-pinned deploy",
]

result = {
    "complete": complete,
    "gates": gates,
    "failed_gates": sorted(name for name, ok in gates.items() if not ok),
    "ticket": (
        "SR-004 (service smoke-test half, and the uid-1000 slice) + SR-085 "
        "(production run command) + SR-014 (portable CPU pinning) + SR-086 "
        "(baked cache env) + SR-092 (credential from a file) + #12 "
        "(Azure Table key store)"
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
        + (". #12 keystore slice: a fourth arm constructed the table backend, "
           "logged keystore.verify_failed for an unreachable lookup, returned "
           "401 for an unknown token, and accepted a static credential during "
           "that outage. See does_not_prove: it does not prove a real Azure "
           "Table read, managed-identity token, or playground-token "
           "authentication")
        + ((". SR-004 uid-1000 slice: a third arm ran the SAME production run "
            "command as the image's real USER 1000 — uid "
            + os.environ.get("UID1000_EXEC_ID", "?") + ", CapEff "
            + os.environ.get("UID1000_CAPEFF", "?") + " and CapPrm "
            + os.environ.get("UID1000_CAPPRM", "?")
            + " read out of PID 1 in the live container — under --read-only, "
            "and returned the same kind of transcript with no permission "
            "error in its log. "
            "Read uid1000_credential_gates and the does_not_prove entry about "
            "--group-add before quoting this")
           + ("; the credential was also read from /etc/dicon/credential and "
              "both of its lines accepted"
              if uid1000_extra.get("uid1000_credential_file_read") is not None
              else "; SR-092's credential file was NOT exercised, because the "
                   "image predates it")
           if uid1000_ran else
           ". The uid1000 arm did not run on this node")
    ),
    "does_not_prove": does_not_prove,
    "slurm_job_id": os.environ["SLURM_JOB_ID"],
    "node": os.uname().nodename,
    "subid_mode": os.environ["SMOKE_SUBID_MODE"],
    "ran_as_user": (
        "arms 1, prod and keystore: 0. arm uid1000: 1000:2000, reached by spending the "
        "single mapped id on container uid 1000 with --uidmap 1000:0:1 "
        "--gidmap 2000:0:1 --user 1000:2000 under crun. A plain --user 1000 "
        "does fail under rootless single mapping; that is not the same as uid "
        "1000 being unreachable, which this file asserted until 2026-08-22"
        if uid1000_ran else
        "0 for arms 1, prod and keystore: the uid1000 arm was skipped on this node, so the "
        "image's USER 1000 is NOT exercised by this job"
    ),
    "uid1000_arm": (
        ("ran, gated: the 9 shared per-arm gates plus "
         + str(len(uid1000_extra)) + " of its own")
        if uid1000_ran else
        "skipped: " + os.environ.get("SMOKE_UID1000_PROBE", "(no probe output)")
    ),
    "uid1000_credential_gates": (
        ("ARMED: this image carries an auth_configured key, so the credential "
         "was mounted, read from /etc/dicon/credential, and both lines of it "
         "were checked against a live listener")
        if uid1000_ran and uid1000_extra.get("uid1000_credential_file_read")
           is not None else
        ("NOT ARMED: the image under test predates SR-020/SR-092. Its "
         "/v1/metadata carries no auth_configured key and its server ignores "
         "DICON_AUTH_HEADER_FILE, so an unauthenticated /v1/metadata returned "
         + os.environ.get("UID1000_NOAUTH_STATUS", "?") + ". The credential "
         "directory was still mounted and the container still started clean "
         "under it, but SR-092's file delivery is UNTESTED and needs a "
         "rebuilt image. Not a defect in SR-092; a defect in what is "
         "published.")
        if uid1000_ran else "n/a: the uid1000 arm did not run"
    ),
    "keystore_arm_flags": [
        "(everything in prod_arm_flags, plus:)",
        "-v <node-local keystore credential dir>:/etc/dicon:ro",
        "-e DICON_AUTH_HEADER_FILE=/etc/dicon/credential",
        "-e DICON_KEYSTORE=table",
        "-e DICON_KEYSTORE_TABLE_ENDPOINT=https://srsmokenoexist.table.core.windows.net",
        "-e DICON_KEYSTORE_TABLE_NAME=apikeys",
        "(the endpoint is deliberately unresolvable; credentials are generated "
        "per job, never echoed, never recorded here, and removed by cleanup)",
    ],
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
    "uid1000_arm_flags": ([
        "(everything in prod_arm_flags, plus:)",
        "--runtime crun",
        "--read-only-tmpfs=false",
        "--tmpfs /dev/shm:rw,nosuid,nodev,noexec,size=64m",
        "--uidmap 1000:0:1",
        "--gidmap 2000:0:1",
        "--user 1000:2000",
        "-v <node-local credential dir>:/etc/dicon:ro",
        "-e DICON_AUTH_HEADER_FILE=/etc/dicon/credential",
        "(the two credentials are generated per job into node-local TMPDIR, "
        "never echoed, never recorded here, and removed by the cleanup trap. "
        "DICON_AUTH_HEADER is never passed: -e would put the value in docker "
        "inspect and /proc/<pid>/environ, which is the whole point of SR-092)",
    ] if uid1000_ran else []),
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
        "uid1000": uid1000_diag,
        "keystore": keystore_diag,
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
    echo "  bare gate names      -> arm 1, the image itself: SR-004 stays open on this point."
    echo "  prod_* gate names    -> the production run command: SR-085 stays open."
    echo "  uid1000_* gate names -> the image as its own USER 1000 with a"
    echo "                          file-delivered credential: SR-004's uid-1000"
    echo "                          item stays open."
    echo "  keystore_* gate names -> the table backend's unreachable fail-closed"
    echo "                          path: #12 stays open."
    exit 1
fi
"$CLIENT_PYTHON" -c '
import json, sys
print("uid1000 arm:", json.load(open(sys.argv[1]))["uid1000_credential_gates"])
' "$OUTPUT_ROOT/result.json"
echo "all gates passed; the entrypoint runs and returns a transcript, bare and"
echo "under the production run command's --read-only hardening, including the"
echo "table backend's unreachable fail-closed path"
