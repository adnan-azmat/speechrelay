# dicon_serve — CPU-only streaming multi-talker ASR.
#
# Build with an OCI runtime that supports user namespaces on its build host:
#   podman build -t dicon-serve:1.1.0 -f docker/Dockerfile .
#
# Run. Two flags are load-bearing and easy to leave off:
#   * -e DICON_HOST=0.0.0.0 — the server binds 127.0.0.1 by default, which
#     inside a bridge netns is the CONTAINER's loopback, so a published port
#     maps to nothing and every client gets "connection refused".
#   * -e DICON_AUTH_HEADER — a non-loopback bind refuses to start without one,
#     because _authorize() is a no-op while it is unset. Publish -p on the
#     host's loopback too unless the network in front of the port is trusted.
#
#   token="Bearer $(openssl rand -hex 16)"      # keep it; the client presents it
#   podman run --rm \
#       -v /srv/models:/models:ro -v "$PWD/audio":/audio:ro \
#       --cpuset-cpus 0-15 \
#       -p 127.0.0.1:8000:8000 \
#       -e DICON_HOST=0.0.0.0 -e DICON_AUTH_HEADER="$token" \
#       -e DICON_PREQUANT_ARTIFACT=/models/se_dicon_int8 \
#       -e DICON_SORTFORMER_NEMO=/models/sortformer.nemo dicon-serve:1.1.0
#
# Without a published port, leave both off: the defaults bind the container's
# own loopback and nothing outside the netns can reach it.
#
# See docker/README.md for volumes, CPU pinning, rootless notes, and where the
# credential ends up (it is visible in `docker inspect`).

# bullseye, not bookworm, on purpose. Bookworm ships glibc 2.36, whose thread
# creation uses the clone3 syscall; seccomp profiles shipped with older
# container runtimes (podman <= 3.2, docker <= 20.10) block it, and every
# threaded process inside the image then dies with "can't start new thread".
# Bullseye's glibc 2.31 uses clone and works everywhere. Switch to bookworm
# only if your runtime's seccomp profile is new enough — do NOT reach for
# `--security-opt seccomp=unconfined` instead.
# --platform is not optional. The digest below is a multi-arch OCI index
# (amd64, arm/v7, arm64/v8, 386); without an explicit platform an arm64
# builder silently produces an arm64 image, and the int8 artifact is
# FBGEMM-packed x86 — it cannot load there. See CLAUDE.md invariant 8 and
# docs/AZURE_VALIDATION.md ("Arm64 SKUs remain ruled out").
FROM --platform=linux/amd64 docker.io/library/python:3.10-slim-bullseye@sha256:f1fb49e4d5501ac93d0ca519fb7ee6250842245aba8612926a46a0832a1ed089 AS runtime

# SOURCE_DATE_EPOCH, not just --timestamp (SR-004, #12, 2026-08-23, measured
# on jobs 2998/2999). --timestamp (slurm/build_container.sbatch) normalises
# the image manifest's created time and every layer's file mtimes, and it
# works — 10 of 14 layers came back byte-identical across two builds of the
# same commit. The other 4 are exactly the 4 `pip install` layers, and every
# differing byte inside them was a `.pyc`: CPython's default (TIMESTAMP)
# invalidation mode embeds the SOURCE file's mtime and size in the .pyc
# HEADER, which is written the moment `pip install` compiles it, before
# --timestamp normalises anything at layer-commit time — --timestamp cannot
# reach inside a file it didn't write. Setting SOURCE_DATE_EPOCH switches
# CPython to PEP 552 hash-based (CHECKED_HASH) invalidation instead
# (py_compile._get_default_invalidation_mode() reads this exact env var, and
# pip's own site-packages precompile — pip/_internal/operations/install/wheel.py,
# `compileall.compile_file(path, force=True, quiet=True)` — passes no
# invalidation_mode of its own, so it inherits that default), which hashes
# the SOURCE CONTENT instead of embedding its mtime. Verified locally before
# relying on it: compiling the same unchanged source at two different mtimes
# produced two different .pyc hashes without this variable, and identical
# hashes with it set. ARG, not ENV, deliberately — it must not leak into the
# running container (confirmed: an ARG declared in a stage is visible to
# that stage's own RUN steps as a shell variable, but does NOT carry across
# a FROM into a later stage without being redeclared there — see the second
# declaration in the `development` stage below). slurm/build_container.sbatch
# passes the same `--build-arg SOURCE_DATE_EPOCH=<source commit epoch>` used
# for `--timestamp`, so both mechanisms share one source of truth.
ARG SOURCE_DATE_EPOCH

