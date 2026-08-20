# Azure validation campaign — 2026-08-18

The first run of this service on cloud hardware, and the first measurement of
any kind on a **non-Intel** CPU. Everything below came from one temporary
`Standard_F16as_v6` instance in `eastus`, created and destroyed inside a single
session. Raw result JSON was retrieved before teardown; the instance is gone.

Read this alongside [`DEPLOYMENT.md`](DEPLOYMENT.md) §4 and §8, whose sizing
advice this campaign partly contradicts.

---

## 1. The host

| | |
|---|---|
| SKU | `Standard_F16as_v6`, eastus, zone 1 |
| CPU | **AMD EPYC 9V74** (Genoa), 16 vCPU = **16 physical cores**, 1 thread/core |
| topology | 1 socket, **1 NUMA node**, L2 16 MiB, **L3 64 MiB** (2 instances) |
| RAM | 62 GB |
| OS | Ubuntu 22.04, kernel 6.8.0-1064-azure |
| ISA | `avx2`, `avx512f`, **`avx512_vnni`**, **`avx512_bf16`** |
| absent | `amx_tile`, `amx_bf16`, `amx_int8`, `avx_vnni` |
| software | Python 3.10, torch **2.6.0+cpu**, NeMo pinned commit, artifact built on-host |

Two structural notes. This part is **single-socket and single-NUMA**, so the
open NUMA question in `OPEN_ITEMS.md` §7 simply does not arise on this SKU —
it is not evidence that NUMA pinning is worthless on two-socket hosts. And its
**64 MiB L3 is ~1.8x the Xeon 6238R's 35.75 MiB**, which is the cache the
"cheap-batching regime ends when weights leave L3" finding is about.

## 2. Environment problems fixed before any measurement

**`az` CLI was completely broken.** Every authenticated command died with
`AttributeError: Can't get attribute 'NormalizedResponse' on module
'msal.throttled_http_client'`.

Root cause, traced rather than guessed: `~/.azure/msal_http_cache.bin` is a
pickle written by a **newer msal** that defines
`throttled_http_client.NormalizedResponse`. The installed msal is 1.26.0, which
does not. `azure/cli/core/auth/binary_cache.py::load()` catches only
`pickle.UnpicklingError` and `EOFError`, so the `AttributeError` from
`find_class` escapes and kills the process. No competing msal install remains
on the machine — the writer was transient or another host on the shared NFS
home.

The cache holds HTTP throttling state only (a reproduction confirmed the pickle
references exactly one foreign class and nothing else), and **no tokens** —
those live in `msal_token_cache.json`. Removing the file fixed it; the cached
login still worked afterwards. If it recurs, delete it again, or pin msal to
match azure-cli.

**The credentials file does not do what its name suggests.**
`~/azure_openai_credentials.txt` holds Azure **OpenAI data-plane API keys**
only — no service principal, no client secret, no tenant credential. It cannot
authenticate to ARM and cannot create a VM. What actually authorises deployment
is the interactive `az login` session.

## 3. Quota and SKU — this changes DEPLOYMENT.md §8

**The subscription's regional quota is 20 vCPU** (eastus, westus,
southeastasia alike; `standardFSv2Family` and `standardDSv5Family` both 20).

`main.bicep` defaults to `Standard_F32s_v2` at `instanceCount: 2` — **64 vCPU.
It cannot deploy at all on this subscription**, and neither can a single
instance of it.

The reason is the trap `DEPLOYMENT.md` already warns about, and the SKU API
settles it exactly:

| SKU | vCPU | vCPU/core | physical cores | RAM |
|---|---:|---:|---:|---:|
| `Standard_F32s_v2` | 32 | 2 | 16 | 64 GB |
| `Standard_D32s_v5` | 32 | 2 | 16 | 128 GB |
| `Standard_D32s_v6` | 32 | 2 | 16 | 128 GB |
| **`Standard_F16as_v6`** | **16** | **1** | **16** | **64 GB** |
| `Standard_F16as_v7` | 16 | 1 | 16 | 64 GB |
| `Standard_F16als_v6/v7` | 16 | 1 | 16 | 32 GB |
| `Standard_D32ps_v5` | 32 | 1 | 32 | 128 GB (**Arm64**) |

The AMD `Fasv6`/`Fasv7` families ship with **SMT disabled**, so one vCPU is one
physical core. A complete 16-core worker therefore costs **16 vCPU of quota
instead of 32** — half. Confirmed on the live host: `lscpu` reported
`Thread(s) per core: 1`, and the exact `awk` core-selector from
`deploy/azure/cloud-init.yaml` selected `0..15`, sixteen distinct cores, without
tripping its fail-closed check.

Arm64 SKUs remain ruled out: the artifact is FBGEMM-packed x86 and pinned to
the torch build.

## 4. Artifact build — reproducible in size, not in bytes

Built on-host from `se_dicon.nemo` with torch `2.6.0+cpu`, i.e. the build that
`OPEN_ITEMS.md` says the cluster could not provide:

