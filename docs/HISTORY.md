# How these numbers were arrived at

Condensed from the CPU inference campaign (2026-08-02/03) on the DiCoNe branch
`cpu_se_dicon_en`. Kept because the corrections are more useful than the
results: each one is a way of being wrong that will happen again.

**The question:** can SE-DiCoN-en run streaming multi-talker ASR in near real
time on CPU only, and how cheaply?

**The answer:** yes. RTF 0.671 → 0.31, RAM 7.05 GB → 2.9 GB, at +0.04 pp cpWER.

---

## What happened, in order

**1. The baseline was already faster than real time.** The pipeline ran on CPU
unmodified — every stage device-parametric, no `.cuda()`, no autocast, no
flash-attention, no `torch.compile` anywhere. RTF 0.671, 6.89 GB. One of its
three ASR streams was a spurious diarizer slot that burned 0.136 RTF to emit
zero words.

**2. The shape of the problem.** A streaming step pushes only 14 encoder frames
through 750M parameters, so it is dominated by fixed per-step cost. First
speaker ~152 ms, each additional one 10–20 ms. N sequential streamers pay the
fixed cost N times.

**3. Batching the speakers.** Bit-exact (WER 0.0000, identical word timings),
1.45x faster, *less* memory. Pure win.

**4. The diarizer: cadence, not precision.** Quantizing Sortformer gave no
speedup, which ruled out weight bandwidth. Sweeping the cadence confirmed it:
ms/step is flat (132–148 ms) whatever the chunk covers. 12:4 instead of the
shipped 6:7 — 1.9x faster *and* better DER.

**5. Precision.** On a Xeon with VNNI but no AVX512-BF16 and no AMX, int8 is
the only reduced precision that is real. bf16 is 4x slower than fp32, fp16 is
1502x slower, fp8 cannot execute at all. The cause is *which kernel torch
dispatches*, not conversion overhead — manually upconverting and calling the
fp32 kernel costs 1.1x.

**6. A real evaluation campaign.** A frozen 12-dataset, 53-session, 2.48-hour
master subset; oracle arms × 5 precisions plus a 3×3 diarizer × ASR factorial
plus DER; 210 SLURM tasks. Result: ASR int8 costs +0.04 pp end to end, diarizer
int8 costs +0.58 pp for no speed. Interaction −0.06 pp — the components are
independent and additive.

**7. Memory: the 7 GB was mostly dead heap.** `.nemo` restore deserializes the
full fp32 state dict alongside the model; glibc never returns those pages. One
`malloc_trim(0)` reclaims 2.74 GB.

**8. FDDT fusion.** The four branches are diagonal, so the mask distributes.
4.16x on the block, 2.29e-07 max relative fp32 error, byte-identical transcripts.

**9. Bounded the live-mode buffers.** `push()` accumulated raw audio for the
session — ~230 MB/hour — and the STNO buffer did the same. Both now trim to the
earliest position a later step can reach.

**10. Three parallel workstreams, reviewed adversarially before merge.** ONNX
export, the prequant artifact, and cross-session diarizer batching. All three
landed; the review found one real blocker in each — a capture-order divergence
from upstream NeMo, an unsynchronized global monkeypatch, and a queued-tensor
aliasing bug plus a cross-width FIFO interference bug. Those fixes are in this
repo; the ONNX path is not (see below).

**11. A latency sweep, and three rejections.** Deployment preference was low
latency, so every reduction was tested. All cost accuracy. **No configuration
change was warranted** — 2.40 s is paid for, not slack.

---

## The corrections, and what each one teaches

These changed a conclusion. They are the reason to read this file.

**"int8 costs 11.4% WER."** That was divergence from the fp32 *transcripts*, not
accuracy. Inspection showed int8 producing *more* correct text ("humble hobbit /
dark lord sauron" against fp32's "humble habit / dark cloud sauron"). Ground
truth reversed it: +0.23 pp oracle, +0.04 pp joint.
→ **Score against references, never against another system.**

**`fifo_len = 40` was made a default and reverted.** −20% diarizer RTF at
**99.45% frame agreement**, no latency cost, since the FIFO is past context. DER
on real meetings: **+11.1 pp on AMI, almost entirely speaker confusion (2.74 →
13.07).** The FIFO is the diarizer's short-term speaker memory. Frame agreement
is blind to identity swaps.
→ **A proxy metric can be structurally blind to the failure you care about.**

**`right_context 4 → 1` was predicted "nearly free".** The RTF reasoning was
right (0.169 vs 0.167) and the conclusion was still wrong: +10.1 pp DER.
→ **Cheap in compute is not cheap in accuracy.**

**Capacity was extrapolated at ~45 streams from batch ≤ 8.** Measured to batch
32, it is ~24: marginal cost per stream goes 0.039 RTF at batch 4 to 0.217 at
batch 16, once the weights stop fitting in L3.
→ **Do not extrapolate a scaling curve past where you measured it.**

**An unweighted micro average across datasets** let a 145-word Libri2Mix set
count as much as an 8,948-word AMI meeting, inflating int8's cost 6x (+1.56 →
+0.23 pp). A partially finished bf16 arm was separately credited +34.81 pp for
having been scored on a different subset.
→ **Weight by reference words; aggregate only over datasets every arm finished.**

