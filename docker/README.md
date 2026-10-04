# Running dicon_serve in a container

The image is plain OCI and is intended for either `podman` or `docker`. It has
built successfully on this site: rootless podman produced
`localhost/dicon-serve:1.0.0` on the **login node** on 2026-08-03 in 13 m 29 s,
at repo commit `05c6f88`/`fc78e1a` (podman store metadata,
`overlay-images/images.json`). Building on the login node is nevertheless
against policy — see below — so route builds through
`slurm/build_container.sbatch`.

The earlier claim that "this site's rootless runtime cannot execute even the
first build layer because subordinate UID/GID mappings and `setgroups` are
disabled" was wrong. The login node has `adnan:2459296:65536` in both
`/etc/subuid` and `/etc/subgid`, and `setgroups` reads `allow` on the compute
nodes too. Compute nodes do lack the subordinate ranges, but podman still runs
there in rootless *single mapping* mode; see
[`../docs/OPEN_ITEMS.md`](../docs/OPEN_ITEMS.md) for exactly what that costs and
which podman flags it needs.

## Build

```bash
cd dicon_serve
podman build -t dicon-serve:1.1.0 -f docker/Dockerfile .
```

Weights are **not** baked in; they are separately licensed and mounted at
runtime. On this cluster, submit the build instead of running it by hand:

```bash
DICON_IMAGE_ROOT=/path/for/results sbatch slurm/build_container.sbatch
```

That script runs the rootless preflight, builds both the `production` and
`development` targets, records digest/size/layer count/build time and the
resolved package set to `result.json`, runs the fast test tier, audits the
image for host bytecode, and saves an OCI archive. It then derives
`"complete"` from those gates and exits non-zero if any of them failed — a
drifted or dirty build cannot report success.

The authoritative build is job **`2892`** (2026-08-22, `node08`, source commit
`6f75873`): `production` in **204 s**, uncompressed image
**2,357,802,300 B (2.196 GiB)**, **13 layers** (OCI archive
`dicon-serve-2892.oci.tar`, **718,847,488 B** — a different number from the
image size; do not quote one as the other), manifest digest
`sha256:be5086fc57acfa0a…`, all **188** constraint pins matched with none
missing, fast tier 288 passed / 16 skipped in-image (291 passed / 13 skipped on
the host), zero `__pycache__` under `/opt/dicon_serve`, all five gates true. It
supersedes job **`2733`** (2026-08-21: 221 s, 2,357,747,514 B, 13 layers, digest
`sha256:7b2ffee9e78a7f05…`, 138 passed / 15 skipped) — **not because anything
was wrong with `2733`'s build mechanism**, but because the image it published
was **security-stale**: built 2026-08-21 02:43, before both SR-020 (the auth
fence, landed 2026-08-21 21:40) and SR-092 (credential-file delivery, landed
2026-08-22 11:35), so its `/v1/metadata` carried no `auth_configured` key at
all and job `2874` measured it answering an unauthenticated request with a
plain **200**. Full account in [`../docs/OPEN_ITEMS.md`](../docs/OPEN_ITEMS.md).
Job `2733` in turn superseded job **`2457`** (2026-08-19: 220 s, 2,357,684,848 B,
13 layers, digest `sha256:10b923ba168c6ab2…`, 111 passed / 13 skipped), which
was authoritative until SR-014/SR-086 changed the `ENV` block and the
console-script target. Quote `2892`'s figures and no others: the numbers
printed here before `2457` (job `2452`: 274 s, 2.197 GiB, 12 layers) predate the
licence `COPY`, the `.dockerignore` fix and the NeMo-layer index revert, and
were superseded then.

Building is network- and CPU-heavy, so never run it on the shared login node.
Use a compute node or external CI, and first check what the rootless runtime
there actually provides:

```bash
srun --cpus-per-task=8 bash -c 'grep $USER /etc/subuid; ls -d /run/user/$(id -u); unshare -U -r id'
```

Compute nodes here return no `/etc/subuid` line and no `/run/user/$UID`, but
`unshare -U -r id` succeeds, so podman works in rootless *single mapping* mode.
Two consequences, both already handled in the sbatch: layer extraction needs
`--storage-opt overlay.ignore_chown_errors=true`, and containers cannot start as
the image's UID 1000, so verification runs pass `--user 0`. Do not work around
missing user namespaces with privileged containers.