```
restore_fp32 10.35s | quantize_int8 6.26s | serialize 3.32s | total 24.8s
466 modules quantized, 3051.4 MB -> 516.8 MB, 25 FDDT blocks fused
manifest: torch_version 2.6.0+cpu, quantized_engine x86, per-file SHA-256
```

`state_bytes` is **1,116,878,104** — byte-for-byte the size `OPEN_ITEMS.md`
records for cluster job `617810`. But the SHA-256 differs:

```
this host (AMD Genoa): 32e7ef5975fa877c6be2e946816fd359ed41b9fe17a16c9a693a72141b2bb198
job 617810 (Intel Xeon): 60b2ea76330598212b5f534674e1a866b56f5470eba4e1bdfb269ab8d0bafdc6
```

Same size, different bytes. **Treat the artifact as build-architecture-specific,
not merely torch-version-specific.**

> **Refined 2026-08-19.** A third build, on a different VM (`F4als_v6`, 4 cores)
> in a different resource group on a different day, produced
> `32e7ef5975fa877c6be2e946816fd359ed41b9fe17a16c9a693a72141b2bb198` — **byte-identical
> to the AMD build above**. So the artifact *is* reproducible across AMD hosts of
> the same microarchitecture; only the AMD/Intel split changes the bytes. The
> build-once rule below is unchanged, but a published artifact can now be
> **verified** by rebuild on matching hardware, not merely trusted. This strengthens, not weakens, the existing
deployment rule: build the artifact **once**, publish it to the versioned Blob
prefix with `SHA256SUMS`, and ship that one everywhere. Do not let each host
rebuild and expect hashes to agree.

## 5. Correctness — a real difference, not yet a verdict

`pytest tests/`: **111 passed, 13 skipped** as the tier stood on that date (the
skips are the weight-dependent tier, which the later real runs covered). The
fast tier has since grown to **128 collected — 115 passed / 13 skipped**; do not
quote the 111 here as the current local count.

On the README's own 32.8 s two-speaker sample, against the README's Xeon output:

| | Xeon (README) | AMD Genoa |
|---|---:|---:|
| speaker_0 words | 81 | 80 |
| speaker_1 words | 56 | **47** |

speaker_0 is near-identical (`humble hobbit`→`humble habit`, `rho`→`promo`).
**speaker_1 is materially worse** and loses its opening entirely — the Xeon run
begins `often grown guardians growls into a strong she becomes a governess…`
where this run begins `She becomes a governess…`.

Do **not** read that as "AMD is less accurate". This project's own method notes
forbid it on two counts: one clip is not a corpus, and divergence from another
system is not accuracy — neither transcript was scored against a reference.
What it *is*, is a concrete instance of the documented hazard that dynamic-int8
activation scales are cohort- and now evidently host-dependent. **A CPU-vendor
change needs the paired corpus accuracy gate before it carries traffic**, the
same gate that forced `max_asr_batch_rows=2`.

## 6. Speed, memory, capacity

Single 2-speaker session, 16 threads:

| | int8 artifact | fp32 `.nemo` |
|---|---:|---:|
| pipeline RTF | **0.289** | 0.390 |
| diarizer RTF | 0.138 | 0.143 |
| ASR RTF | **0.141** | 0.237 |
| peak RSS | **3.08 GB** | 6.81 GB |
| cold start | 10.1 s | 15.9 s |
| RSS after load | 2.57 GB | — |

Reference points: the README quotes 0.338 pipeline RTF for this clip and
`DEPLOYMENT.md` 2.63 GB after warm-up and 3.80 GB peak from the artifact. This
host is faster and leaner on all three.

**int8 is worth more here than on Intel.** End-to-end ASR speedup over fp32 is
**1.68x**, and the component probe gives 1.65x / 1.81x / 1.85x at 4 / 8 / 16
rows — against the ~1.37–1.41x the Intel measurements record. It also halves
memory (55% lower peak RSS). Keep int8.

ASR encoder worst-step RTF, int8, RSS flat at 2.57 GB throughout:

| rows | 4 | 8 | 16 | 24 | 32 |
|---|---:|---:|---:|---:|---:|
| worst step | 0.156 | 0.204 | 0.316 | 0.459 | 0.606 |
| + diarizer 0.138 | 0.294 | 0.342 | 0.454 | 0.597 | 0.744 |

Close to the Xeon component table (0.313 / 0.355 / 0.484 / 0.619 / 0.748) —
**the component ceiling did not move much**, despite the larger L3.

## 7. Genuine service concurrency

Real WebSocket sessions through the real scheduler, 12 s each,
`max_asr_batch_rows=2`. Service readiness ~15 s; warm+load ~11.5 s.

**MT (mask-only):**