# PYTHONHASHSEED=0, for the same reason and discovered the same way (jobs
# 3004/3005: SOURCE_DATE_EPOCH fixed the .pyc HEADER — same source mtime
# now hashes identically — but two builds of the identical commit still
# differed, down to 30 `.pyc` files instead of the original 409. Byte-diffing
# one (typing.cpython-310.pyc) showed an identical 16-byte header and a
# difference starting at offset 33085, deep in the code object body: a
# frozenset/set literal's element order, which follows CPython's per-process
# randomised string hashing (PYTHONHASHSEED, randomised by default since
# Python 3.3, unrelated to SOURCE_DATE_EPOCH). Verified locally: compiling
# a module with a frozenset literal in two separate interpreter processes
# produced two different .pyc hashes with only SOURCE_DATE_EPOCH set, and
# identical hashes with PYTHONHASHSEED=0 added.
#
# ARG here too, and for a SHARPER reason than SOURCE_DATE_EPOCH: a
# persistent `ENV PYTHONHASHSEED=0` would disable hash randomisation at
# RUNTIME for a network-facing service, which is a hash-flooding DoS
# hardening regression, not just a cosmetic leak. Confirmed after each
# build below that `PYTHONHASHSEED` does not appear in the production
# image's `Config.Env`.
ARG PYTHONHASHSEED

COPY constraints-linux-py310.txt /tmp/constraints-linux-py310.txt
COPY pip-bootstrap-requirements.txt /tmp/pip-bootstrap-requirements.txt

# --constraint as a FLAG does not reach the PEP 517 isolated build environments
# that `pip install .` and the NeMo sdist create; only an environment variable
# does. Without one the pinned setuptools==83.0.0 is ignored and every build
# picks up whatever setuptools is current, which defeats reproducibility.
#
# Both variables are set on purpose. PIP_CONSTRAINT still covers build
# dependencies in pip 26.1, but pip warns that it will stop doing so and that
# pip 26.2 enforces the change; PIP_BUILD_CONSTRAINT is the named replacement.
# Setting both keeps isolated build envs pinned across that transition.
#
# IMPORTANT, learned the hard way (job 2997, 2026-08-23): the moment
# constraints-linux-py310.txt carries even one --hash, pip's hash-checking
# mode is auto-enabled for EVERY install that can see this file via
# PIP_CONSTRAINT/PIP_BUILD_CONSTRAINT — pip's own error text says so
# verbatim ("it turns on automatically when any package has a hash"), and it
# is a global, all-or-nothing switch, not something scoped to the
# requirements that actually need it. It is NOT the `--require-hashes` flags
# below that turn hashing on for the torch/NeMo/pip-bootstrap layers — those
# are redundant, deliberately: they assert "and I expect this to already be
# true" so a future change that strips the constraints file's hashes fails
# loudly here instead of silently reverting to `==`-only pinning. The two
# layers that broke from this (production stage `pip install --no-deps .` of
# the local source tree, and the development stage's `pytest` install) have
# no relation to anything hashed and cannot be hash-checked (a local
# directory has no distribution file to hash; pytest and its transitive deps
# are not in this file at all) — both clear PIP_CONSTRAINT/PIP_BUILD_CONSTRAINT
# for just that one command, at the RUN line itself. The PEP 517 build
# environments this comment used to worry about turned out fine in practice
# (job 2997 built NeMo's, antlr4's, sox's, kaldi-python-io's, docopt's and
# wget's sdists to wheels with no complaint) even though `wheel` has no hash
# anywhere — apparently that resolution path does not trip the same
# auto-enable rule. Treat that as observed, not proven safe in general; see
# docs/OPEN_ITEMS.md for exactly what is and is not hash-verified.
#
# pip itself is not one of the 196 pins in constraints-linux-py310.txt (its
# own upgrade has to run before that file's constraints govern anything), so
# it is hashed in a separate one-line file instead: see
# pip-bootstrap-requirements.txt.
# PIP_NO_CACHE_DIR is here for the SAME reason as the two above: the
# `--no-cache-dir` FLAG on every RUN below is a parent-process flag, and PEP
# 517 isolated build-env subprocesses never see it, so they happily write
# pip's HTTP cache into the image (SR-004, #12, 2026-08-23).
#
# Measured, not assumed. Comparing jobs 3008/3009 (same node08, same HEAD
# 06878e4, same source_timestamp, both complete=true) left 6 differing files:
# 1 .pyc in layer 7, and 5 `root/.cache/pip/http-v2/...` entries — 2 in layer
# 8, 3 in layer 11.
#
# The DISTRIBUTION of the cache files that are PRESENT is what names the
# cause: 4 in layer 8 (the NeMo sdist) and 5 in layer 11 (the local-package
# sdist), and ZERO in the wheel-only layers 6 and 7. Only layers that run a
# PEP 517 build carry any cache at all. A flag that reached the build
# subprocess would have suppressed these the same way it suppresses the
# wheel layers' cache.
#
# This is also a plain hygiene defect independent of reproducibility: an HTTP
# download cache has no business in a 2.2 GiB shipped image.
ENV PIP_CONSTRAINT=/tmp/constraints-linux-py310.txt \
    PIP_BUILD_CONSTRAINT=/tmp/constraints-linux-py310.txt \
    PIP_NO_CACHE_DIR=1

