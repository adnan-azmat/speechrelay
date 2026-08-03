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
| per additional stream | ~50 MB working memory |

A lean fp32 path measured **4.53 GB** with enrollment and **3.99 GB** mask-only
(dropping the 134M enrollment blocks entirely).

## 7. Concurrency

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

## 8. Does a longer session cost more?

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

## 9. FDDT fusion

FDDT's four branches are *diagonal*, so the mask distributes and the block folds
to a single per-frame affine. **4.16x on the block in isolation** (5.476 ms →
1.316 ms over 24 layers), roughly 1–4% end to end since FDDT is ~5% of a step.
Verified across all 25 modules with max relative error **2.29e-07** (this was
not a ULP-distance measurement) and **byte-identical transcripts**.

## 10. Load time

| path | cold start | peak RSS |
|---|---|---|
| `.nemo` restore + boot-time quantization | 32.3 s | 7.05 GB |
| **pre-quantized artifact** | **18.7 s** | **3.80 GB** |
| artifact, oneDNN engine | ~13.6 s | — (but +4.5% RTF) |
| `fork()` from a warm parent | **17.8–19.3 ms** | shared |

The remaining 18.7 s is torch re-packing 233 FBGEMM matrices, which cannot be
serialized in a backend-portable way. Removing 233 *wasted* packs (placeholder
modules that were being packed and immediately discarded) took the packing stage
from 15.85 s to 13.20 s for free.

The artifact produces **transcripts and word timings identical to the `.nemo`
path** — verified directly, not assumed.

> The 32.3 s `.nemo` figure is a warm-cache number. That path reads a 3.0 GB
> file, so on a contended shared filesystem it is far worse: a cold read on a
> busy NFS node measured **195 s** against the artifact's **11.6 s** on the same
> node in the same minute. On any host where model storage is not local NVMe,
> the artifact is the difference between a worker that starts and one that
> appears hung.

CRIU process checkpointing was tried and is unusable under Slurm (no
`CAP_SYS_ADMIN` / `CAP_CHECKPOINT_RESTORE`); the dump failed in 14 ms. Warm-fork
is the working answer for density.

## 11. Reproducing these numbers

```bash
python scripts/benchmark.py --wav sample.wav \
    --prequant-artifact /srv/models/se_dicon_int8 \
    --threads 16 --capacity 8 16 24 32 --json report.json
```

The report includes the host's CPU feature flags, so a number that does not
match can be attributed to hardware before anything else is suspected.
