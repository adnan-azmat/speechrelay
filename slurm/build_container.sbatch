#!/bin/bash
#SBATCH --job-name=dicon-image
#SBATCH --partition=defq
#SBATCH --cpus-per-task=8
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:30:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/slurm-%j.image.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_IMAGE_ROOT:?set DICON_IMAGE_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
# Build-tree root, overridable for worktree builds (SR-099): the default stays
# the main checkout; a lane worktree sets DICON_BUILD_ROOT to itself so the job
# builds THAT tree's Dockerfile/constraints without touching any other checkout.
DICON_BUILD_ROOT=${DICON_BUILD_ROOT:-/home3/adnan/repos/SpeechRelay/dicon_serve}
echo "building from DICON_BUILD_ROOT=$DICON_BUILD_ROOT"
test -f "$DICON_BUILD_ROOT/docker/Dockerfile" || { echo "FATAL: $DICON_BUILD_ROOT has no docker/Dockerfile"; exit 2; }
git -C "$DICON_BUILD_ROOT" diff --quiet || echo "WARNING: $DICON_BUILD_ROOT has uncommitted changes"
cd "$DICON_BUILD_ROOT"

# ---------------------------------------------------------------------------
# Rootless-podman preflight. Fail loudly and specifically, never ambiguously.
#
# Measured on this cluster (2026-08-19), and the two node types genuinely
# differ — do not state a single answer for both:
#
#   login node `ntu-speechlab` : /etc/subuid + /etc/subgid contain
#                                `adnan:2459296:65536`; newuidmap carries
#                                cap_setuid=ep and newgidmap cap_setgid=ep.
#   compute node `node01`      : NO subuid/subgid entry, no /run/user/$UID,
#                                and newuidmap/newgidmap are plain
#                                `-rwxr-xr-x` with NO setuid bit and NO file
#                                capabilities at all.
#
# So the id-mapping helpers are only privileged on the login node. Job 2452's
# own preflight log printed `caps=` (empty) for both tools on node01; an
# earlier version of this script reported that as a pass because it only
# tested that the binaries were on PATH, and because `getcap X || echo none`
# never prints "none" (getcap exits 0 while printing nothing for a file with
# no capabilities). Both bugs are fixed below: we test the capability, and we
# only require it in the mode that actually uses it.
#
# Without subordinate ranges podman still works, in "rootless single mapping"
# mode: only your own UID is mapped, via unshare(2) directly — newuidmap and
# newgidmap are never invoked, which is why node01 builds fine without them.
# That mode cannot chown extracted layer files to other UIDs (the base image
# owns /etc/gshadow 0:42), so it needs ignore_chown_errors, and it cannot
# start a container as the image's unprivileged UID 1000 (`cannot setgid to
# unmapped gid 1000`), so the verification runs below use --user 0. The BUILD
# is unaffected: the Dockerfile has no RUN after `USER 1000`.
# ---------------------------------------------------------------------------
echo "=== preflight on $(hostname) ==="
RUN_AS=$(id -un)
PREFLIGHT_FATAL=0
command -v podman >/dev/null || { echo "FATAL: podman not on PATH on $(hostname)"; PREFLIGHT_FATAL=1; }

# Which mapping mode are we in? Decide this FIRST: it determines whether the
# newuidmap/newgidmap capability below is required or merely irrelevant.
SUBID_MODE=mapped
if grep -q "^${RUN_AS}:" /etc/subuid 2>/dev/null && grep -q "^${RUN_AS}:" /etc/subgid 2>/dev/null; then
    echo "  subuid: $(grep "^${RUN_AS}:" /etc/subuid)"
    echo "  subgid: $(grep "^${RUN_AS}:" /etc/subgid)"
else
    SUBID_MODE=single
    echo "############################################################"
    echo "# WARNING: no /etc/subuid or /etc/subgid range for this user #"
    echo "# on $(hostname). Podman falls back to rootless SINGLE      "
    echo "# MAPPING. The build still works, but only with             "
    echo "# overlay.ignore_chown_errors=true, and containers cannot   "
    echo "# start as UID 1000, so verification runs use --user 0.     "
    echo "# Files the image would own as another UID (e.g. the        "
    echo "# useradd home dir) end up root-owned. Note this in any     "
    echo "# reproducibility claim.                                    "
    echo "############################################################"
fi

