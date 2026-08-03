# Deployment

The measured production configuration, what one worker costs, how many streams
it holds, and what machine to buy.

---

## 1. The configuration

```
ASR — nemotron-speech-streaming-en-0.6b + FDDT (+ enrollment)
  precision           int8 dynamic, PER-CHANNEL      (prequant artifact)
  att_context         [70, 13]                       # 1.12 s lookahead
  decoding            RNNT greedy
  speaker batching    on (all speakers, one encoder pass)
  FDDT fusion         on

Diarizer — streaming Sortformer 4spk v2.1
  precision           fp32          <- do NOT quantize
  chunk_len           12
  left_context        1
  right_context       4
  fifo_len            188
  spkcache_len        188
  min_active_s        1.0

Runtime
  threads             16 physical, interop 1
  malloc_trim         on after load                  # reclaims 2.74 GB
  loader              prequant artifact, FBGEMM engine
```

Every one of those was tested against an alternative and won. None is an
inherited default. The evidence is in [`DECISIONS.md`](DECISIONS.md).

## 2. What one worker costs

| | value |
|---|---|
| **RAM, idle** | **2.22 GB** |
| RAM, 8 streams | 2.73 GB |
| RAM, 24 streams | 3.42 GB |
| RAM, 32 streams | 3.85 GB |
| peak during load | 7.05 GB from `.nemo`, **3.80 GB** from the artifact |
| model on disk | 1117 MB ASR (int8) + 471 MB diarizer |
| **threads** | **16 physical cores** |
| cold start | 32.3 s from `.nemo`, **18.7 s** from the artifact |
| pipeline RTF, 2 speakers | **0.31** |
| **algorithmic latency** | **2.40 s** (diarizer 1.28 + ASR 1.12) |

RAM grows about **50 MB per stream**: weights are fixed, working memory is not.
(An earlier "RAM is flat" claim was measured only to 32 streams at one point and
was too strong.)

## 3. Capacity

| streams | ASR worst-step RTF | + diarizer | verdict |
|---|---|---|---|
| 16 | 0.334 | 0.501 | safe |
| **24** | 0.456 | **0.623** | **recommended** |
| 32 | 0.564 | 0.731 | safe but thin (limit 0.75) |
| 40 | 0.694 | 0.861 | real-time only, no margin |

**24 ASR streams per 16-thread worker, ceiling 32.**

Sized on the **worst observed step**, not the median, because a streaming
session that falls behind never catches up. The tail happens to be unusually
tight (p50 625 ms against max 632 ms at 32 streams, 1.1% spread), which is what
makes a firm limit possible at all.

> ### Read this before planning capacity
>
> **A "stream" is one row of the ASR encoder batch**, and that is exactly what
> the probe measures: `scripts/benchmark.py --capacity N` widens one encoder
> pass to N rows and times its worst step. It is a sound number for the ASR
> encoder, which is the dominant cost and whose per-step cost depends on batch
> width rather than on what the rows contain.
>
> It is **not** a measured multi-session throughput figure. Two things stand
> between it and one:
>
> 1. **The diarizer.** One session = 1 diarizer stream + one ASR stream per
>    speaker. The diarizer does not batch across sessions in the shipped
>    pipeline — `streaming/diarizer_batch.py` has the primitive (8 → 16
>    sessions/worker, ~1.93x) but nothing wires it in.
> 2. **There is no multi-session scheduler in this repo.** `Pipeline` handles
>    one session at a time and batches that session's speakers. Serving many
>    sessions in one process means writing the scheduler that aligns their
>    chunk boundaries.
>
> So use 24 as **the ASR encoder's ceiling on one worker**, and derive sessions
> from it only once you have measured your own scheduler. As a planning
> estimate — not a measurement — 2 speakers per session puts the ASR side at
> ~12 sessions, with the diarizer needing its own budget on top.

An earlier linear extrapolation from batch ≤ 8 predicted ~45 streams. That was
wrong: marginal cost per stream is 0.039 RTF at batch 4 but 0.217 at batch 16,
because the cheap-batching regime ends once the weights stop fitting in L3.
Measure, do not extrapolate.

## 4. Sizing a machine