**Never put the podman graphroot on `/home3` from a compute node.** `/home3`
is a local `ext4` filesystem on the login node but `10.200.0.254:/home3` over
`nfs4` on the compute nodes, and with an NFS-backed store `podman info` and
`podman unshare id` hang indefinitely. Pass a node-local `--root` **and** a
node-local `--runroot`, both under `$TMPDIR`. Do **not** reach for
`/run/user/$UID` here: as the preceding paragraph says, it does not exist on
these compute nodes. (`/run/user/$UID` is the right runroot on a normal
systemd-logind host; it just is not available on this cluster.)
`slurm/build_container.sbatch` no longer trusts `$TMPDIR` blindly — it resolves
it, refuses to run if the result is on a network filesystem or under a shared
home tree, and prints the filesystem type it accepted. The consequence is that
the resulting image lives on that node's local disk only — which is why the
sbatch also writes a portable OCI archive.

## Lay out the model volume

```
/srv/models/
├── se_dicon_int8/            # built by scripts/build_prequant_artifact.py
│   ├── manifest.json
│   ├── model_config.yaml
│   ├── model_int8.pt
│   └── tokenizer/
├── sortformer.nemo           # fp32 Nemotron-3-Diarization
└── hf/                       # optional HF cache for non-explicit lookup
```

Build the artifact once from the source checkout in a PyTorch `2.6.0+cpu`
environment matching the image. Do not build it with the similarly named local
conda environment without checking `torch.__version__`: the historical
artifact there used `2.6.0+cu124` and is intentionally rejected by the CPU
image. The production image omits build/evaluation scripts:

```bash
python scripts/build_prequant_artifact.py \
    --nemo /srv/models/se_dicon.nemo --out /srv/models/se_dicon_int8
```

On this cluster, `sbatch slurm/build_cpu_artifact.sbatch` creates an isolated
CPU-wheel environment and performs a paired transcript/timestamp equivalence
gate. Job `617810` passed that gate; its versioned, hash-verified result is under
`/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810`.

## Run the network service

```bash
token="Bearer $(openssl rand -hex 16)"      # keep it; clients present it verbatim
podman run --rm \
    --userns=keep-id \
    -v /srv/models:/models:ro \
    --cpuset-cpus 0-15 \
    -p 127.0.0.1:8000:8000 \
    -e DICON_HOST=0.0.0.0 \
    -e DICON_AUTH_HEADER="$token" \
    -e DICON_HEAT4_ARTIFACT=/models/heat4_int8 \
    -e DICON_SORTFORMER_NEMO=/models/sortformer.nemo \
    -e DICON_THREADS=16 \
    dicon-serve:1.1.0
```

This serves the default HEAT4 engine, one session per worker; build
`heat4_int8/` as the top-level README's "Run the service" shows. For the
`dicon` rollback, the only engine serving TS-ASR, replace the artifact line
with `-e DICON_ASR_ENGINE=dicon -e DICON_PREQUANT_ARTIFACT=/models/se_dicon_int8`.

```bash
DICON_AUTHORIZATION="$token" python scripts/client.py sample.wav --mode mt_asr
```

**`DICON_HOST` and `DICON_AUTH_HEADER` are a pair, and `-p` is why.** The server
binds `127.0.0.1` by default. Under bridge networking that is the *container's*
own loopback, not the host's, so a published port maps to nothing: the client
gets `connection refused`, and there is no error and no log line to explain it.
`DICON_HOST=0.0.0.0` puts the listener on the container's external interface —
and a non-loopback bind **refuses to start** without `DICON_AUTH_HEADER`,
because `_authorize()` is a complete no-op while that is unset. Publishing on
`127.0.0.1:8000:8000` keeps the port off the host's other interfaces as well;
widen it only behind a gateway that terminates TLS and enforces identity.

