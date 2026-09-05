# Performance — the measurement record

Every number here was measured, not estimated. Where a figure was later
corrected, the correction is shown next to it, because the corrections are the
most useful part of this document.

**Hardware unless stated otherwise:** Intel Xeon Gold 6238R (Cascade Lake,
2019), 2 sockets × 28 physical cores, 503 GB RAM, 16 threads, one 33 s
2-speaker recording, `att_context [70, 13]`.

**ISA:** AVX-512 with `avx512_vnni`, but **no `avx512_bf16` and no AMX**. That
one fact drives most of the precision decisions below.

---

## 1. Headline

| configuration | RTF | latency | RSS |
|---|---|---|---|
| baseline, as found | 0.671 | 2.16 s | 6.89 GB |
| batched fp32 + tuned diarizer | **0.358** | 2.40 s | 5.22 GB |
| batched int8 + tuned diarizer | **0.278** | 2.40 s | 7.78 GB* |
| **+ malloc_trim + FDDT fusion (shipped)** | **0.31** | 2.40 s | **2.93 GB** |

\* int8's *peak* RSS is higher because `quantize_dynamic` runs after the fp32
checkpoint is already resident. The pre-quantized artifact fixes that: peak
3.80 GB.

The unmodified pipeline was **already faster than real time on CPU** — every
stage was device-parametric, with no `.cuda()`, no autocast, no flash-attention,
no `torch.compile` anywhere. The work here made it 2.4x faster and 2.4x smaller.

## 2. Where the time goes

Per session, per second of audio:

| stage | what it is | cost |
|---|---|---|
| streaming Sortformer | 117.7M params, emits (T, 4) slot probabilities at 12.5 Hz | fixed **~135 ms per step** |
| STNO derivation | 4-channel mask per speaker, pure numpy | negligible |
| DiCoN encoder + RNNT | 752.6M params, 3.01 GB fp32 | ~150 ms per 1.12 s chunk, **all speakers batched** |

## 3. Batching speakers — the single biggest ASR win

A streaming step pushes only 14 encoder frames through 750M parameters, so cost
is dominated by fixed per-step work rather than arithmetic:

| batch (speakers) | 1 | 2 | 3 | 4 | 6 | 8 |
|---|---|---|---|---|---|---|
| step time, fp32 | 152 ms | 236 | 249 | 259 | 297 | 322 |
| step time, int8 | 118 ms | 170 | 181 | 197 | — | 280 |

**The first speaker costs ~152 ms; each additional one costs 10–20 ms.** Eight
speakers cost 2.1x one speaker, not 8x. So N sequential per-speaker streamers
pay the fixed cost N times for nothing.

The curve fits `T(B) = T_fixed + B·T_incr`, which is consistent both with
"bound by streaming weights from DRAM" and with "bound by fixed per-step
dispatch overhead". The implied weight bandwidth is only ~20 GB/s, well under
what this socket can do, so it is likely a mix. Either way the conclusion —
batch the speakers — is the same.

End-to-end A/B, before and after the diarizer was tuned:

| config | RTF | diar | ASR | speedup | divergence vs ref | RSS |
|---|---|---|---|---|---|---|
| `seq_fp32` (baseline) | 0.672 | 0.246 | 0.425 | — | — | 7.03 GB |
| `batch_fp32` | 0.463 | 0.239 | 0.223 | **1.45x** | **0.0000** | **5.15 GB** |
| `batch_int8` | 0.395 | 0.243 | 0.152 | 1.70x | 0.1212 | 6.92 GB |
| `seq_fp32` + 12:4 diarizer | 0.424 | 0.122 | 0.302 | 1.58x | — | 7.05 GB |
| `batch_fp32` + 12:4 | **0.358** | 0.125 | 0.233 | **1.88x** | **0.0000** | **5.22 GB** |
| `batch_int8` + 12:4 | **0.278** | 0.125 | 0.152 | **2.41x** | 0.1085 | 7.78 GB |

**Batching is bit-exact** — WER 0.0000 against the per-speaker path, identical
word timings — *and* uses less memory, because it holds one set of encoder
caches instead of N. It is a pure win and is on by default.

## 4. Diarizer: cadence, not precision

