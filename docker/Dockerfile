# dicon_serve — CPU-only streaming multi-talker ASR.
#
# Build with an OCI runtime that supports user namespaces on its build host:
#   podman build -t dicon-serve:1.1.0 -f docker/Dockerfile .
#
# Run:
#   podman run --rm \
#       -v /srv/models:/models:ro -v "$PWD/audio":/audio:ro \
#       --cpuset-cpus 0-15 \
#       -p 8000:8000 -e DICON_PREQUANT_ARTIFACT=/models/se_dicon_int8 \
#       -e DICON_SORTFORMER_NEMO=/models/sortformer.nemo dicon-serve:1.1.0
#
# See docker/README.md for volumes, CPU pinning and rootless notes.

# bullseye, not bookworm, on purpose. Bookworm ships glibc 2.36, whose thread
# creation uses the clone3 syscall; seccomp profiles shipped with older
# container runtimes (podman <= 3.2, docker <= 20.10) block it, and every
# threaded process inside the image then dies with "can't start new thread".
# Bullseye's glibc 2.31 uses clone and works everywhere. Switch to bookworm
# only if your runtime's seccomp profile is new enough — do NOT reach for
# `--security-opt seccomp=unconfined` instead.
FROM docker.io/library/python:3.10-slim-bullseye@sha256:f1fb49e4d5501ac93d0ca519fb7ee6250842245aba8612926a46a0832a1ed089 AS runtime

COPY constraints-linux-py310.txt /tmp/constraints-linux-py310.txt

# No apt layer, deliberately. The two native libraries this needs are already
# inside the wheels: `soundfile` >= 0.12 bundles libsndfile, and the torch
# wheel bundles libgomp. Skipping apt keeps the image ~200 MB smaller and
# avoids dpkg failing under rootless podman on older kernels.

# The base image's pip is too old to parse the PyTorch index's wheel metadata
# ("inconsistent Name: expected 'typing-extensions'"). Upgrade it first.
RUN pip install --no-cache-dir --upgrade "pip==26.1.2"

# CPU-only torch. The default index would pull the CUDA build: ~2.5 GB of
# libraries this image can never use.
ARG TORCH_VERSION=2.6.0
RUN pip install --no-cache-dir \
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
RUN pip install --no-cache-dir \
        --constraint /tmp/constraints-linux-py310.txt \
        "nemo_toolkit[asr] @ https://github.com/NVIDIA/NeMo/archive/${NEMO_COMMIT}.tar.gz" \
        "numpy==1.26.4" \
        "omegaconf==2.3.0" \
        "soundfile==0.13.1" \
        "fastapi==0.139.0" \
        "uvicorn==0.50.2" \
        "websockets==16.0"

WORKDIR /opt/dicon_serve
COPY pyproject.toml README.md ./
COPY dicon_serve ./dicon_serve
# --no-deps: everything is already installed above at pinned versions, and we
# do not want pip re-resolving NeMo's tree at image-build time.
RUN pip install --no-cache-dir --no-deps . \
    && python -c "import dicon_serve, soundfile, torch; print('ok', torch.__version__)"

# Serving defaults. Threads are overridden per run with --threads; keep these in
# step with it, or the OpenMP pool and torch disagree about how many workers
# exist. See docs/CONFIGURATION.md §5.
ENV OMP_NUM_THREADS=16 \
    MKL_NUM_THREADS=16 \
    OMP_PROC_BIND=close \
    OMP_PLACES=cores \
    KMP_BLOCKTIME=1 \
    TOKENIZERS_PARALLELISM=false \
    HF_HOME=/models/hf \
    HF_HUB_OFFLINE=1 \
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
ENTRYPOINT ["dicon-serve-api"]

# Explicit local/CI target. The default final stage below contains neither
# evaluation scripts nor pytest.
FROM runtime AS development
USER 0
COPY scripts ./scripts
COPY tests ./tests
RUN pip install --no-cache-dir "pytest==9.1.1"
USER 1000

FROM runtime AS production