Drop both flags if you do not publish a port at all — with `--network=none` or
no `-p`, the defaults already confine the listener to the container's netns.
`DICON_AUTH_DISABLED=1` skips the startup refusal for a throwaway local
container on a routable bind; it does not disable a credential that *is* set,
and it makes the worker log an `error`-level `auth.disabled_on_routable_bind`
event on every start. Do not use it on anything a second machine can reach.

**Where the credential ends up.** `-e` puts it in the container's environment,
so it is readable through `docker inspect`, `podman inspect` and
`/proc/<pid>/environ` for anyone who can run those. That is acceptable for a
developer box and is *not* a production issuance story — see
`docs/OPEN_ITEMS.md` for the SR-021 precondition.

`--userns=keep-id` maps your host UID straight through, so bind-mounted files
are readable without chowning anything. Without it, rootless podman maps the
container's UID 1000 to some other host UID and read-only mounts of
your own files can come back permission-denied.

`--cpuset-cpus` matters, and it is the *orchestrator's* half of the job. The
entrypoint selects whole physical cores from the container's own cgroup cpuset
and pins to them before torch loads (SR-014), but it can only narrow within its
allowance — it cannot partition a host. Without a cpuset every container sees
every host CPU, so two co-located workers would both pick cores `0..W-1` and
collide. Pin each worker to its own core range and set `DICON_THREADS` to the
number of **whole physical cores** in that range; the entrypoint then sets
`OMP_NUM_THREADS` and `MKL_NUM_THREADS` to match, and aborts rather than
starting narrow if the range cannot supply the width. `DICON_CPU_PIN=off`
disables the selection entirely.

Or use Compose after arranging the two model paths shown above. `compose.yaml`
sets `DICON_HOST=0.0.0.0` itself and publishes on the host's loopback, so the
only thing it needs from you is the credential — it fails fast with a message
rather than starting open:

```bash
token="Bearer $(openssl rand -hex 16)"      # keep it; clients present it verbatim
DICON_MODEL_ROOT=/srv/models DICON_CPUSET=0-15 \
  DICON_AUTH_HEADER="$token" docker compose up --build
```

### Running with `--read-only`

`--read-only` works, but only with two cache redirections and a `/tmp` tmpfs
big enough for the checkpoint. This is what `deploy/azure/cloud-init.yaml:106-107`
now passes, and what `slurm/smoke_container.sbatch`'s production arm gates on:

```bash
--read-only \
--tmpfs /tmp:rw,noexec,nosuid,mode=1777,size=768m \
-e NUMBA_CACHE_DIR=/tmp/numba-cache \
-e MPLCONFIGDIR=/tmp/matplotlib
```

**`NUMBA_CACHE_DIR` is the load-bearing one.** NeMo's mel preprocessor imports
`librosa.filters`, which pulls in `@numba.jit(cache=True)` modules. Numba tries
five cache locators in order (`numba/core/caching.py:376-382`); the two that
would otherwise apply both write-probe their directory, and both `site-packages`
and `$HOME` are read-only here, so numba ends up with *no* locator and
**raises** rather than degrading to no caching. `UserProvidedCacheLocator` is
tried first and its only condition is a non-empty `NUMBA_CACHE_DIR`, so setting
it sidesteps the whole search. Without it: container exit code 3, `/ready` never
reached (Slurm job `2509`, arm 2). Pre-warming `__pycache__` at build time does
**not** help — the locator is chosen before any read/write distinction exists.

**`size=768m` is the other half.** NeMo's `restore_from` untars the whole
`sortformer.nemo` into `TMPDIR` on every start; the extracted tree is
471,356,465 B (449.5 MiB), so the default 256 MB tmpfs cannot hold it. `size=`
is a cap, not a reservation, so the headroom costs nothing until it is used. Do
not shrink `--memory 6g` to compensate: peak charge during the diarizer restore
is around 3.94 GB with this tmpfs live.

`MPLCONFIGDIR` is cosmetic — matplotlib already falls back to a temporary
directory successfully. It only silences a warning.

## Smoke-test the published image on the cluster

`slurm/smoke_container.sbatch` is the proof that the **entrypoint runs**, not
just that the image builds: it hash-checks the published OCI archive, loads it,
starts the service, and drives one real MT WebSocket session with
`scripts/client.py` from the **host** (`scripts/` is not in the production
target, so the client cannot come from inside the image).