Quantizing Sortformer produced **no** speedup (0.243 → 0.247 RTF), which ruled
out weight bandwidth and pointed at per-step overhead. Sweeping the streaming
cadence confirmed it — **ms per step is flat** regardless of how much audio a
step covers:

| chunk:right-ctx | latency | RTF | steps/audio-s | ms/step | frame agreement |
|---|---|---|---|---|---|
| 6:7 *(NVIDIA's preset)* | 1.04 s | 0.278 | 2.10 | 132 | — |
| **12:4** *(shipped)* | **1.28 s** | **0.167** | 1.07 | 136 | **99.1%** |
| 12:7 | 1.52 s | 0.151 | 1.07 | 142 | 98.9% |
| 24:7 | 2.48 s | 0.074 | 0.53 | 138 | 98.5% |
| 48:7 | 4.40 s | 0.039 | 0.27 | 148 | 98.4% |

NVIDIA's own model card independently validates the mechanism: on identical
hardware, RTF 0.093 at 1.04 s latency versus 0.002 at 30.4 s — **46x from chunk
size alone.**

The diarizer is small enough that fewer threads might plausibly suit it better.
Measured, they do not: it keeps scaling to 16 like the ASR does (4 threads
0.261, 8 threads 0.189, 16 threads 0.166 at 12:4). **One thread budget serves
both models.**

> ### The `fifo_len` mistake — worth reading before you trust a proxy metric
>
> `fifo_len` is PAST context, so shrinking it costs no lookahead at all, and at
> `fifo_len=40` it cut diarizer RTF 20% at **99.45% frame agreement** on a 33 s
> clip. It was made the default on that basis. Scoring real DER on real
> meetings showed the decision was wrong:
>
> ```
> AMI, 12:4, fifo=188   DER 24.83%   (miss 20.39  fa 1.70  conf  2.74)
> AMI, 12:4, fifo= 40   DER 35.95%   (miss 21.04  fa 1.84  conf 13.07)
> ```
>
> **+11.1 pp, essentially all speaker CONFUSION (4.8x).** The FIFO is the
> diarizer's short-term speaker memory; starving it makes the model lose track
> of *who* spoke while still correctly detecting *that* someone spoke. Frame
> agreement is blind to identity swaps, so it could never have caught this.
> Reverted to 188.
>
> The same shape recurred with `right_context`: the RTF reasoning was right
> (0.169 vs 0.167) and the conclusion still wrong — rc 4→1 costs **+10.1 pp
> DER**, because right context is genuine future evidence the diarizer uses to
> decide identity. **Cheap in compute is not cheap in accuracy.**

## 5. Precision: only int8 is real on this hardware

One precision per process, measured on the real model:

| precision | ms/step | pipeline RTF | real time? | RSS |
|---|---|---|---|---|
| **int8 per-channel** | **145.7** | **0.256** | yes, fastest | 4.89 GB |
| fp32 | 218.5 | 0.321 | yes | 7.05 GB |
| bf16 | 294.7 | 0.389 | yes, but slower than fp32 | 5.99 GB |
| fp16 | 2309.5 | 2.188 | **no** | 5.91 GB |
| fp8 | — | — | **cannot execute** | — |

### Why fp32 beats bf16 and fp16 here

The intuitive answer — "reduced precision is slow because operands get cast to
fp32 on the fly" — is measurably wrong. Casting is nearly free (512×2048
matmul):

| path | time | vs fp32 |
|---|---|---|
| fp32 matmul | 1.080 ms | 1.0x |
| cast both bf16 operands to fp32 | 0.130 ms | (3% of its own matmul) |
| **bf16 upconvert + fp32 kernel** | 1.157 ms | **1.1x** |
| bf16 native path | 4.269 ms | 4.0x |
| **fp16 upconvert + fp32 kernel** | 1.151 ms | **1.1x** |
| fp16 native path | 1622.8 ms | **1502x** |

Manually upconverting and calling the fp32 kernel costs 1.1x — that *is* the
"converts on the fly" hypothesis, priced. The native paths are 3.7x and 1410x
worse than that bound, so the cost is **which kernel torch dispatches**, not the
conversion.

The shape sweep separates the two failure modes:

