# Accuracy

What the shipped configuration costs in accuracy versus full fp32, how that was
measured, and where the measurement does *not* apply.

**Short answer: int8 on the ASR costs +0.04 pp cpWER end to end. int8 on the
diarizer costs +0.58 pp and buys nothing. So: quantize the ASR, never the
diarizer.**

---

## 1. The evaluation

A frozen master subset, chosen once and reused for every arm so results are
paired:

* **12 datasets, 53 sessions, 2.48 hours**, deterministic seeded selection
* paired LibriMix ids across clean/both and min/max variants
* NOTSOFAR stratified at Sortformer's 4-speaker capacity (70 ≤4spk / 90 >4spk)
* every cut load-audio validated before the campaign ran
* 210 SLURM tasks: oracle-mask arms × 5 precisions, plus a 3×3 diarizer × ASR
  factorial, plus DER on AMI and NOTSOFAR

Two protocols, and they answer different questions:

| protocol | mask source | what it isolates |
|---|---|---|
| **oracle** | ground-truth speaker activity | the ASR alone — the diarizer contributes no variance |
| **joint** | streaming Sortformer | the deployed system end to end |

## 2. ASR precision, isolated (oracle masks, 25,736 reference words)

| precision | cpWER | Δ vs fp32 |
|---|---|---|
| fp32 | 16.15% | ref |
| fp16 (simulated) | 16.14% | −0.01 |
| bf16 (simulated) | 16.11% | −0.04 |
| **int8 per-channel** | **16.38%** | **+0.23** |
| fp8 (simulated) | 15.94% | −0.21 |

