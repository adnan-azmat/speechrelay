# Running dicon_serve in a container

The image is plain OCI and is intended for either `podman` or `docker`. The
Dockerfile and deployment manifests pass static validation, but this HPC site's
rootless runtime cannot execute even the first build layer because subordinate
UID/GID mappings and `setgroups` are disabled. Build and smoke-test the image
on CI or a compute/build host with a working OCI runtime before deployment.

## Build

```bash
cd dicon_serve
podman build -t dicon-serve:1.1.0 -f docker/Dockerfile .
```

Weights are **not** baked in; they are separately licensed and mounted at
runtime. Image size and build duration must be recorded by the external image
build, because the current image could not be built on this cluster.

Building is network- and CPU-heavy, so never run it on the shared login node.
Use an approved compute/build node or external CI, and first check that rootless
podman actually works there. It needs a
`/etc/subuid` range for your user and a `/run/user/$UID` runtime directory, and
compute nodes often have neither even when the login node does:

```bash
srun --cpus-per-task=8 bash -c 'grep $USER /etc/subuid && ls -d /run/user/$(id -u)'
```

If that check fails, stop and use a correctly provisioned build host. Do not
work around missing user namespaces with privileged containers. Rootless podman
normally keeps its store under `~/.local/share/containers`, so an image built on
a suitable node may be visible elsewhere when the home directory is shared.

## Lay out the model volume

```
/srv/models/
├── se_dicon_int8/            # built by scripts/build_prequant_artifact.py
│   ├── manifest.json
│   ├── model_config.yaml
│   ├── model_int8.pt
│   └── tokenizer/
├── sortformer.nemo           # fp32 diar_streaming_sortformer_4spk-v2.1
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
podman run --rm \
    --userns=keep-id \
    -v /srv/models:/models:ro \
    --cpuset-cpus 0-15 \
    -p 8000:8000 \
    -e DICON_PREQUANT_ARTIFACT=/models/se_dicon_int8 \
    -e DICON_SORTFORMER_NEMO=/models/sortformer.nemo \
    -e DICON_THREADS=16 \
    dicon-serve:1.1.0
```

`--userns=keep-id` maps your host UID straight through, so bind-mounted files
are readable without chowning anything. Without it, rootless podman maps the
container's UID 1000 to some other host UID and read-only mounts of
your own files can come back permission-denied.

`--cpuset-cpus` matters. One worker wants **16 physical cores**; two unpinned
workers on the same host will fight over them and both miss real time. Pin each
worker to its own core range and keep `--threads` equal to the range size.

Or use Compose after arranging the two model paths shown above:

```bash
DICON_MODEL_ROOT=/srv/models DICON_CPUSET=0-15 docker compose up --build
```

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
`nemotron-speech-streaming-en-0.6b`, `diar_streaming_sortformer_4spk-v2.1` and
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

**CPU-only torch.** The Dockerfile installs from
`download.pytorch.org/whl/cpu`; the default index would pull ~2.5 GB of CUDA
libraries the image can never use.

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

The image entrypoint is `dicon-serve-api`. Uvicorn runs one process and the
service creates one dedicated model-owner thread; HTTP/WebSocket handlers never
touch mutable model state. Scale with separately pinned containers, not
Uvicorn's `--workers`, so each model copy has an explicit core and memory
budget. The shipped ceilings are four MT sessions or one TS session per 16
physical cores; eight MT sessions was the measured saturation edge. Historical
24/16 figures are ASR batch-row measurements only.