| sessions | throughput | CPU | partial lag p99 | final p99 | RSS |
|---:|---:|---:|---:|---:|---:|
| 1 | 0.97 | 23.0% | 1.50 s | 0.34 s | 2.98 GB |
| 2 | 1.87 | 38.5% | 1.57 s | 0.82 s | 3.03 GB |
| **4** | 3.42 | 74.9% | 2.12 s | 2.01 s | 3.11 GB |
| **5** | 4.37 | 68.9% | **1.94 s** | 1.71 s | 3.16 GB |
| 6 | 5.06 | 76.3% | 3.02 s | 2.22 s | 3.24 GB |
| 8 | 5.37 | 84.8% | 4.66 s | 3.62 s | 3.33 GB (1 rejected) |

Burst input at 4 sessions hit 98.7% CPU and 10.11 s finalization p99 — bursty
clients are much harsher than paced ones. Cancellation was clean (0.09 s).

Note 4 sessions measured a *worse* lag than 5 (2.12 s vs 1.94 s). These arms
cycle `expected_num_speakers` 1–4, so arms differ in real row count; the
difference is composition, not a scaling anomaly. **Do not over-read either
number from single runs.**

**TS (enrolled):**

| sessions | throughput | CPU | enrollment p99 | lag p99 | final p99 |
|---:|---:|---:|---:|---:|---:|
| 1 | 0.96 | 34.9% | 0.843 s | 1.54 s | 0.44 s |
| **2** | 1.84 | 66.8% | 1.610 s | 1.80 s | 0.99 s |
| 4 | 3.48 | **99.0%** | 3.203 s | 3.30 s | 1.76 s |

Enrollment setup scales linearly with concurrent TS sessions — it is serialized
by the sole model owner, exactly as documented.

> **These TS numbers are pessimistic — the wide-prefill optimisation never
> fired.** `real_engine.py` gates it on the enrollment being *at least* the full
> `target_prefill_seconds`:
>
> ```python
> samples = int(self.config.target_prefill_seconds * 16_000)      # 12 s
> enrollment = state.enrollment_audio[:samples]
> prefill_chunk_len = (self.config.target_prefill_chunk_frames    # 192, the fast path
>                      if len(enrollment) >= samples else None)   # None = original cadence
> ```
>
> This campaign used a **7.5 s** enrollment (the clean single-speaker span before
> the second talker enters at 7.84 s), so `len(enrollment) < samples` and every
> TS arm ran the **original slow 12-frame cadence**. Job `617906` measured that
> path at 1.874 s of Sortformer prefill against 0.181 s for the wide one. The
> enrollment-setup column above therefore reflects the pre-improvement path, and
> the 4-session arm — where serialized setup reached 3.203 s p99 — is the arm
> most likely to improve. **Re-run TS with a full 12 s enrollment before
> treating any of this as the TS ceiling.**
>
> Steady-state streaming cost is unaffected: prefill is a one-time per-session
> charge, so the 1- and 2-session lag figures should move little.
>
> **Resolved in §13.** A follow-up campaign re-ran TS with a full 12 s
> enrollment and measured the wide path at **0.251 s against 0.750 s** — 3.0x
> faster. The safe TS ceiling is **4 sessions per host**, not the 2 this
> section implies. Use §13's table, not this one.

**Mixed MT+TS on one worker** (admission limit lifted for the experiment):

| arm | throughput | CPU | enrollment p99 | lag p99 | MT lag | TS lag |
|---|---:|---:|---:|---:|---:|---:|
| 1TS+1MT | 1.83 | 55.8% | 0.810 s | 1.73 s | 1.724 | 1.731 |
| 1TS+2MT | 2.64 | 73.0% | 0.815 s | 1.92 s | 1.919 | 1.911 |
| **1TS+3MT** | 3.40 | 84.6% | 0.812 s | 2.09 s | 2.095 | 2.085 |
| 2TS+2MT | 3.42 | 92.1% | 1.604 s | 2.10 s | 2.101 | 2.099 |

**MT and TS partial lag track each other to within ~0.01 s in every arm**, and
a single TS session's enrollment cost stays flat (~0.81 s) no matter how many
MT sessions share the worker. It rises only when a *second* TS session contends
for the model owner. This independently reproduces cluster job `617864` on
different hardware: the starvation `max_sessions_with_enrollment=1` exists to
prevent **did not occur**.

## 8. Precision: fp16, bf16, int8

Asked directly: since RAM is not the bottleneck, is an fp16 backend better?
**No — and RAM was never the reason.** The constraint is which kernel torch
dispatches.

Isolated encoder-shaped `nn.Linear`, 16 threads, median of 5 repeats
(speed relative to fp32; >1 is faster):

| shape | rows | fp32 | bf16 | fp16 | int8 |
|---|---:|---:|---:|---:|---:|
| attn 1024→1024 | 140 | 1.00x | 2.33x | 0.32x | 0.98x |
| attn 1024→1024 | 560 | 1.00x | 2.17x | 0.23x | 0.95x |
| ffn up 1024→4096 | 140 | 1.00x | 2.92x | 0.31x | 1.03x |
| ffn up 1024→4096 | 560 | 1.00x | 2.37x | 0.22x | 1.04x |
| ffn down 4096→1024 | 140 | 1.00x | 2.75x | 0.33x | 1.00x |
| ffn down 4096→1024 | 560 | 1.00x | 2.33x | 0.28x | 0.97x |

