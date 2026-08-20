# Licensing determination

Reviewed 2026-08-19 against the terms as published on that date. This is an
engineering read of the licences, not legal advice; the conclusions are strong
enough to build on. §6 (fine-tuning corpus provenance), the last item that was
still open, was closed on 2026-08-20 — commercial use is permitted throughout.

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

## 6. Fine-tuning corpus provenance — CLOSED, and the earlier assumption was wrong

Every licence above clears the *code and weights*. This section covers the
separate question of which corpora `SE-DiCoN-en` was **trained** on, and under
what terms; evaluating on a restricted corpus is not the same act as training
on it.

**Finding, 2026-08-20: NOTSOFAR-1 *is* in the SE-DiCoN-en fine-tuning corpus.**
The owner read the fine-tuning manifest on 2026-08-20 and found NOTSOFAR-1
listed at weight 6, at `se_dicon_ml_v1.yaml:53-54`. That file lives in the
DiCoNe training tree, **outside this repository**, so it cannot be cited from
here; the read is the owner's, on that date, and no agent has verified it in
this repo.

**This refutes the position recorded from 2026-08-19 to 2026-08-20**, which was
that NOTSOFAR-1 was *absent* from the fine-tune. That was an owner assumption
resting on recollection, it was labelled as an assumption, and reading the
source overturned it. It is kept on the record here because the failure mode —
a plausible recollection propagating through five documents until someone opened
the file — is the thing to avoid, not the conclusion.

**Verdict: commercial use is permitted. What is owed is attribution.**
NOTSOFAR-1 is licensed **CC BY 4.0**, verified from the dataset's `DATA_LICENSE`
and the `LICENSE.txt` shipped with the data on Hugging Face. CC BY 4.0 grants
commercial use of the licensed material and of adaptations, so a model trained
on it may be monetised; the condition is attribution of the source, not
Microsoft's permission. The obligation this creates is tracked in §7 —
`NOTICE` (shipped) and the `Adnan256/SE-DiCoN-en` model card (outstanding,
SR-084).

**A full corpus-by-corpus listing was not produced and will not be.** The other
sets these docs name — LibriSpeechMix, Libri2Mix, AMI — appear here as
*evaluation* sets; the 2026-08-19 review recorded LibriSpeech and AMI as
CC BY 4.0, and nothing has been checked beyond that. Whether they also fed the
fine-tune is **not established** and is not being pursued: the owner has
directed that corpus and model licence questions are **not to be investigated
further** and are **not a launch blocker** (`DECISIONS.md`, "Owner decisions —
product and programme"). Do not reopen it, and do not restate the unchecked
corpora as cleared.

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
4. **Half done — `NOTICE` yes, model card no (SR-084).** CC BY 4.0 obliges us to
   attribute NOTSOFAR-1 wherever the fine-tuned model is distributed. `NOTICE`
   §4 now carries it (Microsoft's NOTSOFAR-1 Meeting Transcription dataset,
   CC BY 4.0, <https://creativecommons.org/licenses/by/4.0/>). It ships in the
   repository now, and **build job `2733` (2026-08-21) is that next build** —
   the image copy at `/usr/share/doc/dicon-serve/NOTICE` now carries §4. (The
   superseded job-2457 image predates the edit and does not.) Verified in the
   artefact, not asserted: layer `baee3af592f3…` of `dicon-serve-2733.oci.tar`
   holds `usr/share/doc/dicon-serve/{LICENSE,NOTICE}` and that `NOTICE` names
   NOTSOFAR-1. **Still
   outstanding: the Hugging Face
   model card for `Adnan256/SE-DiCoN-en` does not carry the attribution.** That
   is where a downstream user of the weights actually looks, and it is a real
   obligation, not a formality — ticket **SR-084**.

**Where the notices ship.** `docker/Dockerfile` copies both files into the
service image at **`/usr/share/doc/dicon-serve/`** (`/usr/share/doc/dicon-serve/LICENSE`
and `/usr/share/doc/dicon-serve/NOTICE`), in both the `production` and
`development` targets. The `COPY` is deliberately the last content instruction
so editing a notice does not invalidate the pip layers. Also documented in
[`../docker/README.md`](../docker/README.md#licence-notices-in-the-image).
Source distributions carry them at the repository root.

Items 5-7 below are standing conditions of use, not one-off deliverables.

5. Do not disable or weaken any safety guardrail in the NVIDIA models without
   substituting equivalent protection — an explicit condition of the grant.
6. Keep use aligned with NVIDIA's Trustworthy AI terms.
7. Note that the grant terminates if we bring an IP infringement claim against
   NVIDIA over the models. Not a practical constraint; worth knowing.

Nothing here requires us to publish source, pay a royalty, or ask NVIDIA's
permission.

[noml]: https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/
[tsasr]: https://github.com/BUTSpeechFIT/TS-ASR-Whisper
