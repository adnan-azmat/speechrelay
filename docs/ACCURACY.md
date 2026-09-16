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

## 6. Enrollment and inference calibration

Enrollment was scored separately on a paired 150-mixture Libri2Mix shard with
oracle VAD and independent enrollment utterances (5,531 reference words, 300
target decodes):

| ASR precision | cpWER | Δ vs fp32 | RTF | model tensors |
|---|---:|---:|---:|---:|
| fp32 | 12.385% | ref | 0.262 | 3,051 MB |
| **full per-channel int8** | **12.692%** | **+0.307 pp** | **0.183** | **517 MB** |
| int8 backbone, enrollment FFNs fp32 | 12.566% | +0.181 pp | 0.199 | 920 MB |

The full-int8 delta's paired-bootstrap 95% CI is [−1.177, +1.779], so this shard
does not establish an accuracy difference. Full int8 is 1.43x faster than fp32;
the hybrid is only 1.31x faster and is not statistically distinguishable from
either arm. Use full int8 ASR for enrollment and keep the diarizer fp32.
`nn.MultiheadAttention`'s packed q/k/v parameter remains fp32 automatically;
dynamic quantization reaches the enrollment FFN Linears.

The target-speaker inference profile also transfers to the actual serving
configuration. On a paired 150-mixture run with fp32 `12:4` Sortformer,
per-channel int8 ASR and non-leaky enrollment:

| mask / decode calibration | cpWER | Δ | ASR decode wall time |
|---|---:|---:|---:|
| hard mask, blank bias 0 | 17.953% | ref | 234.4 s |
| **soft mask, blank bias 0.5** | **14.681%** | **−3.272 pp** | **233.8 s** |

The paired-bootstrap 95% CI is [−5.291, −1.410], with 99.94% of resamples
favoring the profile. This independently confirms the older `6:7` campaign's
−3.31 pp result and makes soft + bias `0.5` the recommendation whenever clean
target-speaker enrollment is supplied.

The current meeting sweep answers the hard-versus-soft question directly. On
two AMI and four NOTSOFAR sessions with saved fp32 `12:4` posteriors and int8
ASR, raw soft masks were slightly favorable but inconclusive: tcpWER 28.817% →
28.665% (−0.152 pp, CI [−0.971, +0.293]). Hard masks plus blank bias `0.5` were
the best arm: 28.817% → 28.341% tcpWER (−0.476 pp, CI [−1.203, +0.195]) and
27.104% → 26.748% cpWER (−0.355 pp). The direction was favorable on both AMI
and NOTSOFAR and decode time was unchanged, but the interval crosses zero.

Soft plus bias `0.5` gained only −0.209 pp tcpWER. Historical meeting gamma
`0.7` did not transfer, regressing +0.267 pp tcpWER and +0.317 pp cpWER. For the
meeting accuracy profile use hard masks with bias `0.5`; retain hard/bias-0 as
the exact broad-traffic baseline. Treat the meeting gain as directional rather
than statistically established until the current-cadence meeting set is wider.

The exact paired protocols are preserved in
[`scripts/evaluate_target_profile.py`](../scripts/evaluate_target_profile.py)
and [`scripts/evaluate_meeting_profile.py`](../scripts/evaluate_meeting_profile.py).
They require the external evaluation corpora and should be submitted through
Slurm; neither is part of the serving process.

### Target-conditioned streaming STNO does not replace Sortformer yet

The published `Adnan256/streaming-target-stno-wavlm-base` checkpoint was tested
as a direct per-target mask source on a deterministic 10-mixture Libri2Mix
subset (20 independent-enrollment target trials, 362 reference words). Both
arms used the same enrollment clips, blank bias `0.5`, and the same per-channel
int8 SE-DiCoN-en decoder. No source track from the evaluated mixture was used as
enrollment.

| mask source | cpWER | errors / words | delta vs Sortformer |
|---|---:|---:|---:|
| fp32 Sortformer, soft | **18.785%** | 68 / 362 | ref |
| streaming target STNO, published hard states | 31.492% | 114 / 362 | **+12.707 pp** |
| streaming target STNO, soft posterior states | 33.978% | 123 / 362 | **+15.193 pp** |

For hard STNO the paired-bootstrap 95% interval is [+0.600, +25.537] pp; for
soft STNO it is [+1.044, +30.267] pp. The small subset is a rejection screen,
not a publication-grade estimate, but both intervals exclude zero. Softening
does not rescue this checkpoint.

Target-activity F1 alone points the wrong way: STNO scored 0.877 versus
Sortformer's 0.870, while its ASR error was much worse. STNO traded precision
for recall (91.5/84.2 versus 96.6/79.1), and target-only activity F1 does not
measure non-target/overlap state errors or how FDDT reacts to them. End-to-end
WER is the decision metric.

Timing for 90.0 s of mixture audio was 8.98 s for one shared CPU Sortformer pass
(RTF 0.100), 21.83 s for 20 sequential GPU target-STNO inferences (aggregate
RTF 0.243, about 0.121 per target), and 16.5--17.0 s for each two-row int8 ASR
arm. STNO checkpoint construction itself took 2.13 s on the allocated GPU.
Sortformer therefore remains both more accurate and reusable across targets.

One scope caveat matters: this older comparison maps each reference speaker to
a Sortformer slot using oracle activity. The production non-oracle result is
reported separately in section 9; do not combine the oracle mask-quality result
with its matching errors.

The reproducible two-phase Slurm protocol is
[`scripts/evaluate_streaming_stno.py`](../scripts/evaluate_streaming_stno.py):
`generate` uses a GPU for the WavLM STNO masks, then `evaluate` uses the current
CPU int8 serving artifact for both paired ASR arms.

## 7. Caveats — read these before quoting a number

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

## 8. Cross-session batching equivalence

Measured 2026-08-05 on `node01`, Xeon Gold 6238R, 16 pinned physical cores,
PyTorch 2.6.0, greedy RNNT, attention `[70,13]`, using the first 12 seconds of
`sess_01_LOTR_JANE_mixed_input.wav`. One row ran independently, then two copies
ran with the second joining three ASR ticks late.

| precision | result |
|---|---|
| fp32 checkpoint | both staggered transcripts exactly matched independent |
| prequantized per-channel dynamic int8 | all three transcripts differed |

The control isolates ASR: it uses identical precomputed mel frames and an
all-target STNO, with no diarizer. A separate Sortformer join test on the same
host produced all 150 frames and differed from independent execution by at most
`7.75e-7`. The remaining cause is PyTorch dynamic activation quantization: its
input scale depends on the current batched tensor. Caches, hypotheses and time
offsets are still per row, but int8 output is not bit-independent of co-tenants.

The diagnostic was followed by a full paired reference-scored gate (job
`617802`) on all 2,620 LibriSpeechMix test-clean 1-mix cuts: 5.403 hours of
audio and 53,116 reference words. It ran on 16 physical Xeon Gold 6336Y cores
with PyTorch 2.6.0, the per-channel dynamic-int8 artifact, blank bias `0.5`,
greedy RNNT, attention `[70,13]`, and identical shuffled cohorts for every arm.
The independent baseline scored 2.6621% cpWER.

| 16-row schedule | cpWER | paired delta | session-bootstrap 95% CI | +0.10 pp gate |
|---|---:|---:|---:|---|
| aligned | 2.7035% | +0.041 pp | [−0.027, +0.111] | fail |
| stagger-4 | 2.7110% | +0.049 pp | [−0.027, +0.127] | fail |
| stagger-8 | 2.7431% | +0.081 pp | [−0.023, +0.225] | fail |

All observed deltas were smaller than the margin, but all upper confidence
bounds crossed it. Therefore 16-row cross-session int8 batching did **not**
establish non-inferiority under the predeclared rule. It cut wall RTF from
0.1093 independently to 0.0544 aligned, but speed does not override the accuracy
gate. Jobs `617821`, `617822`, and `617823` are testing ceilings four, eight,
and two on the same complete protocol. Only batch 2 passed:

| row ceiling | aligned wall RTF | largest observed delta | worst 95% upper bound | gate |
|---:|---:|---:|---:|---|
| 2 | 0.0970 | −0.002 pp | +0.059 pp | pass |
| 4 | 0.0842 | +0.096 pp | +0.245 pp | fail |
| 8 | 0.0651 | +0.040 pp | +0.110 pp | fail |
| 16 | 0.0544 | +0.081 pp | +0.225 pp | fail |

For the adopted two-row ceiling, aligned scored 2.6602% cpWER (−0.0019 pp,
95% CI [−0.0621, +0.0587]); stagger-4 and stagger-8 both scored 2.6527%
(−0.0094 pp, upper bounds +0.0459 and +0.0466). The production worker therefore
admits up to 16 aggregate MT rows but executes at most two per int8 forward.
This preserves genuine cross-session batching without adopting an unproven
wider activation-scale cohort. Capacity must be taken from the post-change
network benchmark, not the old 16-row-forward result.

Raw JSON and logs are under
`/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/{asr_diagnostic,asr_diagnostic_fp32,diar_diagnostic,asr_batch_accuracy_full8h_v6,asr_batch_accuracy_rows2,asr_batch_accuracy_rows4,asr_batch_accuracy_rows8}`.

### The published `+cpu` lineage, corpus-scored at last (SR-070 Tier-1)