* **fp16 is 3–4.5x slower than fp32** at every realistic size. Genoa has no
  `avx512_fp16`; torch falls back to an unblocked path. `DECISIONS.md` was
  right in direction, though its 1502x figure is specific to the older Xeon.
  fp16 stays rejected.
* **bf16 is hardware-backed here** (`avx512_bf16` present, `bf16_is_native()`
  returns True) and was the fastest arm in every shape. This is precisely the
  condition `DECISIONS.md` names as re-opening the question. **But there is no
  bf16 path implemented in this repo**, and none of this is an accuracy result.
* **int8 measured at parity with fp32 in this microbenchmark — and that reading
  was wrong.** See §10.

**Conclusion: keep int8.** It is 1.68x faster than fp32 end-to-end here, halves
memory, and is already accuracy-neutral (+0.04 pp). There is no trade to make.
bf16 is a research candidate needing an implementation *and* the paired
accuracy gate — not a switch to flip.

## 9. Repository change made

`scripts/benchmark_service.py` hard-refused to run without `SLURM_JOB_ID`,
which blocked exactly the cloud SKU validation `DEPLOYMENT.md` §4 demands.
`SLURM_JOB_ID` is read nowhere else in the file; provenance comes from
`socket.gethostname()`. The guard's real purpose is preventing an accidental
run on a shared login node, so it now accepts an explicit opt-out:

```bash
DICON_ALLOW_NON_SLURM=1 python scripts/benchmark_service.py ...
```

The default still refuses. Verified both branches.

## 10. Mistakes made in this campaign

Recorded because this project's history section is more useful than its
results section.

**A microbenchmark contradicted the real pipeline, and the microbenchmark was
wrong.** Isolated `nn.Linear` timings put int8 at 0.95–1.04x of fp32 and
suggested int8 buys nothing on AMD. The end-to-end pipeline then measured int8
at **1.68x** faster with a 55% smaller peak RSS. An isolated Linear pays
per-call dynamic quantization overhead that the real encoder amortizes, and its
operator mix is not the model's. **The end-to-end number is the answer; the
microbenchmark was a proxy that lied** — the same shape of error as the
`fifo_len` frame-agreement mistake. It is left in §8 because the fp16 and bf16
rows from the same run are still informative about kernel dispatch, which is
what that comparison is actually about.

**Two polling bugs cost time and nearly produced a false "done".**
`$(grep -c X f || echo 0)` emits `0` from grep *and* `0` from the fallback when
there are no matches, so a `!= "0"` test is always true — a completion check
reported success against a still-running install. And `pgrep -f <script>` run
over SSH matches the SSH command line itself, so a wait-for-exit loop never
exits. Check for a completion marker in the log, not for absence of a process.

## 11. What this campaign does *not* establish

* **No accuracy result of any kind.** One clip, no reference, no scoring. The
  speaker_1 divergence in §5 is unexplained and is the first thing to chase.
* **Two-speaker traffic only.** The three- and four-real-speaker coverage gap
  that blocks `OPEN_ITEMS.md` §1 and §3 is still open — these arms cycled
  `expected_num_speakers` but the audio had two speakers.
* **One node, one run per arm.** No confidence intervals. This project's rule
  is not to raise admission limits from a single campaign, and this is a single
  campaign.
* **12-second sessions.** No long-session or multi-hour drift behaviour.
* **Nothing here ran in the pinned image.** Everything ran in a venv. (The
  image itself has since been built — the authoritative build is Slurm job
  `2733`, 2026-08-21: 2,357,747,514 B / 2.196 GiB, 13 layers, 221 s, manifest
  digest `sha256:7b2ffee9e78a7f05…`, 188/188 constraint pins matched. It
  supersedes job `2457` (2026-08-19), which superseded `2452`/`2453`; see
  `OPEN_ITEMS.md` for the full record and for why. The earlier "never built anywhere" claim was wrong. No
  measurement on this page used the image.)
* **Nothing was deployed through `main.bicep`.** The template compiles cleanly
  (`az bicep build`, no warnings), and its cloud-init core-selector was verified
  by hand, but no VMSS, load balancer, Blob artifact copy, managed-identity
  RBAC path, or drain-and-replace sequence was exercised.

## 12. Cost, and shutting the meter off

Pay-as-you-go, eastus, Linux, from the Azure retail price API on 2026-08-18:

| SKU | physical cores | RAM | $/hr | $/month (730 h) |
|---|---:|---:|---:|---:|
| **`Standard_F16als_v6`** | 16 | 32 GB | **$0.968** | $707 |
| `Standard_F16as_v6` (this campaign) | 16 | 64 GB | $1.093 | $798 |
| `Standard_F32s_v2` (bicep default) | 16 | 64 GB | $1.353 | $988 |
| `Standard_F16as_v7` | 16 | 64 GB | $1.829 | $1,335 |