"Simulated" means **fake quantization**: weights and activations are rounded
onto the target format's grid and then computed in fp32. Those rows are
*accuracy* answers for hardware that could run the format — they are **not**
speed results, and this repo has no such execution path (see
[`PERFORMANCE.md §5`](PERFORMANCE.md#5-precision-only-int8-is-real-on-this-hardware)).

## 3. End to end, with predicted masks (the deployed condition)

| configuration | cpWER | Δ |
|---|---|---|
| diar fp32 + ASR fp32 | 22.98% | ref |
| **diar fp32 + ASR int8** | **23.03%** | **+0.04** |
| diar int8 + ASR fp32 | 23.56% | **+0.58** |
| diar fp8 + ASR fp32 | 25.39% | +2.41 |

Interaction term: **−0.06 pp**. The two components are independent and additive.

**Quantizing the diarizer costs 14x what quantizing the ASR costs** — and buys
*no speed at all* (0.243 → 0.247 RTF), because the diarizer is bound by per-step
overhead, not weight bandwidth. DER agrees: diarizer int8 is +1.39 pp on AMI,
fp8 +8.64 pp.

Notice also that int8's cost *shrinks* from +0.23 pp (oracle) to +0.04 pp
(joint). Under real diarization there is more error in the system, and the
quantization perturbation is well inside it.

## 4. The shipped configuration, per dataset

fp32 diarizer (12:4, fifo 188) + int8 per-channel ASR:

| | |
|---|---|
| cpWER vs full fp32 | **+0.04 pp** (25,736 reference words, 12 datasets) |
| LibriSpeechMix 2-mix | 6.80% cpWER |
| AMI-SDM | 17.04% cpWER / **24.83% DER** |
| NOTSOFAR ≤4 spk | **19.73% DER** |

At scale on LibriSpeechMix — 328 sessions per set, 33,574 reference words —
int8 costs **+0.04 pp** (2-mix) and **+0.13 pp** (3-mix).

An earlier, smaller run scored int8 per-channel at 6.611% against fp32's 6.648%
tcpWER on a 131-session LibriSpeechMix shard: −0.04 pp, i.e. marginally
*better*, comfortably inside noise. Per-**tensor** int8 on the same shard cost
**+0.37 pp** micro and +0.65 pp macro. That gap is why `per_channel=True` is not
optional here.

## 5. Latency versus accuracy

Deployment preference was **low latency**: trade latency for accuracy, never the
reverse. Total is 2.40 s. Every reduction tested costs accuracy.

**ASR lookahead** (LibriSpeechMix test-clean-2mix, 328 sessions, oracle STNO, int8):

| att_context | lookahead | cpWER | Δ | RTF |
|---|---|---|---|---|
| **70,13** | 1.12 s | **6.80%** | ref | **0.136** |
| 70,6 | 0.56 s | 7.38% | +0.58 pp | 0.198 |
| 70,1 | 0.16 s | 8.56% | +1.76 pp | 0.644 |

Monotone, and worse on **both** axes — shorter chunks mean more steps per second
at roughly fixed cost per step, so RTF *rises* 4.7x at 70,1. DiCoN genuinely
needs its lookahead, plausibly because FDDT conditions on a mask derived from
future frames.

**Diarizer cadence** (fifo 188, strict DER, AMI + NOTSOFAR):

| cadence | latency | RTF | AMI DER | NSF ≤4spk | NSF all |
|---|---|---|---|---|---|
| 6:1 | 0.56 s | 0.291 | 27.12% | 25.65% | 26.22% |
| 12:1 | 1.04 s | 0.169 | 34.96% | 23.03% | 25.05% |
| **12:4 (shipped)** | **1.28 s** | **0.167** | **24.83%** | **19.73%** | **22.98%** |

The shipped setting is simultaneously the **fastest and the most accurate** of
the three. Cutting latency costs accuracy in both directions.

**Conclusion: 2.40 s of latency is paid for, not slack.** No configuration
change was warranted; the pipeline was already at its accuracy-optimal operating
point.

## 6. Caveats — read these before quoting a number

**Enrollment under int8 was never scored.** Every number above was produced
mask-only, so the 134M-parameter enrollment cross-attention was quantized but
never *executed*. Partly reassuring: `nn.MultiheadAttention` packs q/k/v into a
single `in_proj_weight` Parameter that dynamic quantization cannot reach, so
25.19M of that path stays fp32 regardless. The enrollment FFN Linears are the
untested part. If you deploy enrollment + int8 and accuracy matters, score it
first, or run enrollment at fp32.

**Divergence from fp32 transcripts is not an accuracy metric.** int8 differs
from the fp32 transcripts by ~12% WER, and that was initially reported as
"int8 costs 11.4% WER". It does not. On overlapping mixtures fp32 is itself
wrong often enough that small numeric perturbations flip tokens in *both*
directions — and int8 frequently flips them the right way:

| | transcript |
|---|---|
| fp32 | "a humble **habit** inherits a powerful ring posed by the dark **cloud** sauron" |
| int8 | "a humble **hobbit** inherits a powerful ring posed by the dark **lord** sauron" |

Ground-truth scoring reversed the conclusion entirely: +0.23 pp oracle, +0.04 pp
joint. **Always score against ground truth, never against another system's
output.**

**Aggregate over reference words, not over datasets.** An unweighted average
across the 12 datasets let a 145-word Libri2Mix set count as much as an
8,948-word AMI meeting, inflating int8's apparent cost 6x (+1.56 → +0.23 pp).
Aggregate only over datasets every arm completed, too: a partially finished bf16
arm was once credited +34.81 pp purely for having been scored on a different
subset.

**LibriMix rows in this campaign measured a degenerate condition.** In the
`libri2mix_min_*` manifests every speaker's supervision spans **100% of the
cut**, so a supervision-span oracle mask derives "both speakers active
everywhere" — a pure *overlap* STNO carrying no information about which speaker
to transcribe. With no enrollment either, the model is being asked to separate
two speakers from a mixture with **zero conditioning**; ~61% cpWER is the
expected score for that, not a defect.

| dataset | span coverage per speaker |
|---|---|
| **libri2mix_min** | **100% / 100%** |
| librispeechmix 2mix | 23–93% |
| ami_sdm_test | 0.0–1.3% |
| nsf_eval_small_gt | 0.0–2.0% |

The published SE-DiCoN Libri2Mix numbers (23.47 no-enroll / 13.13 enroll) come
from frame-level VAD activity, not whole-cut spans. **The two are not comparable
and never were.** Excluding LibriMix from every conclusion above was correct;
the pipeline was validated on LibriSpeechMix at scale instead. Every other
dataset in the subset has genuine per-frame supervisions and is unaffected.

**One more mask-collision trap.** Libri2Mix variants deliberately share cut ids.
Writing all datasets' diarizer probabilities to one root produced 33 mask files
for 53 sessions, so 4 of 12 datasets would have replayed masks from the *wrong
audio*. Caught by a file count before the factorial ran. If you build any
mask cache, key it per dataset.

## 7. What the model is, in accuracy terms

For context on why the enrollment path exists at all — from the training
project's own results:

| Libri2Mix (full overlap, 2 speakers) | cpWER |
|---|---|
| perfect frame-VAD oracle mask, no enrollment | 37.3% |
| SE-DiCoN, oracle-VAD masks, no enrollment | 23.47% |
| **SE-DiCoN, oracle-VAD masks, with enrollment** | **13.13%** |
| SE-DiCoN, streaming Sortformer, with enrollment | 17.08% |

An activity mask cannot say *which* speaker to transcribe; under full overlap
even a perfect one leaves 37.3%. Enrollment supplies the missing identity
signal and nearly halves the error.

Meeting conditions, fully online (streaming diarizer):

| | tcpWER |
|---|---|
| AMI-sdm | 29.8% |
| NOTSOFAR | 48.0% overall, 31.4% on ≤4-speaker sessions |

On the hardest meeting rows the error budget is dominated by **diarization**
failures — missed speakers, slot confusion, the 4-slot cap — which no amount of
ASR-side work recovers. That is the honest ceiling of this system, and it is
where future effort belongs (see [`OPEN_ITEMS.md`](OPEN_ITEMS.md)).