| physical cores | workers @16 threads | ASR batch rows (ceiling) | RAM needed |
|---|---|---|---|
| 16 | 1 | 24 | ~4 GB |
| 32 | 2 | 48 | ~8 GB |
| 56 | 3 | **72** | ~12 GB |

**Cores bind; RAM never does.** Buy compute-optimized instances, not
memory-optimized. A 503 GB node is nowhere near memory-limited.

**Cloud caveat: these are *physical* cores.** A cloud "16 vCPU" instance with
SMT is 8 physical cores and delivers roughly **12 streams**, not 24. AWS
Graviton (`c7g`, `c8g`) has no SMT, so 16 vCPU really is 16 cores.

**CPU generation matters more than precision.** Same code, same 16 threads:

| CPU | fp32 step | int8 step |
|---|---|---|
| Xeon 6238R (Cascade Lake, 2019) | 281.8 ms | 200.4 ms |
| Xeon 6336Y (Ice Lake SP, 2021) | **152.9 ms** | **113.9 ms** |
| | **1.84x** | **1.76x** |

Free speed, no precision change. Prefer Ice Lake or newer. On Sapphire Rapids
and later, AMX-INT8 should accelerate the int8 path further — untested here.
(Caveat: the 2019 box was carrying other jobs during that measurement, so
re-measure on idle hardware before quoting the ratio as a hardware figure.)

## 5. Operational rules

**Pre-warm workers; do not autoscale on demand.** Cold start is 18.7 s even
from the artifact. If you need many workers on one host, `fork()` from a warm
parent: each extra child is ready in **17.8–19.3 ms** and all 12 tested
transcript pairs matched exactly. The parent still pays the 18.7 s.

**Admission-control at the limit.** Reject or queue past 24 streams rather than
degrading everyone. Streaming ASR that falls behind cannot catch up, so
overload converts one rejected session into N broken ones.

**One thread budget, one process.** `threads`, `OMP_NUM_THREADS` and
`MKL_NUM_THREADS` must agree, and the process should be pinned
(`--cpuset-cpus`, `taskset`, or the container's CPU set) so two workers on the
same host do not fight over cores.

**NUMA is not controlled.** On a 2-socket box, pinning a worker to one socket
would likely help. Untested — measure before assuming.

**Verify each host before it takes traffic:**

```bash
DICON_RUN_SLOW=1 pytest tests/
python scripts/benchmark.py --wav sample.wav \
    --prequant-artifact /srv/models/se_dicon_int8 --capacity 8 16 24 32
```

The capacity probe prints the worst-step RTF per stream count and flags
anything above the 0.75 margin.

## 6. What a request costs end to end

For a 2-speaker session on 16 cores, per second of audio:

| stage | RTF | note |
|---|---|---|
| streaming Sortformer | 0.167 | ~135 ms per step, 1.07 steps/s |
| STNO derivation | <0.001 | pure numpy |
| DiCoN encoder + RNNT | 0.141 | ~150 ms per 1.12 s chunk, all speakers batched |
| **pipeline** | **0.31** | |

The ASR runs **once per active speaker** — but batched, so speaker 2 costs
~10–20 ms per step, not another 150 ms. That fan-out, not model size, is what
makes multi-talker CPU inference hard, and batching is what makes it tractable.

The diarizer's RTF *rises then plateaus* with session length: it fits
`RTF = 0.1695 − 2.11/T` to within 0.0002 for `T ≥ 240 s`. That is warm-up, not
unbounded growth — the 188-frame speaker cache and 188-frame FIFO take about
30 s of audio to fill, and short clips are cheap because they never fill them.
Steady state is **~0.17 diarizer + ~0.14–0.22 ASR, indefinitely.**

## 7. Multi-session serving

The diarizer is the part that does *not* batch for free: one session's ASR
already puts all its speakers in one encoder pass, but each session runs its own
diarizer step. `dicon_serve/streaming/diarizer_batch.py` provides the primitive
that fixes that — diarizer capacity **8 → 16 sessions per worker**, with
probabilities matching the per-session path to 1e-6.

It is not free scaling: 16 sessions cost 8.27x a batch-1 step, i.e. ~1.93x
throughput. Treat it as a 2x. The single-session `Pipeline` does not use it; a
scheduler that does must own its own mel framing and must keep the diarizer's
0.96 s tick separate from the ASR's 1.12 s tick.