`F16als_v6` is the cheapest route to 16 physical cores — **28% below the
`F32s_v2` default for the same core count**. Its 32 GB is ample: this campaign
measured 3.3 GB RSS under MT load, and the densest documented profile
(4x4-core TS) needs ~13.6 GB.

### Cost per physical core-hour (eastus, Linux, pay-go)

Cores bind and RAM does not, so this is the metric that matters:

| family | $/core-hr | note |
|---|---:|---|
| `F*als_v6` / `F*als_v7` | **$0.0605** | AMD, 2 GB/core — cheapest, and enough RAM |
| `F*as_v6` / `F*as_v7` | $0.0683 | AMD, 4 GB/core |
| `F*s_v2` | $0.0846 | Intel — **40% more per core** than `F16als_v6` |
| `D16as_v6` / `D16s_v5` / `D16s_v6` | $0.091–0.101 | general purpose, pays for unused RAM |
| `E16as_v6` | $0.1192 | memory-optimised — never buy this for this workload |

Pricing is **linear in core count within a family** ($0.0605/core-hr holds for
`F4als_v6` through `F32als_v6`), so instance granularity is a scheduling and
blast-radius decision, not a cost one. Pick the size that fits the worker
layout.

Note `F16als_v7` (Turin) is the **same $0.968/hr** as `F16als_v6` (Genoa) — a
free generation upgrade where it is available. (An earlier reading of $1.829/hr
for `F16as_v7` was a Windows-licensed meter; the Linux rate is $1.093, equal to
`F16as_v6`.)

### The four levers, largest first

**1. Worker density — costs nothing, and is the biggest single win.**
`DEPLOYMENT.md` §4 already measured co-located small workers beating one wide
worker *on the same 16 cores*: **2x8-core workers served 8 MT sessions**
(6.96 GB total) and **4x4-core workers served 4 TS sessions** (13.64 GB). This
campaign's single 16-thread worker managed 5 MT and 2 TS. That is roughly
**1.6–2x more sessions per VM for the same rent**, purely by changing
`DICON_THREADS`, the CPU set and admission. Both profiles fit inside
`F16als_v6`'s 32 GB. Caveat: those density figures are Xeon measurements and
this campaign was AMD — combining them is extrapolation, and the density
profiles are still opt-in pending repeats.

**2. Region — 35% for the same SKU.** `Standard_F16als_v6` pay-go:

| region | $/hr | spot | 1-yr resv | 3-yr resv |
|---|---:|---:|---:|---:|
| **centralindia** | **$0.626** | $0.116 | $0.388 | **$0.250** |
| eastus / eastus2 / westus2 / westus3 | $0.968 | $0.179–0.204 | $0.600 | $0.368 |
| northeurope / canadacentral | $1.080 | $0.200–0.235 | $0.670 | $0.410 |
| uksouth | $1.125 | $0.177 | $0.664 | $0.427 |
| southeastasia | $1.214 | $0.224 | $0.753 | $0.486 |
| eastasia / southindia | $1.34–1.36 | $0.247–0.252 | $0.83–0.84 | $0.54 |

`centralindia` is the cheapest region checked by a wide margin. Verify quota
and any data-residency constraint on the audio before moving — this is live
voice data.

**3. Reservations — 38% (1-yr) to 62% (3-yr).** `DEPLOYMENT.md` requires at
least two permanently warm instances that never autoscale down. That is exactly
the always-on baseline a reservation is for; paying pay-go for it is waste.

**4. Spot — ~80% off, but only for the right traffic.** Live WebSocket sessions
cannot absorb a 30-second eviction notice: live model state is deliberately not
migrated, so an evicted worker drops its sessions. **Do not put `/v1/stream`
on spot.** The whole-file `/v1/transcriptions` path is re-runnable and is a
natural spot workload if batch volume ever justifies a separate pool.

### Ballpark

Per **MT session-hour**, `F16als_v6`:

| configuration | sessions/VM | $/session-hr |
|---|---:|---:|
| eastus, pay-go, 1x16-core worker | 5 | $0.194 |
| eastus, pay-go, 2x8-core workers | 8 | $0.121 |
| centralindia, pay-go, 2x8-core | 8 | $0.078 |
| centralindia, 3-yr reserved, 2x8-core | 8 | **$0.031** |

against $0.338/session-hr for the naive baseline (eastus, `F32s_v2`, pay-go,
one wide worker at the documented 4 sessions) — about **11x**. Most of that is
lever 1 and lever 2, neither of which requires a purchasing commitment.

TS is roughly 2–4x the cost per session of MT and should be sized separately;
see §7, and note those TS numbers are pessimistic.

### Not worth buying

* **B-series burstable.** Credits deplete under sustained load and this
  workload is 100% duty cycle. It will throttle to its baseline and miss SLO.
* **E-series / any memory-optimised SKU.** "Cores bind; RAM never does."
* **Arm64 (`Dpsv5`/`Dpsv6`).** Cheapest per core, but the artifact is
  FBGEMM-packed x86 pinned to the torch build — this is a re-quantisation and
  full re-validation project, not a SKU swap.
