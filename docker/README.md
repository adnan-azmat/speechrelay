# Running dicon_serve in a container

The image is plain OCI — `podman` and `docker` both work. **Rootless podman is
the tested path**, because it needs no admin rights and nothing here wants
privileges.

## Build

```bash
cd dicon_serve
podman build -t dicon-serve:1.0.0 -f docker/Dockerfile .
```

**2.35 GB**, mostly torch and NeMo. Weights are **not** baked in — they are
3.5 GB and separately licensed. The build takes 15–25 minutes, nearly all of it
downloading wheels.

Building is network- and CPU-heavy, so on a cluster prefer a compute node —
**but check first that rootless podman actually works there.** It needs a
`/etc/subuid` range for your user and a `/run/user/$UID` runtime directory, and
compute nodes often have neither even when the login node does:

```bash
srun --cpus-per-task=8 bash -c 'grep $USER /etc/subuid && ls -d /run/user/$(id -u)'
```

If that fails, build on the login node under `nice -n 15`; the build is mostly
network wait. Rootless podman keeps its store under
`~/.local/share/containers`, so an image built anywhere is visible on any node
that shares your home directory.

## Lay out the model volume

```
/srv/models/
├── se_dicon_int8/            # built by scripts/build_prequant_artifact.py
│   ├── manifest.json
│   ├── model_config.yaml
│   ├── model_int8.pt
│   └── tokenizer/
└── hf/                       # HF_HOME; holds the diarizer checkpoint
    └── hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/...
```

Build the artifact once on the host (or in the container with the `.nemo`
mounted):

```bash
podman run --rm -v /srv/models:/models \
    --entrypoint python dicon-serve:1.0.0 \
    scripts/build_prequant_artifact.py \
        --nemo /models/se_dicon.nemo --out /models/se_dicon_int8
```

## Run

```bash
podman run --rm \
    --userns=keep-id \
    -v /srv/models:/models:ro \
    -v "$PWD/audio":/audio:ro \
    --cpuset-cpus 0-15 \
    dicon-serve:1.0.0 \
        --wav /audio/meeting.wav \
        --prequant-artifact /models/se_dicon_int8 \
        --threads 16
```

`--userns=keep-id` maps your host UID straight through, so bind-mounted files
are readable without chowning anything. Without it, rootless podman maps the
container's UID 1000 to some other host UID and read-only mounts of
your own files can come back permission-denied.

`--cpuset-cpus` matters. One worker wants **16 physical cores**; two unpinned
workers on the same host will fight over them and both miss real time. Pin each
worker to its own core range and keep `--threads` equal to the range size.

Writing JSON out needs a writable mount:

```bash
podman run --rm --userns=keep-id \
    -v /srv/models:/models:ro -v "$PWD/audio":/audio:ro -v "$PWD/out":/out \
    --cpuset-cpus 0-15 dicon-serve:1.0.0 \
        --wav /audio/meeting.wav --prequant-artifact /models/se_dicon_int8 \
        --json /out/meeting.json
```

## Verify the image

```bash
# the unit tests need nothing mounted (20 pass, 11 slow ones skip)
podman run --rm --entrypoint python dicon-serve:1.0.0 -m pytest tests/ -q

# the real end-to-end suite needs the checkpoint and an audio file
podman run --rm --userns=keep-id \
    -v /srv/models:/models:ro -v "$PWD/audio":/audio:ro \
    -e DICON_RUN_SLOW=1 \
    -e DICON_NEMO_PATH=/models/se_dicon.nemo \
    -e DICON_TEST_WAV=/audio/meeting.wav \
    --entrypoint python dicon-serve:1.0.0 -m pytest tests/ -q
```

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

**The correctness-critical versions are pinned.** The quantized artifact format
is tied to the torch version, and `tests/test_nemo_api_pin.py` is tied to the
exact NeMo commit. Changing either `ARG` means rebuilding the artifact and
re-running the pin test; ordinary transitive utilities are still range-resolved.

**Cold start is 18.7 s** from the artifact. Start containers ahead of traffic;
do not autoscale on demand. See
[`../docs/DEPLOYMENT.md`](../docs/DEPLOYMENT.md#5-operational-rules).

## Long-running service

The image's entrypoint is the one-shot CLI. For a service, keep the process
alive and reuse the loaded `Pipeline` — loading is the expensive part:

```python
from dicon_serve import Pipeline, PipelineConfig

PIPE = Pipeline(PipelineConfig(prequant_artifact="/models/se_dicon_int8",
                               threads=16))       # 18.7 s, once

def handle(audio):                                 # 0.31 RTF, forever
    return PIPE.transcribe(audio)
```

`Pipeline` is **not** thread-safe — it holds mask and enrollment state on the
model. One pipeline per worker process. The 24-row figure is an ASR batch-width
measurement, not an admission-control limit for this one-session API; see the
capacity caveat in [`../docs/DEPLOYMENT.md`](../docs/DEPLOYMENT.md#3-capacity).