# No apt layer, deliberately. The two native libraries this needs are already
# inside the wheels: `soundfile` >= 0.12 bundles libsndfile, and the torch
# wheel bundles libgomp. Skipping apt keeps the image ~200 MB smaller and
# avoids dpkg failing under rootless podman on older kernels.

# The base image's pip is too old to parse the PyTorch index's wheel metadata
# ("inconsistent Name: expected 'typing-extensions'"). Upgrade it first.
# -r, not a bare "pip==26.1.2": --require-hashes only reads hashes out of a
# requirements/constraint file, never off a bare CLI --hash flag (verified:
# pip 26.1.2 rejects "no such option: --hash" when passed directly).
RUN pip install --no-cache-dir --upgrade \
        --require-hashes \
        -r /tmp/pip-bootstrap-requirements.txt

# CPU-only torch. The default index would pull the CUDA build: ~2.5 GB of
# libraries this image can never use.
ARG TORCH_VERSION=2.6.0
RUN pip install --no-cache-dir \
        --require-hashes \
        --constraint /tmp/constraints-linux-py310.txt \
        --index-url https://download.pytorch.org/whl/cpu \
        --extra-index-url https://pypi.org/simple \
        "torch==${TORCH_VERSION}" "torchaudio==${TORCH_VERSION}"

# NeMo's ASR extra, pinned to an exact commit.
#
# 2.8.0rc0 was never published to PyPI, and this is not a version we may drift
# from: tests/test_nemo_api_pin.py hashes the source of six NeMo internals that
# dicon_serve/model/encoder.py reimplements. Installed from the GitHub source
# tarball rather than `git+https://` so the image needs no git binary.
ARG NEMO_COMMIT=8cad3a635a36782cb91571edcb4d1c4ec07b836e
# Deliberately NO PyTorch index on this layer. It was briefly added here on the
# theory that "a NeMo dependency triggering a torch reinstall would fail with
# no matching distribution", and that was reverted: with torch==2.6.0+cpu in
# the constraints file, any requirement that would force a different torch is a
# hard resolution error whether or not the index is reachable, so the flag
# bought nothing. What it did buy was risk — download.pytorch.org/whl/cpu is
# not a torch-only mirror. It also carries numpy and setuptools (2.5.2 and
# 78.1.0 at the time of writing), both of which this layer installs, so making
# it the PRIMARY --index-url silently moves the wheel FILES for up to ~180
# packages to a different host. constraints-linux-py310.txt now carries a
# --hash per pin, which auto-enables pip's hash-checking mode for this whole
# install (see the ENV block above for why that is automatic, not something
# the `--require-hashes` flag below turns on) — a substituted file from
# either index now fails with "THESE PACKAGES DO NOT MATCH THE HASHES"
# instead of being silently accepted. The PyTorch index still has no reason
# to be here. Keep it on the torch layer only.
#
# The direct-URL requirement's own #sha256= fragment is its hash under
# hash-checking mode; a --hash= line in the constraints file would NOT be
# consulted for it (constraints only carry hashes for name==version pins
# resolved against an index, and this package is not one — see
# scripts/generate_hashed_constraints.py's SKIP_NAMES). Computed from the
# actual archive bytes at the pinned commit, not asserted:
#   curl -sL https://github.com/NVIDIA/NeMo/archive/${NEMO_COMMIT}.tar.gz | sha256sum
# The other six packages on this line keep getting their hashes from
# --constraint, same as before: verified locally (a real venv, not --dry-run)
# that this exact command, under hash-checking mode, resolves this layer's
# full transitive closure — including packages this layer doesn't name
# directly (torch's own dependents, NeMo's ~180-package extra) — with every
# hash satisfied and torch/torchaudio correctly NOT redownloaded (they were
# already installed by the layer above).
RUN pip install --no-cache-dir \
        --require-hashes \
        --constraint /tmp/constraints-linux-py310.txt \
        "nemo_toolkit[asr] @ https://github.com/NVIDIA/NeMo/archive/${NEMO_COMMIT}.tar.gz#sha256=491f50f441c4097b95417a93286171a9fc92582acca71c7492d00d500247f9f0" \
        "numpy==1.26.4" \
        "omegaconf==2.3.0" \
        "soundfile==0.13.1" \
        "fastapi==0.139.0" \
        "uvicorn==0.50.2" \
        "websockets==16.0" \
        "azure-data-tables==12.7.0" \
        "azure-identity==1.25.3"