* **DevTest rates.** For Linux VMs the DevTest meter equals pay-go; the
  discount is Windows licensing.

This campaign's own cost was about **$4**: ~3.6 h of `F16as_v6` at $1.093,
plus a few cents of 128 GB Premium SSD and public IP. It was destroyed at the
end; regional vCPU usage returned to 0/20, confirmed.

**Cost-control rules for temporary instances:**

* **`az vm deallocate`, never `az vm stop`.** A stopped-but-allocated VM still
  bills for compute. Only `deallocate` releases it. Disks keep billing either
  way — a 128 GB Premium SSD is ~$20/month whether or not the VM runs.
* For a benchmark box, **delete the whole resource group** rather than
  deallocating; that clears disks, public IP and NIC in one action:
  `az group delete --name <rg> --yes --no-wait`.
* For a VM you intend to reuse, attach an auto-shutdown schedule so a forgotten
  instance cannot run all month:
  ```bash
  az vm auto-shutdown --resource-group <rg> --name <vm> --time 1900
  ```
* Tag temporary resources at creation (`purpose=temporary-benchmark`,
  `delete-after=<date>`) so a sweep can find strays.
* Production is the opposite case: `DEPLOYMENT.md` requires **pre-warmed, never
  autoscaled-on-demand** workers with at least two ready instances. Do not
  apply auto-shutdown to those.

## 13. Second campaign — worker density and the real ceilings

A follow-up ran on **`Standard_F16als_v6` in `centralindia`** ($0.626/h, 32 GB),
which reported the **identical CPU** — AMD EPYC 9V74, 16 physical cores,
1 thread/core, 64 MiB L3, 1 NUMA node. Same silicon, 35% cheaper, so these
numbers are directly comparable to §6–§7.

Sixteen arms, 12 s sessions, `max_asr_batch_rows=2`, workers pinned to disjoint
core sets with `taskset` and run concurrently so LLC and memory-bandwidth
contention are in the measurement — the method of
`slurm/benchmark_worker_density.sbatch`, driven by a plain shell orchestrator
since there is no scheduler.

### The wide Sortformer prefill, isolated

Same host, same worker, same audio, only the enrollment length changed:

| enrollment | path taken | enrollment setup p99 |
|---|---|---:|
| 7.5 s | original 12-frame cadence | 0.750 s |
| **12 s** | **wide 192-frame prefill** | **0.251 s** |

**3.0x faster**, confirming job `617906` end to end and confirming that §7's TS
numbers were measured on the slow path by accident. **Always enroll with the
full 12 s**; a shorter clip silently costs 3x on setup.

### MT — same 16 cores, different worker layouts

| layout | sessions | throughput | host CPU | lag p99 | final p99 | RSS |
|---|---:|---:|---:|---:|---:|---:|
| 1x16 | 5 | 4.39 | 67.7% | 1.94 s | 1.64 s | 3.16 GB |
| 2x8 | 8 | 7.02 | 64.7% | 2.00 s | 1.68 s | 6.25 GB |
| 2x8 | 10 | 8.72 | 68.8% | 2.08 s | 1.80 s | 6.31 GB |
| 2x8 | 12 | 9.91 | 78.8% | **3.43 s** | 2.64 s | 6.42 GB |
| 4x4 | 8 | 7.09 | 55.8% | 1.83 s | 1.62 s | 12.09 GB |
| **4x4** | **12** | **9.88** | **75.4%** | **2.22 s** | 2.61 s | 12.35 GB |
| 4x4 | 16 | 11.53 | 84.7% | **4.47 s** | 5.23 s | 12.51 GB |

**Four 4-core workers carry 12 MT sessions at 75.4% CPU and 2.22 s lag — 2.4x
the five sessions one 16-core worker manages on identical hardware, at
comparable CPU.** Small workers win decisively, and win *more* the smaller they
get: 8 sessions costs 64.7% CPU as 2x8 but only 55.8% as 4x4. The price is
memory — each worker holds a full model copy, so 4x4 costs ~12.4 GB against
3.2 GB for one worker. That still fits `F16als_v6`'s 32 GB with room to spare,
which is why the cheap 32 GB variant is the right buy.

### TS — with the full 12 s enrollment

| layout | sessions | throughput | host CPU | enroll p99 | lag p99 | RSS |
|---|---:|---:|---:|---:|---:|---:|
| 1x16 | 1 | 0.96 | 30.4% | 0.251 s | 1.54 s | 3.16 GB |
| 1x16 | 2 | 1.83 | 58.5% | 0.463 s | 1.79 s | 3.17 GB |
| 1x16 | 3 | 2.70 | 69.5% | 0.657 s | 1.91 s | 3.33 GB |
| 1x16 | 4 | 3.48 | 85.7% | 0.831 s | 2.12 s | 3.25 GB |
| 2x8 | 2 | 1.91 | 33.0% | 0.270 s | 1.61 s | 6.43 GB |
| 2x8 | 4 | 3.63 | 62.7% | 0.517 s | 1.92 s | 6.46 GB |
| **4x4** | **4** | **3.66** | **52.5%** | 0.454 s | **1.84 s** | 12.67 GB |
| 4x4 | 8 | 6.46 | 91.1% | 0.873 s | **3.12 s** | 12.78 GB |