# Test CAPABILITY, not presence. newuidmap must be able to gain privilege —
# either through the setuid bit or through a cap_setuid file capability — or
# it can only ever write the caller's own single mapping.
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
    # getcap succeeds and prints NOTHING for a file with no capabilities, so
    # never use `|| echo none` here. Print the empty set explicitly instead.
    tool_caps=$(getcap "$tool_path" 2>/dev/null | head -1 | cut -s -d' ' -f2-)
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
    echo "FATAL: $(hostname) has subordinate ID ranges in /etc/subuid+/etc/subgid,"
    echo "       but newuidmap/newgidmap cannot apply them (no setuid bit and no"
    echo "       cap_setuid/cap_setgid). Podman would fail mid-build rather than"
    echo "       fall back. Fix the helpers, or remove the subid ranges to get a"
    echo "       clean single-mapping build."
    PREFLIGHT_FATAL=1
else
    echo "  id-mapping helpers: UNPRIVILEGED on $(hostname). Not fatal — in"
    echo "  rootless single-mapping mode podman maps only this UID with"
    echo "  unshare(2) and never calls them. This is the real state on this"
    echo "  cluster's compute nodes; do not record it as 'capabilities present'."
fi

if ! unshare -U -r true 2>/dev/null; then
    echo "FATAL: unprivileged user namespaces are unavailable on $(hostname)."
    echo "       max_user_namespaces=$(cat /proc/sys/user/max_user_namespaces 2>/dev/null || echo '?')"
    echo "       Rootless podman cannot run here. Use a node that allows them."
    PREFLIGHT_FATAL=1
fi

if [ "$PREFLIGHT_FATAL" -ne 0 ]; then
    echo "preflight failed; refusing to build. See messages above."
    exit 2
fi

# ---------------------------------------------------------------------------
# Node-local podman store. NEVER put the graphroot on a shared filesystem:
# with an NFS-backed graphroot `podman info` and `podman unshare` hang
# indefinitely on this cluster's compute nodes (verified twice, killed at
# >120 s and >180 s). /home3 is local ext4 on the login node but `nfs4` from
# 10.200.0.254 on the compute nodes, which is exactly why the same default
# graphroot worked on 2026-08-03 and hangs under sbatch.
#
# $TMPDIR is not trusted blindly: Slurm, a site profile, or a caller can point
# it anywhere, including back at /home3. Resolve it and verify the filesystem
# before we hand it to podman.
# ---------------------------------------------------------------------------
STORE_PARENT=$(readlink -f "${TMPDIR:-/tmp}")
if [ ! -d "$STORE_PARENT" ] || [ ! -w "$STORE_PARENT" ]; then
    echo "FATAL: graphroot parent '$STORE_PARENT' (from TMPDIR=${TMPDIR:-unset})"
    echo "       is not a writable directory. Refusing to build."
    exit 2
fi
STORE_FSTYPE=$(stat -f -c '%T' "$STORE_PARENT" 2>/dev/null || echo unknown)
case "$STORE_FSTYPE" in
    nfs*|autofs|cifs|smb*|fuse*|lustre|gpfs|beegfs|gfs*|glusterfs|ceph*|afs|9p)
        echo "FATAL: graphroot parent '$STORE_PARENT' is on a shared/network"
        echo "       filesystem (type '$STORE_FSTYPE'). podman info and podman"
        echo "       unshare hang indefinitely there. Set TMPDIR to node-local"
        echo "       disk and resubmit."
        exit 2
        ;;