All four gate jobs above (`617802`, `617821`, `617822`, `617823`) scored the
**historic `+cu124`** artifact `prequant_current`. The lineage that was actually
published — the hash-complete `2.6.0+cpu` build — had **never been corpus-scored
at all**. Slurm job `2794` (2026-08-21, `node02`, Xeon Gold 6238R,
`avx512_bf16 false`, torch `2.6.0+cpu`, 2.078 h wall) closed that gap for the
**Intel** member of that lineage: `model_int8.pt` SHA-256 `60b2ea76…` at
`/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/prequant_cpu`,
scored on the same complete protocol — 2,620 LibriSpeechMix test-clean 1-mix
cuts (cutset SHA-256 `a7f8fc81…`), 5.403 audio-hours, 53,116 reference words,
`batch_rows 2`, 16 threads, shuffle seed `20260805`, blank bias `0.5`, attention
`[70,13]`, greedy RNNT, 10,000 bootstrap samples, margin +0.10 pp. The
independent baseline (rows = 1) scored **2.6621% cpWER micro**, 1,414 errors
over 53,116 words.

| 2-row schedule | cpWER | paired delta | session-bootstrap 95% CI | +0.10 pp gate |
|---|---:|---:|---:|---|
| aligned | 2.6602% | −0.0019 pp | [−0.0621, +0.0587] | pass |
| stagger-4 | 2.6527% | −0.0094 pp | [−0.0686, +0.0459] | pass |
| stagger-8 | 2.6527% | −0.0094 pp | [−0.0702, +0.0466] | pass |

Overall `status: passed`, 2,620 / 2,620 cuts completed. The rule is on the
**upper** bound — `ci95_pp[1] < 0.10` (`scripts/diagnose_asr_batch.py:658`) — not
on the observed delta, which is why the four failures in the table above failed
despite small deltas.

**These are essentially the same numbers as job `617823`**, the rows = 2 arm on
`+cu124` (aligned delta −0.0019 pp, 95% upper +0.0587 pp). That corroborates job
`617810`'s separate finding at corpus scale: the `+cu124` vs `+cpu` torch build
is **not an accuracy variable**. `617810` had shown byte-identical transcripts
between the two artifacts on one 32.8 s clip on the same Intel host; cpWER over
5.4 hours of audio now agrees. It also re-confirms invariant 2
(`max_asr_batch_rows = 2`) on the lineage that ships rather than only on the
historic one.

**What this run does NOT cover — read this before quoting it.**

* **It bypasses the diarizer entirely.** The gate hard-codes an all-target STNO
  mask (`scripts/diagnose_asr_batch.py:74-75`) and rejects multi-speaker cuts
  (`:168`). What is measured is **single-speaker cpWER through the int8 ASR
  encoder + RNNT**. It says nothing about MT accuracy, nothing about TS
  accuracy, nothing about overlapped speech, and nothing about Sortformer slot
  assignment — which is precisely where the Intel/AMD transcript divergence in
  `AZURE_VALIDATION.md` §5 sits.
* **It says nothing about AMD on its own.** These are the Intel bytes on an
  Intel host. The AMD arm below is what pairs against it.
* **Thread count was 16; production serves at 2** (eight 2-core workers,
  SR-008). Whether cpWER moves with thread count is **unmeasured** — do not
  assume it does not.

Result JSON:
`/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/asr_batch_accuracy/result-2794.json`.
The arm was only possible because `slurm/asr_batch_accuracy.sbatch` gained
`DICON_ASR_BATCH_ARTIFACT` and `DICON_ASR_BATCH_THREADS` (commit `217c2ce`);
before that it hard-coded the `+cu124` artifact and 16 threads, which is why the
published lineage had gone unscored. This is the **baseline arm** of SR-070; the
AMD arm below is the candidate, and together they close it.

### The AMD arm — the published artifact on the CPU that serves it (SR-070, DONE)

