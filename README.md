# dicon_serve — SE-DiCoN-en streaming multi-talker ASR, on CPU

Transcribe a meeting with several people talking at once, **who said what**,
**in real time**, on **CPU only**. No GPU, no VRAM, no cloud call.

Historical SF v2.1 output, two people talking over each other for 33 seconds, 16 cores:

```
$ python -m dicon_serve --wav meeting.wav --nemo-path se_dicon.nemo --quantize

[speaker_0]  (30.4s speech, 81 words)
in a world called middle earth a humble hobbit inherits a powerful ring posed by
the dark lord sauron to control all life joined by loyal friends and brave
warriors rho must journey into the heart of darkness to destroy it in the fires
of nondoom along the way friendship courage and hope battle against evil and
temptation the lord of the rings is a timeless stage of sacrifice destiny and
the fight for good in the face of overwhelming darkness

[speaker_1]  (24.4s speech, 56 words)
often grown guardians growls into a strong she becomes a governess at zero call
and fourth in love with her mysterious employer mister roch but these dark
secret threatens their happiness through heartbreak and resilience jane stays
cool to her morals and solitude just a story of love freedom and the courage to
follow my process

--- 32.8s audio, 2 speaker(s) ---
pipeline RTF   0.338  (faster than real time)
  diarizer     0.181
  ASR          0.157
latency        2.40s algorithmic
memory         3.20 GB resident (peak 7.07 GB)
```

Both speakers overlap for most of those 33 seconds, and each transcript contains
only its own speaker's words — that is the whole point of the system. (Peak RSS
is 7.07 GB here because this run restored the `.nemo` directly; the
pre-quantized artifact peaks at 3.80 GB. Errors like "nondoom" for "Mount Doom"
are the model's, on heavily overlapped audio.)

The performance measurements below are historical SF v2.1 results. N3 capacity,
RTF, accuracy and live latency require fresh validation; only the buffer defaults
have changed in the configuration row.