esac
case "$STORE_PARENT" in
    /home3|/home3/*|/home|/home/*)
        echo "FATAL: graphroot parent '$STORE_PARENT' is under a shared home"
        echo "       tree. Even where it reports as local (it is ext4 on the"
        echo "       login node) it is NFS on the compute nodes. Set TMPDIR to"
        echo "       node-local disk and resubmit."
        exit 2
        ;;
esac
echo "graphroot parent: $STORE_PARENT (fstype $STORE_FSTYPE, node-local: ok)"
STORE_BASE=$(mktemp -d "$STORE_PARENT/dicon-podman-${SLURM_JOB_ID}.XXXXXX")
export XDG_RUNTIME_DIR="$STORE_BASE/run"
mkdir -p "$STORE_BASE/store" "$XDG_RUNTIME_DIR"
cleanup() {
    chmod -R u+w "$STORE_BASE" 2>/dev/null || true
    rm -rf "$STORE_BASE" 2>/dev/null || true
}
trap cleanup EXIT

PODMAN_ARGS=(--root "$STORE_BASE/store" --runroot "$XDG_RUNTIME_DIR" --storage-driver overlay)
if [ "$SUBID_MODE" = single ]; then
    PODMAN_ARGS+=(--storage-opt overlay.ignore_chown_errors=true)
    RUN_USER=(--user 0)
else
    RUN_USER=()
fi
PODMAN=(podman "${PODMAN_ARGS[@]}")
echo "podman store: $STORE_BASE/store  ($(df -h "$STORE_BASE" | tail -1 | awk '{print $4}') free)"

# The tag is DELIBERATELY not job-specific (SR-004, #12, 2026-08-23).
#
# `podman save --format oci-archive` writes the tag into the archive's
# index.json as the org.opencontainers.image.ref.name annotation, so a tag
# carrying $SLURM_JOB_ID makes two otherwise byte-identical archives differ.
# That was the entire remaining difference between jobs 3021 and 3022:
#
#   A: "localhost/dicon-serve:validation-3021"
#   B: "localhost/dicon-serve:validation-3022"
#
# while their manifest AND config blobs were byte-identical, both
# sha256:4b5030040a7987c8bb1a1b6f52c8bf9c81e1305ed5940e611f55150027eadbb6,
# with all 14 layers identical and zero differing files.
#
# A fixed tag is safe here because every job gets its own private podman store
# (STORE_BASE is mktemp'd per job and removed on exit), so two concurrent jobs
# cannot collide on it. The job id still identifies the ARCHIVE, via its
# filename, which is not part of the archive's content.
IMAGE="localhost/dicon-serve:build"
DEV_IMAGE="localhost/dicon-serve-dev:build"

# --timestamp fixes the created time written into the image manifest AND onto
# every file committed to every layer (man buildah-build) to the source
# commit's own epoch, instead of "now". Without it, two builds from the
# identical tree at different wall-clock times get different manifests and
# therefore different image ids/digests even when every layer's *content* is
# identical - this is the SOURCE_DATE_EPOCH-shaped half of byte
# reproducibility. It only makes sense "within a fixed builder type": see the
# 2026-08-23 #12 decision in docs/DECISIONS.md for why the two ownership
# divergences under rootless single mapping (untouched here) are explicitly
# out of scope.
#
# --timestamp alone was not enough (measured: jobs 2998/2999, same commit,
# same node, same subid mode, still produced different image_digest and
# oci_archive_sha256). 10 of 14 layers matched byte-for-byte; the 4 that
# didn't were exactly the 4 `pip install` layers, and every differing byte
# inside them was in a `.pyc` file — CPython's default invalidation mode
# embeds the SOURCE file's mtime in the .pyc header at compile time, which
# --timestamp cannot reach (it only normalises the layer's own commit
# metadata, after the fact). --build-arg SOURCE_DATE_EPOCH switches CPython
# to PEP 552 hash-based invalidation instead (docker/Dockerfile has the full
# mechanism and how it was verified). Same source of truth as --timestamp,
# passed to both builds below.
SOURCE_TIMESTAMP=$(git log -1 --format=%ct)
echo "source commit epoch (used for --timestamp and SOURCE_DATE_EPOCH): $SOURCE_TIMESTAMP"

# ---------------------------------------------------------------------------
# ASLR off for the build, and ONLY for the build (SR-004, #12, 2026-08-23).
#
# PYTHONHASHSEED=0 is necessary but NOT sufficient: hash randomisation does
# not cover POINTER hashes, and in CPython 3.10 `hash(None)` is the address of
# the None singleton. Measured on the login node, PYTHONHASHSEED=0 set and
# verified in effect (hash('abc') identical across processes):
#
#   hash(None) = 5874997430674 / 5873367270546 / 5868519079826  <- 3 processes
#
# sympy/logic/tests/test_lra_theory.py:102-105 is a set literal of constant
# tuples, four of which contain None. The compiler constant-folds it to a
# frozenset; a tuple's hash derives from its elements' hashes, so the set's
# iteration order — and therefore the order marshal writes its elements into
# the .pyc — moves with ASLR. That is the single .pyc that still differed
# between jobs 3008/3009 (layer 7, 20 bytes, "_s1"/"_s2" transposed with the
# following back-reference indices shifted by one).
#
# Reproduced and fixed locally on the exact same file, sympy 1.13.1 /
# CPython 3.10, SOURCE_DATE_EPOCH and PYTHONHASHSEED=0 held constant
# throughout:
#   ASLR on : 3 compiles -> 3 distinct body hashes
#   ASLR off: 5 compiles -> 5 identical body hashes
#
# This is a property of the BUILD PROCESS, inherited by children; it is not
# recorded in the image and does not weaken ASLR for the shipped service at
# runtime. That is the crucial difference from PYTHONHASHSEED, which must
# stay an ARG and must never become a persistent ENV.
#
# `setarch -R` without an explicit arch argument is rejected by this cluster's
# util-linux ("no architecture argument specified"), hence $(uname -m).
command -v setarch >/dev/null 2>&1 || {
  echo "PREFLIGHT_FATAL: setarch not found; cannot disable ASLR for the build" >&2
  exit 1
}
SETARCH=(setarch "$(uname -m)" -R)
"${SETARCH[@]}" true || {
  echo "PREFLIGHT_FATAL: 'setarch $(uname -m) -R' failed; ASLR cannot be disabled here" >&2
  exit 1
}
echo "ASLR disabled for build processes via: ${SETARCH[*]}"

# --omit-history, for the LAST source of divergence (SR-004, #12, 2026-08-23).
#
# With ASLR off and PIP_NO_CACHE_DIR set, jobs 3019/3020 produced 14 of 14
# BYTE-IDENTICAL layers and zero differing files -- yet still disagreed on
# image_digest, because the config blob differed. The only field that differed
# anywhere in it was the per-step history `comment`, which buildah writes as
# "FROM <intermediate image id>":
#
#   history[11] A: 'FROM 4c7a47e353dc'   B: 'FROM 3dae308ad3af'
#
# Every `created` was already identical (2026-08-23T07:04:01Z), every
# `created_by` identical, every diff_id identical. --timestamp normalises the
# FINAL commit; the intermediate images that --layers creates still take their
# created time from the wall clock, so their ids differ between two builds and
# leak into the final config through these comments.
#
# --omit-history drops that metadata and nothing else: the layer set, the
# 14-layer structure and Config are untouched. Nothing in this repo reads image
# history (checked across scripts/, tests/, deploy/), and
# scripts/check_deploy_assets.py:112 exists to keep secrets OUT of image
# history, so removing it strictly helps there.
#
# The cost, stated plainly: `podman history` on the shipped image no longer
# shows the per-instruction build steps. Provenance lives in result.json, this
# job's log and docs/ instead. If that trade is ever judged wrong, the fallback
# is to keep history and verify reproducibility at the layer/diff_id level
# rather than on the final manifest digest.

echo "=== build (production target) ==="
BUILD_START=$SECONDS
"${SETARCH[@]}" "${PODMAN[@]}" build --layers --timestamp "$SOURCE_TIMESTAMP" \
  --build-arg SOURCE_DATE_EPOCH="$SOURCE_TIMESTAMP" \
  --build-arg PYTHONHASHSEED=0 \
  --omit-history \
  --target production --format docker \
  -t "$IMAGE" -f docker/Dockerfile .
BUILD_SECONDS=$(( SECONDS - BUILD_START ))
echo "production build took ${BUILD_SECONDS}s"

echo "=== build (development target, for the fast test tier) ==="
DEV_START=$SECONDS
"${SETARCH[@]}" "${PODMAN[@]}" build --layers --timestamp "$SOURCE_TIMESTAMP" \
  --build-arg SOURCE_DATE_EPOCH="$SOURCE_TIMESTAMP" \
  --build-arg PYTHONHASHSEED=0 \
  --omit-history \
  --target development --format docker \
  -t "$DEV_IMAGE" -f docker/Dockerfile .
DEV_BUILD_SECONDS=$(( SECONDS - DEV_START ))
echo "development build took ${DEV_BUILD_SECONDS}s"

"${PODMAN[@]}" image inspect "$IMAGE" >"$OUTPUT_ROOT/image-inspect.json"
"${PODMAN[@]}" image inspect "$DEV_IMAGE" >"$OUTPUT_ROOT/image-inspect-dev.json"

echo "=== import check ==="
"${PODMAN[@]}" run --rm "${RUN_USER[@]}" --entrypoint python "$IMAGE" -c \
  'import dicon_serve, torch, platform; print(dicon_serve.__version__, torch.__version__, platform.machine())' \
  | tee "$OUTPUT_ROOT/import-check.txt"

echo "=== architecture gate (invariant 8: the int8 artifact is x86-only) ==="
IMAGE_ARCH=$("${PODMAN[@]}" image inspect --format '{{.Architecture}}' "$IMAGE")
echo "image architecture: $IMAGE_ARCH"
# Fail fast here rather than spend five more minutes on an unusable image. The
# same condition is also recorded as a derived gate in result.json below, so
# the published record states it explicitly instead of implying it.
test "$IMAGE_ARCH" = "amd64"

echo "=== build-context hygiene gate (no host bytecode may be baked in) ==="
# The 2026-08-19 images shipped 68 host __pycache__ entries, including
# cpython-311 and cpython-39 bytecode that this Python-3.10-only image cannot
# have produced, because .dockerignore's patterns were non-recursive. COPY
# preserves mtimes and CPython validates a .pyc by magic + source mtime +
# size, so those files would also execute in preference to the copied source.
# The digest must not be a function of the builder's bytecode cache. Assert it
# from inside the image rather than trusting the ignore file.
set +e
"${PODMAN[@]}" run --rm "${RUN_USER[@]}" --entrypoint python "$IMAGE" -c '
import pathlib, sys
copied = pathlib.Path("/opt/dicon_serve")
caches = sorted(str(p) for p in copied.rglob("__pycache__"))
roots = [copied, pathlib.Path("/usr/local/lib/python3.10")]
foreign = sorted(
    str(p)
    for r in roots
    for p in r.rglob("*.pyc")
    if "cpython-310" not in p.name
)
print("copied-tree __pycache__ dirs:", len(caches))
print("non-cpython-310 .pyc files:  ", len(foreign))
for p in (caches + foreign)[:20]:
    print("  OFFENDER:", p)
sys.exit(1 if (caches or foreign) else 0)
' >"$OUTPUT_ROOT/bytecode-audit.txt"
BYTECODE_RC=$?
set -e
cat "$OUTPUT_ROOT/bytecode-audit.txt"
echo "bytecode audit rc=$BYTECODE_RC"

echo "=== resolved package set ==="
# `pip list --format=freeze`, not `pip freeze`: freeze hides setuptools (which
# the constraints file pins) and renders the NeMo URL requirement as
# "name @ url" rather than "name==version". list --format=freeze reports both
# as plain pins, so the comparison below can actually see all 196.
"${PODMAN[@]}" run --rm "${RUN_USER[@]}" --entrypoint python "$IMAGE" \
  -m pip list --format=freeze >"$OUTPUT_ROOT/pip-freeze.txt"

echo "=== fast test tier inside the development target ==="
set +e
"${PODMAN[@]}" run --rm "${RUN_USER[@]}" --entrypoint python "$DEV_IMAGE" -m pytest tests/ -q \
  >"$OUTPUT_ROOT/pytest-fast.txt" 2>&1
PYTEST_RC=$?
set -e
tail -5 "$OUTPUT_ROOT/pytest-fast.txt"
echo "pytest rc=$PYTEST_RC"

echo "=== save as an OCI archive (content-addressable, no registry needed) ==="
ARCHIVE="$OUTPUT_ROOT/dicon-serve-${SLURM_JOB_ID}.oci.tar"
SAVE_START=$SECONDS
"${PODMAN[@]}" save --format oci-archive -o "$ARCHIVE" "$IMAGE"
echo "save took $(( SECONDS - SAVE_START ))s"
# Normalise the ARCHIVE's own tar metadata (SR-004, #12, 2026-08-23).
#
# Jobs 3023/3024 produced an image that was byte-identical by every content
# measure -- same oci_manifest_digest
# (sha256:b53b7cd7db5c2abd9cbaa666dce0e770f88b71d8bac97...), all 14 layers
# identical, all 20 archive members present in the same ORDER with identical
# content hashes -- and still had different oci_archive_sha256, because
# `podman save` stamps each tar member's mtime with the wall clock as it
# writes it. The two runs were one second apart:
#
#   blobs                    mtime 1787470402 vs 1787470401
#   blobs/sha256/0244c7d6...  mtime 1787470421 vs 1787470420
#
# 15 of 20 members differed, in mtime and nothing else. So the IMAGE was
# already reproducible here; the tarball around it was not. Repack it with
# sorted names and the source commit's epoch, the same clock --timestamp and
# SOURCE_DATE_EPOCH already use.
echo "=== normalise archive tar metadata ==="
NORM_DIR=$(mktemp -d "$STORE_PARENT/dicon-ocinorm-${SLURM_JOB_ID}.XXXXXX")
mkdir -p "$NORM_DIR/x"
tar -xf "$ARCHIVE" -C "$NORM_DIR/x"
# The members are listed explicitly rather than as "." so the repacked archive
# keeps podman's own top-level names (blobs, index.json, oci-layout) instead of
# gaining a "./" prefix -- OCI_MANIFEST_DIGEST below extracts "index.json" by
# exact name. Read from the directory rather than hardcoded, so an entry podman
# adds in a future version is carried through instead of silently dropped.
mapfile -t NORM_MEMBERS < <(cd "$NORM_DIR/x" && ls -A)
[ "${#NORM_MEMBERS[@]}" -gt 0 ] || { echo "PREFLIGHT_FATAL: empty OCI archive after extract" >&2; exit 1; }
echo "archive top-level members: ${NORM_MEMBERS[*]}"
tar --sort=name --mtime="@$SOURCE_TIMESTAMP" \
    --owner=0 --group=0 --numeric-owner --format=gnu \
    -cf "$NORM_DIR/norm.tar" -C "$NORM_DIR/x" "${NORM_MEMBERS[@]}"
mv "$NORM_DIR/norm.tar" "$ARCHIVE"
rm -rf "$NORM_DIR"

# Repacking a tar that podman can no longer read would be a bad trade, so
# prove it still loads. This is the only gate that reads the shipped bytes
# back; without it the normalisation above is unverified.
echo "=== verify the normalised archive still loads ==="
if "${PODMAN[@]}" load -i "$ARCHIVE" >"$OUTPUT_ROOT/archive-load.txt" 2>&1; then
    ARCHIVE_RELOADABLE=1
else
    ARCHIVE_RELOADABLE=0
    echo "WARNING: normalised archive failed to load; see archive-load.txt" >&2
fi
echo "archive reloadable: $ARCHIVE_RELOADABLE"

ARCHIVE_SHA=$(sha256sum "$ARCHIVE" | awk '{print $1}')
ARCHIVE_BYTES=$(stat -c%s "$ARCHIVE")

# The OCI manifest digest of the archive -- the digest that actually describes
# the PUBLISHED artifact, and the one to compare across builds.
#
# It is NOT the same as `podman image inspect .Digest` (recorded below as
# image_digest). The image is built --format docker, so what podman keeps in
# its local store is a Docker v2s2 manifest whose config carries
# build-container-specific fields; `podman save --format oci-archive` converts
# on export and drops them. Measured on jobs 3021/3022: image_digest differed
# (a2fc51ea... vs 1a65258d...) while the exported OCI manifest and config were
# byte-identical. Compare THIS field across two builds, not image_digest.
OCI_MANIFEST_DIGEST=$(tar -xOf "$ARCHIVE" index.json \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["manifests"][0]["digest"])')
echo "oci manifest digest: $OCI_MANIFEST_DIGEST"
echo "$ARCHIVE_SHA  $(basename "$ARCHIVE")" >"$ARCHIVE.sha256"

python3 - "$OUTPUT_ROOT/result.json" "$IMAGE" <<PY
import json, os, pathlib, sys

out = pathlib.Path(sys.argv[1])
root = pathlib.Path("$OUTPUT_ROOT")
inspect = json.loads((root / "image-inspect.json").read_text())[0]

def norm(name):
    return name.lower().replace("_", "-")

constraints = {}
for line in pathlib.Path(
    f"{os.environ['DICON_BUILD_ROOT']}/constraints-linux-py310.txt"
).read_text().splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "==" not in line:
        continue
    name, _, ver = line.partition("==")
    # constraints-linux-py310.txt now carries "name==version --hash=sha256:..."
    # (SR-004, #12, 2026-08-23) on all but one pin (nemo-toolkit, hashed via
    # its own direct-URL fragment in docker/Dockerfile instead). Compare only
    # the version against pip-freeze.txt's plain "name==version" lines, or
    # every hashed pin would spuriously mismatch.
    ver = ver.split()[0] if ver.split() else ver
    constraints[norm(name)] = ver

frozen = {}
for line in (root / "pip-freeze.txt").read_text().splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "==" not in line:
        continue
    name, _, ver = line.partition("==")
    frozen[norm(name)] = ver

matched = sorted(n for n in constraints if n in frozen and frozen[n] == constraints[n])
mismatched = {
    n: {"constraint": constraints[n], "image": frozen[n]}
    for n in sorted(constraints)
    if n in frozen and frozen[n] != constraints[n]
}
absent = sorted(n for n in constraints if n not in frozen)
extra = {n: frozen[n] for n in sorted(frozen) if n not in constraints}

bytecode_audit = (root / "bytecode-audit.txt").read_text().strip()

# CLAUDE.md invariant 7 is build-once-publish-once: whatever this job blesses
# is what gets published. So "complete" is DERIVED from the gates below, never
# asserted. Earlier revisions computed the constraint drift, serialised it, and
# then wrote "complete": true regardless — a future resolve that pulled an
# unpinned version would have recorded the mismatch and still exited 0.
gates = {
    "pytest_fast_rc_zero": int("$PYTEST_RC") == 0,
    "image_architecture_amd64": inspect.get("Architecture") == "amd64",
    "no_constraint_mismatches": not mismatched,
    "no_constraints_absent_from_image": not absent,
    "no_host_bytecode_in_image": int("$BYTECODE_RC") == 0,
    "oci_archive_reloadable": "$ARCHIVE_RELOADABLE" == "1",
}
complete = all(gates.values())

out.write_text(json.dumps({
    "complete": complete,
    "gates": gates,
    "failed_gates": sorted(n for n, ok in gates.items() if not ok),
    "slurm_job_id": os.environ["SLURM_JOB_ID"],
    "node": os.uname().nodename,
    "image": sys.argv[2],
    "subid_mode": "$SUBID_MODE",
    "source_timestamp": int("$SOURCE_TIMESTAMP"),
    "image_id": inspect.get("Id"),
    "image_digest": inspect.get("Digest"),
    "image_architecture": inspect.get("Architecture"),
    "image_os": inspect.get("Os"),
    "size_bytes": inspect.get("Size"),
    "size_gib": round(inspect.get("Size", 0) / 2**30, 3),
    "layer_count": len(inspect.get("RootFS", {}).get("Layers", [])),
    "build_seconds_production": int("$BUILD_SECONDS"),
    "build_seconds_development": int("$DEV_BUILD_SECONDS"),
    "oci_archive": str(pathlib.Path("$ARCHIVE")),
    "oci_archive_sha256": "$ARCHIVE_SHA",
    "oci_manifest_digest": "$OCI_MANIFEST_DIGEST",
    "oci_archive_bytes": int("$ARCHIVE_BYTES"),
    "import_check": (root / "import-check.txt").read_text().strip(),
    "pytest_fast_rc": int("$PYTEST_RC"),
    "pytest_fast_tail": (root / "pytest-fast.txt").read_text().strip().splitlines()[-1:],
    "bytecode_audit_rc": int("$BYTECODE_RC"),
    "bytecode_audit": bytecode_audit.splitlines(),
    "constraints_total": len(constraints),
    "constraints_matched": len(matched),
    "constraints_mismatched": mismatched,
    "constraints_absent_from_image": absent,
    # pip and wheel are deliberately unpinned in the constraints file.
    "packages_not_in_constraints": extra,
}, indent=2) + "\n")
print("wrote", out)
PY

echo "=== done ==="
cat "$OUTPUT_ROOT/result.json"

# Fail the JOB on the same derived verdict, so a drifted or dirty build can
# never be mistaken for a publishable one by looking at the exit status.
FAILED_GATES=$(python3 -c '
import json, sys
d = json.load(open(sys.argv[1]))
print(" ".join(d["failed_gates"]))
' "$OUTPUT_ROOT/result.json")
if [ -n "$FAILED_GATES" ]; then
    echo "FAILED GATES: $FAILED_GATES"
    echo "This build is NOT publishable. Do not record its digest as authoritative."
    exit 1
fi
echo "all gates passed; result.json complete=true"