**The published AMD artifact is non-inferior to the Intel one on the
single-speaker ASR path, and SR-070 (issue #50) is closed.** The candidate run
scored the **published** bytes — `model_int8.pt` SHA-256 `32e7ef59…`, the
`dicon-serve/2026-08-19-amd64` prefix — on `sr-amd-01`
(`Standard_F16als_v6`, `centralindia`, AMD EPYC 9V74 Genoa, **16 physical cores,
SMT off**), `environment.cpu_features.avx512_bf16` **true**, torch `2.6.0+cpu`,
16 threads, 2.074 h wall, peak RSS 3.34 GB. `sha256sum -c SHA256SUMS` returned
**exit 0 on all 7 files** before the run started. Full 2,620 cuts, no
`--max-cuts`; identical protocol to job `2794` on every knob the pairing tool
checks — cutset SHA-256 `a7f8fc81…`, `batch_rows 2`, shuffle seed `20260805`,
blank bias `0.5`, attention `[70,13]`, greedy RNNT, 10,000 bootstrap samples,
margin +0.10 pp. Its own in-run baseline (rows = 1) scored **2.6828% cpWER
micro**, 1,425 errors over 53,116 words, against Intel's 2.6621% / 1,414.

The in-run batching gate passed on AMD too, re-confirming invariant 2 on the
silicon that serves: aligned 2.6696% (−0.0132 pp vs its own rows = 1, 95% CI
[−0.0812, +0.0577]), stagger-4 and stagger-8 both 2.6640% (−0.0188 pp, upper
bounds +0.0298 and +0.0306).

**The cross-run paired verdict** — Intel job `2794` as baseline A, AMD as
candidate B, positive means AMD worse — from `scripts/pair_accuracy_runs.py`
(commit `ee18251`), per-arm seeds, 10,000 bootstrap samples, margin +0.10 pp:

| arm | delta | session-bootstrap 95% CI | gate |
|---|---:|---:|---|
| independent (rows = 1) | **+0.0207 pp** | [−0.0449, **+0.0823**] | pass |
| aligned (production, rows = 2) | +0.0094 pp | [−0.0516, +0.0727] | pass |
| stagger-4 | +0.0113 pp | [−0.0466, +0.0707] | pass |
| stagger-8 | +0.0113 pp | [−0.0470, +0.0702] | pass |

Overall `status: passed`, 2,620 / 2,620 cuts on both sides. The composed serving
configuration — the Intel **rows = 1** reference against the AMD **rows = 2
aligned** production schedule, i.e. vendor change and batching change together —
was computed during review with the same tool at seed `20260805` and also
passes: **+0.0075 pp, 95% CI [−0.0566, +0.0726]**.

**It passes with 0.018 pp of margin — not comfortably.** The headline upper
bound is **+0.0823 pp against a +0.10 pp margin, 82% of the budget**. For
calibration, `DECISIONS.md` records ceiling 2 *passing* at +0.059 and ceiling 8
*rejected* at +0.110; this sits between them, on a variable — silicon — that was
never in that margin's original scope. Do not describe it as comfortable, and do
not spend the remaining margin on a second unvalidated change.

**Divergence — the direct answer to `AZURE_VALIDATION.md` §5.** The two vendors
do produce different transcripts, and the difference is **symmetric**:

| arm | differing texts | discordant sessions | words worse (AMD) | words better (AMD) | net | worst single session |
|---|---:|---:|---:|---:|---:|---|
| independent | 160 / 2620 (6.1%) | **120** | 84 | 73 | +11 | **−9, in AMD's favour** (`test-clean-1mix-1922`) |
| aligned | 163 | 119 | 83 | 78 | +5 | +7 AMD worse (`test-clean-1mix-2202`) |
| stagger-4 / -8 | 180 | 136 | 87 | 81 | +6 | +5 AMD worse |

For scale, the **within-host** divergence the project already accepted is
larger: on Intel alone, rows = 2 aligned against rows = 1 differs on **196
texts / 2,228 word events** (146 discordant sessions, 90 worse / 91 better, net
−1). Cross-vendor divergence is the same order as an effect already shipped.

**The honest N is 120, not 2,620.** Only 120 sessions are discordant in error
count in the headline arm, so the difference distribution rests on 120 nonzero
clusters; the other 2,500 contribute exact zeros. Quote 120.

**What the AMD arm does NOT cover — the same three limits as the Intel arm.**

* **It bypasses the diarizer.** Same hard-coded all-target STNO mask
  (`scripts/diagnose_asr_batch.py:74-75`) and same rejection of multi-speaker
  cuts (`:168`). This certifies **the int8 ASR path on AMD** and nothing else:
  **MT accuracy, TS accuracy, overlapped speech and Sortformer slot assignment
  on AMD remain ungated** — which is exactly where the §5 divergence sat.
  **SR-070 closing does not mean MT/TS accuracy on AMD is validated.** That needs
  a different corpus (genuine multi-speaker, with references) and a harness that
  runs the diarizer; it is tracked as its own ticket (`OPEN_ITEMS.md`).
* **Threads were 16; production serves at 2** (eight 2-core workers, SR-008).
  Whether cpWER moves with thread count is **unmeasured** on either vendor.
* **One host, one region, one run per arm.** No repeat run, no second AMD SKU.

**Cost and cleanup.** Resource group `sr-amd-gate-rg` existed 2.484 h,
≈**$1.55** at the measured $0.6260/hr, inside the $5 the owner approved. The VM
and the resource group were **deleted and independently verified gone** —
`az group list` no longer shows the group, and the only VM left in the
subscription is the pre-existing, deallocated `sr-mt-01`. The role assignment
created for the VM's identity was removed too, leaving no orphan.

Artifacts:
`/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/asr_batch_accuracy/result-sr070-amd.json`
(the AMD run) and `.../pair-2794-vs-sr070-amd.json` (the verdict, regenerated
byte-reproducibly by committed code). Tool and its tests:
`scripts/pair_accuracy_runs.py`, `tests/test_pair_accuracy_runs.py`, commit
`ee18251`.

### Expected-speaker-count behavior

The setting is downstream admission, not a constraint inside Sortformer. Two
Slurm evaluations measured its effect with fp32 `12:4` Sortformer, hard masks,
blank bias `0.5`, dynamic-int8 ASR and greedy RNNT.

On ten two-speaker Libri2Mix-max sessions (job `617767`), `auto` selected 2.1
rows on average; the correct count `2` selected exactly two. Both scored 38.40%
micro cpWER, while count `2` reduced DER slightly (21.04% to 20.93%), stabilized
at 1.66 seconds, avoided two of four possible ASR rows, and deleted no real
speakers. Counts `3` and `4` did not manufacture unsupported rows because the
evidence gate remained active. Wrong count `1` deleted one real speaker in all
ten sessions and regressed micro cpWER to 66.57% and DER to 61.29%.

On six meeting sessions (two AMI, four NOTSOFAR, jobs `617740`--`617742`),
`auto`/count `4` scored 26.75% cpWER and 24.17% DER. Restricting to 3, 2 and 1
rows avoided 1, 2 and 3 ASR rows but raised cpWER by 10.00, 22.57 and 43.77 pp;
their paired-bootstrap 95% intervals were [5.79,13.63], [14.18,29.92] and
[31.05,49.97] pp. The source meetings contained four to seven reference
speakers, so some deletion is unavoidable under the checkpoint's four-slot
ceiling. These are small paired screens, not deployment-domain confidence
intervals for absolute WER.

## 9. Production non-oracle TS-ASR

Slurm job `617791` re-evaluated 40 Libri2Mix-max sessions using independent,
non-leaky LibriSpeech enrollment: 32 target-present and eight target-absent.
Hardware was `node02`, Xeon Gold 6238R, 16 physical cores. Sortformer remained
fp32; ASR and its enrollment path used the shipped per-channel dynamic-int8
artifact, soft masks, blank bias `0.5`, attention `[70,13]`, and greedy RNNT.
No oracle activity influenced the production arm. This rerun uses the bounded
rolling evidence gate, so sparse slot leakage cannot accumulate indefinitely;
its result exactly matched the earlier cumulative-gate screen.

| result | measured value |
|---|---:|
| correct target locks | 29/32 (90.63%) |
| false rejection | 3/32 (9.38%) |
| wrong-speaker lock | 0/32 |
| target-absent false accept | 0/8 |
| mean audio time to correct lock | 1.58 s |
| production target cpWER / tcpWER | 16.85% / 20.83% |
| oracle-slot upper bound cpWER / tcpWER | 10.33% / 14.63% |
| runtime / peak RSS | 196.1 s / 3.96 GB |

The 6.52 pp cpWER gap is primarily the explicit no-match cost: the service
suppresses output rather than risk returning another speaker. Zero errors in
32 or eight trials is not a population guarantee—the absent set in particular
is small. Far-field enrollment, longer target absence, and more speakers remain
deployment-domain validation. Raw machine-readable output is
`ts_prefill_e2e/results.json` in the dated evaluation directory.
The rolling-gate output is `ts_prefill_rolling_gate/results.json`. A separate
actual-service absent run (job `617792`) returned `target_not_found` and zero
transcript rows for every completed absent session.

**That caution is now discharged, and the zeros above did not hold.** The
full-corpus run (Slurm job `6205`, 3,000 cuts, §9c) measured a **9.875%
wrong-speaker lock rate** — 237 of 2,400 target-present sessions — beside
10.875% false rejections and a 0.333% target-absent false-accept rate. The
0/32 and 0/8 in the table above are a 32- and 8-trial screen and must never be
quoted as a rate. §9c and §9e carry the numbers that may be.

Rejected matchers were substantially worse on the same screen. TitaNet
candidates derived from mixture masks achieved 23--50% identification; weighted
WeSpeaker peaked at 59.4% with 15.6% misidentification. Direct causal
Sortformer-cache cosine matching reached 62.5% identification at zero observed
FAR, with 31.3% rejection and 6.3% misidentification.

ReDimNet2-B0/B1 did not change that conclusion. Jobs `617848`--`617852` used
the same independent enrollment and causal mixture-derived evidence. At a
zero-observed-FAR threshold, both identified 7/30 present targets (23.3%),
rejected 23/30, and made no wrong present lock. Lower thresholds introduced
wrong and absent locks without adding a correct lock. This is evidence that
mixture-to-slot candidate quality, rather than TitaNet size, limits a separate
embedding matcher. See `RESEARCH.md` for runtime and provenance details.

## 9b. MT on AMD is NOT gated — the paired run FAILED non-inferiority (SR-091, #59, 2026-08-24)

**Do not publish an MT accuracy claim for AMD hosts.** This is the first time
the MT path has ever been accuracy-measured through the REAL diarizer, and the
AMD arm did not pass.

Harness: `scripts/evaluate_mt_accuracy.py` via `slurm/mt_accuracy.sbatch`. It
drives `Pipeline.transcribe()` — the service's own chunked path — so the ASR is
conditioned on live streaming-Sortformer STNO. The older
`scripts/diagnose_asr_batch.py` pins a constant all-target mask and rejects
multi-speaker cuts, so none of this was covered before.

Corpus: full LibriSpeechMix `test-clean-2mix`, **2620 cuts / 523.2 min**, every
cut carrying exactly 2 supervisions. `cutset_sha256` identical on both sides.

| arm | host | torch | cpWER micro | cp errors | DER |
|---|---|---|---:|---:|---:|
| baseline | node01 (Intel) | 2.6.0+cu124 | 9.1865% | 9,759 | 14.2503% |
| candidate | sr-mt-01 (AMD EPYC 9V74) | 2.6.0+cpu | 9.3597% | 9,943 | 14.2503% |

**Verdict: `failed_noninferiority`.** Δ = **+0.173 pp**, 95% CI
**[−0.019, +0.378] pp** against the project's **+0.10 pp** rule; the CI upper
bound is nearly 4x the margin. 861 of 2620 sessions produced different text,
596 discordant, 804 words worse against 620 better, worst session +49 errors
(`test-clean-2mix-0280`). Verdict JSON:
`mt_accuracy/verdict-intel-vs-amd.json`.

**The divergence is entirely in the int8 ASR.** DER is *bit-identical* on all
2620 sessions — **zero** differ, including `miss`, `false_alarm` and
`confusion` components. The fp32 streaming diarizer produces the same output on
both machines; only the quantized ASR moves. A representative case is a proper
noun degrading: `"rodful"` -> `"rudal"`.

**For scale:** SR-070's single-speaker gate passed with **0.018 pp** of margin.
MT comes in at +0.173 pp — an order of magnitude worse. #59 predicted exactly
this ("little headroom to assume a harder path behaves the same").

### Attribution: RESOLVED — it IS the silicon (2026-08-24)

The environment skew above was ruled out empirically, not argued away. The
Intel arm was re-run (job 3167) with **every** non-silicon variable matched to
the AMD host:

* torch `2.6.0+cpu` (matched venv `/home3/adnan/venvs/dicon-cpu-matched`, built
  from this repo's own pinned `constraints-linux-py310.txt`), lhotse 1.33.0,
  meeteval 0.4.3
* a **rebuilt Intel int8 artifact** quantized under `2.6.0+cpu` (job 3166).
  This step was forced: `dicon_serve/prequant.py:322` refuses to load an
  artifact whose torch build differs from the runtime's, because FBGEMM-packed
  quantized parameters are **torch-version-specific**, not merely
  architecture-specific. The original Intel artifact had been built under
  `2.6.0+cu124` and was never production-representative.

**The two Intel runs are bit-identical.** Different node (node01 vs node08),
different torch build (`+cu124` vs `+cpu`), different artifact — and **0 of 2620
sessions differ** in text, `cp_errors` or DER.

| Intel run | node | torch | artifact built under | cpWER micro | cp errors |
|---|---|---|---|---:|---:|
| 3047 | node01 | 2.6.0+cu124 | 2.6.0+cu124 | 9.1865% | 9,759 |
| 3167 | node08 | 2.6.0+cpu | 2.6.0+cpu | 9.1865% | 9,759 |

So torch build, lhotse version, artifact rebuild and node are **all** ruled out
as causes. The matched verdict is unchanged from the unmatched one to every
digit — Δ **+0.173 pp**, CI **[−0.019, +0.378] pp**, 861 differing sessions,
`failed_noninferiority` (`mt_accuracy/verdict-matched-intel-vs-amd.json`).

**Therefore the +0.173 pp regression is attributable to the AMD host**, i.e. to
the silicon and/or the architecture-specific FBGEMM packing that running on AMD
necessarily entails. Combined with DER being bit-identical, the cause is
narrowed to **int8 ASR execution on AMD**.

> **Historical note, kept deliberately.** When only the unmatched pair existed,
> this section carried an explicit caveat that the result did **not** prove AMD
> silicon was the cause, because the hosts also differed in torch build and
> lhotse version. That caveat was right to make and is now discharged by the
> matched run above — the confounds turned out to change nothing at all. Had
> the result been reported as an AMD-silicon finding on the strength of the
> first pair alone, it would have been correct by luck rather than by evidence.

### Two further caveats on these numbers

- **tcpWER from this harness is not trustworthy.** The scorer warns throughout
  that mean word length (7-11 s) exceeds the 5 s collar, because the references
  are utterance-level rather than word-level. tcpWER is collar-sensitive;
  cpWER and DER are not. Do not quote the ~25% tcpWER.
- **Not comparable to §4's 6.80% LibriSpeechMix figure.** That is 328 sessions
  and its neighbouring tables are labelled *oracle STNO*; this is 2620 sessions
  through the real diarizer. The direction is expected but no delta between
  them is claimed — establishing one needs an oracle-STNO arm on this same
  2620-cut set.
- **DER here is miss-dominated**: 13.56 pp of the 14.25 pp is `miss`, against
  0.15 pp false alarm and 0.54 pp confusion. The diarizer under-detects speech
  rather than confusing speakers.

This run also found a **session-killing service crash** on a short final audio
tail (#64, fixed in `7cb9071`) — 2.9% of this corpus ends in such a tail.

## 9c. Full-corpus TS baseline exposes wrong-speaker locks (SR-091, #59, 2026-09-01)

Slurm job `6205` completed in `03:50:14` with exit `0:0`. It ran
`scripts/evaluate_ts_accuracy.py` via `slurm/ts_accuracy.sbatch` on `node01`
(Intel), torch `2.6.0+cu124`, 16 physical cores, using the published int8
artifact `state_file_sha256`
`32e7ef5975fa877c6be2e946816fd359ed41b9fe17a16c9a693a72141b2bb198` — the
`32e7ef59…` lineage named elsewhere in this file. This is the production
non-oracle path: real streaming Sortformer STNO, no oracle activity.

Corpus: the full Libri2Mix-max test manifest with independent, non-leaky
LibriSpeech enrollment. `requested_cuts` and `completed_cuts` were both
`3000`; `enrollment_excluded_cuts` was `0`; `gate_eligible` was `true`; and
`limit` was `null`. `cutset_sha256` was
`6b213f69bffcc8127243fd6bf44cb642e51c440de0b5e1480690fa6956490c29` and
`source_manifest_sha256` was
`f7e1ecdec5933e165a79e686339fbdaa2bcaa5bbc8011bb64859c78667704b32`.

| result | measured value |
|---|---:|
| target-present sessions | 2400 |
| target-absent sessions | 600 |
| correct target locks | 1902/2400 (**79.25%**) |
| false rejection | 261/2400 (**10.875%**) |
| **wrong-speaker lock** | **237/2400 (9.875%)** |
| target-absent false accept | 2/600 (**0.333%**) |
| mean audio time to correct lock | **1.550 s** |
| target cpWER micro / macro | **25.114% / 27.159%** |
| cp errors / cp length | 11,372 / 45,282 |
| decode time / audio | 2,144.1 s / 25,244.7 s |
| model load | 39.76 s |
| peak RSS | 8.61 GB |

**§9's warning is now discharged with data, and it was right.** At 2400
target-present sessions, the wrong-speaker lock rate is **9.875%**: 237
sessions where the service locked onto and transcribed the wrong speaker. Zero
wrong-speaker locks in §9's 32 present sessions was a small-sample artifact.
Correct locks fall from 90.63% to 79.25%, and target cpWER rises from 16.85% to
25.11%. §9's 40 sessions and this 3000-cut run are not the same corpus
selection, so the gap is not attributable to sample size alone — §9 was a
curated 32-present/8-absent screen, while this is the full test manifest. What
is established is that the full-corpus rates are these, and that §9's zeros do
not survive contact with the population.

186 of the 3000 trials required more than one enrollment utterance to reach the
mandatory full 12 s. The concatenation fix preserves that full 12 s enrollment;
silence padding was rejected. Before the fix, the first such trial aborted the
entire run: job `6177` died at trial 37 of 3000, making 6.2% of this corpus
unreachable.

This is Intel only. `node01` is an Intel cluster node; the AMD arm now appears
in §9d and **FAILED** non-inferiority. This is a **BASELINE**, not a gate, and
nothing here validates TS accuracy on the AMD hosts that actually serve traffic
(#59).

`tcpWER` from this harness is not trustworthy. The scorer emits the collar
warning throughout because references are utterance-level and mean word length
exceeds the 5 s collar. cpWER is not collar-sensitive. The tcpWER figures
(27.744% micro / 30.859% macro) are recorded as untrustworthy and are not an
accuracy claim.

The decode/audio ratio, 2144.1 / 25244.7 = **0.085**, is an offline
batch-of-one scoring figure on 16 cores. It is not a serving RTF and supports
no capacity claim.

**These counts are the pre-reconciliation gate.** Job `6205` (and its
reproduction `11247`) ran the accuracy harness's cumulative-13 gate. The
canonical production gate is a rolling 13-in-26 (#111,
`dicon_serve/service/target_evidence.py`); on the same 3000 recorded traces it
admits **1900 correct / 224 wrong**, i.e. **9.33%** wrong locks, against the
table's 237 / 9.875%. §9d and §9e quote those same cumulative-gate numbers
because they are the recorded Intel/AMD paired run; §9f carries the recomputed
canonical curve. The cpWER in this table was measured with the cumulative gate;
cpWER under the canonical gate is not re-measured and needs a new gate-eligible
run.

## 9d. TS on AMD is NOT gated — the paired run FAILED non-inferiority (SR-091, #59, 2026-09-05)

**Do not publish a TS accuracy claim for AMD hosts.** The paired AMD arm exists,
but it did not pass the predeclared non-inferiority rule.

Host: `sr-ts-amd-01`, `Standard_F16als_v6`, **AMD EPYC 9V74**, 16 physical
cores, 1 thread per core, 31 GB RAM, region `centralindia`, resource group
`sr-ts-amd`, created and deleted the same day (2026-09-04/05).

Harness: `scripts/evaluate_ts_accuracy.py`, run directly rather than through
the Slurm-only `slurm/ts_accuracy.sbatch`, with the same environment the sbatch
exports: `OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close
OMP_PLACES=cores HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
DICON_THREADS=16`. The one deviation was explicit `HF_HOME` =
`/home3/adnan/.cache/huggingface`, because the VM's home directory is not
`/home3/adnan`; it resolves the same cached `.nemo` file.

Everything was matched except the silicon:

| guarded field | Intel baseline (job 6205) | AMD candidate |
|---|---|---|
| `cutset_sha256` | `6b213f69bffcc8127243fd6bf44cb642e51c440de0b5e1480690fa6956490c29` | identical |
| `source_manifest_sha256` | `f7e1ecdec5933e165a79e686339fbdaa2bcaa5bbc8011bb64859c78667704b32` | identical |
| `requested_cuts` / `completed_cuts` | 3000 / 3000 | 3000 / 3000 |
| `gate_eligible` | true | true |
| `enrollment_excluded_cuts` | 0 | 0 |
| artifact `state_file_sha256` | `32e7ef5975fa877c6be2e946816fd359ed41b9fe17a16c9a693a72141b2bb198` | identical |
| torch | `2.6.0+cu124` | `2.6.0+cu124` |
| python | 3.10.20 | 3.10.20 |
| `torch_threads` / physical cores | 16 / 16 | 16 / 16 |
| host | `node01` (Intel) | `sr-ts-amd-01` (AMD EPYC 9V74) |
| `avx512_bf16` | false | **true** |

The cluster's own conda environment was shipped and unpacked at the identical
absolute path on the AMD host rather than rebuilt, so the interpreter and every
pinned wheel are the same bytes. This contrasts with §9b, which needed an
entire extra Intel re-run (job 3167) to rule out torch build, lhotse version,
artifact rebuild and node after the fact. The repo was pinned to commit
`cff4dc8` with a clean tree; the report records `git_commit`
`cff4dc8853258a012d02c741a9a346f909a0ed63` and `git_dirty false`.

| result | Intel (job 6205) | AMD (`sr-ts-amd-01`) |
|---|---:|---:|
| target-present / target-absent sessions | 2400 / 600 | 2400 / 600 |
| correct target locks | 1902 (79.25%) | 1902 (79.25%) |
| false rejections | 261 (10.875%) | 261 (10.875%) |
| wrong-speaker locks | 237 (9.875%) | 237 (9.875%) |
| target-absent false accepts | 2 (0.333%) | 2 (0.333%) |
| mean audio time to correct lock | 1.550241850683491 s | 1.550241850683491 s |
| target cpWER micro | 25.1137% | 25.3876% |
| target cpWER macro | 27.159% | 27.519% |
| cp errors / cp length | 11,372 / 45,282 | 11,496 / 45,282 |

**Every locking metric is bit-identical across the two silicons**, down to the
last digit of the mean lock time. As in §9b, where DER was bit-identical on all
2620 MT sessions, the fp32 streaming Sortformer agrees exactly across hosts;
only the quantized int8 ASR moves. The 9.875% wrong-speaker lock rate is
therefore a property of the MODEL, not of the host — a real finding for #78.
Both arms ran the pre-reconciliation cumulative-13 gate; §9c and §9f give the
canonical rolling gate's counts on the same traces.

**Verdict: `failed_noninferiority`.** Δ = **+0.2738 pp**, 95% CI
**[−0.080, +0.637] pp** against the predeclared **+0.10 pp** margin; in prose,
the regression is +0.274 pp and the CI upper bound is 6.4x the margin.
`p_batched_worse` was 0.9354 from 10,000 paired bootstrap samples, seed
20260806, base seed 20260805.

663 of 3000 sessions produced different text, 474 discordant, 637 words worse
against 513 better, net 124. The single worst session,
`2300-131720-0036_2094-142345-0039`, at −20 errors, is candidate-better. This
is broad two-directional drift that nets worse, not one pathological case.
Verdict JSON: `ts_accuracy/2026-09-05-amd-arm/verdict-intel-vs-amd.json`.

Elapsed time was **13,842.4 s (3 h 50 m 42 s)**, against Intel job `6205`'s
`03:50:14`. Model load was 24.22 s. Peak RSS was **8.27 GB** (Intel: 8.61 GB).
Decode was 2,109.2 s over 25,244.7 s of audio, ratio **0.084** (Intel 2,144.1 /
25,244.7 = 0.085). This is offline batch scoring, not a serving RTF, and
supports no capacity claim.

**For scale:** SR-070's single-speaker gate passed with **0.018 pp** of margin;
MT on AMD came in at **+0.173 pp** (§9b); TS on AMD comes in at **+0.274 pp**.
The harder the path, the worse int8-on-AMD looks against int8-on-Intel.

**What this does NOT cover.**

- One AMD host, one run per arm; no confidence interval ACROSS hosts.
- Offline batch scoring through `Pipeline.transcribe()` — no capacity, RTF or
  streaming-latency claim.
- `tcpWER` from this harness remains untrustworthy for the reason §9c already
  gives: the collar warning fires throughout because references are
  utterance-level. The AMD figures are 28.022% micro / 31.262% macro and are
  recorded as untrustworthy, not as an accuracy claim.
- **Do not publish a TS accuracy claim for AMD hosts.**

Cost: approximately 4.6 h of `F16als_v6` at $0.6260/hr, about **$2.9**, inside
the ~$10 ceiling the owner approved; resource group deleted the same day.

## 9e. The wrong-speaker TS locks concentrate by relative talk time (#78, 2026-09-05)

This is a descriptive breakdown of the Intel full-corpus TS baseline, Slurm job
`6205`, whose per-session rows are described in §9c. The 2,400 target-present
sessions contain 237 wrong-speaker locks (9.875%) and 261 false rejections. The
source, `scripts/analyze_ts_lock_failures.py` (added 2026-09-05), recomputes
all three counts from the rows and refuses to run if they disagree with the
run's own `summary`. These are the run's cumulative-13 counts; §9c and §9f note
that the canonical rolling gate would admit 224 wrong locks (9.33%) on the same
recorded traces. The concentration finding is about *which* sessions lock wrong,
not the gate that admits them.

The covariates are from the Libri2Mix TextGrids, not from the model.
`target_active_s` and `other_active_s` are each speaker's total non-empty
interval time. `target_activity_share` is `target_active_s / (target_active_s
+ other_active_s)`; `overlap_ratio_of_target` is both-active seconds divided by
`target_active_s`.

The quartile edges are 0.1552, 0.3943, 0.5030, 0.6111, and 0.8613.

| quartile | share range | n | wrong locks | rate | Wilson 95% | false rejections | wrong \| admitted |
|---|---|---:|---:|---:|---|---:|---:|
| Q1 | 0.155–0.394 | 600 | 16 | 2.67% | [1.65%, 4.29%] | 86 | **3.11%** |
| Q2 | 0.394–0.503 | 600 | 98 | 16.33% | [13.59%, 19.50%] | 68 | **18.42%** |
| Q3 | 0.503–0.611 | 600 | 97 | 16.17% | [13.44%, 19.33%] | 75 | **18.48%** |
| Q4 | 0.611–0.861 | 600 | 26 | 4.33% | [2.97%, 6.27%] | 32 | **4.58%** |

The rates are unconditional. The last column conditions on admission, which
matters because the quartiles reject at different rates. **The failures
concentrate where the two speakers hold similar amounts of the conversation.**
The middle two quartiles run about **6x** the wrong-lock rate of the outer two,
and the Wilson intervals of Q2/Q3 do not overlap those of Q1/Q4. The effect
survives conditioning on admission, so it is not an artifact of Q1 rejecting
more often.

Gender pairing is null: same is 125/1194 = 10.47% [8.86%, 12.33%]; different
is 112/1206 = 9.29% [7.78%, 11.06%]; two-sided Fisher exact **p = 0.339**.
Target gender is at most weak: F is 114/1248 = 9.13% [7.66%, 10.86%]; M is
123/1152 = 10.68% [9.02%, 12.59%]. The intervals overlap.

`overlap_ratio_of_target` is NOT independent evidence. It is rank-inverse to
`target_activity_share`, **Spearman −0.88**, because Libri2Mix `max` mode
contains the shorter utterance inside the longer one. Its quartiles are
degenerate: the top bin holds 1,183 sessions pinned at ratio 1.0 and one bin
holds only 17. They are not quoted as a separate result.

`target_active_s` alone is a much weaker axis than the share: its quartile rates
are 7.35%, 12.83%, 11.15%, and 8.17%. **Absolute** target talk time is not the
driver; talk time **relative to the other speaker** is.

This makes no causal claim and proposes no fix. No new inference run was made:
no model was loaded and no audio was decoded. The scope is Intel job 6205,
Libri2Mix-max 2-speaker, one run. §9d established that every TS locking metric
is bit-identical on AMD, so this breakdown is expected to hold on AMD, but it
was not recomputed there.

This does not block launch: TS is not exposed by the playground, which
hard-codes `mode: "mt_asr"`.

## 9f. The TS admission curve from one run (#78, 2026-09-15)

§9e could not be swept: its per-session rows carry no per-frame evidence score,
so the false-rejection / wrong-lock curve needed one new gate-eligible run with
`--dump-slot-activity`. `scripts/sweep_ts_operating_point.py` then computes
admission at any (threshold, frames) pair from the recorded primed-slot trace,
with no model and no decode.

**Run.** Slurm `11247` on `node08` (Intel Xeon Gold 6132, 16 cores, torch
`2.6.0+cu124`), the `slurm/ts_accuracy.sbatch` gate-eligible configuration:
`gate_eligible` true, `limit` null, `requested_cuts` = `completed_cuts` =
3000, `enrollment_excluded_cuts` 0. Artifact `state_file_sha256` `32e7ef59…`,
`cutset_sha256` `6b213f69…` and `source_manifest_sha256` `f7e1ecde…` are all
identical to §9c's job `6205`. Elapsed `04:19:00`, exit `0:0`; model load
35.4 s, decode 2,411.1 s over 25,244.7 s of audio, peak RSS 8.67 GB. The trace
and the run JSON are under
`/home3/adnan/data/TS_ASR/sr091_ts_accuracy_20260915/` (`slot-activity.jsonl`,
`result-11247.json`, `sweep-11247.json`).

**It ran the pre-reconciliation harness.** `result-11247.json` reports correct
locks 1902/2400, false rejections 261, wrong-speaker locks 237 (9.875%),
target-absent false accepts 2/600, and mean correct lock `1.550241850683491 s` —
digit-for-digit identical to §9d's paired Intel figure. Those are the
**cumulative-13** harness counts. The canonical production gate is a rolling
13-in-26, shared by the engine, the harness and this sweep since #111
(`dicon_serve/service/target_evidence.py`); recomputing it on this run's
`slot-activity.jsonl` dump gives:

| gate | correct locks | false rejections | wrong-speaker locks | absent accepts | mean correct lock |
|---|---:|---:|---:|---:|---:|
| `0.5 / 13` (production) | 79.17% (1900) | 11.50% (276) | **9.33% (224)** | 2/600 | 1.564 s |

The harness decoded only under the cumulative gate, so **cpWER under the
canonical gate is not re-measured** — admission is all a recorded dump can
answer. Every number below is recomputed offline from that dump with the gate
the service actually applies.

```bash
python scripts/sweep_ts_operating_point.py \
  --activity .../slot-activity.jsonl \
  --thresholds 0.3,0.4,0.5,0.6,0.7,0.8,0.9 \
  --frames 8,13,20,25,30,40 --json .../sweep-11247.json
```

The full 42-point grid is in `sweep-11247.json`. The tables below give the
Pareto frontier (no other sampled point has both more correct locks and fewer
wrong locks) and each knob moved alone.

### The frontier, loosest to tightest

| gate (threshold/frames) | correct locks | false rejections | wrong-speaker locks | absent false accepts | mean correct lock |
|---|---:|---:|---:|---:|---:|
| `0.4 / 13` | 79.21% (1901) | 10.58% (254) | 10.21% (245) | 3/600 | 1.512 s |
| `0.4 / 25` | 78.00% (1872) | 14.75% (354) | 7.25% (174) | 0/600 | 2.530 s |
| `0.5 / 13` **(production)** | 79.17% (1900) | 11.50% (276) | 9.33% (224) | 2/600 | 1.564 s |
| `0.5 / 20` | 78.29% (1879) | 13.88% (333) | 7.83% (188) | 0/600 | 2.166 s |
| `0.6 / 8` | 79.25% (1902) | 9.92% (238) | 10.83% (260) | 3/600 | 1.170 s |
| `0.6 / 13` | 78.96% (1895) | 12.38% (297) | 8.67% (208) | 1/600 | 1.612 s |
| `0.6 / 20` | 78.12% (1875) | 14.58% (350) | 7.29% (175) | 0/600 | 2.223 s |
| `0.6 / 25` | 76.92% (1846) | 16.54% (397) | 6.54% (157) | 0/600 | 2.637 s |
| `0.6 / 30` | 73.33% (1760) | 20.96% (503) | 5.71% (137) | 0/600 | 3.071 s |
| `0.6 / 40` | 63.38% (1521) | 32.00% (768) | 4.62% (111) | 0/600 | 3.939 s |
| `0.7 / 13` | 78.79% (1891) | 12.92% (310) | 8.29% (199) | 1/600 | 1.660 s |
| `0.7 / 20` | 77.71% (1865) | 15.29% (367) | 7.00% (168) | 0/600 | 2.278 s |
| `0.7 / 25` | 76.00% (1824) | 17.58% (422) | 6.42% (154) | 0/600 | 2.693 s |
| `0.7 / 40` | 62.25% (1494) | 33.42% (802) | 4.33% (104) | 0/600 | 4.013 s |
| `0.8 / 13` | 78.42% (1882) | 13.58% (326) | 8.00% (192) | 0/600 | 1.705 s |
| `0.8 / 20` | 77.08% (1850) | 16.08% (386) | 6.83% (164) | 0/600 | 2.334 s |
| `0.8 / 25` | 75.42% (1810) | 18.54% (445) | 6.04% (145) | 0/600 | 2.763 s |
| `0.8 / 30` | 71.42% (1714) | 23.17% (556) | 5.42% (130) | 0/600 | 3.204 s |
| `0.8 / 40` | 60.83% (1460) | 35.12% (843) | 4.04% (97) | 0/600 | 4.094 s |
| `0.9 / 20` | 75.50% (1812) | 18.38% (441) | 6.12% (147) | 0/600 | 2.458 s |
| `0.9 / 25` | 73.08% (1754) | 21.46% (515) | 5.46% (131) | 0/600 | 2.897 s |
| `0.9 / 30` | 69.46% (1667) | 25.71% (617) | 4.83% (116) | 0/600 | 3.349 s |
| `0.9 / 40` | 58.54% (1405) | 37.79% (907) | 3.67% (88) | 0/600 | 4.254 s |

### Threshold alone, `frames=13`

| threshold | correct | false rejections | wrong locks | absent accepts | mean lock |
|---|---:|---:|---:|---:|---:|
| `0.3` | 79.25% (1902) | 9.46% (227) | 11.29% (271) | 6/600 | 1.449 s |
| `0.4` | 79.21% (1901) | 10.58% (254) | 10.21% (245) | 3/600 | 1.512 s |
| `0.5` | 79.17% (1900) | 11.50% (276) | 9.33% (224) | 2/600 | 1.564 s |
| `0.6` | 78.96% (1895) | 12.38% (297) | 8.67% (208) | 1/600 | 1.612 s |
| `0.7` | 78.79% (1891) | 12.92% (310) | 8.29% (199) | 1/600 | 1.660 s |
| `0.8` | 78.42% (1882) | 13.58% (326) | 8.00% (192) | 0/600 | 1.705 s |
| `0.9` | 77.67% (1864) | 15.08% (362) | 7.25% (174) | 0/600 | 1.821 s |

### Frame count alone, `threshold=0.5`

| frames | correct | false rejections | wrong locks | absent accepts | mean lock |
|---|---:|---:|---:|---:|---:|
| `8` | 79.25% (1902) | 9.33% (224) | 11.42% (274) | 6/600 | 1.110 s |
| `13` | 79.17% (1900) | 11.50% (276) | 9.33% (224) | 2/600 | 1.564 s |
| `20` | 78.29% (1879) | 13.88% (333) | 7.83% (188) | 0/600 | 2.166 s |
| `25` | 77.42% (1858) | 15.58% (374) | 7.00% (168) | 0/600 | 2.587 s |
| `30` | 74.38% (1785) | 19.50% (468) | 6.12% (147) | 0/600 | 3.013 s |
| `40` | 64.67% (1552) | 30.42% (730) | 4.92% (118) | 0/600 | 3.869 s |

### Reading

**The threshold is the efficient knob; the frame count mostly buys lock
latency.** At `frames=13`, moving the threshold `0.5 -> 0.8` removes 32 of the
224 wrong locks (9.33% -> 8.00%) at a cost of 18 correct locks (79.17% ->
78.42%) and 0.14 s on the mean correct lock. Removing a similar number of
wrong locks by raising the frame count to 20 at `threshold=0.5` removes 36 but
costs 21 correct locks and 0.46 s. The two points trade within a few locks of
each other; the threshold is the cheaper knob.

**Every point that removes wrong locks also gives up correct locks.** No
sampled operating point keeps the 79.17% correct-lock rate and reduces the
wrong-lock rate. The production gate sits on the cheap end of that trade: the
`0.3` threshold adds 47 wrong locks for 2 extra correct locks, and the frame
count of 13 removes 50 wrong locks for 2 correct ones against 8.

**One gate, one definition (#111).** The sweep, `scripts/evaluate_ts_accuracy.py`
and `dicon_serve/service/real_engine.py` all call
`dicon_serve/service/target_evidence.py`: a hard `0.5` threshold and
`ceil(min_seconds * 12.5)` active frames in a rolling double-length window.
With the default `target_min_evidence_seconds = 1.0` that is **13 active frames
in a rolling 26-frame window (1.04 s)** — what `docs/API.md` and §9 already
described. Before the reconciliation the engine truncated `12.5` to 12 frames
and the harness counted cumulatively with no window. On the 3000 recorded traces
the canonical gate admits 1900 correct / 224 wrong; the engine's old 12-in-24
gave 1902 / 236 and the harness's cumulative-13 gave 1902 / 237. That
reconciliation is why the tables above differ from the first version of this
section.

**This is admission only.** cpWER at any other operating point is not
obtainable offline, because it needs the decode that runs after admission; the
sweep prints that limitation itself. The wrong locks removed are not attributed
here to §9e's talk-time quartiles — that needs a per-session join and is not
claimed.

**Libri2Mix-max is not real audio, and this curve is a property of that
corpus.** It is two speakers, fully overlapping, clean 16 kHz, with close-mic
LibriSpeech enrollment and utterance-level references; the model's four slots
are never stressed by more than two identities. The serving domain is far-field
meetings — AMI-SDM at 24.83% DER and NOTSOFAR ≤4-speaker at 19.73% — where the
error budget is dominated by diarization failures (missed speakers, slot
confusion, the four-slot cap), not by the evidence gate (§9, §10). **No
operating-point curve exists on real or meeting audio, and the gate has not
been tuned on either.** The direction of the trade (a higher threshold removes
wrong locks and adds rejections) is expected to carry, but the point does not
transfer and must not be adopted for production on this evidence alone. TS is
not exposed by the playground, so nothing regresses by waiting.

Intel, Libri2Mix-max 2-speaker, one run, recomputed offline with the canonical
rolling gate. §9d established that every TS locking metric is bit-identical
across Intel and AMD, so this is expected to hold on AMD, but it was not
recomputed there. **No gate value moved:** the shared gate is `0.5` / `13` with
`target_min_evidence_seconds = 1.0`, and choosing another point stays the
owner's decision.

### The canonical-gate cpWER, measured (job 11359, 2026-09-16)

The offline sweep above answers admission only. The owner asked for the
canonical gate's cpWER, and a fresh gate-eligible run of
`slurm/ts_accuracy.sbatch` on the reconciled harness supplied it: Slurm `11359`
on `node01`, Intel, the published artifact `32e7ef59…`, `gate_eligible` true,
3000/3000 cuts, `COMPLETED` in `03:48:29`, from a clean checkout at `c87ac34`.

At the canonical gate `0.5 / 13` it admits **1900 correct / 224 wrong /
276 rejected / 2 absent false accepts** — bit-for-bit the offline sweep's
counts — and the decoded target **cpWER is 25.20% micro / 27.29% macro**
(`cp_errors` 11412 / `cp_length` 45282) over the 2400 target-present sessions.
The old cumulative-13 harness reported 25.11%; the canonical gate rejects 15
sessions the old harness admitted, which is the whole of the difference. This
supersedes the old summary as the canonical-gate number. Rejected sessions
still contribute their references, so this is the gate's real cost, not a
corrected-only rate.

## 9g. Target-speaker admission on real meeting audio (#78, 2026-09-16)

§9f's curve is Libri2Mix-max — two speakers, clean, close-mic enrollment — and
it could not speak for the serving domain. This section is the real-domain
measurement the owner asked for: **one harness,
`scripts/evaluate_ts_admission_meetings.py`, run on AMI-SDM and NOTSOFAR
≤4-speaker**, reported per corpus, using the canonical gate and the same
`scripts/sweep_ts_operating_point.py` as §9f.

**Protocol, and why it is non-leaky.** A target-present trial enrolls the target
speaker from a **different recording** that contains them (AMI: a sibling
meeting of the same scenario; NOTSOFAR: another ≤4-speaker eval recording). A
target-absent trial enrolls a speaker who does not appear in the meeting at
all. Enrollment is 12.0 s concatenated from **solo** intervals only, so it never
contains a second voice. Both mixture and enrollment are far-field array audio,
which is harder than Libri2Mix's close-mic LibriSpeech enrollment. The harness
emits the same slot-activity JSON Lines as the Libri2Mix harness, so the one
shared gate defines admission. It never loads the ASR decoder: **there is no
meeting cpWER here** and none may be inferred.

Intel, CPU, fp32 diarizer + the published x86 int8 artifact
(`state_file_sha256 32e7ef59…`); one gate-eligible run per corpus
(`slot-activity-*.jsonl` under
`/home3/adnan/data/TS_ASR/sr091_ts_admission_20260916/`).

| corpus | meetings | audio | present trials | absent trials |
|---|---:|---:|---:|---:|
| AMI-SDM test (4 scenarios × 4) | 16 | 9.06 h | 63 | 16 |
| NOTSOFAR ≤4 spk (70 of 80 eval recordings) | 70 | 7.07 h | 262 | 70 |

AMI-SDM, `frames=13`:

| gate | correct | false reject | wrong lock | absent false accept |
|---|---:|---:|---:|---:|
| `0.5 / 13` (production) | 82.5% (52/63) | 0.0% (0/63) | 17.5% (11/63) | 87.5% (14/16) |
| `0.6 / 13` | 82.5% (52/63) | 0.0% (0/63) | 17.5% (11/63) | 81.2% (13/16) |
| `0.7 / 13` | 82.5% (52/63) | 0.0% (0/63) | 17.5% (11/63) | 75.0% (12/16) |
| `0.8 / 13` | 82.5% (52/63) | 0.0% (0/63) | 17.5% (11/63) | 62.5% (10/16) |
| `0.9 / 13` | 82.5% (52/63) | 1.6% (1/63) | 15.9% (10/63) | 56.2% (9/16) |

NOTSOFAR ≤4-speaker, `frames=13`:

| gate | correct | false reject | wrong lock | absent false accept |
|---|---:|---:|---:|---:|
| `0.5 / 13` (production) | 68.3% (179/262) | 3.1% (8/262) | 28.6% (75/262) | 90.0% (63/70) |
| `0.6 / 13` | 68.3% (179/262) | 3.4% (9/262) | 28.2% (74/262) | 84.3% (59/70) |
| `0.7 / 13` | 67.9% (178/262) | 6.1% (16/262) | 26.0% (68/262) | 82.9% (58/70) |
| `0.8 / 13` | 67.9% (178/262) | 7.6% (20/262) | 24.4% (64/262) | 71.4% (50/70) |
| `0.9 / 13` | 67.6% (177/262) | 11.8% (31/262) | 20.6% (54/262) | 64.3% (45/70) |

The tightest sampled point, `0.7 / 25`, still leaves absent false accepts at
62.5% (AMI) and 62.9% (NOTSOFAR). The full grids are re-derivable from the
recorded `slot-activity-*.jsonl`.

### Reading

**`0.8 / 13` does not transfer, and neither does §9f's direction.** On AMI the
gate is inert: from `0.3 / 8` to `0.7 / 25` the correct and wrong counts never
move (52 / 11) and the false-rejection count is **zero at every point**; only
the absent false-accept rate falls, from 87.5% to 62.5%, and no further. On
NOTSOFAR, `0.5 -> 0.9` at `frames=13` removes 21 of 75 wrong locks for 2 correct
locks and 24 extra rejections.

**The failure is slot assignment, not low evidence.** A wrong lock here means
the primed slot was confidently active — it reached 13-in-26 frames easily — but
it was the wrong speaker's slot. No threshold separates that, because the
evidence is real; it is evidence for the wrong identity. The same mechanism
admits absent speakers at 62–90%: the enrolled stranger's prefill still lights
one slot, and the meeting keeps that slot active.

**This is materially worse than Libri2Mix, and the corpus is why.** Wrong locks
are 17.5% (AMI) / 28.6% (NOTSOFAR) against 9.33%, and absent false accepts are
87.5% / 90.0% against 0.33%. §9 and §10 predicted that the meeting error budget
is dominated by diarization — missed speakers, slot confusion, the four-slot
cap — and the admission curve confirms it and shows the gate cannot fix it.

**Effect on the deferred `0.8 / 13`.** It was conditional on a meeting-domain
curve that supported it. It does not: on NOTSOFAR it removes 11 wrong locks for
1 correct lock and 12 extra rejections, on AMI it removes none, and it leaves
absent false accepts above 60% on both. **No gate value moved** — the shared
gate is `0.5` / `13` with `target_min_evidence_seconds = 1.0` — and this
evidence argues against moving it. The wrong-lock and absent problems need
better slot assignment or a speaker-verification stage, not a threshold.

**Limits.** Intel CPU, one run per corpus, not AMD. Admission only, no cpWER.
The samples are small: AMI is 63 present / 16 absent over four four-person
scenarios, so its rates carry wide intervals; NOTSOFAR is 70 of 80 eval
recordings, all ≤4 speakers. The reference slot is the harness's greedy oracle
mapping, identical to the Libri2Mix harness; a "wrong lock" is admitted with the
primed slot not equal to the mapped target slot. Enrollment recordings are
themselves test-set meetings in the same corpus (a different recording, by
design), not held-out train audio.

## 9h. Where meeting wrong locks and absent false accepts come from (#112, 2026-09-16)

§9g established that the evidence gate cannot fix meeting admission: a wrong
lock means the primed slot is genuinely active. This section measures what that
activity is. `scripts/attribute_ts_meeting_admission.py` joins a recorded
slot-activity dump to the run's lhotse manifest, rebuilds each reference
speaker's frame activity from the manifest's supervisions, and asks which
speaker the primed slot's active frames belong to. It recomputes the gate's own
correct / wrong / reject / absent counts and refuses to report unless they
reproduce the run's summary; here they reproduce §9g exactly. It reads only
recorded dumps and manifests: no checkpoint was loaded and these are not new
model runs.

| corpus | correct target share (mean / median) | wrong target share (mean / median) | wrong locks on another speaker | wrong locks with the target in the primed slot | absent-accept primed-slot purity |
|---|---:|---:|---:|---:|---:|
| AMI-SDM | 0.876 / 0.922 | 0.469 / 0.418 | 7 / 11 | 4 / 11 | 0.780 |
| NOTSOFAR ≤4 spk | 0.918 / 0.945 | 0.481 / 0.430 | 42 / 75 | 33 / 75 | 0.894 |

"Target share" is the fraction of the primed slot's frames at or above the `0.5`
threshold that overlap the target speaker's reference activity. "Other speaker"
counts a wrong lock whose target share is below `0.5`; the split at `0.5` is a
convention, and the means and medians carry the same information without it.

**A wrong lock is two failures in one bucket.** About 40% (4/11 AMI, 33/75
NOTSOFAR) have the target as the primed slot's majority speaker — the lock is on
a slot the target really occupies, and the greedy reference mapping gave that
slot to someone else. These are shared-slot / assignment ambiguities, and
rejecting on ambiguity is the safe response. The other ~60% (7/11, 42/75) are
locks on a slot dominated by a different identity: a prefill or slot-assignment
error that no evidence threshold can reach. A correct lock's primed slot is the
target 88–92% of the time, so the two populations separate on the target share,
not on how confident the slot is.

**Absent false accepts are speaker-verifiable.** When an enrolled stranger is
absent, the meeting still lights a slot, and that slot is a real present speaker:
its purity (the largest single-speaker share of the active frames) is 0.78 (AMI)
/ 0.89 (NOTSOFAR). That is the signal a verification stage would use — compare
the primed slot's audio with the enrollment and refuse the lock when it matches a
different, more confident identity. It is also why a threshold cannot help: the
evidence is real, it just belongs to the wrong person.

**What this means for the fix.** The two wrong-lock populations and the absent
accepts need different mechanisms: speaker verification on the primed slot
reaches the other-speaker wrong locks and the absent accepts, and reject-on-
ambiguity reaches the shared-slot wrong locks. The follow-up is
[#112](https://github.com/adnan-azmat/speechrelay/issues/112); no gate value
moved and TS stays unexposed.

**Limits.** The AMI sample is small (11 wrong locks over 16 four-person
meetings), so its split carries wide intervals; NOTSOFAR (75 wrong locks, 70
recordings) is the stronger estimate. The reference activity is the manifest's
supervisions at the 12.5 Hz gate rate, the same oracle the harness's greedy
mapping uses; a slot is attributed to its dominant overlap, so simultaneous
speech inside one slot is recorded as the majority speaker rather than modelled.
The dumps are under
`/home3/adnan/data/TS_ASR/sr091_ts_admission_20260916/attribution/`.

## 9i. A small pooled probe of verification and ambiguity gates (#112, 2026-09-16)

§9h said the fix needs two mechanisms and the owner asked to test both on a small
probe before committing to either. This is that probe. The meeting harness now
records, per trial, a TitaNet cosine between the 12 s enrollment and the primed
slot's soft-masked audio (`--verify`), plus the enrollment's Sortformer
cache-profile similarity to the primed slot and its margin over the best other
slot. `scripts/sweep_ts_meeting_verification.py` sweeps reject-below thresholds
offline; it never loads a model and says nothing about cpWER.

**Probe.** Slurm `11469` (AMI-SDM) and `11470` (NOTSOFAR ≤4-speaker) on `node01`,
clean `b195274`. AMI is four meetings, one per scenario (`EN2002a`, `ES2004a`,
`IS1009a`, `TS3003a`), one present and one absent trial each; NOTSOFAR is 12 of
the 70 ≤4-speaker recordings, two present and one absent each. 28 present / 16
absent trials. TitaNet is `titanet-l`, CPU fp32; admission is the unchanged
`0.5 / 13` gate and the enrollment protocol is §9g's.

Score by outcome, mean:

| corpus | score | correct lock | wrong lock | absent accept |
|---|---|---:|---:|---:|
| AMI-SDM | TitaNet cosine | 0.403 (n=3) | 0.302 (n=1) | 0.132 (n=4) |
| AMI-SDM | cache profile | 0.873 (n=3) | 0.646 (n=1) | 0.559 (n=4) |
| NOTSOFAR ≤4 spk | TitaNet cosine | 0.529 (n=18) | 0.219 (n=5) | 0.222 (n=10) |
| NOTSOFAR ≤4 spk | cache profile | 0.703 (n=18) | 0.678 (n=5) | 0.712 (n=11) |

**The TitaNet cosine separates; the cache profile does not; the ambiguity margin
is inverted.** On NOTSOFAR the enrollment-to-slot cosine is 0.529 for correct
locks against ~0.22 for both wrong locks and absent accepts. The Sortformer cache
profile is flat across the three classes (~0.70), the same failure the Libri2Mix
cache screen recorded. The best-minus-second `profile_margin` is *higher* for bad
locks (0.22–0.25) than for correct ones (0.12), so reject-on-ambiguity would
remove correct locks first and is refuted as a signal here.

Rejecting below a TitaNet cosine, calibrated on NOTSOFAR at a 10% correct-lock
budget, chooses `0.30`:

| corpus | threshold | correct kept | wrong removed | absent removed |
|---|---:|---:|---:|---:|
| NOTSOFAR (calibration) | 0.30 | 17 / 18 | 4 / 5 | 7 / 11 |
| AMI-SDM (transfer) | 0.30 | 2 / 3 | 0 / 1 | 4 / 4 |

At the zero-correct-cost point `0.20`, NOTSOFAR keeps 18/18 correct and removes
2/5 wrong and 5/11 absent accepts; AMI at the same threshold loses 1/3 correct to
remove all four absent accepts. Thresholds below `0.10` do nothing.

**Reading.** A voice check is worth a real measurement; the cache-profile and
ambiguity-margin mechanisms are not. The signal is the absolute cosine, not any
margin. The probe is far too small to set a production threshold, and it does not
transfer cleanly at one value (AMI's correct cosines are lower than NOTSOFAR's),
so a full per-corpus run with the same calibrate-on-one/report-on-the-other split
is the next step. No serving default moved and TS stays unexposed.

**Limits.** 28 present / 16 absent trials, one run, Intel `node01`, admission
only, no cpWER. One absent trial had no embeddable slot audio (its soft weights
never reached half a second) and is absent from the cosine column. The AMI arm is
four meetings, so its rates carry wide intervals. Results are under
`/home3/adnan/data/TS_ASR/sr091_ts_probe_20260916/`.

## 9j. The full meeting corpora confirm the voice check (#112, 2026-09-16)

§9i's probe was 28 present / 16 absent trials. This is the full run: both corpora,
the same non-leaky harness with `--verify`, admission only. Slurm shards
`11471`–`11501` on `node01`/`node09` (the owner's reserved nodes excluded), all
15 `passed`, `git_dirty` false (shards `11471`–`11473` at `d045d6a2`, the rest at
`672670e7`). AMI-SDM is 16 meetings, 63 present / 16 absent; NOTSOFAR ≤4-speaker
is 70 recordings, 262 present / 70 absent. The gate reproduces §9g exactly (AMI
52 / 11 / 0 / 14; NOTSOFAR 179 / 75 / 8 / 63), so the baseline is unchanged.

Mean enrollment-to-primed-slot cosine by outcome:

| corpus | correct lock | wrong lock | absent accept |
|---|---:|---:|---:|
| AMI-SDM | 0.515 (n=52) | 0.231 (n=11) | 0.127 (n=14) |
| NOTSOFAR ≤4 spk | 0.539 (n=179) | 0.259 (n=73) | 0.190 (n=58) |

The cache profile is again flat or inverted (AMI 0.795 / 0.795 / 0.685; NOTSOFAR
0.681 / 0.737 / 0.682), and the best-minus-second ambiguity margin is again
inverted (correct 0.106 / 0.155 against absent 0.278 / 0.293), so
**reject-on-ambiguity and cache-profile matching are refuted on the full corpora
too.** Only the absolute TitaNet cosine separates.

**Calibrated on NOTSOFAR at a 10% correct-lock budget, reported on AMI** —
reject below cosine `0.30`:

| corpus | correct kept | wrong removed | absent removed |
|---|---:|---:|---:|
| NOTSOFAR (calibration) | 170 / 179 (−5.0%) | 45 / 75 (−60.0%) | 47 / 63 (−74.6%) |
| AMI-SDM (transfer) | 48 / 52 (−7.7%) | 7 / 11 (−63.6%) | 14 / 14 (−100%) |
| pooled | 218 / 231 (−5.6%) | 52 / 86 (−60.5%) | 61 / 77 (−79.2%) |

The cheaper point `0.20` keeps 229 / 231 correct (−0.9%) and removes 36 / 86
wrong (−41.9%) and 47 / 77 absent accepts (−61.0%). Thresholds at or below
`0.10` do nothing.

**This is the measured reduction #112 asked for:** about 60% of wrong locks and
75–100% of absent accepts removed for about 5–8% of correct locks, calibrated on
one corpus and reported on the other, same non-leaky protocol. It does **not** set
a production threshold and nothing is wired into serving; a gated build is the
owner's decision and is a serving change.

**Limits.** Intel CPU, admission only, no cpWER. The correct-lock loss is real:
a rejected lock suppresses output rather than returning a transcript, and the
fewer-than-total `n` in the table is trials whose soft-masked slot never reached
half a second and could not be embedded (2 wrong and 5 absent on NOTSOFAR, none
on AMI). The cosine is over the whole meeting's soft-masked primed-slot audio,
not causal at lock time, so a live gate would need the causal form re-measured.
Results are under `/home3/adnan/data/TS_ASR/sr091_ts_verify_20260916/`
(`sweep-full.json`, `result-*-full-*.json`).

## 9k. The causal (lock-time) voice check does not separate (#112, 2026-09-16)

§9j's reduction used the whole meeting's primed-slot audio. A live gate must
decide at the lock, so the owner asked to test the causal form before building.
The harness now records the same cosine from the meeting start to the lock and to
lock +3 s and +5 s (`verify_cosine_lock`, `..._lock3`, `..._lock5`), on the same
44-trial pooled subset as §9i: AMI-SDM 4 meetings (8 trials) and NOTSOFAR 12
recordings (36 trials). Slurm `11545` (AMI) and `11546` (NOTSOFAR), clean
`d12a8ca`, both `passed`.

Mean cosine by outcome:

| score | AMI correct | AMI absent | NOTSOFAR correct | NOTSOFAR absent |
|---|---:|---:|---:|---:|
| whole meeting | 0.403 | 0.132 | 0.529 | 0.222 |
| at lock | 0.036 (n=2) | 0.084 (n=3) | 0.234 (n=9) | 0.152 (n=6) |
| lock +3 s | 0.070 | 0.066 | 0.368 (n=14) | 0.175 (n=8) |
| lock +5 s | 0.081 | 0.080 | 0.438 (n=14) | 0.183 (n=8) |

**At the lock the score is flat and often unavailable.** Correct and absent
overlap on both corpora, and about half the trials have less than half a second
of weighted slot audio at lock time and cannot be embedded at all (the reduced
`n`). A lock-time gate therefore does not exist on this evidence.

**A short delay helps NOTSOFAR and fails AMI.** At lock +3 s or +5 s on NOTSOFAR
a threshold `0.20` keeps 17/18 correct and removes 3/5 wrong and 5/11 absent
accepts. The same threshold on AMI keeps **0/3** correct, because AMI's causal
cosines are 0.07–0.08 for every class and there is no separation to threshold.
The AMI arm is only three correct locks, but the flatness is not a direction
artefact: correct is *below* absent at each cutoff.

**Reading.** The §9j reduction is a property of the accumulated meeting, not of
the first seconds, and the causal gate a live service would need does not
reproduce it. **The build is stopped** (`docs/DECISIONS.md`). No serving default
moved and TS stays unexposed. A future attempt needs a different mechanism
(accumulate longer before locking, a different embedding, or slot assignment),
which is a new measurement, not a re-run of this one.

**Limits.** Same as §9i: 44 trials, one Intel run per corpus, admission only, no
cpWER. The causal score is weak in absolute terms because the masked far-field
slot audio is short and noisy; longer minimum waits and other embeddings were
not tested. Results under
`/home3/adnan/data/TS_ASR/sr091_ts_verify_early_20260916/`.

## 10. What the model is, in accuracy terms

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
