# dicon_serve — SE-DiCoN-en streaming multi-talker ASR, on CPU

Transcribe a meeting with several people talking at once, **who said what**,
**in real time**, on **CPU only**. No GPU, no VRAM, no cloud call.

```
$ python -m dicon_serve --wav meeting.wav --nemo-path se_dicon.nemo --quantize

[speaker_0]  (18.4s speech, 61 words)
a humble hobbit inherits a powerful ring posed by the dark lord sauron ...

[speaker_1]  (11.2s speech, 38 words)
it is a truth universally acknowledged that a single man in possession ...

--- 33.0s audio, 2 speaker(s) ---
pipeline RTF   0.308  (faster than real time)
  diarizer     0.167
  ASR          0.141
latency        2.40s algorithmic
memory         2.93 GB resident
```

| | |
|---|---|
| **Real-time factor** | **0.31** for 2 speakers on 16 physical cores |
| **Algorithmic latency** | **2.40 s** (1.28 s diarizer + 1.12 s ASR) |
| **Memory** | **2.2 GB** idle, ~2.9 GB serving, +50 MB per stream |
| **Capacity** | **24 concurrent streams** per 16-core worker (≈12 two-speaker sessions) |
| **Accuracy cost of int8** | **+0.04 pp** cpWER against full fp32 |
| **Cold start** | 32 s, or **18.7 s** from a pre-quantized artifact |
| **Speakers** | up to 4 per session (the diarizer's slot limit) |
| **Language** | English |

Measured on a 2019 Xeon Gold 6238R. A 2021 Ice Lake part is ~1.8x faster at
identical precision and accuracy. Full numbers and how they were obtained:
[`docs/PERFORMANCE.md`](docs/PERFORMANCE.md).

---

## What this is

Two models in a pipeline:

```
audio ──► streaming Sortformer ──► STNO masks ──► DiCoN encoder + RNNT ──► text
          (nvidia/diar_streaming_    4 channels    (nemotron-speech-        per
           sortformer_4spk-v2.1)     per speaker    streaming-en-0.6b        speaker
           117.7M, fp32                             + FDDT + enrollment)
                                                    752.6M, int8
```

The diarizer says *where* each speaker is active. That is turned into a
four-channel **STNO** mask — silence / target / non-target / overlap — which is
injected into **every** encoder layer by an FDDT block, so the ASR transcribes
one target speaker at a time from the *mixed* audio. No source separation, no
per-speaker audio.

Optionally, up to 12 s of clean **enrollment** audio per speaker is
cross-attended inside the first eight encoder layers. That is what makes this
target-speaker ASR rather than mask-gated ASR: on fully overlapped speech a
*perfect* activity mask still leaves 37.3% cpWER, because a mask cannot say
*who*. Enrollment nearly halves the error on Libri2Mix (23.47 → 13.13 cpWER).

All the speakers of one session go through the encoder in **one batched pass**,
which is bit-identical to running them separately and 1.45x faster.

**This repo does inference only.** No training, no datasets, no evaluation
harness. See [`docs/DESIGN.md`](docs/DESIGN.md) for what was deliberately left
out and why.

## Install

```bash
git clone <this repo> && cd dicon_serve
pip install -r requirements.txt        # torch 2.6 + NeMo 2.8.0rc0, CPU wheels are fine
pip install -e .
```

Or use the container, which needs no conda and pins everything:

```bash
podman build -t dicon-serve -f docker/Dockerfile .        # or docker build
podman run --rm -v /srv/models:/models:ro -v $PWD/audio:/audio:ro \
    --cpuset-cpus 0-15 dicon-serve \
    --wav /audio/meeting.wav --prequant-artifact /models/se_dicon_int8 --threads 16
```

See [`docker/README.md`](docker/README.md).

## Get the weights

Two checkpoints, neither shipped in this repo.

```bash
# 1. the ASR: SE-DiCoN-en (3.0 GB)
huggingface-cli download Adnan256/SE-DiCoN-en se_dicon.nemo --local-dir /srv/models

# 2. the diarizer: streaming Sortformer (471 MB); found via the HF cache
huggingface-cli download nvidia/diar_streaming_sortformer_4spk-v2.1
```

Then either point at the `.nemo` directly, or build the fast-loading artifact
once (recommended for anything long-running):

```bash
python scripts/build_prequant_artifact.py \
    --nemo /srv/models/se_dicon.nemo --out /srv/models/se_dicon_int8
```

## Use it

```bash
# mask-only multi-talker transcription
python -m dicon_serve --wav meeting.wav --nemo-path /srv/models/se_dicon.nemo \
    --quantize --threads 16

# fast start from the pre-quantized artifact
python -m dicon_serve --wav meeting.wav --prequant-artifact /srv/models/se_dicon_int8

# target-speaker mode: condition each stream on that speaker's enrollment audio
python -m dicon_serve --wav meeting.wav --nemo-path /srv/models/se_dicon.nemo \
    --quantize --enroll alice=alice.wav --enroll bob=bob.wav

# full JSON: per-word timings, per-stage RTF, memory, the exact config that ran
python -m dicon_serve --wav meeting.wav --prequant-artifact /srv/models/se_dicon_int8 \
    --json out.json
```

From Python:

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

## Verify it on your machine

```bash
pytest tests/                              # fast unit tests, seconds
DICON_RUN_SLOW=1 pytest tests/             # the real checkpoint, ~10 min, CPU only
python scripts/benchmark.py --wav meeting.wav --prequant-artifact /srv/models/se_dicon_int8 \
    --quantize --capacity 8 16 24 32
```

The slow suite asserts every property the optimizations claim: mask alignment
against real encoder forwards, FDDT fusion exact to one float32 ULP, batching
bit-identical to per-speaker decoding, live buffers bounded, int8 leaving the
decode loop in fp32. **Run it once on any host that will serve traffic.**

## Documentation

| | |
|---|---|
| [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) | every knob, what it costs, and how to set it |
| [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) | the production config, capacity, VM sizing, operational rules |
| [`docs/PERFORMANCE.md`](docs/PERFORMANCE.md) | the full measurement record — RTF, memory, latency, scaling |
| [`docs/ACCURACY.md`](docs/ACCURACY.md) | cpWER and DER numbers, the evaluation protocol, and its caveats |
| [`docs/DESIGN.md`](docs/DESIGN.md) | how the code is arranged and why |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | **what was tried and rejected, with the evidence** — read before changing a default |
| [`docs/OPEN_ITEMS.md`](docs/OPEN_ITEMS.md) | known limits and what to do next |
| [`docs/HISTORY.md`](docs/HISTORY.md) | how these numbers were arrived at, including the mistakes |

If you are about to change a configuration default, `DECISIONS.md` probably
already has the measurement. Several knobs that look free are not.

## Credit and provenance

* ASR backbone: [`nvidia/nemotron-speech-streaming-en-0.6b`](https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b)
* Diarizer: [`nvidia/diar_streaming_sortformer_4spk-v2.1`](https://huggingface.co/nvidia/diar_streaming_sortformer_4spk-v2.1)
* FDDT and the enrollment block are ports from DiCoW / SE-DiCoW (TS-ASR-Whisper)
* Fine-tuned checkpoint: [`Adnan256/SE-DiCoN-en`](https://huggingface.co/Adnan256/SE-DiCoN-en)

The training code, evaluation harness and research history live in the DiCoNe
repository. This repository is the serving extract of branch `cpu_se_dicon_en`,
verified to produce identical transcripts and identical word timings to that
branch on real audio at both fp32 and int8.

**Licensing:** no licence is asserted for this code yet — it inherits whatever
the DiCoNe project settles on. The two model checkpoints carry their own
licences (NVIDIA's on Hugging Face); read them before redistributing weights.
FDDT and the enrollment block derive from TS-ASR-Whisper (DiCoW / SE-DiCoW).