# The two azure packages (SR-099, #67): TableKeyStore imports them lazily, and
# they must be NAMED on an install line to enter the image — a constraints-file
# pin alone installs nothing, and build_container.sbatch's gate
# `no_constraints_absent_from_image` fails if a pinned package is not installed.
# Their full transitive closure is hash-pinned in constraints-linux-py310.txt,
# so hash-checking mode governs them exactly like everything else on this line.
# Plain PyPI only (no torch index on this layer), which is where their wheels
# were hashed. Reachability of the import is all this buys: TableKeyStore
# remains unverified against real Azure Table Storage.

WORKDIR /opt/dicon_serve
COPY pyproject.toml README.md ./
COPY dicon_serve ./dicon_serve
# --no-deps: everything is already installed above at pinned versions, and we
# do not want pip re-resolving NeMo's tree at image-build time.
#
# PIP_CONSTRAINT/PIP_BUILD_CONSTRAINT are cleared for this one RUN, and that
# is load-bearing, not cosmetic. pip enables hash-checking mode automatically
# the moment ANY requirement it can see carries a hash — the pip 26.1.2 error
# text says so verbatim ("it turns on automatically when any package has a
# hash") — and it does not matter that this install passes no --require-hashes
# flag of its own: the two ENV vars above are still globally set and point at
# constraints-linux-py310.txt, which now has 195 hashed pins, so hash-checking
# mode was ALREADY on for this line before this fix (job 2997, 2026-08-23,
# failed here: "Can't verify hashes for these file:// requirements because
# they point to directories"). `--require-hashes` on the earlier RUN lines in
# this file is consequently not what turns hashing on — it never was; the
# hashed constraints file is what does that, globally, the moment it's
# populated. Those flags only assert "and I expect it to be on here." A local
# source directory has no fixed distribution file to hash in the first place,
# so hash-checking cannot be satisfied here no matter what: clear both
# variables for just this command. Safe precisely because --no-deps means
# nothing is resolved or downloaded here, so clearing the constraints
# constrains nothing that was doing work.
#
# `python -B`, not `python`: the WORKDIR is /opt/dicon_serve, so this import
# resolves `dicon_serve` from the COPYd source tree next to it and, without
# -B, writes /opt/dicon_serve/dicon_serve/**/__pycache__ into this layer.
# PYTHONDONTWRITEBYTECODE is only set further down (it must not suppress the
# .pyc that pip precompiles into site-packages, which is what keeps container
# start-up fast). -B scopes the suppression to this one command, so the layer
# stays free of build-time bytecode without touching site-packages.
RUN PIP_CONSTRAINT= PIP_BUILD_CONSTRAINT= pip install --no-cache-dir --no-deps . \
    && python -B -c "import dicon_serve, soundfile, torch; print('ok', torch.__version__)"