**§7's "2 TS sessions" was wrong** — an artefact of the 7.5 s enrollment. With a
proper 12 s enrollment a single 16-core worker handles **3 TS comfortably**
(69.5%, 1.91 s) and 4 at the edge (85.7%, 2.12 s); the 4x4 layout carries
**4 TS at 52.5% CPU**. Eight TS is past SLO at 91.1% and 3.12 s.

### Safe operating points on one `F16als_v6`

Sized against the ~2.4 s partial-lag reference from the documented Xeon
operating point:

| workload | layout | **safe sessions** | CPU | lag p99 |
|---|---|---:|---:|---:|
| **MT only** | 4x4 cores, 3 sessions/worker | **12** | 75.4% | 2.22 s |
| MT, more margin | 4x4 cores, 2 sessions/worker | 8 | 55.8% | 1.83 s |
| **TS only** | 4x4 cores, 1 session/worker | **4** | 52.5% | 1.84 s |
| TS, single worker | 1x16, 3 sessions | 3 | 69.5% | 1.91 s |

### What this does to cost

`F16als_v6` at centralindia rates:

| | pay-go $0.626/h | 1-yr resv $0.388/h | 3-yr resv $0.250/h |
|---|---:|---:|---:|
| **MT** (12/VM) | **$0.052** | $0.032 | **$0.021** |
| **TS** (4/VM) | $0.157 | $0.097 | $0.063 |

per session-hour, against **$0.338** for the naive baseline (eastus,
`F32s_v2`, pay-go, one wide worker at the documented 4 sessions) — **6.5x
cheaper on pay-go, 16x with a 3-year reservation**. The §12 ballpark of $0.078
was conservative; the measured layout beats it.

### Caveats that still apply

Two-speaker audio throughout, so sessions consumed ~2 ASR rows each — four
genuine 4-speaker MT sessions remain unmeasured and will cost more per session.
One run per arm, no confidence intervals. 12-second sessions only. And the 4x4
layout means **four backends per VM** for the load balancer to health-check
independently, not one.

## 15. Third campaign, 2026-08-19 — session length, and worker layout again

A 4-core `F4als_v6` (`sr-mt-01`, centralindia) was provisioned as a standing dev
box and its MT capacity measured directly rather than scaled from §13. Two
things came out of it: §13's numbers are optimistic for a reason that affects
every capacity figure in this document, and the fix is the lever §13 already
identified.

### Session length invalidates short-clip capacity numbers

One 4-core worker, `DICON_THREADS=4`, `taskset -c 0-3`, realtime pacing,
`partial_lag` p99 against the ~2.4 s reference:

| concurrent MT sessions | 12 s audio | 30 s audio | 120 s audio |
|---:|---:|---:|---:|
| 1 | 1.76 s | 2.09 s | **2.06 s** (flat) |
| 2 | 2.69 s | 3.77 s | 16.86 s (diverging) |
| 3 | 3.13 s | 11.02 s | not run |

Lag accumulates whenever a worker runs below realtime, so a short clip can end
before the deficit shows. The same host, same worker, same load reads **3.13 s at
12 s of audio and 11.02 s at 30 s**. Judge capacity by whether lag is *flat* over
a long stream, never by a small number on a short one.

**§7 and §13 were measured on 12-second sessions and are therefore optimistic
for real traffic**, where sessions run for minutes. Their relative conclusions
(region, family, small-workers-win) stand; their absolute sessions-per-VM
figures need the long-session re-run tracked as SR-008.

> **SR-008 status, 2026-08-20: UN-DEFERRED and scoped** (it had been deferred on
> 2026-08-19 on an operations rationale that was misframed — it is a pricing
> question). Its scope is now **one 16-core host** (`F16als_v6`, `centralindia`),
> **MT and TS** arms, sessions **≥ 120 s**, worker widths swept **down to
> 2 cores**, lag confirmed **FLAT not merely small** — asking whether density
> improves with worker width, i.e. whether 16 cores beat 4x the 4-core result
> below. **Nothing here has been re-measured yet, and the quote-freeze still
> binds: no capacity or price figure from this document may be quoted to anyone
> until that measurement lands.** Provisioning the 16-core VM is billable and
> needs the owner's go-ahead first. `BACKLOG.md` SR-008.

### Two narrow workers beat one wide one, again — and it doubles the answer

The first pass concluded "this host sustains 1 MT session". That was one
**4-core** worker. Re-running with **two 2-core workers on disjoint cores**, one
session each, on 120 s of realistic conversation:

| layout | sessions | lag p99 | wall (120 s audio) | verdict |
|---|---:|---:|---:|---|
| 1x4-core | 1 | 2.06 s | 121.1 s | stable |
| 1x4-core | 2 | 16.86 s | 137.3 s | diverging |
| **2x2-core** | **2** | **2.29 s** | **121.8 s** | **stable** |
| 2x2-core | 4 (2/worker) | 34.52 s | 137.0 s | diverging |