```bash
ROOT=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/container_smoke
mkdir -p "$ROOT"
sbatch --export=ALL,TMPDIR=/tmp,DICON_SMOKE_ROOT="$ROOT" slurm/smoke_container.sbatch
```

It runs **three gated arms**: arm 1 is the image with no container hardening
(is the *image* sound?), the `prod` arm re-runs it under
`deploy/azure/cloud-init.yaml`'s flags — `--read-only`, the `/tmp` tmpfs, the
two cache redirections above, and production's full `DICON_MAX_*` admission set
(is the *run command* sound?) — and a third `uid1000` arm re-runs the `prod`
flags again as the image's real, unprivileged `USER 1000` (is the *image*
runnable at all as a non-root user?), skipped rather than failed on a node
without `crun`. It writes `result.json` with three run-level gates, nine for
arm 1, nine `prod_`-prefixed, and — when the `uid1000` arm runs — up to fifteen
`uid1000_`-prefixed, for **up to 36 gates total**; three of those fifteen
(`uid1000_credential_file_read`, `uid1000_unauthenticated_401`,
`uid1000_second_credential_ok`) arm themselves only against an image whose
`/v1/metadata` carries an `auth_configured` key, i.e. one built after SR-020 and
SR-092 (job `2892` onward; unarmed against job `2733`'s image, 33 gates there).
`result.json` derives `complete` from every gate that armed and exits non-zero
if any is false. Arm 1 keeps the unsuffixed `metadata.json` / `client.jsonl` /
`server.log` filenames; the production and uid1000 arms write `-prod` /
`-uid1000` variants. Overridable inputs: `DICON_SMOKE_ARCHIVE`,
`DICON_SMOKE_IMAGE`, `DICON_SMOKE_ARTIFACT`, `DICON_SMOKE_STATE_SHA`,
`DICON_SMOKE_SORTFORMER`, `DICON_SMOKE_WAV`, `DICON_SMOKE_WAV_SECONDS`,
`DICON_SMOKE_PYTHON`.

Three things about it are deliberate and easy to get wrong:

- **`--user 0` for arms 1 and prod; an explicit id map for the third arm.**
  Compute nodes here have no `/etc/subuid` range, so rootless podman is in
  single-mapping mode and a plain `--user 1000` fails (`cannot setgid to
  unmapped gid 1000`). That is *not* the same as uid 1000 being unreachable,
  which this file claimed until 2026-08-22. Single mapping supplies exactly
  **one** id; it does not dictate which container id that one is spent on.
  `--runtime crun --uidmap 1000:0:1 --gidmap 2000:0:1 --user 1000:2000` spends
  it on container 1000/2000 instead of on container root, and job `2876`
  measured `uid=1000(serve) gid=2000(2000)` inside the real image, and reads
  `CapEff`/`CapPrm` back out of PID 1 in the live container — both
  `0000000000000000`, gated as `uid1000_no_capabilities`. `--user 0` can never
  demonstrate that: container root holds `CAP_DAC_OVERRIDE` and satisfies every
  permission check vacuously. `runc` refuses the mapping outright ("user
  namespaces enabled, but no mapping found for uid 0"); `crun` accepts it. The
  `uid1000` arm runs exactly this, behind a probe that records a skip where
  `crun` is absent. Against an image built after SR-020/SR-092 (job `2892`
  onward), the same arm also mounts a fixture credential file and gates three
  more things: job `2893` (2026-08-22) measured the credential read
  (`auth_configured: true`), a real `401` with no credential presented, and a
  `200` with only the file's second line presented — the first time SR-092's
  file has been read inside any container. **Caveat, and it matters:** with one
  mapped id every host file the container sees is owned by the *same* container
  uid the process runs as, so any file the arm reads succeeds through OWNER
  bits. It proves nothing about production's `--group-add 2000` read of a
  `0640 root:dicon` file through *supplementary* group bits — that needs a host
  with more than one mapped id.
- **No `--cpuset-cpus`, `--memory` or `--cpus`.** This is RHEL 8 with cgroup v1,
  where rootless podman cannot enforce any of them; passing them would look like
  a pinned run that it is not. The Slurm step's own cpuset confines the tree —
  which means the entrypoint's core selection *is* exercised, from a real
  narrowed mask, just one imposed by Slurm rather than by `--cpuset-cpus`. The
  identical code path runs either way (`sched_getaffinity` plus sysfs
  topology), but `docker --cpuset-cpus` on cgroup v2 stays unproven.
- **`-e DICON_HOST=127.0.0.1` on top of `--network=host`.** `_authorize()` is a
  no-op without `DICON_AUTH_HEADER`, so the listener is pinned to the compute
  node's loopback. Since SR-020 that is also `server.py`'s default, and a
  non-loopback `DICON_HOST` without a credential refuses to start, so the flag
  is now explicit rather than corrective.

Both models are staged onto node-local disk first: `prequant.py` loads the
1.1 GB state with `mmap=True`, and `/home3` is NFS from the compute nodes.

**It is a functional proof and nothing else.** The clip is 32.79 s, well under
the 120 s that any capacity claim requires, so `result.json` carries no RTF,
lag or sessions-per-host figure and labels its timings as diagnostics. It also
gates that a transcript comes back, never that it is correct.

## Verify the image

```bash
# Tests live only in the explicit development target.
podman build --target development -t dicon-serve-dev:1.1.0 -f docker/Dockerfile .
podman run --rm --entrypoint python dicon-serve-dev:1.1.0 -m pytest tests/ -q

# the real end-to-end suite needs the checkpoint and an audio file
podman run --rm --userns=keep-id \
    -v /srv/models:/models:ro -v "$PWD/audio":/audio:ro \
    -e DICON_RUN_SLOW=1 \
    -e DICON_NEMO_PATH=/models/se_dicon.nemo \
    -e DICON_TEST_WAV=/audio/meeting.wav \
    --entrypoint python dicon-serve-dev:1.1.0 -m pytest tests/ -q
```

## Licence notices in the image

`LICENSE` (Apache-2.0, our code) and `NOTICE` (upstream attribution) are copied
into the image at **`/usr/share/doc/dicon-serve/`**:

```bash
podman run --rm --user 0 --entrypoint ls dicon-serve:1.1.0 -l /usr/share/doc/dicon-serve
podman run --rm --user 0 --entrypoint cat dicon-serve:1.1.0 /usr/share/doc/dicon-serve/NOTICE
```

Both the `production` and `development` targets contain them. `NOTICE` names
TS-ASR-Whisper (DiCoW / SE-DiCoW) and NeMo as the Apache-2.0 upstreams and lists
the files in this repository that are modified derivatives of each, and it
carries `Licensed by NVIDIA Corporation under the NVIDIA Open Model License` for
`nemotron-speech-streaming-en-0.6b`, `Nemotron-3-Diarization` and
the `SE-DiCoN-en` derivative. Do not publish an image or a source package
without them — see [`../docs/LICENSING.md`](../docs/LICENSING.md) §7.

The `COPY` sits after every pip layer on purpose, so rewording a notice
rebuilds only that tiny layer and the `RUN useradd` layer that follows it, never
the multi-GB pip layers. It is **not** the last instruction in the Dockerfile —
`RUN useradd`, `USER 1000`, `STOPSIGNAL` and `ENTRYPOINT` all come after it, and
the `development` stage adds three more. Note that `.dockerignore` excludes
`docs/`; the two notice files live at the repository root and are unaffected.

## Notes and gotchas

**Base image is bullseye, not bookworm — deliberately.** Bookworm's glibc 2.36
creates threads with the `clone3` syscall, which the seccomp profiles shipped
with podman ≤ 3.2 and docker ≤ 20.10 block. Every threaded process inside such
an image dies with `RuntimeError: can't start new thread`. Bullseye's glibc 2.31
uses `clone` and works on old and new runtimes alike. If your runtime is
current you may switch the base — but do **not** work around it with
`--security-opt seccomp=unconfined`.

**No apt layer.** `soundfile` ≥ 0.12 bundles libsndfile and the torch wheel
bundles libgomp, so the image needs no system packages at all. That also
sidesteps `dpkg` failing under rootless podman on older kernels.

**CPU-only torch, on the torch layer only.** The Dockerfile installs torch and
torchaudio from `download.pytorch.org/whl/cpu`; the default index would pull
~2.5 GB of CUDA libraries the image can never use. That index is deliberately
**not** applied to the NeMo layer. It is not a torch-only mirror — it also
carries `numpy` and `setuptools`, both of which the NeMo layer installs — so
making it that layer's primary `--index-url` would silently move the wheel
files for most of ~180 packages to a different host. `constraints-linux-py310.txt`
now carries a `--hash=sha256:...` per pin, which auto-enables pip's
hash-checking mode GLOBALLY the moment `PIP_CONSTRAINT`/`PIP_BUILD_CONSTRAINT`
point at it — not something the `--require-hashes` flags on the torch/NeMo
`RUN` lines turn on (those are left in as assertions that fail loudly if the
file's hashes are ever removed; the real switch is the hashed file itself,
confirmed the hard way by job `2997`, which failed on a line that had no
`--require-hashes` flag at all). A substituted file from either index now
fails the build instead of being silently accepted; a wrong hash fails with
"THESE PACKAGES DO NOT MATCH THE HASHES". Two lines that resolve nothing this
file covers — the final `pip install --no-deps .` of the local source tree,
and the development stage's `pytest` install — clear both variables for
themselves, because hash-checking mode can never be satisfied for a local
directory or for a package the file doesn't pin; see
[`../docs/OPEN_ITEMS.md`](../docs/OPEN_ITEMS.md) for exactly what is and is
not hash-verified, and `scripts/generate_hashed_constraints.py` to
regenerate the file after any version pin changes.

**`.dockerignore` patterns are path patterns, not `.gitignore` patterns.** They
match the whole path relative to the context root and are not re-applied inside
each directory, so `__pycache__/` excludes only the one at the repository root.
Anything that can appear at depth must be written `**/name`. Getting this wrong
baked 68 host `__pycache__` entries — including bytecode from Python 3.9 and
3.11 — into the shipped image, and `COPY` preserves mtimes, so those `.pyc`
files validate and execute inside the container in preference to the copied
source. The sbatch now asserts the image is clean from the inside and fails the
job if it is not.

**The correctness-critical versions are pinned.** CPU-only torch and torchaudio
are pinned together; the quantized artifact format is tied to that torch
version, and `tests/test_nemo_api_pin.py` is tied to the exact NeMo commit.
Changing either `ARG` means rebuilding the artifact and re-running the pin test.
The Python 3.10/Linux transitive resolution is captured in the repository lock
generated from Slurm job `617787`; job `617788` successfully re-resolved all
188 packages under those constraints. Deploy the externally validated image by
immutable digest rather than rebuilding a tag during rollout.

Before stopping a worker, call `POST /v1/admin/drain`. The bundled Azure
systemd unit does this over loopback, waits for the bounded drain, and then gives
the container a short final stop grace. Remote drain callers must authenticate.

Artifact restoration is **18.7 s**. The measured service reached readiness in
**30.4 s** after exercising ordinary MT, target enrollment, and prefilled
Sortformer paths. Start containers ahead of traffic; do not autoscale on demand. See
[`../docs/DEPLOYMENT.md`](../docs/DEPLOYMENT.md#5-operational-rules).

## Service ownership

The image entrypoint is `dicon-serve-api` — `dicon_serve.service.entrypoint:main`,
which pins whole physical cores from the container's own cgroup cpuset and only
then imports the service and torch (SR-014). It does not `exec`, so the process
keeps PID 1 and `STOPSIGNAL SIGTERM`, uvicorn's signal handlers and the 45 s
drain are unchanged. It reads no argv: `docker run <image> --wav x.wav` starts
the **service** and ignores the arguments. Uvicorn runs one process and the
service creates one dedicated model-owner thread; HTTP/WebSocket handlers never
touch mutable model state. Scale with separately pinned containers, not
Uvicorn's `--workers`, so each model copy has an explicit core and memory
budget. The shipped ceilings are four MT sessions or one TS session per 16
physical cores; eight MT sessions was the measured saturation edge. Historical
24/16 figures are ASR batch-row measurements only.
