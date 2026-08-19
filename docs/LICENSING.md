# Licensing determination

Reviewed 2026-08-19 against the terms as published on that date. This is an
engineering read of the licences, not legal advice; the conclusions are strong
enough to build on, and the one genuinely open item is called out in §6.

This document is the redistribution review `OPEN_ITEMS.md` used to be blocked
on. **Serving this pipeline as a commercial API is permitted.** The obligations
are attribution and notice, not permission — and as of SR-007 the notices ship,
in the repository and inside the image at `/usr/share/doc/dicon-serve/`.

## 1. `nvidia/nemotron-speech-streaming-en-0.6b` — ASR backbone

Licence tag `other` / `nvidia-open-model-license`, governed by the
[NVIDIA Open Model License Agreement][noml]. The model card states plainly:
*"This model is ready for commercial/non-commercial use."*

The grant is *perpetual, worldwide, non-exclusive, no-charge, royalty-free* and
includes the right to reproduce, prepare derivative models, and **sell, offer
for sale and distribute** the model. There is no user cap, no revenue cap, and
no field-of-use restriction that touches speech transcription.

## 2. `nvidia/diar_streaming_sortformer_4spk-v2.1` — diarizer

Same licence: tag `other`, `license_name: nvidia-open-model-license`. The card
carries no geography or use-case restriction beyond the agreement itself. Its
stated limits are technical (four speakers, English, streaming-only), not legal.

## 3. FDDT and the enrollment block

Ported from [TS-ASR-Whisper][tsasr] (DiCoW / SE-DiCoW, BUT Speech@FIT), which
states: *"Source codes in this repository are licensed under the Apache License
2.0."* Apache-2.0 permits commercial use and SaaS. It requires that we ship the
licence text and mark the files we changed.

## 4. NeMo

Apache-2.0 framework source, pinned at commit `8cad3a63`. Same obligations as
§3. The NeMo *checkpoints* are separate — those are §1 and §2.

## 5. This repository and the SE-DiCoN-en checkpoint

Both are ours to licence. `SE-DiCoN-en` is a **Derivative Model** of §1 under
the agreement's definition (*"works based on the Model"*), so it inherits the
attribution duty in §7 below — but §3.3 of the agreement lets us set our own
terms for the derivative, so we are not forced to open-source it.

Serving output is unencumbered either way: *"NVIDIA claims no ownership rights
in outputs. You are responsible for outputs and their subsequent uses."*
Customer transcripts are the customer's.

## 6. The one open item: fine-tuning corpus provenance

Every licence above clears the *code and weights*. What is not yet written down
is which corpora `SE-DiCoN-en` was **trained** on, and under what terms. The
docs here record evaluation sets — LibriSpeechMix, Libri2Mix, AMI, NOTSOFAR —
and their terms differ: LibriSpeech and AMI are CC-BY-4.0 and fine for
commercial use, while NOTSOFAR-1 carries Microsoft's own dataset terms that
must be read before a model trained on it is monetised.

Evaluating on a restricted corpus is not the same act as training on it. Confirm
against the DiCoNe training manifests which sets fed the fine-tune, and record
the answer here. **This is the only licensing item that can still block launch.**

### The NOTSOFAR-1 position is an ASSUMPTION, not a finding

On 2026-08-19 the owner instructed that work proceed on the assumption that
**NOTSOFAR-1 is not part of the SE-DiCoN-en fine-tuning corpus**. That is the
current planning position and it is recorded here so nobody re-litigates it.

It is equally important what this is **not**:

* **The DiCoNe training manifests have not been read.** Nobody has opened them.
* **Nothing has been verified.** No manifest, no training config, no dataset
  listing and no author statement supports the assumption. It rests on the
  owner's recollection alone.
* **It is therefore an owner assumption, not a verified finding**, and it must
  never be restated — in a policy, a contract, a customer answer, a README or
  another doc — as though the provenance had been checked.

**Confirm this against the DiCoNe training manifests before any commercial
launch.** SR-006 stays open until then. This is the one item in the whole
project that could unwind the product *commercially* rather than technically: if
NOTSOFAR-1 did feed the fine-tune, Microsoft's dataset terms govern a model we
intend to monetise, and that is discovered cheapest now and most expensively
after the first paying customer.

## 7. What we must actually do

1. **Done (SR-007).** Ship a text file with distributions and in the service
   image stating:
   `Licensed by NVIDIA Corporation under the NVIDIA Open Model License`
   — `NOTICE` §3, which carries that line for both NVIDIA checkpoints and for
   `SE-DiCoN-en` as a Derivative Model of the first.
2. **Done (SR-007).** Ship the Apache-2.0 licence text and a `NOTICE` naming
   TS-ASR-Whisper and NeMo, marking the files we modified — `LICENSE` and
   `NOTICE` at the repository root. `NOTICE` §1 names
   `dicon_serve/model/fddt.py`, `dicon_serve/model/enrollment.py` and
   `dicon_serve/model/fddt_fused.py` as modified derivatives of TS-ASR-Whisper,
   and §2 names `dicon_serve/model/encoder.py` as a modified derivative of NeMo.
3. **Done (SR-007).** Add a `LICENSE` for our own code — root `LICENSE` is the
   verbatim Apache-2.0 text, `Copyright 2026 Adnan`.

**Where the notices ship.** `docker/Dockerfile` copies both files into the
service image at **`/usr/share/doc/dicon-serve/`** (`/usr/share/doc/dicon-serve/LICENSE`
and `/usr/share/doc/dicon-serve/NOTICE`), in both the `production` and
`development` targets. The `COPY` is deliberately the last content instruction
so editing a notice does not invalidate the pip layers. Also documented in
[`../docker/README.md`](../docker/README.md#licence-notices-in-the-image).
Source distributions carry them at the repository root.

Items 4-6 below are standing conditions of use, not one-off deliverables.

4. Do not disable or weaken any safety guardrail in the NVIDIA models without
   substituting equivalent protection — an explicit condition of the grant.
5. Keep use aligned with NVIDIA's Trustworthy AI terms.
6. Note that the grant terminates if we bring an IP infringement claim against
   NVIDIA over the models. Not a practical constraint; worth knowing.

Nothing here requires us to publish source, pay a royalty, or ask NVIDIA's
permission.

[noml]: https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/
[tsasr]: https://github.com/BUTSpeechFIT/TS-ASR-Whisper