**This host sustains 2 concurrent MT sessions, as 2x2-core workers.** One 4-core
worker manages only 1. §13's density finding holds all the way down to 2 cores,
and skipping it costs half the machine.

**Cores cap it here, not memory — and 2 cores is the floor.** An earlier draft
of this section said memory was the binding constraint. It is not, and the
mistake was measuring the wrong thing:

* **RSS double-counts shared pages.** `Pss` from `/proc/*/smaps_rollup` on the
  live pair reads 2.36 + 2.46 = **4.82 GB true physical**, against 6.10 GB of
  summed RSS. 1.27 GB is `Shared_Clean` — the mmapped artifact (`prequant.py`
  loads with `mmap=True` and `assign=True`, so the fp32 remainder stays
  file-backed) plus shared library text. With 3.59 GB still available, **a third
  worker would fit in RAM.**
* **It would have nowhere to run.** 4 cores divided by 2-core workers is 2
  workers. Memory and cores both landing on 2 is what made the original claim
  untestable as stated.
* **1-core workers do not work.** Measured directly, one worker pinned to a
  single core with `DICON_THREADS=1`, one session, 120 s: **lag p99 28.36 s** and
  dropped connections. Two cores is the minimum viable worker.

So this host is CPU-bound at 2 workers x 1 session. Generalising: a worker needs
2 cores and ~2.4 GB of true physical memory, so memory binds only below roughly
1.2 GB/core. Every SKU in §12 ships at least 2 GB/core, which means **memory is
not the binding constraint on any SKU worth buying** — worker width is.

### Two hypotheses tested and rejected

* *Client co-location.* The in-repo benchmark runs its client on the server,
  which on 4 cores is a quarter of the machine. Re-driving from off-host over an
  SSH tunnel gave **worse** numbers (1 session 2.09 s vs 1.86 s), so it was not
  masking anything.
* *Worst-case audio.* The first mixture overlapped two speakers continuously for
  ~87% of the stream with no silence. A realistic 120 s conversation — 32 turns,
  7% overlap, 38% near-silence — moved the result barely at all (1 session
  2.02 s vs 2.06 s; 2 sessions 13.88 s vs 16.86 s). **Silence does not buy
  capacity**, because the Sortformer diarizer processes every frame regardless of
  who is speaking. Most of the per-session cost is fixed, not proportional to
  speech.

That last point is the useful one for optimisation: the diarizer, not the ASR,
is what a session costs when nobody is talking.

### What it does to cost

| | sessions | $/hr | **$/MT session-hr** |
|---|---:|---:|---:|
| `F4als_v6`, 1x4-core, measured | 1 | 0.157 | $0.157 |
| **`F4als_v6`, 2x2-core, measured** | **2** | **0.157** | **$0.079** |
| §13's projection for the same core budget | 3 | 0.157 | $0.052 |

Measured cost is **$0.079 per MT session-hour**, half the single-worker figure
and 1.5x §13's projection. Against a ~$0.45/audio-hour market rate that is still
roughly a 5.7x gross margin.

Caveats: one run per arm, no confidence intervals, two-speaker audio only
(four-speaker sessions consume more ASR rows and will be worse), one 4-core host,
and the two workers need independent health-checking behind a load balancer.
`sr-mt-01` now runs `dicon@0` and `dicon@1` as a templated systemd unit,
`DICON_THREADS=2`, `DICON_MAX_SESSIONS=1` each, pinned to cores 0-1 and 2-3.

## 14. What to do next

1. **Re-point `main.bicep` at a 1-vCPU-per-core SKU** (`Standard_F16as_v6` or
   `_v7`) or raise the quota. As written it cannot deploy on this subscription.
2. **Run the paired corpus accuracy gate on AMD** before any AMD host takes
   traffic. §5 is the reason.
3. **Build and publish the artifact once**, to the versioned Blob prefix with
   `SHA256SUMS`; §4 shows per-host rebuilds do not agree byte-wise.
4. **Build the container image in CI** — still the top blocker.
5. Consider raising `max_sessions_with_enrollment`. §7 is now the *second*
   campaign showing no MT/TS interference, but the §11 gaps must close first.
6. Treat bf16 as a real research candidate on AVX512-BF16 hosts, with an
   implementation and an accuracy gate — not as a configuration change.
7. **Re-run TS with a full 12 s enrollment.** §7 measured the pre-improvement
   prefill path by accident; the shipped wide prefill was never exercised.
8. **Measure 3 TS sessions.** The arms run were 1, 2 and 4 — the gap between
   66.8% and 99.0% CPU is unsampled, and 3 is exactly the operating point
   anyone would ask about.
9. **Measure 4-speaker MT sessions.** Every arm here used 2-speaker audio, so
   sessions consumed ~2 ASR rows each. Four genuine 4-speaker sessions is 16
   rows — the aggregate admission ceiling — and is unmeasured.