| | |
|---|---|
| **Real-time factor** | **0.31** for 2 speakers on 16 physical cores |
| **Algorithmic latency** | **800 ms per model input buffer** (N3 + ASR; live latency unmeasured) |
| **Memory** | **2.63 GB** after production load/warm-up; 3.07 GB after one MT session and 3.98 GB at the end of the TS capacity campaign |
| **Measured service capacity** | **4 MT sessions / 1 enrolled TS session** per 16-physical-core worker; historical 24/16 values are component batch rows, not sessions (see [`DEPLOYMENT.md`](docs/DEPLOYMENT.md#3-capacity)) |
| **Measured live admission** | **4 MT or 1 TS session** per 16-physical-core worker; see workload-specific limits below |
| **Accuracy cost of int8** | **+0.04 pp** cpWER against full fp32 |
| **Startup** | **21.1 s** warm-cache service readiness; **63.2 s** in the final capacity campaigns, showing shared-storage sensitivity |
| **Speakers** | up to 4 served per session; N3 retains 8 internal slots |
| **Language** | English |

Measured on a 2019 Xeon Gold 6238R. A 2021 Ice Lake part is ~1.8x faster at
identical precision and accuracy. Full numbers and how they were obtained:
[`docs/PERFORMANCE.md`](docs/PERFORMANCE.md).

The versioned service accepts live PCM over WebSocket and incrementally runs
independent diarizer and ASR clocks. A dedicated model-owner thread batches
Sortformer sessions and ASR speaker rows while the asyncio transport handles
connections. `Pipeline` and the CLI remain compatibility APIs. The service's
whole-file endpoint feeds the same live scheduler, so there is only one live
inference implementation. See [`docs/API.md`](docs/API.md).

MT-ASR emits one stream per admitted Sortformer slot. TS-ASR accepts one clean
enrollment before streaming and uses it to prefill Sortformer's arrival-order
speaker cache. The reserved target slot must then accumulate one second of live
speech before its only ASR row is created. A 40-mixture non-leaky screen measured
90.6% correct locks, 9.4% explicit no-match, and no wrong-speaker/absent accepts;
see [`docs/ACCURACY.md`](docs/ACCURACY.md).

---

## What this is

Two models in a pipeline:

```
audio ──► Nemotron-3 diarizer ──► STNO masks ──► DiCoN encoder + RNNT ──► text
          nvidia/                 4 channels    nemotron-speech-        per
          Nemotron-3-Diarization   per speaker   streaming-en-0.6b       speaker
          fp32                                  + FDDT + enrollment
                                                752.6M, int8
```

The diarizer says *where* each speaker is active. That is turned into a
four-channel **STNO** mask — silence / target / non-target / overlap — which is
injected into **every** encoder layer by an FDDT block, so the ASR transcribes
one target speaker at a time from the *mixed* audio. No source separation, no
per-speaker audio.

TS-ASR accepts one clean **enrollment** recording of at most 12 seconds. Its
features are cross-attended inside the first eight encoder layers of the sole
target row. That is what makes this target-speaker ASR rather than mask-gated
ASR: on fully overlapped speech a *perfect* activity mask still leaves 37.3%
cpWER, because a mask cannot say *who*. Enrollment nearly halves the error on
Libri2Mix (23.47 → 13.13 cpWER in the isolated oracle-mask experiment).

All ready speaker rows go through the encoder in one batched pass. The fp32
path is transcript-identical to separate execution and batching is faster.
Dynamic-int8 activation scales are batch-dependent, however, so the production
int8 path requires paired corpus-level accuracy validation rather than a
bit-identity assertion; see [`docs/ACCURACY.md`](docs/ACCURACY.md).

**This repo does inference only.** No training or datasets are included. Two
targeted profile evaluators record the paired CPU regression protocol; the
general research evaluation harness remains outside this serving package. See
[`docs/DESIGN.md`](docs/DESIGN.md) for what was deliberately left out and why.

## Install

```bash
git clone <this repo> && cd dicon_serve
# Install torch from its CPU index first; PyPI's Linux build pulls CUDA libraries.
pip install --index-url https://download.pytorch.org/whl/cpu \
  torch==2.6.0 torchaudio==2.6.0
pip install -c constraints-linux-py310.txt -r requirements.txt
pip install -e .
```

Or use the container, which needs no conda and applies the same exact
CPython-3.10/Linux transitive constraints plus the pinned NeMo commit:

```bash
podman build -t dicon-serve -f docker/Dockerfile .        # or docker build
podman run --rm -v /srv/models:/models:ro -v $PWD/audio:/audio:ro \
    --cpuset-cpus 0-15 --entrypoint dicon-serve dicon-serve \
    --wav /audio/meeting.wav --prequant-artifact /models/se_dicon_int8 --threads 16
```

See [`docker/README.md`](docker/README.md).

## Get the weights

Two checkpoints, neither shipped in this repo.

```bash
# 1. the ASR: SE-DiCoN-en (3.0 GB)
huggingface-cli download Adnan256/SE-DiCoN-en se_dicon.nemo --local-dir /srv/models

# 2. the diarizer: released N3; found via the pinned HF cache snapshot
huggingface-cli download nvidia/Nemotron-3-Diarization --revision f667ed73aee57d40cc39428eb768b4fd87a0a29e
```

Then either point at the `.nemo` directly, or build the fast-loading artifact
once (recommended for anything long-running). Dynamic-int8 artifacts are tied
to the exact PyTorch build: build the container artifact with PyTorch
`2.6.0+cpu`, matching the production image, rather than a CUDA-enabled conda
environment:

```bash
python scripts/build_prequant_artifact.py \
    --nemo /srv/models/se_dicon.nemo --out /srv/models/se_dicon_int8
```

Current builders record the PyTorch build and SHA-256 for every artifact file;
the network service requires those records and rejects a mismatch or changed
file. The library's compatibility path alone can load a legacy size-only
manifest for measurement reproduction. The cluster reproduction is
`sbatch slurm/build_cpu_artifact.sbatch`.

## Run the service

The service serves the HEAT4 engine by default: released N3 fp32 for up to
eight speakers, recognized four at a time by the HEAT4 ASR in int8, MT only,
one session per worker. Its artifact is a pre-quantized directory built once
from the HEAT4 `.nemo` export, whose adjacent `manifest.json` the build checks
([`docs/research/HEAT4_INTEGRATION.md`](docs/research/HEAT4_INTEGRATION.md)):

```bash
python scripts/build_prequant_artifact.py --heat4 \
    --nemo /srv/models/heat4/heat4.nemo --out /srv/models/heat4_int8
```

Mount it and the released N3 checkpoint, then pin the worker to 16 physical
cores:

```bash
export DICON_HEAT4_ARTIFACT=/srv/models/heat4_int8
export DICON_SORTFORMER_NEMO=/srv/models/sortformer.nemo   # released N3
export DICON_THREADS=16          # worker width in WHOLE PHYSICAL cores
taskset -c 0-15 dicon-serve-api
```

The worker refuses any `DICON_MAX_SESSIONS` but 1. Two workers on one 16-core
host each take 8 cores and `DICON_WORKERS_PER_VM=2`, as the fleet runs.

The previous engine is the rollback, and the only one serving TS-ASR (at most
four speakers). Select it explicitly with its SE-DiCoN artifact:

```bash
export DICON_ASR_ENGINE=dicon
export DICON_PREQUANT_ARTIFACT=/srv/models/se_dicon_int8
export DICON_SORTFORMER_NEMO=/srv/models/sortformer.nemo
export DICON_THREADS=16
taskset -c 0-15 dicon-serve-api
```

`dicon-serve-api` selects `DICON_THREADS` whole physical cores out of whatever
`taskset`/cgroup allowance it was given, pins itself to them, and sets
`OMP_NUM_THREADS`/`MKL_NUM_THREADS` to match — all before torch is imported,
because `OMP_PROC_BIND=close` makes `import torch` collapse the affinity mask.
It aborts rather than running narrow. Leave `DICON_THREADS` unset to derive the
width from the allowance, or set `DICON_CPU_PIN=off` to skip pinning.

`GET /health` checks the process; `GET /ready` becomes successful only after
the worker is loaded and warmed. `GET /metrics` is Prometheus text format and
`GET /v1/metadata` reports protocol, model profile, and limits. Connect to
`/v1/stream` and create the session as the first WebSocket message:

```json
{"type":"session.create","protocol_version":"1.0","mode":"mt_asr","expected_num_speakers":2}
```

Binary WebSocket messages are little-endian signed 16-bit, mono, 16 kHz PCM.
The one-connection handshake is safe behind a multi-worker load balancer; the
legacy POST-then-WebSocket route requires worker affinity.
For TS-ASR, on a worker started with `DICON_ASR_ENGINE=dicon`, use
`"mode":"ts_asr"`, send `enrollment.submit`, then `stream.start`. The runnable client covers both modes:

```bash
python scripts/client.py --url ws://127.0.0.1:8000 --wav meeting.wav \
  --mode mt_asr --expected-num-speakers 2
python scripts/client.py --url ws://127.0.0.1:8000 --wav meeting.wav \
  --mode ts_asr --enrollment alice.wav
```

See [`docs/API.md`](docs/API.md) for schemas, ordering, partial revisions,
errors, overload, cancellation, and completion semantics. `compose.yaml`
provides the local container workflow.

## Use the compatibility CLI

```bash
# mask-only multi-talker transcription
python -m dicon_serve --wav meeting.wav --nemo-path /srv/models/se_dicon.nemo \
    --quantize --threads 16

# fast start from the pre-quantized artifact
python -m dicon_serve --wav meeting.wav --prequant-artifact /srv/models/se_dicon_int8

# single-target compatibility mode; the enrollment pre-fills the target slot
python -m dicon_serve --wav meeting.wav --nemo-path /srv/models/se_dicon.nemo \
    --quantize --diar-mask-mode soft --blank-bias 0.5 \
    --enroll alice=alice.wav

# full JSON: per-word timings, per-stage RTF, memory, the exact config that ran
python -m dicon_serve --wav meeting.wav --prequant-artifact /srv/models/se_dicon_int8 \
    --json out.json
```

The Python whole-file wrapper is retained. It feeds the same bounded live core
in 320 ms chunks and accepts zero or one enrollment recording:

```python
from dicon_serve import Pipeline, PipelineConfig

pipe = Pipeline(PipelineConfig(prequant_artifact="/srv/models/se_dicon_int8",
                               threads=16))
out = pipe.transcribe(audio)               # (N,) float32 @ 16 kHz
for s in out["speakers"]:
    print(s["slot"], s["text"])
```

Audio must be **16 kHz mono float32**. Resample first:
`ffmpeg -i in.wav -ar 16000 -ac 1 out.wav`.

The broad-traffic default remains hard masks with blank bias 0. For meetings,
keep hard masks and use `--blank-bias 0.5`; this was the best current-pipeline
candidate, although its six-session confidence interval still crosses zero.
For enrolled target-speaker ASR, the soft-mask + bias profile above is confirmed
on the current `12:4` CPU int8 pipeline: **17.95% → 14.68% cpWER** (−3.27 pp,
95% CI [−5.29, −1.41]) at unchanged decode time. Enrollment itself should use
the ordinary int8 ASR: it was within +0.307 pp of fp32 (wide CI), 1.43x faster,
and about one sixth the model tensor memory. See
[`docs/CONFIGURATION.md §6`](docs/CONFIGURATION.md#6-choosing-a-configuration)
for the decision table and [`docs/ACCURACY.md`](docs/ACCURACY.md) for metrics.

## Verify it

```bash
pytest tests/                              # lightweight unit/integration tests
# On an HPC system, submit real-model tests and benchmarks through Slurm:
DICON_VALIDATION_ROOT=/persistent/results sbatch slurm/validate_live_scheduler.sbatch
```

Do not run checkpoint tests or benchmarks on a shared login node. The Slurm
scripts write logs and machine-readable JSON to persistent result directories.

## Documentation

| | |
|---|---|
| [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) | every knob, what it costs, and how to set it |
| [`docs/API.md`](docs/API.md) | versioned HTTP/WebSocket protocol and event ordering |
| [`docs/RESEARCH.md`](docs/RESEARCH.md) | current serving-stack and open-source component review |
| [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) | the production config, capacity, VM sizing, operational rules |
| [`docs/AZURE_VALIDATION.md`](docs/AZURE_VALIDATION.md) | the 2026-08-18 cloud/AMD campaign — **read before choosing an Azure SKU** |
| [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) | overload, WebSocket, readiness, performance, and privacy diagnostics |
| [`docs/PERFORMANCE.md`](docs/PERFORMANCE.md) | the full measurement record — RTF, memory, latency, scaling |
| [`docs/ACCURACY.md`](docs/ACCURACY.md) | cpWER and DER numbers, the evaluation protocol, and its caveats |
| [`docs/DESIGN.md`](docs/DESIGN.md) | how the code is arranged and why |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | **what was tried and rejected, with the evidence** — read before changing a default |
| [`docs/OPEN_ITEMS.md`](docs/OPEN_ITEMS.md) | measured limits and proof scope; live work is in the issue queue |
| [`docs/LICENSING.md`](docs/LICENSING.md) | what the model and code licences permit |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) | sequencing and durable rationale; live status is the issue queue |
| [`docs/HISTORY.md`](docs/HISTORY.md) | how these numbers were arrived at, including the mistakes |
| [`docs/archive/`](docs/archive/README.md) | superseded journals, handoffs and session prompts, kept as history |

Sessions, the handoff and the rules for delegating work to other CLI models
live in the workspace repository
[`adnan-azmat/speechrelay-workspace`](https://github.com/adnan-azmat/speechrelay-workspace)
(`../AGENTS.md`, `../docs/HANDOFF.md`, `../docs/DELEGATION.md` from a standard
checkout).

If you are about to change a configuration default, `DECISIONS.md` probably
already has the measurement. Several knobs that look free are not.

## Credit and provenance

* ASR backbone: [`nvidia/nemotron-speech-streaming-en-0.6b`](https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b)
* Diarizer: [`nvidia/Nemotron-3-Diarization`](https://huggingface.co/nvidia/Nemotron-3-Diarization)
* FDDT and the enrollment block are ports from DiCoW / SE-DiCoW (TS-ASR-Whisper)
* Fine-tuned checkpoint: [`Adnan256/SE-DiCoN-en`](https://huggingface.co/Adnan256/SE-DiCoN-en)

The training code, evaluation harness and research history live in the DiCoNe
repository. This repository is the serving extract of branch `cpu_se_dicon_en`,
verified to produce identical transcripts and identical word timings to that
branch on real audio at both fp32 and int8.

**Licensing:** see [`docs/LICENSING.md`](docs/LICENSING.md) for the full
determination. Both NVIDIA checkpoints are under the NVIDIA Open Model License,
which permits royalty-free commercial use and service hosting; FDDT and the
enrollment block derive from TS-ASR-Whisper (DiCoW / SE-DiCoW) and NeMo, both
Apache-2.0. This code is Apache-2.0 — see [`LICENSE`](LICENSE), with upstream
attribution and the list of modified files in [`NOTICE`](NOTICE); the service
image carries both at `/usr/share/doc/dicon-serve/`. One item is still open:
which corpora the fine-tune was trained on.