| shape | bf16 ÷ fp32 | fp16 ÷ fp32 |
|---|---|---|
| 14×1024 | 4.0 | 709 |
| 256×1024 | 4.7 | 1793 |
| 1024×4096 | 5.2 | 2728 |

bf16 holds a roughly constant 4–5x: a real kernel exists, it is just not
optimized for an ISA without `avx512_bf16`. fp16 *degrades with size* — the
signature of an unblocked scalar fallback falling out of cache.

Consequences:

* **int8 is the useful reduced precision**, because VNNI gives it native GEMM.
* **bf16 is a dead end on pre-Sapphire-Rapids hardware.** `bf16_is_native()`
  checks the ISA rather than assuming.
* **fp8 has no CPU silicon** until Intel Diamond Rapids (2027); `AMX-FP8` is
  `diamondrapids`-only in GCC and LLVM.
* Low-precision **storage** with fp32 **compute** costs only ~1.1x while keeping
  the memory saving — which is why the fake-quant accuracy numbers in
  [`ACCURACY.md`](ACCURACY.md) are the right ones to reason about for hardware
  that *can* run those formats.

No node on this cluster has bf16, including the 2021 Ice Lake part. AVX512-BF16
arrived with Sapphire Rapids, not Ice Lake.

## 6. Memory

The 7 GB was mostly **dead heap**. Restoring a `.nemo` deserializes the full
fp32 state dict alongside the constructed model; glibc keeps the freed pages in
its arenas forever.

| stage | RSS | after `malloc_trim` | reclaimed |
|---|---|---|---|
| ASR loaded | 6.78 GB | 4.04 GB | **2.74 GB** |
| + Sortformer | 5.00 GB | 4.53 GB | 0.47 GB |
| ASR → int8 | 3.40 GB | **2.65 GB** | 0.75 GB |

One `malloc_trim(0)` call is the largest memory win in the project.

| | RSS |
|---|---|
| fp32 weights on disk / in memory | 3.01 GB |
| int8 serialized artifact | 1117 MB |
| diarizer | 471 MB |
| steady state, int8, 2 speakers | **2.93 GB** |
| per additional ASR row in the widened-row probe | ~50 MB working memory |

A lean fp32 path measured **4.53 GB** with enrollment and **3.99 GB** mask-only
(dropping the 134M enrollment blocks entirely).

## 7. Concurrency

The current pre-quantized serving artifact was re-probed separately for
mask-only and 12-second enrolled rows. At the 0.75 worst-step pipeline margin,
mask-only supports 24 rows (0.619) while enrollment supports 16 (0.693).
Mask-only 32 is at the edge (0.748); enrolled 24 is over budget (0.845). These
are encoder batch rows, not multi-session throughput: the compatibility
`Pipeline` serves one session at a time, while the network scheduler's measured
session limit is reported separately below.

fp32, 16 threads, all streams batched into one encoder pass:

| streams | 1 | 2 | 4 | 8 | 16 | 24 | 32 |
|---|---|---|---|---|---|---|---|
| ASR RTF | .187 | .287 | .326 | .390 | .606 | .769 | .958 |
| pipeline RTF | .348 | .448 | .487 | .551 | .768 | **.930** | **1.119** |