# Serving defaults.
#
# OMP_NUM_THREADS / MKL_NUM_THREADS are a floor, not the operating value: the
# `dicon-serve-api` entrypoint (dicon_serve/service/entrypoint.py) overwrites
# all three of DICON_THREADS, OMP_NUM_THREADS and MKL_NUM_THREADS with the
# number of whole physical cores it actually pinned, before torch is imported.
# They are kept here so a direct `python -m dicon_serve.service.server` run and
# any tooling that reads them still see a sane value.
#
# OMP_PROC_BIND=close is why the entrypoint exists. Under it, `import torch`
# collapses the process affinity mask to ONE cpu and the mask cannot be widened
# again (measured; docs/DECISIONS.md, SR-014). All pinning therefore has to
# happen before the first torch import.
#
# NUMBA_CACHE_DIR / MPLCONFIGDIR are what make `--read-only` work (SR-086).
# librosa carries @numba.jit(cache=True) functions and numba's locator search
# (numba/core/caching.py:376-382) picks UserProvidedCacheLocator FIRST when
# NUMBA_CACHE_DIR is non-empty; the locators it would otherwise pick both
# write-probe their directory, and both site-packages and $HOME are read-only
# under production's run command, so with no locator numba RAISES rather than
# skipping the cache (measured: smoke job 2509, arm 2 died on exactly this).
# MPLCONFIGDIR is cosmetic — matplotlib already falls back to a tempdir — and
# only removes the warning. Baking them in means the run command no longer has
# to remember them. Both point into /tmp, which production mounts as a tmpfs.
# See docs/CONFIGURATION.md §5.
ENV OMP_NUM_THREADS=16 \
    MKL_NUM_THREADS=16 \
    OMP_PROC_BIND=close \
    OMP_PLACES=cores \
    KMP_BLOCKTIME=1 \
    TOKENIZERS_PARALLELISM=false \
    HF_HOME=/models/hf \
    HF_HUB_OFFLINE=1 \
    NUMBA_CACHE_DIR=/tmp/numba-cache \
    MPLCONFIGDIR=/tmp/matplotlib \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Weights are mounted, never baked in: they are 3.5 GB and separately licensed.
VOLUME ["/models"]

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=120s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=2)"]

# Licence notices. Apache-2.0 §4(a), §4(b) and §4(d), and the NVIDIA Open Model
# License attribution, all have to travel with the image, not just with the
# repo. Placed after every pip layer so rewording a notice rebuilds only this
# tiny layer and the `useradd` layer below it, never the multi-GB pip layers.
# It is not the last instruction in the file: `RUN useradd` follows.
# Documented path: /usr/share/doc/dicon-serve/ (see docker/README.md and
# docs/LICENSING.md §7). Not under docs/, which .dockerignore excludes.
COPY LICENSE NOTICE /usr/share/doc/dicon-serve/

# Rootless-friendly: an unprivileged UID, and nothing in the image needs to be
# written at runtime. With `--userns=keep-id` podman maps your host UID straight
# through, which is what makes bind-mounted audio readable without chowning it.
RUN useradd --create-home --uid 1000 serve
USER 1000

STOPSIGNAL SIGTERM
# `dicon-serve-api` is dicon_serve.service.entrypoint:main, NOT server:main. It
# selects and pins whole physical cores from this container's own cgroup cpuset
# and only then imports the service (and torch). It does not exec, so this
# process keeps PID 1 and STOPSIGNAL/drain behaviour is unchanged. The
# entrypoint reads no argv: `docker run <image> foo` starts the service and
# ignores `foo`.
ENTRYPOINT ["dicon-serve-api"]

# Explicit local/CI target. The default final stage below contains neither
# evaluation scripts nor pytest.
FROM runtime AS development
# Redeclared, not inherited: an ARG's value does not cross a FROM into a new
# stage on its own (verified locally with a throwaway two-stage Dockerfile) —
# only ENV values baked into the filesystem/image config survive that
# boundary. This stage's own `pip install` below writes .pyc files too and
# needs the same hash-based invalidation as the `runtime` stage's installs.
ARG SOURCE_DATE_EPOCH
ARG PYTHONHASHSEED
USER 0
COPY scripts ./scripts
COPY tests ./tests
# PIP_CONSTRAINT/PIP_BUILD_CONSTRAINT are still set (ENV persists from the
# `runtime` stage this FROMs) and constraints-linux-py310.txt now carries 195
# hashes, which auto-enables pip's hash-checking mode for every install that
# can see it — including this one, even though nothing on this line asks for
# it. pytest and its transitive deps (iniconfig, pluggy, exceptiongroup,
# tomli, ...) are not in that file at all (this is a dev/CI-only convenience
# install, deliberately out of hash-pinning's scope — see
# docs/OPEN_ITEMS.md), so hash-checking mode would fail here exactly like it
# failed on the production stage's local-source install (job 2997,
# 2026-08-23): clear both variables for this one command.
RUN PIP_CONSTRAINT= PIP_BUILD_CONSTRAINT= pip install --no-cache-dir "pytest==9.1.1"
USER 1000

FROM runtime AS production