**A diarizer mask collision.** Libri2Mix variants deliberately share cut ids;
writing all datasets to one probs root produced 33 mask files for 53 sessions,
so 4 of 12 datasets would have replayed masks from the *wrong audio*. Caught by
a file count before the factorial ran.
→ **Key any cache per dataset, and count the files.**

**Quantization coverage arithmetic did not add up** (642.0 + 83.6 + 1.7 ≠
752.6). The walk counted only leaf modules and missed 25.19M in
`nn.MultiheadAttention`, which packs q/k/v into one Parameter and is therefore
**never** quantized. Corrected 88.3% → 85.3%.

**int8 model size** was reported as 0.55 GB from a live-tensor walk that missed
packed weights. Serializing gives **1117 MB**.

**`ru_maxrss` is KiB, not KB.** Peak RSS was under-reported ~2.4%, and printed
lower than current RSS.

**The ORT port passed a short-clip check and failed the real protocol.**
"Identical 20 token IDs on one 10 s wav" was true and meaningless; scored end to
end it was +14 to +20 pp cpWER. That was the **third** short-clip proxy in the
project to hide a long-session failure.
→ **Validate on the protocol you will report.**

**A 14.2 s → 0.03 s import-time win was overclaimed.** Most of the 14.2 s was
torch, pulled in transitively, which every caller pays anyway. The true marginal
saving was ~1.76 s — and only on evaluation jobs; the serving path never
imported that module at all.
→ **A cold-process measurement credits your fix with everything the caller was
going to pay regardless.**

**The LibriMix rows measured a degenerate condition, not quantization damage.**
In those manifests every speaker's supervision spans 100% of the cut, so a
span-derived oracle mask says "both speakers active everywhere" — a pure overlap
STNO carrying no information about *which* speaker to transcribe. ~61% cpWER is
the expected score for that. Detail in
[`ACCURACY.md §7`](ACCURACY.md#7-caveats--read-these-before-quoting-a-number).

**`/tmp` is not shared with compute nodes.** Cost two failed jobs. (It cost one
more while extracting this repo.)

---

## External validation

Research across ~20 open-source projects independently confirmed three findings:

* **int8 does not speed up streaming diarization.** Two papers (arXiv
  2606.14030, 2408.02341) measured 0% or negative; a published ONNX int8
  Sortformer measured +8% speed for **+3.8 pp DER**, with int4 *slower* than
  fp32. **Nobody ships a quantized Sortformer.**
* **fp16 has no CPU compute path** in ONNX Runtime, OpenVINO, CTranslate2, ggml
  or vLLM either.
* **fp8 has no CPU silicon** until Intel Diamond Rapids (2027).

It also surfaced things worth taking: the `fifo_len` knob (which then turned out
to be a trap), and that NVIDIA publishes four streaming presets rather than two.

---

## What this repo is

The serving extract of that branch: the inference dependency closure,
restructured and re-documented, with training, data and evaluation removed. See
[`DESIGN.md`](DESIGN.md) for what was dropped and
[`DECISIONS.md`](DECISIONS.md) for why each default is what it is.

### Verified equal to the source branch

Restructuring inference code is exactly the kind of change that can be
"obviously equivalent" and not be. So it was checked: both repos run the same
audio with the same configuration, in separate processes, and the results are
compared word by word.

| audio | speakers | fp32 | int8 |
|---|---|---|---|
| `sess_01_LOTR_JANE_mixed` (33 s, heavy overlap) | 2 | identical | identical |
| `HP_CITR` | 3 | identical | identical |
| `adnan_jabra_tse` | 1 | identical | identical |
| NOTSOFAR `MTG_32087` far-field | 4 | identical | identical |
| NOTSOFAR `CT_22` close-talk | 2 | identical | identical |

**Identical means identical**: the same transcripts *and* the same per-word
start/end timings to the printed precision, for all ten runs. RTF and RSS agree
to within run-to-run noise on a shared node (0.269–0.438 pipeline RTF, ±0.05).

The reproduction script is not carried in this repo — it needs both checkouts —
but it is three steps: run each repo's pipeline in a fresh subprocess with
`PYTHONPATH` pointed at that repo, dump `transcribe()` to JSON, and compare
`speakers[i].text` and `speakers[i].words` elementwise.