Marginal cost per stream is 0.039 RTF at batch 4 but 0.217 at batch 16 — the
cheap-batching regime ends once the weights stop fitting in L3. An earlier
linear extrapolation from batch ≤ 8 predicted ~45 streams; measured, it is ~24.
See [`DEPLOYMENT.md`](DEPLOYMENT.md#3-capacity--sized-on-the-worst-step-not-the-average)
for the worst-step sizing that the recommendation actually uses.

## 8. Genuine network-session capacity

Measured 2026-08-05 by Slurm job `617832` on `node01` (Xeon Gold 6238R), one
worker pinned to 16 physical cores with SMT excluded. Sortformer was fp32;
SE-DiCoN-en used the CPU-runtime per-channel dynamic-int8 artifact, with the
full-corpus-qualified maximum of two rows per forward.
Independent clients sent 12 seconds of a two-speaker mixture through the actual
single-connection WebSocket service at real-time pace. Counts cycled `1,2,3,4`;
the audio itself produced at most two ASR rows per session.

| sessions | throughput audio-s/s | CPU of 16 cores | RSS | first partial p99 | partial lag p99 | final p99 |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 0.96 | 26.3% | 3.07 GB | 2.48 s | 1.51 s | 0.47 s |
| 2 | 1.85 | 44.2% | 3.12 GB | 2.54 s | 1.72 s | 0.97 s |
| **4** | **3.32** | **77.3%** | **3.37 GB** | **2.82 s** | **2.32 s** | **2.42 s** |
| 8 | 4.56 | 88.7% | 3.50 GB | 3.20 s | 10.05 s | 9.01 s |
| 12 | 4.43 | 92.9% | 3.56 GB | 3.89 s | 20.71 s | 20.49 s |
| 16 | 5.10 | 93.1% | 3.84 GB | 4.10 s | 27.52 s | 25.60 s |

With the two-row accuracy ceiling, sustained throughput approaches 5 audio-s/s.
Four sessions retain operating margin; eight fall behind immediately, and tail
latency grows further at 12 and 16. The shipped admission limit is four
sessions. Across the full campaign, cumulative model gauges ended at
Sortformer RTF 0.041 and ASR RTF 0.143; worst model steps were 728 ms and 290 ms
respectively. The burst arm is
throughput-only because client/audiotime lag is undefined when audio is sent
faster than real time. Four cancelled sessions released state in at most 96 ms.
At a requested 20 sessions, bounded admission rejected one and the accepted
sessions reached 33.96-second p99 partial lag.
This is one workload, not a confidence interval or a four-speaker capacity
claim; benchmark the deployment corpus and exact CPU before raising admission.

The target-enrolled campaign (job `617833`, `node02`, the same CPU and thread
allocation) used 10.435-second Libri2Mix mixtures and independent enrollment.
Enrollment prefill is serialized by the sole model owner, so this workload
saturates earlier than MT:

| TS sessions | CPU of 16 cores | enrollment setup p99 | first partial p99 | partial lag p99 | final p99 |
|---:|---:|---:|---:|---:|---:|
| **1** | **39.4%** | **1.43 s** | **2.50 s** | **1.55 s** | **0.43 s** |
| 2 | 76.0% | 2.87 s | 3.66 s | 2.50 s | 0.71 s |
| 4 | 97.7% | 5.55 s | 6.88 s | 5.75 s | 4.91 s |

> **These TS figures predate the enrollment key/value cache** (measured
> separately in §8a). They remain the shipped basis: the cache did not move the
> one-TS-session limit.

All present-target sessions locked and returned one row in this capacity run;
that is a runtime observation, not the separate matching-accuracy estimate.
The shipped enrolled-row budget is therefore **one TS session** per worker.
Two has too little operating margin, and four cannot sustain real time. The run
also covered burst input, eight mixed-duration sessions, and cancellation; it
is saved under `network_ts_batch2_cpu/results.json` in the dated evaluation
tree. Those operational arms also saturated, so they do not raise the limit.

## 8a. The enrollment key/value cache — and a prediction that was 3x too big

Job `617862`, `node01`, 16 physical cores, the hash-complete `run-617810`
artifact under the `+cpu` virtualenv, 12-second Libri2Mix mixtures with
independent enrollment. Both arms ran in one allocation on one node; the
baseline is the treatment commit with only the key/value change inverse-patched,
asserted by a source marker and an import-path check in both directions.

| 1 TS session | baseline | treatment | delta |
|---|---:|---:|---:|
| CPU of 16 cores | 47.7% | 44.5% | **−6.8%** |
| ASR worst step | 0.452 s | 0.328 s | **−27.4%** |
| ASR compute RTF | 0.1165 | 0.1071 | −8.1% |
| partial lag p99 | 1.620 s | 1.580 s | −2.5% |
| finalization p99 | 0.454 s | 0.440 s | −3.2% |
| *Sortformer compute RTF (untouched)* | *0.1155* | *0.1114* | *−3.5%* |

At two sessions CPU fell 89.5% → 85.2%. At four and above the worker is pinned
near 98% and CPU cannot move, so the gain appears as throughput (+1.7%) and
tail latency (partial lag −4.3%; −7.3% on the eight-session mixed-duration arm).

> ### The prediction was wrong by 3.4x, and the error is instructive
>
> [`DECISIONS.md`](DECISIONS.md#cache-the-enrollment-attention-keys-and-values)
> predicted **−23% session CPU** from an operation count: ~2.5 GMAC/step of
> fp32 recomputation, ~60% of enrollment cost, against a measured 1.50x
> enrolled-vs-mask-only row ratio. Measured: **−6.8%**.
>
> The operation count was not wrong; what it was compared *against* was. The
> 1.50x ratio is an **encoder batch-row** ratio, and it was used as if it were
> a **session** ratio. A TS session is not one ASR row and nothing else:
> Sortformer costs about as much as the ASR in this workload (compute RTF
> 0.1155 vs 0.1165), and there is preprocessing, masking and service work
> besides. An 8.1% cut to ASR compute can only ever be a few percent of a
> session. The ASR-level numbers actually agree well with the arithmetic; the
> session-level extrapolation was the mistake.
>
> **Also note the control.** Sortformer is untouched by this change, yet its
> gauges moved −3.5% RTF and −21.4% worst step between arms. That is the noise
> floor of a single paired run on a shared cluster, and it is the same order as
> the effect being measured. The honest statement is that the change is
> bit-identical, directionally positive at every load, and clearly worth its
> ~5 MB of extra session state — **not** that it is worth precisely 6.8%.
> Repeat the job for a confidence interval before quoting a number.

The change did **not** raise the admission limit. One TS session per worker
stands; two sessions still reach 85% CPU with no useful margin.

### Where enrollment setup actually goes

The same job split the 1.4–1.7 s enrollment setup into its two serialized
halves for the first time:

| phase | last | worst | sliceable? |
|---|---:|---:|---|
| ASR enrollment memory | 0.234 s | 0.440 s | no — chunking changes the attention context, and therefore the memories |
| **Sortformer prefill** | **1.278 s** | **1.458 s** | **yes** — it is already a chunked streaming loop |

**~85% of the blocking call was in the Sortformer loop.** Section 8d records
the subsequent fix: a full 12-second clean enrollment can be folded into one
wide prefill step without changing the live mixture cadence.

## 8b. Mixed MT + TS traffic

Job `617864`, `node02`, 16 physical cores, same artifact and pacing, current
code (which includes the key/value cache). `max_sessions_with_enrollment` was
raised for the experiment only.

| arm | CPU of 16 cores | MT partial-lag p99 | TS partial-lag p99 | enrollment setup p99 |
|---|---:|---:|---:|---:|
| 1 MT (reference) | 21.0% | 1.49 s | — | — |
| 4 MT (reference) | 66.0% | 2.40 s | — | — |
| **1 TS + 1 MT** | **65.1%** | **1.78 s** | **1.78 s** | 1.52 s |
| **1 TS + 2 MT** | **81.2%** | **2.35 s** | **2.10 s** | 1.47 s |
| 1 TS + 3 MT | 92.3% | 3.24 s | 2.95 s | 1.47 s |
| 2 TS + 2 MT | 97.8% | 4.35 s | 4.51 s | 2.93 s |

**The specific fear behind the restriction did not materialise.** Enrollment
setup is serialized by the model owner, so a TS session arriving alongside live
MT sessions could have stalled them. It does not: the two modes' partial lags
track each other within 0.3 s in every arm, and enrollment setup stays at its
solo cost (~1.5 s) until a *second* TS session contends for the owner, where it
doubles to 2.93 s exactly as serialization predicts.

1 TS + 2 MT sits at 81.2% CPU with 2.35 s partial lag — comparable to the
shipped four-MT operating point (77.3% / 2.32 s in job `617832`). 1 TS + 3 MT
has too little margin at 92.3%, and two enrolled sessions saturate.

This is **one campaign, one node, one corpus, 12-second sessions producing at
most two real speaker rows.** By this project's own standing rule, that is not
grounds to raise a shipped admission limit; see
[`OPEN_ITEMS.md`](OPEN_ITEMS.md) for what would be.

## 8c. Worker width is a density control

Jobs `617876`, `617878`, and `617879` measured thread width and then ran the
promising layouts concurrently on one 16-physical-core Xeon Gold 6238R. The
co-located arm pinned every worker to a disjoint core set, so model-copy memory,
LLC and memory-bandwidth contention were present rather than extrapolated from
an isolated process.

| 16-core host layout | sessions | aggregate audio-s/s | worst partial lag p99 | worst final p99 | total RSS |
|---|---:|---:|---:|---:|---:|
| 1 x 16-thread MT | 4 MT | 3.45 | 2.06 s | 1.90 s | ~3.5 GB |
| **2 x 8-thread MT** | **8 MT** | **6.59** | **2.61 s** | **2.84 s** | **6.96 GB** |
| 1 x 16-thread TS | 1 TS | 0.96 | 1.59 s | 0.43 s | ~3.4 GB |
| 2 x 8-thread TS | 2 TS | 1.91 | 1.65 s | 0.49 s | 6.77 GB |
| **4 x 4-thread TS** | **4 TS** | **3.75** | **1.83 s** | **0.66 s** | **13.64 GB** |

The reason is parallel efficiency, not a cheaper model. On the same node, four
MT sessions took 166.2 process CPU-seconds with 16 intra-op threads but 87.8
with eight, for only a 2.8% throughput loss in the isolated paired arm. One TS
session took 80.1 CPU-seconds with 16 threads, 45.1 with eight, and 27.7 with
four; p99 partial lag moved from 1.59 to 1.64 to 2.01 seconds. Extra native
threads mostly added fork/join and spin CPU after wall throughput had saturated.

This makes worker width a practical capacity knob:

* For MT, two eight-core workers nearly double throughput, at roughly double
  RAM and a 0.55-second increase in the worst p99 lag in this run. Use three
  sessions per worker when that tail increase is outside the deployment SLO.
* For TS, one session per four-core worker is markedly better than admitting
  multiple TS sessions to one large owner: enrollment setup is no longer
  serialized across the host, and four workers retained substantial CPU
  margin. Never put two TS sessions on one four-core worker; the paired probe
  reached 97.5% CPU and 4.52-second p99 lag.

These are host-layout results, not new per-worker defaults. They come from one
short two-speaker MT recording and one Libri2Mix TS recording on one node. Pin
physical cores explicitly, exclude SMT siblings, and repeat on deployment
traffic before making them automatic defaults. The RAM trade is real because
each independently started worker owns a model copy.

## 8d. Sortformer enrollment prefill: remove repeated tiny steps

The old setup fed 12 seconds of clean enrollment plus one second of silence
through Sortformer with the live 12-frame cadence. That repeatedly entered the
model loop even though enrollment is already complete, offline audio. The new
path uses one 192-frame step for a full 12-second enrollment, then restores the
12-frame cadence before any live mixture audio is accepted. Short enrollments
retain the old cadence because they have not passed the same accuracy screen.

On job `617906`, one four-core worker and the same TS request measured:

| setup profile | Sortformer prefill | ASR enrollment | total setup | first partial | partial-lag p99 |
|---|---:|---:|---:|---:|---:|
| old, chunk 12 | 1.874 s | 0.406 s | 2.327 s | 2.909 s | 1.785 s |
| **wide, chunk 192** | **0.181 s** | 0.415 s | **0.636 s** | **2.619 s** | **1.703 s** |

The Sortformer part fell **90.3%** and total enrollment setup fell **72.7%**.
The remaining irreducible setup is now primarily the ~0.41-second ASR
enrollment-memory forward. CPU percentages from this one short run are not a
steady-state capacity claim; the phase timers are the useful comparison.

The end-to-end target gate covered 40 sessions (32 target-present, 8 absent).
The old and wide 12-second profiles both produced 29 correct admissions, three
false rejections, no wrong-speaker admissions, and no absent-target accepts.
Production cpWER was 16.852% for chunk 12 and 16.057% for chunk 192; treat the
small WER movement as noise/rounding benefit, not an accuracy claim. An
additional six-second control produced identical identification/error rates
between chunk 12 and 192, but production uses the conservative chunk-12 path
for all enrollments shorter than 12 seconds.
This is a 40-session setup-profile comparison, not a lock-rate measurement: the
full-corpus rate is **9.875% wrong-speaker locks (237 of 2,400 target-present
sessions)**, recorded in `ACCURACY.md` §9c and issue #78, so "no wrong-speaker
admissions" here describes 32 trials and is not a rate.

An optional exact-PCM LRU cache removes repeat setup for deployments that reuse
the same enrollment recording. In the same job, the second identical request
set up in 0.043 s; one cached entry occupied 10,671,216 bytes (~10.2 MiB).
It is disabled by default because it deliberately retains derived voice state
in memory. Enable only with an explicit retention/privacy policy via
`DICON_ENROLLMENT_CACHE_ENTRIES`.

## 9. Does a longer session cost more?

Measured over a 32x duration range, 2 speakers, fp32:

| audio | steps | pipeline RTF | diarizer | ASR | RSS | encoder step drift |
|---|---|---|---|---|---|---|
| 30 s | 27 | 0.349 | 0.126 | 0.2235 | 7.05 GB | ×0.99 |
| 60 s | 54 | 0.366 | 0.146 | 0.2199 | 7.06 GB | ×0.99 |
| 2 min | 108 | 0.376 | 0.156 | 0.2197 | 7.06 GB | ×0.95 |
| 4 min | 215 | 0.381 | 0.162 | 0.2195 | 7.06 GB | ×0.97 |
| 8 min | 429 | 0.384 | 0.165 | 0.2192 | 7.06 GB | ×0.99 |
| 16 min | 858 | 0.387 | 0.167 | 0.2199 | 7.06 GB | ×0.99 |

* **ASR RTF is flat to four digits** (0.2192–0.2235 across 32x). The encoder's
  last steps cost what its first steps cost, so cache-aware streaming really is
  O(duration).
* **Memory is flat**: +10 MB from 30 s to 16 min.
* **The diarizer rises then plateaus.** It fits `RTF = 0.1695 − 2.11/T` to
  within 0.0002 for `T ≥ 240 s`. That is *warm-up*, not growth: the 188-frame
  speaker cache plus 188-frame FIFO take ~30 s of audio to fill, and short clips
  are cheap because they never fill them.
* **Latency does not change with duration at all** — it is set by the chunk
  sizes, not by how much audio came before.

### The incremental service, over a full hour

Job `617858`, 16 physical cores, one 3600-second session (the configured
`max_audio_seconds`) driven through the real scheduler, sampled in ten
segments. This tests something the older table could not: the ASR batch
scheduler deep-copies a growing RNNT hypothesis for every row on every tick to
keep the batch decode transactional, which is per-step work that scales with
transcript length.

| audio segment | CPU s per audio s |
|---|---:|
| 0–360 s | 6.47 *(warm-up)* |
| 360–720 s | 7.71 |
| 720–1080 s | 7.82 |
| 1080–1440 s | 7.93 |
| 1440–1800 s | 7.93 |
| 1800–2160 s | 7.79 |
| 2160–2520 s | 7.77 |
| 2520–2880 s | 7.76 |
| 2880–3240 s | 7.80 |
| 3240–3600 s | 7.85 |

Steady state is **flat: mean 7.816, standard deviation 0.075, last-over-second
ratio 1.018** across a 10x growth in transcript length. RSS held at 4.12 GB for
the whole hour and throughput was 2.04x real time.

The first segment is cheap for the reason §9 already gives — Sortformer's
188-frame speaker cache and FIFO take ~30 s of audio to fill. Comparing against
it produces a spurious 1.213 "growth" ratio, so the validator now measures
steady state to steady state and reports the warm-up segment separately.

**The per-step deepcopy is therefore not worth removing.** It is real O(n)
work, but it is invisible beside ~7.8 CPU-seconds of model compute per audio
second, and it is what keeps a failed row from committing its cohort's
hypotheses. Removing a transactional safeguard to reclaim an unmeasurable cost
would be the exact trade this document's method notes warn against.

## 10. FDDT fusion

FDDT's four branches are *diagonal*, so the mask distributes and the block folds
to a single per-frame affine. **4.16x on the block in isolation** (5.476 ms →
1.316 ms over 24 layers), roughly 1–4% end to end since FDDT is ~5% of a step.
Verified across all 25 modules with max relative error **2.29e-07** (this was
not a ULP-distance measurement) and **byte-identical transcripts**.

## 11. Load time

| path | cold start | peak RSS |
|---|---|---|
| `.nemo` restore + boot-time quantization | 32.3 s | 7.05 GB |
| **pre-quantized artifact (historical warm-cache restore)** | **18.7 s** | **3.80 GB** |
| **CPU artifact, actual service readiness** | **21.1--63.3 s** | **2.63 GB after warm-up** |
| artifact, oneDNN engine | ~13.6 s | — (but +4.5% RTF) |
| `fork()` from a warm parent | **17.8–19.3 ms** | shared |

The remaining 18.7 s is torch re-packing 233 FBGEMM matrices, which cannot be
serialized in a backend-portable way. Removing 233 *wasted* packs (placeholder
modules that were being packed and immediately discarded) took the packing stage
from 15.85 s to 13.20 s for free.

The service-readiness range is measured by jobs `617815`, `617832`, and
`617833`; the slow endpoints were the final capacity campaigns. It includes
model load and production warm-up and varies with shared-storage cache and
contention. Readiness is an observed state, not a timer.

The artifact produces **transcripts and word timings identical to the `.nemo`
path** — verified directly, not assumed.

Artifact serialization is PyTorch-build-specific. Job `617810` rebuilt it with
the production image's `2.6.0+cpu` wheels on 16 physical Xeon Gold 6336Y cores
and compared it with the historical `2.6.0+cu124` artifact on the same 32.8 s
two-speaker overlapped recording. Both speaker texts and all word timestamps
were exactly equal. The replacement is
`cpu_artifact/run-617810/prequant_cpu`; its manifest contains per-file size and
SHA-256 records. Final job `617815` then loaded that artifact through the actual
HTTP/WebSocket service on 16 physical cores: load plus production warm-up took
19.34 s, and one 12 s session completed under real-time pacing (12.32 s wall),
burst pacing (2.92 s wall), mixed duration, and explicit cancellation. Both
scheduler and engine active-session gauges returned to zero. This is a runtime
compatibility smoke, not a new capacity or corpus accuracy estimate.

> The 32.3 s `.nemo` figure is a warm-cache number. That path reads a 3.0 GB
> file, so on a contended shared filesystem it is far worse: a cold read on a
> busy NFS node measured **195 s** against the artifact's **11.6 s** on the same
> node in the same minute. On any host where model storage is not local NVMe,
> the artifact is the difference between a worker that starts and one that
> appears hung.

CRIU process checkpointing was tried and is unusable under Slurm (no
`CAP_SYS_ADMIN` / `CAP_CHECKPOINT_RESTORE`); the dump failed in 14 ms. Warm-fork
is the working answer for density.

## 12. Reproducing these numbers

```bash
python scripts/benchmark.py --wav sample.wav \
    --prequant-artifact /srv/models/se_dicon_int8 \
    --threads 16 --capacity 8 16 24 32 --json report.json
```

The report includes the host's CPU feature flags, so a number that does not
match can be attributed to hardware before anything else is suspected.

For the full paired ASR batching gate, use
`slurm/asr_batch_accuracy.sbatch`. On this cluster, nested `srun
--cpu-bind=cores` pins the main task to one core despite a 16-CPU step; the
script deliberately uses `--cpu-bind=none` and the report unions all native
OpenMP thread affinities. Jobs `617795`, `617798`, `617799`, `617800`, and
`617801` were canceled while diagnosing that binding/metadata issue and are not
accuracy evidence. Job `617802` was the first valid 16-physical-core full-corpus
run. It processed 2,620 cuts (5.403 audio hours) but failed the predeclared
accuracy non-inferiority gate: see `ACCURACY.md` before using its 0.0544 aligned
wall RTF. Set `DICON_ASR_BATCH_ROWS` to reproduce the follow-up batch-ceiling
arms.

After adopting the two-row ceiling, Slurm job `617834` ran the definitive
real-checkpoint test suite on 16 physical cores: **97 passed** in 264.81 s.
The login-node-safe fake-model suite separately passed **85 tests** with 12
checkpoint tests deselected. These are correctness results, not capacity
measurements; the network figures above come only from jobs `617832` and
`617833`.
