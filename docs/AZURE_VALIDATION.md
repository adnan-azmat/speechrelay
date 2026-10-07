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

**Later correction (commit `93f9536`):** `main.bicep` now defaults to
`Standard_F16als_v6` at `instanceCount: 1` — **16 vCPU**, within the 20-vCPU
`centralindia` regional quota.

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

## 5. Correctness — a real difference, and now a verdict (SR-070)

`pytest tests/`: **111 passed, 13 skipped** as the tier stood on that date (the
skips are the weight-dependent tier, which the later real runs covered). The
fast tier has since grown to **153 collected — 140 passed / 13 skipped**
(re-run 2026-08-21); do not quote the 111 here as the current local count.

> **Corrected 2026-08-21 (SR-070 Tier-1).** This section used to compare the AMD
> run against the **README's** Xeon output and conclude that speaker_1 was
> "materially worse" and "lost its opening entirely". The README block is not a
> like-for-like reference: it is a runtime `--nemo-path … --quantize` run at code
> state 2026-08-03 (commit `fc78e1a`), not an artifact run. Against the correct
> reference — the Intel **artifact** run, Slurm job `617810`, same clip, same
> knobs — that reading does not hold and is **withdrawn**. Nothing has been
> *measured* for SR-070; a false alarm was removed, that is all.

Like-for-like, artifact against artifact, on the README's 32.8 s two-speaker
sample:

| | Intel artifact (job `617810`) | AMD Genoa (this run) |
|---|---|---|
| artifact SHA-256 | `60b2ea76…` | `32e7ef59…` |
| host | Xeon 6238R, 16 threads | EPYC 9V74, 16 threads |
| speaker_0 words | 81 | 80 |
| speaker_1 words | 42 | **47** |
| speaker_1 opening | `she becomes a governess…` | `She becomes a governess…` |
| speaker_0 / speaker_1 `speech_s` | 30.4 / 24.4 | 30.4 / 24.4 |

The configs are identical on every knob — `att_context [70, 13]`, `threads 16`,
`blank_bias 0.0`, `batched true`, `diar_fifo_len 188` — differing only in
`cpu.avx512_bf16` (true on AMD, false on Intel) and `n_cpus`. So on this clip
AMD lost one word on speaker_0 and produced **five more** on speaker_1, and both
runs open speaker_1 at the same words. "Materially worse" is not supported.

The non-comparable run, kept because it is the reason the earlier conclusion was
drawn:

| | README block (`README.md`:11-24) |
|---|---|
| code path | runtime `--nemo-path … --quantize`, **not** the int8 artifact |
| code state | 2026-08-03, commit `fc78e1a` |
| host | Xeon 6238R |
| speaker_0 / speaker_1 words | 81 / 56 |
| speaker_1 opening | `often grown guardians growls into a strong she becomes a governess…` |

Only that different-code-path run has the longer speaker_1 opening. Do not use
it as an accuracy reference for any artifact run.

Two facts this comparison surfaced:

- **The divergence is downstream of the diarizer.** `speech_s` is 30.4 / 24.4 in
  all three runs, so the fp32 diarizer agreed across vendors; what differs is the
  int8 ASR path.
- **The `+cu124` vs `+cpu` torch build is not the variable.** Job `617810`'s
  `result.json` is `status: passed` — those two artifacts produced byte-identical
  speaker text on the same Intel host.

Sources: `/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/run-617810/cpu.json`
and `/home3/adnan/dicon_azure_validation_20260818/lotr.json`.

Do **not** read the one-clip numbers above as evidence either — one clip is not
a corpus and neither transcript was scored against a reference. **The question
this section opened is now answered, by corpus, elsewhere: SR-070 (issue #50) is
DONE and it passed.**

> **Resolved 2026-08-21 (SR-070).** The published AMD artifact (`32e7ef59…`) was
> scored on `sr-amd-01` (`F16als_v6`, EPYC 9V74, `avx512_bf16 true`) over the
> full 2,620-cut LibriSpeechMix test-clean 1-mix corpus and paired against the
> Intel arm (Slurm job `2794`, `60b2ea76…`) with `scripts/pair_accuracy_runs.py`.
> **Every arm passes the +0.10 pp non-inferiority rule**: independent
> **+0.0207 pp, 95% CI [−0.0449, +0.0823]**; aligned +0.0094; stagger-4/-8
> +0.0113. Baselines 2.6828% (AMD) vs 2.6621% (Intel) cpWER micro.
> **The divergence is real and symmetric** — 160 of 2,620 texts differ, 120
> sessions discordant, 84 words worse and 73 better on AMD, and the single worst
> session (−9 errors) goes **AMD's way**. That is the same order as the
> within-host batching divergence already accepted on Intel (196 texts / 2,228
> word events). Full record and caveats: `ACCURACY.md` §8.
>
> Read the scope narrowly. The gate **bypasses the diarizer**
> (`scripts/diagnose_asr_batch.py:74-75` hard-codes an all-target STNO,
> `:168` rejects multi-speaker cuts), so what is certified is the **int8 ASR
> path on AMD** for single-speaker audio. **MT and TS accuracy on AMD are still
> ungated** — precisely the case this section's clip was about. It passes with
> **0.018 pp of margin**, not comfortably, and it ran at 16 threads while
> production serves at 2.

Dynamic-int8 activation scales remain cohort- and host-dependent, so the
standing rule is unchanged for **any further** vendor, SKU or thread-count
change: run the paired corpus gate before it carries traffic.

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

> ## ⚠️ SUPERSEDED by §16 (2026-08-21) — 12-second arms
>
> **Every sessions-per-host figure in this section is measured on 12-second
> sessions and is optimistic.** Lag accumulates whenever a worker runs below
> realtime, so a short clip can end before the deficit appears. Re-measured at
> 120 s on the same CPU family, one 16-core worker sustains **4 MT** (marginal,
> 91% CPU) and **diverges at 5** — where the table below reports 5 as the best
> arm and 8 as merely degraded. TS re-measures to **3 clean / 4 marginal** on one
> worker.
>
> The numbers are kept because the mistake is part of the record. **Do not quote
> them.** Use §16.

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
  `2892`, 2026-08-22: uncompressed image 2,357,802,300 B / 2.196 GiB, 13 layers
  (OCI archive 718,847,488 B — a different, smaller number, do not conflate the
  two), 204 s, manifest digest `sha256:be5086fc57acfa0a…`, 188/188 constraint
  pins matched. It supersedes job `2733` (2026-08-21, superseded because its
  published image predated SR-020/SR-092 and shipped with no auth fence — see
  `OPEN_ITEMS.md`), which superseded `2457` (2026-08-19), which superseded
  `2452`/`2453`; see `OPEN_ITEMS.md` for the full record and for why. The
  earlier "never built anywhere" claim was wrong. No measurement on this page
  used the image.)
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

> ## ⚠️ SUPERSEDED by §16 (2026-08-21) — 12-second arms
>
> **This section's headline MT number is wrong by 3x.** It concludes "four 4-core
> workers carry 12 MT sessions"; re-measured at 120 s on the same SKU, `4x4`
> **diverges at 8** and **collapses entirely at 12**. Its true MT ceiling is
> **4**. The best layout found at 120 s is `8x2` at **8 MT sessions**, still
> below the 12 claimed here.
>
> What survives: the **TS `4x4` = 4 sessions** figure reproduces exactly (1.97 s
> p99, flat), the **wide 12 s prefill** result reproduces (0.244 s vs 0.251 s),
> and the qualitative "small workers win" thesis holds — but the winner is
> **2-core** workers, not 4-core.
>
> What does not: the cost table below ($0.052/MT-session-hour on 12 per VM) is
> superseded by **$0.078** on 8 per VM. TS improves instead, from $0.157 to
> $0.078. And "12 s sessions only" in its own caveats is exactly why.
>
> The numbers are kept because the mistake is part of the record. **Do not quote
> them.** Use §16.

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
box and its MT capacity measured directly rather than scaled from §13. (That SKU
is what this campaign ran on. `sr-mt-01` has since been resized to
`Standard_F16als_v6`, 16 vCPU, $0.6260/hr — verified against the live resource
2026-08-30; it is deallocated and still holds all 16 of centralindia's 16/20
vCPUs.) Two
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

> **SR-008 status, 2026-08-21: COMPLETE — see §16.** The re-measurement below
> landed on `sr-bench-16`. Headline: **8 MT sessions per 16-core host as 8x2-core
> workers, $0.078/MT-session-hour**, scaling **linearly** from the 4-core host's
> 2 sessions. The historical scoping note is kept below.
>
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

## 16. Fourth campaign, 2026-08-21 — SR-008, long sessions on 16 cores

**This is the measurement the quote-freeze was waiting for.** It re-runs the
§7/§13 capacity question with sessions of **120 s** instead of 12 s, on a
dedicated 16-core host, sweeping worker width from 16 cores down to 2, MT and
TS, with lag judged **flat or not flat** rather than by a percentile.

It answers the question SR-008 existed to ask — *does density improve with
worker width?* — with a clear **no**, and it **contradicts §13's headline MT
figure by 3x**.

### The host and the setup

| | |
|---|---|
| host | `sr-bench-16`, `Standard_F16als_v6`, centralindia, **$0.6260/hr** (confirmed against the Azure retail price API, 2026-08-21) |
| CPU | AMD EPYC 9V74, **16 physical cores, SMT off** (1 thread/core), 31 GB RAM |
| software | **venv, not the container** — matching §13's method (python 3.10.12, torch 2.6.0+cpu, `dicon_serve` 1.1.0, x86_64) |
| artifact | published `dicon-serve/2026-08-19-amd64`, pulled by managed identity; **`sha256sum -c SHA256SUMS` exit 0**, all 7 files OK, `model_int8.pt` = `32e7ef59…` (the AMD bytes, correct for this AMD host — invariant 7) |
| audio | `mt_150s.wav`, **150.00 s** 16 kHz mono, driven with `--seconds 120` |
| raw output | `sr008-20260821/` (per-worker JSON per arm, `RESULTS.md`, `summary.json`) |

**The truncation trap was live and was checked.** `benchmark_service.py`
`_load_pcm` does `audio[:int(seconds * rate)]` — it truncates and never loops or
pads, so `--seconds 120` against a 32.79 s clip yields a 32.79 s session while
the label still claims 120. A 150 s source file was built for this reason, and
**every arm below was verified to report `audio_seconds_per_session = 120.0`**
before its numbers were believed. This is precisely how the original
12-second-arm error would have recurred.

`--max-batch-rows 2` on every arm (invariant 2). TS enrollment was the full 12 s
(invariant 6) and took the wide 192-frame prefill: **0.244 s** setup at one
session against §13's 0.251 s. `target_not_found` was false in **every** TS
session, so the TS arms transcribed a genuinely enrolled target.

### How flatness was decided, and why arms are tiered

Lag was recorded against **stream position**, not merely as a percentile: each
`transcript.partial` now carries its `audio_end_s` alongside its lag
(`partial_audio_end_s`, added to `scripts/benchmark_service.py` for this
campaign). Flatness is the linear fit of lag against stream position, plus the
rise from the first to the last quartile of the stream.

A single pass/fail threshold would overclaim, so arms are **tiered**. 120 s is
long enough to expose a deficit but far shorter than a real call, and a rise
that looks negligible over 120 s is not negligible over an hour — the
`drift/hour` column below is the slope extrapolated to a 3600 s session:

| tier | rise across the stream | meaning |
|---|---|---|
| **FLAT** | ≤ 0.15 s | holding realtime; safe to quote |
| **MARGINAL** | 0.15–0.35 s | at the ceiling. Real but **not proven** beyond 120 s |
| **DIVERGING** | > 1.0 s, or slope ≥ 0.01 s/s | below realtime; a failure |
| **COLLAPSED** | — | every worker dropped every connection |
| **PARTIAL-FAIL** | — | some workers collapsed, others survived |

This tiering matters. Two arms would have passed a percentile-only reading and
are failures: `mt_4x4` at 8 sessions rises **15.69 s** across the stream, and
`mt_1x16` at 5 rises **13.02 s**.

### MT — the four layouts

Sessions are per host. Workers are pinned to disjoint physical cores with
`taskset` and run concurrently, so LLC and memory-bandwidth contention are
inside the measurement.

| layout | sessions | lag p50 | lag p99 | slope (s/s) | rise | rise/hour | host CPU | tier |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| 1x16 | 1 | 1.18 | 1.60 | 0.00034 | 0.04 | 1.2 s | 28.6% | FLAT |
| 1x16 | 2 | 1.41 | 1.91 | 0.00069 | 0.07 | 2.5 s | 50.9% | FLAT |
| 1x16 | **4** | 1.99 | 2.44 | 0.00274 | 0.26 | 9.8 s | 91.3% | **MARGINAL — ceiling** |
| 1x16 | 5 | 8.52 | 17.60 | 0.14652 | 13.02 | 528 s | 95.5% | **DIVERGING** |
| 1x16 | 6 | — | — | — | — | — | — | **COLLAPSED** |
| 2x8 | 4 | 1.50 | 2.00 | 0.00141 | 0.14 | 5.1 s | 59.1% | FLAT |
| 2x8 | **6** | 1.90 | 2.44 | 0.00346 | 0.32 | 12.5 s | 86.7% | **MARGINAL — ceiling** |
| 2x8 | 8 | — | — | — | — | — | — | **COLLAPSED** |
| 2x8 | 10 | — | — | — | — | — | — | **COLLAPSED** |
| 4x4 | **4** | 1.43 | 1.94 | 0.00155 | 0.15 | 5.6 s | 53.9% | **FLAT — ceiling** |
| 4x4 | 8 | 9.54 | 20.63 | 0.17724 | 15.69 | 638 s | 93.8% | **DIVERGING** |
| 4x4 | 12 | — | — | — | — | — | — | **COLLAPSED** |
| **8x2** | **8** | **1.75** | **2.34** | 0.00346 | 0.32 | 12.5 s | **81.0%** | **MARGINAL — BEST** |
| 8x2 | 8 *(repeat)* | 1.72 | 2.31 | 0.00355 | 0.34 | 12.8 s | 79.5% | MARGINAL |
| 8x2 | 10 | — | — | — | — | — | — | **PARTIAL-FAIL** |
| 8x2 | 12 | — | — | — | — | — | — | **PARTIAL-FAIL** |
| 8x2 | 16 | — | — | — | — | — | — | **COLLAPSED** |

**`8x2` carries 8 concurrent MT sessions at 2.34 s lag p99 and 81% CPU — the
most of any layout — and 8 is a genuine ceiling, not a floor: 10 already
fails.** The two 8-session runs are independent repeats and agree to 0.03 s on
p99, so this operating point is reproducible, not a single lucky run.

### The ceiling is a per-worker limit, not host contention

The 10- and 12-session arms are the most informative in the campaign. Because
12 is not divisible by 8, they were run **unevenly**: some 2-core workers
carried 2 sessions, the rest carried 1.

**Exactly the 2-session workers collapsed. Every 1-session worker survived
untouched** — 6 of 8 completed at 10 sessions, 4 of 8 at 12 — and the survivors
posted p99 2.30 and 2.32 s with the same 0.32–0.34 s rise as the healthy
8-session arm, i.e. **no degradation at all from having neighbours die beside
them.**

So the host limit is not aggregate contention. It is the flat per-worker rule:
**a 2-core worker sustains exactly 1 MT session and cannot sustain 2.** Eight
such workers is 8 sessions, and that is the whole story. It also means worker
isolation genuinely works — a worker that goes down does not take its
co-tenants with it.

### TS — full 12 s enrollment, same host

| layout | sessions | enroll p99 | lag p50 | lag p99 | rise | rise/hour | host CPU | tier |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| 1x16 | 1 | 0.244 | 1.18 | 1.61 | -0.02 | -0.8 s | 30.9% | FLAT |
| 1x16 | 2 | 0.451 | 1.30 | 1.90 | -0.01 | -0.3 s | 61.2% | FLAT |
| 1x16 | **3** | 0.648 | 1.44 | 2.13 | 0.01 | -0.1 s | 75.0% | **FLAT** |
| 1x16 | 4 | 0.834 | 1.83 | 2.51 | 0.17 | 5.1 s | 96.0% | **MARGINAL — ceiling** |
| 4x4 | **4** | 0.452 | 1.48 | 1.97 | 0.02 | 0.8 s | 59.6% | **FLAT — ceiling** |
| 4x4 | 8 | 0.849 | 13.00 | 25.62 | 19.13 | 771 s | 98.1% | **PARTIAL-FAIL** (3 of 4 workers collapsed) |
| **8x2** | **8** | 0.746 | **1.86** | **2.43** | **0.14** | **5.4 s** | **90.3%** | **FLAT — BEST** |
| 8x2 | 8 *(repeat)* | 0.748 | 1.88 | 2.41 | 0.14 | 5.7 s | 90.2% | FLAT |

Enrollment setup still scales linearly with concurrent TS sessions *per worker*
(0.244 → 0.451 → 0.648 → 0.834 s for 1–4 on one worker), reconfirming that it
is serialized by the sole model owner.

**TS at `8x2` is the single best-behaved arm in the campaign**: 8 sessions,
2.43 s p99, and a 0.14 s rise that is *cleanly* flat — better than MT at the
same session count, despite 90.3% CPU against MT's 81.0%. Both repeats agree.

### The finding: density is LINEAR in cores. A bigger host buys no discount.

Read the ceilings as sessions per worker and the campaign reduces to one number:

| worker width | MT sessions that worker sustains | sessions per core |
|---|---:|---:|
| 16 cores | 4 | 0.25 |
| 8 cores | 3 | 0.375 |
| 4 cores | 1 | 0.25 |
| **2 cores** | **1** | **0.50** |

The best layout is the **narrowest viable worker** — 2 cores, one session each —
at **one MT session per two physical cores**. That is *exactly* what the 4-core
host measured in §15: 2 sessions on 4 cores as 2x2-core workers.

**16 cores does 8. The 4-core host does 2. 8 = 4 x 2. The scaling is linear, and
buying a bigger host buys no density discount whatsoever** — unit cost is flat
with host size. This is the direct answer to SR-008's question, and it is the
unfavourable one: **density is not a lever.**

Two honest qualifications. Sessions-per-worker is integer-quantised, so a layout
whose next integer failed has a ceiling that is a *lower* bound — a 4-core
worker sustains 1 and fails at 2, so its true capacity is somewhere between, and
the `4x4` row understates that layout. The non-monotonicity (8-core workers beat
4-core ones per core) is that same quantisation artefact, not a real reversal.

### Overload is a cliff, not a slope

Every failed worker failed the same way: it **dropped every connection it held**
with WebSocket `1011 (internal error) keepalive ping timeout`. The progression is
flat → diverging → total connection loss, and the last step is abrupt.

**The service has no graceful-degradation behaviour at the overload boundary**,
so admission control is the only thing standing between an over-subscribed
worker and a mass disconnect. That is a production-relevant finding this
campaign did not go looking for, and it is not tracked anywhere yet. (The
proximate signal is a server-side keepalive going unanswered; the benchmark
client is co-located on the same cores per §15's method, so client and server
starvation cannot be fully separated here.)

### Memory: "cores bind, RAM never does" SURVIVES — but only when measured right

Summed per-worker RSS at `8x2` reads **25.91 GB (MT) / 27.18 GB (TS)** on a
31 GB host, which looks like RAM is about to bind and would argue that §15's
"cores bind; RAM never does" fails at 8 workers.

**It does not, and summed RSS is the wrong instrument** — the same trap §15
already documented. Measured directly from `/proc/*/smaps_rollup` while the
8-session arms were at full load:

| | summed RSS | **true Pss** | per worker | headroom on 31 GB |
|---|---:|---:|---:|---:|
| MT, 8x2, 8 sessions | 25.91 GB | **16.22 GB** | 2.03 GB | 14.8 GB |
| TS, 8x2, 8 sessions | 27.18 GB | **17.65 GB** | 2.21 GB | 13.3 GB |

RSS over-counts by ~9.6 GB because all eight workers share the same mmapped
artifact (`prequant.py` loads with `mmap=True`); only ~63% of summed RSS is real
physical memory. **The host still had ~13–15 GB free at its CPU ceiling, and the
10-session arm failed with memory nowhere near exhausted.** Cores bind. RAM does
not — at 4 cores (§15) *and* at 16 with eight workers.

The per-worker figure is the durable one: **~2.0–2.2 GB of true physical memory
per 2-core worker.** That does constrain SKU choice even though it never binds
here: `F16als_v6`'s 32 GB is ample, but a 16 GB 16-core SKU **could not run TS
`8x2` at all** (17.65 GB needed).

### What this does to cost, at the measured $0.6260/hr

| workload | layout | sessions | tier | $/session-hour |
|---|---|---:|---|---:|
| **MT** | **8x2** | **8** | MARGINAL | **$0.078** |
| MT | 2x8 | 6 | MARGINAL | $0.104 |
| MT | 4x4 | 4 | FLAT | $0.157 |
| **TS** | **8x2** | **8** | **FLAT** | **$0.078** |
| TS | 4x4 | 4 | FLAT | $0.157 |

**MT costs $0.078 per session-hour — statistically identical to the 4-core
host's measured $0.079** (§15). The bigger machine is the same price per
session. There is no economy of scale here.

**TS is NOT 3x MT.** At the winning layout TS carries the same 8 sessions at the
same $0.078, and does so on a *cleanly flat* curve where MT is only marginal.
The ~3x TS premium implied by §13 was an artefact of comparing MT at a
12-second-inflated 12 sessions against TS at 4. §15 already explained the
mechanism: the Sortformer diarizer runs on every frame regardless of who is
speaking, so most of a session's cost is fixed, and TS merely transcribes fewer
ASR rows than MT.

**Caveat on the MT figure.** $0.078 rests on a **MARGINAL** arm rising ~12.5 s
per hour of session. It is honest for 120 s sessions; it is **not** established
for hour-long calls. The clearly-flat MT operating point measured here is 4
sessions at `4x4`, i.e. **$0.157**. The TS figure sits on a FLAT arm and is the
sturdier of the two.

### What this campaign does NOT cover

- **One host type, one region.** Two arms (MT and TS at `8x2` × 8) were run
  twice and agree closely; every other arm is a single run with no confidence
  interval.
- **Two-speaker synthetic tiled audio.** `mt_150s.wav` is one 32.79 s mixture
  tiled 5x, so sessions consume ~2 ASR rows. Genuine 4-speaker MT is still
  unmeasured and will cost more.
- **120 s is still not a real call.** The MARGINAL tier exists because of this.
  Nothing here establishes behaviour at 10-minute or hour-long sessions.
- **No accuracy claim of any kind.** This campaign scored nothing. (SR-070 has
  since gated the AMD bytes for the **single-speaker ASR path** — `ACCURACY.md`
  §8 — but that is a different run, and MT/TS accuracy on AMD stays ungated.)
- **No autoscaling, no load balancer, no container.** `8x2` means **eight**
  backends per VM for a load balancer to health-check independently.
- The 2-core worker floor is inherited from §15, not re-established here.

## 14. What to do next

1. **Re-point `main.bicep` at a 1-vCPU-per-core SKU** (`Standard_F16as_v6` or
   `_v7`) or raise the quota. As written it cannot deploy on this subscription.
2. ~~**Run the paired corpus accuracy gate on AMD**~~ — **DONE 2026-08-21
   (SR-070)**, passed on every arm; see §5 and `ACCURACY.md` §8. What remains is
   an **MT/TS** accuracy gate on AMD, which this harness cannot provide.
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
9. ~~**Measure 4-speaker MT sessions.**~~ — **PARTLY DONE 2026-08-30, see
   §17.** Measured for the `1x16` layout on an Intel cluster node: the ceiling
   halves from 4 sessions to 2. Still unmeasured on **AMD** and for the **`8x2`**
   layout, which is the one the shipped prices come from.


---

## 17. 4-speaker MT, 2026-08-30 — SR-071, the row cost made visible

Every arm in §16 used 2-speaker audio with `expected_num_speakers` cycling
1..4, averaging ~2.5 reserved ASR rows. A genuine 4-speaker session reserves 4.
This is the first measurement of one.

**Slurm job 5723**, `node01` (**Intel cluster node — NOT AMD**), 16 threads,
`1x16` layout, 150 s sessions, `--expected-speakers 4`, `max_asr_batch_rows=2`,
clip `mix_4spk_150s.wav` (`522cb134…`, 4 speakers, 24 turns, measured overlap
0.241, peak simultaneity 3).

| sessions | lag p99 | drift | host CPU | tier |
|---:|---:|---:|---:|---|
| 1 | 1.86 s | 0.08 s | 44.9% | FLAT |
| 2 | 2.28 s | 0.20 s | 78.0% | **MARGINAL — ceiling** |
| 3 | 37.99 s | 29.19 s | 93.8% | **DIVERGING** |
| 4 | — | — | — | **COLLAPSED** (no report) |

§16's `1x16` column had its ceiling at 4 sessions and diverged at 5. **A
4-speaker session costs about twice a 2-speaker one, and the ceiling halves.**
That is the row arithmetic appearing as capacity.

**Do not quote this as an AMD number and do not derive a price from it** — the
job runs `analyze_capacity.py` with no cost flag deliberately. It covers
`1x16` only; the `8x2` layout behind the $0.078 figure is still unmeasured at 4
speakers. The load-bearing arms are n=2 and n=3, both with complete reports;
n=4's collapse is a connection-level failure that cannot be cleanly separated
from driver co-location.

### The layout sweep, same day — 2x confirmed at two independent points

**Slurm job 5725**, same node type, same clip, 150 s sessions, 4 speakers,
`analyze_capacity.py --pool` over each layout's workers:

| layout | sessions | lag p99 | drift | host CPU | tier |
|---|---:|---:|---:|---:|---|
| `2x8` | 2 | 2.01 s | 0.13 s | 56.4% | **FLAT** |
| `1x16` | 2 | 2.30 s | 0.21 s | 79.3% | MARGINAL |
| `4x4` | 4 | 2.42 s | 0.28 s | 81.5% | **MARGINAL** |
| `8x2` | 8 | — | — | — | **COLLAPSED** (8 of 8 workers) |

Line these up against §16's 2-speaker arms and the ratio is not an inference
from one column — it repeats at two operating points, matching on **both** host
CPU and tier:

| | 4-speaker (§17) | 2-speaker (§16) |
|---|---|---|
| flat point | `2x8`, **2** sessions, 56.4% | `4x4`, **4** sessions, 53.9% |
| marginal point | `4x4`, **4** sessions, 81.5% | `8x2`, **8** sessions, 81.0% |

**Half the sessions for the same CPU at the same tier, twice over.** A genuine
4-speaker session costs about two 2-speaker sessions.

**Operational consequence, and it contradicts what `DEPLOYMENT.md` tells
operators to configure.** `8x2` — the shipped layout, `DICON_THREADS=2` and
`DICON_MAX_SESSIONS=1` per 2-core worker — **collapsed on all eight workers**.
A 2-core worker sustains one 2-speaker session and **cannot sustain one
4-speaker session**. A fleet configured as documented will drop 4-speaker
sessions rather than degrade, and the service has no graceful degradation at
that boundary (#58).

Narrower is still better where it fits: `2x8` at 2 sessions is FLAT at 56.4%
while `1x16` at the same 2 sessions is only MARGINAL at 79.3%.

Still Intel, still not AMD, and still no price derived. The best 4-speaker
point found here is `4x4` at 4 sessions, and it is MARGINAL — whether a FLAT
4-session layout exists was not established.

### TS on 4-speaker audio — it does NOT survive narrow workers either

Every TS arm before this used 2-speaker audio, and TS at `8x2` was the
**best-behaved arm in the whole §16 campaign** — 8 sessions, FLAT, 0.14 s
drift. The obvious reasoning said TS should be immune to speaker count: it
reserves exactly **one** ASR row however many people are in the room
(`scheduler.py:689`), and the diarizer's cost is fixed at four slots. That
reasoning is wrong.

Slurm job 5727, Intel node, 150 s sessions, 4-speaker mix, 12 s enrollment of
one speaker who is in it:

| layout | sessions | lag p99 | drift | host CPU | tier |
|---|---:|---:|---:|---:|---|
| `4x4` | 4 | 1.82 s | 0.16 s | 46.0% | MARGINAL |
| `8x2` | 8 | 12.11 s | **8.34 s** | 95.2% | **DIVERGING** |

**`8x2` goes from FLAT on 2-speaker audio to DIVERGING on 4-speaker audio** —
0.14 s drift to 8.34 s. A 2-core worker cannot carry a TS session on a
4-speaker recording any more than it can carry an MT one, so **the 4-core
fleet decision covers both modes** rather than being an MT-only concern.

Genuine, and checked before believing: `audio_seconds_per_session = 150.0`,
**`target_not_found` false in every session** — each one really did find and
follow its enrolled speaker — `final_rows = 1` throughout, enrollment setup
p50 0.472 s at `4x4` and 0.825 s at `8x2`, consistent with §16's
per-worker serialization.

One observation, deliberately not a conclusion: TS `4x4` is MARGINAL at only
**46.0% CPU**, far below MT's 76-81% at the same tier. Whatever produces that
drift is not CPU saturation. Unexplained; it would need its own measurement.

Intel, one run per layout, no repeats (#52).

### On AMD, the deployment silicon — 2026-08-30, `sr-mt-01`

Everything above is an Intel cluster node. **This is the same experiment on the
production CPU**: `sr-mt-01`, `Standard_F16als_v6`, **AMD EPYC 9V74, 16
physical cores, SMT off**, `centralindia`, the published int8 artifact in
`~/models/se_dicon_int8` (torch 2.6.0+cpu, x86 FBGEMM — the AMD bytes,
invariant 7). Same 150 s clip, transferred byte-identically
(`522cb134…`); VM started, used and **deallocated the same session**.

| layout | sessions | lag p99 | drift | slope | host CPU | tier | $/session-hr |
|---|---:|---:|---:|---:|---:|---|---:|
| `2x8` | 2 | 1.85 s | 0.090 s | 0.00074 | 45.2% | **FLAT** | **$0.313** |
| `4x4` | 4 | 2.26 s | 0.206 s | 0.00175 | 76.4% | **MARGINAL** | **$0.157** |
| `8x2` | 8 | — | — | — | — | **COLLAPSED** (4 of 8 workers) | — |

**Against §16's 2-speaker arms on the same host type, the factor is exactly
two, at both tiers:**

| tier | 4-speaker | 2-speaker (§16) |
|---|---|---|
| FLAT | `2x8`, **2** sessions, 45.2% CPU | `4x4`, **4** sessions, 53.9% |
| MARGINAL | `4x4`, **4** sessions, 76.4% CPU | `8x2`, **8** sessions, 81.0% |

So on the deployment silicon a genuine 4-speaker session costs **two**
2-speaker sessions, and the Intel sweep predicted it correctly at both points.

**Price basis for 4-speaker MT** on $0.6260/hr: **$0.313/session-hour on the
safe FLAT arm**, $0.157 on the marginal one — exactly 2x §16's $0.157 and
$0.078. Same caveat as §16: the marginal figure is honest for 150 s calls and
**not established for hour-long ones** (#53).

**`8x2` — the shipped layout — fails on AMD too.** Four of eight 2-core
workers died outright, and analysing only the four SURVIVORS gives drift
**29.03 s**, p99 36.79 s, DIVERGING. So it is not that half the workers were
unlucky: **no 2-core worker served a 4-speaker session acceptably.** §16's
PARTIAL-FAIL taxonomy applies. `DEPLOYMENT.md`'s recommended
`DICON_THREADS=2` / `DICON_MAX_SESSIONS=1` fleet cannot take 4-speaker traffic.

Read narrowly: one host, one run per layout, no repeats, so there are no
confidence intervals (#52); MT only, no TS; 150 s sessions, not hours (#53).

### What COLLAPSED actually means, and a diagnosis corrected

Every collapse in §17 ended the same way: the server closed each session with
**1011 "keepalive ping timeout"**. The mechanism was initially attributed to
the benchmark DRIVER being starved of CPU by the service it launches. **That
was wrong** — the change made on the strength of it (24 allocated cores for 16
threads of model) is harmless but was not the fix, and arms kept collapsing
with eight cores standing free.

The actual mechanism is the **server's own event loop**.
`scripts/benchmark_service.py` sets `DICON_WS_PING_SECONDS=120`, which
`server.py:295` passes to uvicorn as `ws_ping_interval`. **`ws_ping_timeout` is
never set and defaults to 20 s** (uvicorn 0.50.2). The client connects with
`ping_interval=None`, so only the server pings. When inference blocks the
service's asyncio loop for longer than 20 s, the server cannot process the pong
in time and kills its own connections.

That is consistent with what the surviving arms measured: `1x16` at three
4-speaker sessions was already **29.19 s** behind. A service that far behind
necessarily misses a 20 s deadline.

Two consequences worth stating plainly:

* **COLLAPSED is a real failure, but its exact boundary is set by
  `ws_ping_timeout`, not by the model.** A different timeout would move the
  line between DIVERGING and COLLAPSED. The tier still means "this layout does
  not serve", which is what capacity planning needs.
* **This is the shape of #58.** The service has no graceful degradation at the
  overload boundary: past it, connections die on a websocket keepalive rather
  than through admission control or backpressure. Nothing in the admission path
  is involved — job 5725's collapsed workers recorded **zero** rejections.

Client starvation cannot be excluded for every arm — driver and service do
share a host — but it cannot be the dominant cause, because arms collapsed
identically with eight cores reserved for drivers.

**Harness note.** Each load runs as its **own invocation** so a collapsing arm
costs only itself; the sweep previously wrote its results file only at the end
and job 5722 lost two good arms to one bad one.

**The §16 reducer no longer exists.** Neither this repo nor `sr008-20260821/`
contains the code that produced §16's tables, so until 2026-08-30 those figures
could not be recomputed from the raw data. `scripts/analyze_capacity.py` now
implements the published statistic (`drift_s` = last-quartile mean minus
first-quartile mean) and the published tiering (FLAT <= 0.15, MARGINAL <= 0.35,
DIVERGING above 1.0 or slope >= 0.01), and reproduces §16 field for field:
**20 of 20 recomputable arms match their published tier, 0 mismatches**;
`lag_p99` and slope reproduce exactly, `drift_s` to within 0.011 s on
non-diverging arms. The remaining five arms are the COLLAPSED ones, which
produced no partials. Use `--pool` for multi-worker layouts — without it the
tool judges eight one-session arms instead of one eight-session layout.

## 18. Long-session soak, 2026-08-30 — SR-073, the marginal arm was not marginal

§17's AMD sweep ran 150 s sessions. #53 exists because 150 s is not a meeting,
and because the **MARGINAL** verdict on the `4x4` layout — the fleet shape the
$0.90 price rests on — was the last real uncertainty under the cost basis.

Host `sr-mt-01` (`Standard_F16als_v6`, EPYC 9V74, 16 physical cores,
`centralindia`), started and deallocated the same session. Sessions are
**900 s**, six times §17's. Clip `mix_4spk_900s.wav`
(`1362f964…`, 4 speakers, 148 turns, measured overlap 0.244, **peak
simultaneity 3**). `DICON_BENCH_MODEL_CORES=16 DICON_BENCH_MIN_CPUS=16`, so the
drivers share the model's cores, exactly as §16 did.

| layout | sessions | lag p99 | drift | host CPU | tier | $/session-hr |
|---|---:|---:|---:|---:|---|---:|
| `2x8` | 2 | 1.86 s | **0.04 s** | 48.5% | **FLAT** | $0.313 |
| `4x4` | 4 | 2.24 s | **0.06 s** | 81.5% | **FLAT** | $0.157 |

**The `4x4` arm reads FLAT at 900 s where the same arm read MARGINAL at 150 s.**
Drift fell from 0.206 s to 0.06 s while lag p99 barely moved (2.26 s → 2.24 s).
That is the answer #53 was asked for: the marginal call at 150 s was **not** a
worker sitting below realtime and quietly accumulating a deficit. A worker
below realtime produces a rising lag curve, and six times the audio would have
made it worse, not better.

**The comparison is like-for-like on audio structure**, which is the only
reason it means anything: the 150 s and 900 s 4-speaker clips both carry 4
distinct speakers at peak simultaneity 3, with measured overlap 0.241 and
0.244. Same generator, same seed policy, same host type.

**This strengthens the $0.157/session-hour cost basis** under the $0.90 price
(#30), because that basis is exactly the `4x4` arm.

### What this does NOT establish

* **One run of one arm.** No repeats, so no confidence interval (#52). A
  single 900 s sample is not a distribution.
* **Host CPU rose**, 76.4% → 81.5% at `4x4`. Flat drift at 81.5% is a smaller
  margin than flat drift at 76.4%, and the headroom above it is unmeasured.
* **No accuracy was measured.** Not one cpWER or DER number came from this run.
  Flatness is a throughput property and says nothing about transcript quality.
* **Collapse thresholds are NOT comparable with §16/§17.** These arms ran with
  `ws_ping_timeout` explicitly set to 60 s (#58, `ba0b071`); every earlier
  campaign inherited uvicorn's unchosen 20 s default. Neither arm here
  collapsed, so the lag and drift figures stand on their own — but do not
  compare a *collapse* boundary across that change.
* 900 s is fifteen minutes. Meetings are hours; **3600 s remains unmeasured**
  at these layouts.

## 19. Does a 2-speaker cap buy playground capacity? 2026-08-30 — not the way it looks

The owner capped the playground at 2 speakers (#33) and asked whether that
"may allow more MT ASR sessions in playground mode". It was worth measuring
rather than assuming, because the arithmetic looks encouraging: 8 sessions x 2
speakers is **16 speaker-rows**, exactly what the FLAT `4x4` 4-speaker arm in
§18 carries at 4 sessions.

Same host and method as §18. Clip `mix_2spk_900s.wav` (`cfaaec21…`, 2
speakers, peak simultaneity 2, measured overlap 0.243), 900 s sessions.

| arm | speakers | sessions | lag p99 | drift | host CPU | tier |
|---|---:|---:|---:|---:|---:|---|
| `4x4` (§18) | 4 | 4 | 2.24 s | 0.06 s | 81.5% | FLAT |
| `4x4` | **2** | 4 | 2.02 s | 0.02 s | **61.0%** | **FLAT** |
| `4x4` | **2** | **8** | — | — | — | **COLLAPSED (4 of 4 workers)** |

**Halving the speaker count did NOT halve the cost.** At the same 4 sessions,
host CPU went 81.5% → 61.0%, not 81.5% → ~41%. Two points are enough to see
why: fit `cpu_per_session = fixed + per_speaker x speakers` to
`a + 2b = 15.25` and `a + 4b = 20.375` (points of host CPU per session) and
the fixed term is **~10.1 of ~15.25 — about two thirds of a 2-speaker
session's cost.** That is the per-session diarizer, which runs once per
session regardless of how many people are in the room. It is #8's premise
appearing directly in a capacity measurement.

**This is a two-point decomposition, not a model.** It is offered as the
explanation for the third row, not as a capacity claim, and nothing here
licenses extrapolating to session counts that were not run.

It does explain the collapse: eight 2-speaker sessions would need roughly
`8 x 15.25 = 122%` of the host, which the host does not have. The arm ran for
about nine minutes of real streaming — models loaded, `session.created` logged
with `expected_num_speakers: 2` — before all four workers died with
`1011 keepalive ping timeout`.

### The caveat that keeps this from being conclusive on its own

**The AMD collapse is not cleanly attributable.** The failure signature is the
*server* closing because it never received a pong from the *client* within the
60 s `ws_ping_timeout`, and on this fixed 16-core VM
`DICON_BENCH_MODEL_CORES=16 DICON_BENCH_MIN_CPUS=16`, so the benchmark drivers
share the model's cores. Starving a driver produces exactly that signature —
`slurm/benchmark_mt_layouts.sbatch` carries a comment warning about it, and a
wrong diagnosis of this kind was already made and corrected once on 2026-08-30.

So the same arm was re-run on the free Slurm cluster with **8 CPUs reserved
for drivers**, which removes the confound. The cluster regenerated a
**byte-identical clip** (`cfaaec21…`), so the only differences are silicon
(Intel, not the deployment AMD) and driver isolation.

**The Intel re-run collapsed too, and it settles the confound.** Slurm job
`5746`, `node08`, 24 CPUs allocated with 16 for the model and **8 reserved for
the drivers**, identical clip: `4x4:8` ran **five minutes** of real streaming —
`worker.ready` at 00:15:07, two `session.created` per worker, all four workers
dead by 00:20:07 — with the same `1011 keepalive ping timeout`. Drivers that
are not competing for the model's cores still could not be served, so **the
collapse is the workers, not the harness.** It failed sooner than on AMD
(5 min vs ~9 min), which is the direction §17 already established for this
silicon.

Its control arm agrees with AMD's and sharpens the point: `4x4` at **four**
2-speaker sessions is **FLAT on Intel too** (lag p99 2.16 s, drift 0.03 s) but
needs **78.4%** host CPU where AMD needed 61.0%. Intel is the slower silicon
here, exactly as §17 found, so eight sessions were even further out of reach
there — which is why it died in five minutes rather than nine.

**Conclusion: two 2-speaker sessions do not fit on a 4-core worker**, on either
silicon, with or without driver isolation. The playground's 2-speaker cap is a
product decision and **buys no concurrency**.

**Practical reading:** the shipped `MEASURED_MAX_SESSIONS[4] = 1`
— one session per 4-core worker — is what both FLAT arms support, and nothing
here justifies raising it for 2-speaker traffic. **Do not assume the playground
cap buys concurrency.** It was adopted as a product decision, and its capacity
benefit is, at best, not yet demonstrated.

## 20. The harness was measuring with its drivers on the model's cores — 2026-08-30

`benchmark_mt_layouts.sbatch` wrapped the **driver** in `taskset -c $mask` and
started the service with a plain `Popen`, so the child inherited the driver's
mask. Both landed on the model cores and the eight CPUs the script reserved for
drivers were never used.

Measured, job **5764**, node01: CPUs 44-51 at **0.0% busy** while live workers'
model cores read 96.6-97.8%; `taskset -pc` showed a service on ONE cpu with its
driver on two. Sessions died at ~421 s with `1011 keepalive ping timeout`.

**Job 5746's conclusion — "the collapse is the workers, not the harness" — is
not supported by its own evidence**, because it rested entirely on those
reserved cores. §16 has the same flaw. A starved driver produces a `1011`
indistinguishable from a real collapse.

Fixed in `4351405`: `benchmark_service.py` gained `--service-cpus`, and the
sbatch now pins the **service** to the model mask and the **driver** beyond it.
Verified live on job 5766. `driver_group()` is empty on a fixed 16-core host
(the Azure dev VM), where drivers necessarily share the model's cores — that
case is unchanged and must be stated on any number from it.

**§18/§19 are NOT invalidated.** They ran on the fixed 16-core VM where sharing
was acknowledged at the time, with 2 and 4 drivers rather than 8, and both arms
*passed*. Driver starvation can only make a result worse, so **a PASS under
driver sharing is trustworthy; a FAIL is uninterpretable.**

## 21. 2-speaker layouts at 900 s with real driver isolation — 2026-08-30

Job **5766**, node01 (Intel), clip `cfaaec21…` (900 s, 2 speakers, peak
simultaneity 2, overlap 0.243), drivers verified on `44-51` at 0.0% CPU.

| layout | requested | dead | survivors' lag p50 | p99 | host CPU | verdict |
|---|---:|---:|---:|---:|---:|---|
| `8x2:8` | 8 | 3 of 8 | 48.4-50.7 s | 65.5-66.4 s | 96.4% | **COLLAPSED** |
| `2x8:6` | 6 | 1 of 2 | 30.9 s | 58.2 s | 96.7% | **COLLAPSED** |

**§16's 120 s verdicts (`2x8` carries 6, `8x2` carries 8, both MARGINAL) do not
survive to 900 s.** Lag accumulates whenever a worker is below realtime, so the
short clip hid the deficit. Do not publish a 6- or 8-session playground figure.

**Read the margin before concluding.** `8x2:8` implies RTF ~1.056 and `2x8:6`
~1.034 — 5.6% and 3.4% behind realtime, not an order of magnitude. This is
**Intel**; §19's control arm put Intel at 78.4% host CPU where AMD needed 61.0%
for the identical `4x4:4` arm, so AMD is roughly **22% cheaper per unit work**
here. That margin covers this shortfall. **These layouts are ruled out on Intel
and are NOT ruled out on AMD.** The AMD arm was not run.

`MEASURED_MAX_SESSIONS = {2: 1, 4: 1}` was not contradicted: `8x2:8` runs
exactly one session per 2-core worker. `4x4` at 4 sessions on AMD remains the
only 900 s FLAT operating point, still one run with no confidence interval.

## 22. The overload boundary, proven — 2026-08-30

Job **5767**, node01, 300 s sessions, 2-speaker clip `cfaaec21…`, service pinned
to its model cores and the driver beyond them. #58's remaining half.

| arm | width | cap under test | p99 pre | p99 post | delta | post slope |
|---|---:|---|---:|---:|---:|---:|
| `four_core_sessions` | 4 | `active-session limit reached` | 1.883 s | 1.919 s | 0.036 s | -0.00015 s/s |
| `two_core_speakers` | 2 | `declared speaker count exceeds…` | 2.136 s | 2.203 s | 0.067 s | -0.00017 s/s |
| `two_core_auto` | 2 | same, via `"auto"` | 2.127 s | 2.206 s | 0.079 s | -0.00009 s/s |

All nine attempts refused with **HTTP 503, `overload`, `retryable: true`**, each
carrying the message of the cap being tested; every established session
completed with no 1011; every post-attempt slope negative.

**Scope:** one established session per arm, 300 s, Intel, one run. This is a
refusal-and-non-disturbance result, **not** a capacity or accuracy one. Arms 2
and 3 raise `--max-sessions` to 4 only so the session cap cannot fire before the
speaker cap — **not a capacity claim**. The 0.50 s p99-delta and 0.01 s/s slope
are **CHOSEN POLICY VALUES, NOT MEASUREMENTS.**

## 23. AMD, 2-speaker layouts at 900 s — `2x8` carries SIX, flat — 2026-08-30

**Operating-ceiling note (2026-09-05):** this arm stands as a bare-host
measurement with its tables intact; the published operating ceiling is
**four** per §§24–26 (production ingress, harder clip, #58 host budget
enforcing it). Read §23 for what the silicon cleared, §§24–26 for what to
publish.

`sr-mt-01` (`F16als_v6`, EPYC 9V74, 16 cores, SMT off), started and deallocated
the same session — **34.6 min, ~$0.36**. Clip **byte-identical** to the Intel
run (`cfaaec21…`, 900 s, 2 speakers, peak simultaneity 2, overlap 0.243), so
§21 and this are like-for-like on audio. Fixed 16-core host, so `driver_group()`
is empty and drivers are **unpinned across all 16** while each service is pinned
to its own cores — verified live (`drivers 0-15`, servers on 0/2/4/…/14). That
is still driver *sharing*, but no longer driver *pinning onto the service's own
saturated pair*, which is what §20 fixed.

| layout | sessions | lag p99 | drift | verdict | host CPU | $/session-hr |
|---|---:|---:|---:|---|---:|---:|
| `8x2:8` | 8 | 10.61 s | **3.87 s** | **diverging** | 96.9% | — |
| `2x8:6` | 6 | 2.58 s | **0.06 s** | **FLAT** | 94.7% | **$0.104** |

**`2x8` carries six 2-speaker sessions at 900 s, FLAT** — 50% more sessions than
`4x4`'s four, at **$0.104/session-hour against $0.157**. Per-session slope was
0.0001 s/s; all six sessions agree to 0.02 s on p99.

**`8x2:8` completed but is NOT usable.** All eight workers survived where Intel
lost three, but lag rose on **every** worker: per-worker drift 2.5-8.5 s, slopes
0.0038-0.0103 s/s, all positive. Completing is not the criterion — **lag must be
FLAT, not merely small**, and a rising curve only gets worse. Treat `8x2:8` as
below realtime.

**This overturns §21's reading onto AMD, as §21 said it might.** Intel collapsed
both arms; AMD is ~22% cheaper per unit work and clears `2x8:6` comfortably.
§21's Intel result stands for Intel and was correctly not generalised.

### Before anyone deploys `2x8`

* **94.7% host CPU is almost no headroom**, and nothing above it is measured.
* **One run of one arm, no repeat** (#52). No accuracy number came from it.
* **2-speaker traffic ONLY.** §18 measured `2x8` at *two* 4-speaker sessions as
  FLAT (48.5% CPU); six 4-speaker sessions on this layout is unmeasured and
  would very likely fail.
* **Admission does NOT fence an 8-core worker.** `resolve_max_sessions(8, None)`
  returns the legacy default **4** ("may over-admit") and
  `resolve_max_speakers(8, None)` returns a permissive **4** ("unmeasured").
  Both warn, neither protects. Deploying `2x8` for the playground without
  measured entries would over-admit on both axes.
* The constants are keyed by **width alone** and cannot express "3 sessions if
  2-speaker, 1 if 4-speaker", which is what the evidence actually supports. That
  is a modelling gap, not a value to tweak.

## Live go-live deployment and first real concurrent-client measurement — 2026-09-04

Two deployments into `speechrelay-dev`, `centralindia` succeeded:
`sr-golive-20260904-imagefix` and `sr-golive-20260904-autorepair`. The first
ARM result was `Succeeded` in **68 seconds**. A green deployment is not evidence
of a working fleet; health was confirmed separately on the running host.

The deployed shape is `instanceCount=1`, `ingressInstanceCount=1`,
`workersPerVm=2`, `workerCores=8`, `vmSku=Standard_F16als_v6`, and
`ingressVmSku=Standard_B2ts_v2`.

| check | result |
|---|---|
| `/ready` body through the tunnel | `{"ready":true,"reason":null,"ApplicationHealthState":"Healthy"}` |
| `/health` | `{"status":"ok"}`, unchanged |
| Azure instance health, both scale sets | `HealthState/healthy` |
| unauthenticated / authenticated `/v1/metadata` | **401** / **200**, `auth_configured: true` |
| deliberate wrong credential | **401** |
| running image on the host | `sha256:978e3eb4cf66…`, both worker containers |
| `service_version` / `protocol_version` | `1.1.0` / `1.0` |
| `max_asr_batch_rows` / `max_sessions` | **2** (invariant intact) / **3** per worker |

Both workers took traffic. During a two-session soak, `dicon_active_sessions`
sampled on `127.0.0.1:8000` and `:8001` three times, 12 s apart, was **1 and
1 every time**. `dicon-serve-1` had served zero sessions in its life before
today.

The deployed nginx has `least_conn` over `server 10.42.1.10:8000` and
`server 10.42.1.10:8001`, `listen 127.0.0.1:8080`, `proxy_buffering off`,
`proxy_read_timeout 3600s`, `proxy_send_timeout 3600s`, and
`proxy_set_header CF-Connecting-IP $http_cf_connecting_ip`. `nginx -T` found
no `X-Forwarded-*` and no `X-Real-IP` anywhere in the effective configuration;
the distro's `/etc/nginx/proxy_params` defines them but is never `include`d.

Both workers carry `DICON_THROTTLE_CLIENT_HEADER=cf-connecting-ip`,
`DICON_THROTTLE_TRUSTED_PEERS=10.42.2.0/24`,
`DICON_AUTH_HEADER_FILE=/etc/dicon/credential`, `DICON_HOST=0.0.0.0`, and
`DICON_THREADS=8`. `automaticRepairsPolicy` is now
`{"enabled": true, "gracePeriod": "PT15M"}` on both scale sets. The worker
policy changed from false only after `/ready` returned `ApplicationHealthState`
on a booted instance; the 2026-09-01 worker-false/ingress-true asymmetry is
resolved to true/true.

### First full-path concurrency run

`scripts/soak_concurrent.py` used **321.055 s** of audio made by concatenating
**33 distinct** Libri2Mix `mix_clean` 2-speaker mixtures, with no looping.
Sessions were `mt_asr`, `expected_num_speakers=2`, through
`wss://api.speechrelay.online`: Cloudflare tunnel → cloudflared → nginx →
worker. Content latency is `recv_wall - (stream_start + audio_end_s)`, sampled
once per `transcript.partial`.

| 1 concurrent session, 300 s | value |
|---|---:|
| p50 / p90 / p99 / max | **1.737 s** / 2.085 s / 2.215 s / 2.434 s |
| samples; gaps / error events | 290; 0 / 0 |
| slope | **-3.826e-06 s per second of audio** |
| sender drift | 0.94 ms over 321 s |

| 2 concurrent sessions, 300 s each | session 0 | session 1 |
|---|---:|---:|
| p50 / p90 / p99 / max | **1.683 s** / 2.027 s / 2.215 s / 2.765 s | **1.973 s** / 2.327 s / 2.432 s / 2.544 s |
| samples; gaps / errors | 290; 0 / 0 | 290; 0 / 0 |
| sender drift | 0.78 ms | 1.12 ms |

The combined slope was **-1.349e-04 s per second of audio**. The per-30 s
buckets across the 300 s were 1.712, 1.769, 1.831, 1.838, 1.821, 1.836, 1.856,
1.736, 1.839, 1.744 s. The lag is flat, not merely small: this is the first
demonstration with more than one client.

Read this narrowly: one client host, one Cloudflare edge, `instanceCount=1`,
one `F16als_v6` running 2 workers x 8 threads. It supports the claim that **2
concurrent MT sessions hold realtime for 300 s on this host**. It does not
support the 6-concurrent-session figure (2 workers x `max_sessions` 3), which
remains unmeasured. No RTF or accuracy claim comes from these runs. Every
session closed **1006** despite completing successfully; this is issue #79
(closed 2026-09-05 — intentional completion now closes 1000, proven live; see
§26 and the `OPEN_ITEMS.md` 2026-09-04 amendments. Preserved as the pre-fix
record).

## 24. The concurrent-session ceiling through the production path — FOUR, not six — 2026-09-05

The production path carries **four concurrent 2-speaker sessions, FLAT**. Five
is marginal and six is below realtime. This is a latency result, not a failure
result: nothing collapsed and nothing was rejected.

The client was the login node. `scripts/soak_concurrent.py --min-seconds 300`
connected to `wss://api.speechrelay.online`: Cloudflare edge → cloudflared →
nginx `least_conn` → two workers x 8 threads on one `Standard_F16als_v6` in
`centralindia`, `instanceCount=1`.

Audio was **321.055 s**, the first **33** Libri2Mix `mix_clean` test mixtures
in sorted filename order, concatenated with no looping. The built WAV was
SHA-256 `017f6cf5ee2fe7fc299fe71dcb7862940ddfcf3cea326859ac204a6c501d9b85`.
This reproduces the construction and exact duration of the clip used on
2026-09-04, so the comparison is like-for-like; **the 2026-09-04 file itself
was not retained, so byte-identity is inferred from the construction and
duration, not verified.**

| sessions | per-session p50 (s) | combined slope (s per audio s) | verdict |
|---:|---|---:|---|
| 1 (2026-09-04) | 1.737 | −3.826e-06 | FLAT |
| 2 (2026-09-04) | 1.683 / 1.973 | −1.349e-04 | FLAT |
| **4 (today)** | 1.908 / 1.939 / 1.924 / 1.912 | **−2.598e-04** | **FLAT** |
| **5 (today)** | 1.875 / 2.642 / 1.936 / 2.623 / 2.613 | **+1.401e-03** | **marginal** |
| **6 (today)** | 2.703 / 4.346 / 2.714 / 4.319 / 4.329 / 2.734 | **+1.103e-02** | **below realtime** |

Every session in all three runs closed **1000**, `completed=True`, with **0
gaps and 0 errors**, 286-291 latency samples each, and sender drift at most
0.0038 s. Nothing collapsed and nothing was rejected — this is a latency
result, not a failure result.

### Four sessions

At N=4, p90 was 2.32-2.35 s, p99 was 2.52-2.53 s, and max was 3.38 s. The
per-30 s bucket p50 stayed within 1.65-2.00 s for the whole 300 s. All four
sessions agree to 0.03 s on p50: a uniform 2+2 split across the workers.

### Five sessions

At N=5, the `least_conn` 3+2 split is directly visible. The two sessions on the
2-session worker had p50 1.875 / 1.936 s; the three on the 3-session worker had
p50 2.642 / 2.623 / 2.613 s, about **38% higher latency** for the same audio.
p90 was 2.31 versus 3.44 s. The curve wanders rather than accumulates: bucket
p50 rose to 3.17 s at 75 s, fell to 2.11 s at 135 s, and ended at 2.96 s.

### Six sessions

At N=6, the split was 3+3. Sessions separated into two tiers, p50 about 2.71
and about 4.33 s. Bucket p50 climbed from 1.87 s to about 4.6 s and then
plateaued; **p90 was still rising at the end of the run**, reaching 7.22 s in
the final bucket, max 7.52 s.

### Method note

**The harness printed `PASS` and `FLAT` for all three runs, including N=6.**
Its default `--max-slope` is 0.02 and it labels that threshold "a harness
heuristic, not a measured system invariant". N=6's +0.011 slope passes that
heuristic but fails this project's rule that **lag must be FLAT, not merely
small**: it is positive, about 42x the magnitude of N=4's, and latency nearly
tripled while the p90 tail was still growing when the audio ran out.

**A green verdict from a threshold is not a flat curve. Read the bucket series,
not the PASS line.**

### Scope limits

* This does **not** refute §23, which measured `2x8:6` FLAT at 900 s. §23 used
  a different, **easier** clip — overlap 0.243 — on a bare benchmark host with
  no tunnel and no nginx. Today's audio is 33 concatenated Libri2Mix `max`
  mixtures, near-continuously overlapped, and the path includes the full
  production ingress. **Today measures a harder condition, and the one the
  playground will actually serve.** §23 itself warned that its 94.7% host CPU
  left "almost no headroom, and nothing above it is measured."
* One client host, one Cloudflare edge, `instanceCount=1`, 300 s, **one run per
  arm, no repeat** (#52).
* **No accuracy, RTF, or cost-per-session claim** comes from these runs.
* The fleet was up 04:11:34Z-04:33:34Z, **22 minutes, about $0.24**, and both
  scale sets were confirmed back at capacity 0 at 04:33:34Z.

## 25. Six refuses users; four holds for 600 s — the repeat — 2026-09-05

The production path again held **four concurrent 2-speaker sessions, FLAT**,
this time for **600 s** — double §24's duration. Six were requested, with
`expected_num_speakers=2`, on the same fleet and path: Cloudflare edge →
cloudflared → nginx `least_conn` → two workers x 8 threads, one `F16als_v6` in
`centralindia`, `instanceCount=1`. The 321.055 s clip looped twice.

Only four sessions were served; two were refused. Worker-side metrics sampled
with `az vmss run-command invoke` were:

| worker | `sessions_created_total` | `active_sessions` | `session_rejections_total` |
|---|---:|---:|---:|
| `127.0.0.1:8000` | 3 | 3 | **2** |
| `127.0.0.1:8001` | 1 | 1 | 0 |

nginx `least_conn` split the six simultaneous connects **5+1**. Worker 8000
hit its `max_sessions` cap of 3 and refused 2 while worker 8001 had 2 free
slots. The refused sessions never established: `close=None samples=0
completed=False`. This is **#82**, distinct from #58.

| session | worker | p50 | p90 | p99 | max | sender drift |
|---|---|---:|---:|---:|---:|---:|
| 0 | 8000 | 2.278 | 2.725 | 3.383 | 4.264 | 0.0666 |
| 1 | 8000 | 2.267 | 2.711 | 3.382 | 4.265 | 0.0660 |
| 3 | 8000 | 2.267 | 2.711 | 3.381 | 4.265 | 0.0655 |
| 4 | 8001 | **1.718** | 2.086 | 2.180 | 2.209 | 0.0016 |

All four closed **1000**, `completed=True`, with 0 gaps, 0 errors, and 554-560
samples each. The combined slope was **-2.084e-04**, **FLAT across the full
600 s**. Bucket p50 stayed near 2.0-2.3 s throughout, with brief excursions to
3.20 s at the 105 s bucket and 2.60 s at 420 s, both recovering.

This independently confirms §24's four-session arm (slope **-2.598e-04**):
**four concurrent sessions hold realtime for 600 s**. The binding constraint
is the **HOST total**, not the per-worker count. This repeat distributed four
as **3+1**, and the worker carrying three was still FLAT because the host total
was four. §24's N=5 showed the same worker carrying three at p50 2.62 s while
its two-session neighbour ran at 1.88 s. Three per worker is fine; what fails
is a host total above four.

### Instrument notes and scope

* The harness verdict was `FAIL`, and this time it was right: “non-1000 close
  code; missing session.completed”, because of the two refusals. In contrast,
  §24 printed `PASS` on an arm below realtime. **The verdict tracks close
  codes, not the latency curve. Read both.**
* No host-CPU figure is claimed. `top -bn1` reported 3.4% idle then 81.5% idle
  at two samples; its first iteration is a since-boot average and is unsound
  here.
* `az vmss run-command invoke` calls serialise. An overlapping invocation
  returns `Conflict: Run command extension execution is in progress`; one of
  three scheduled samples was lost this way.
* Scope is one client host, one edge, `instanceCount=1`, one run. The 5+1 split
  was observed once and 3+3 once; no distribution rate is claimed.
* Fleet up 05:28:46Z-05:43:38Z, about 15 minutes, roughly **$0.17**, returned
  to capacity 0.

## 26. The host budget refuses the fifth session, and four hold FLAT — 2026-09-05

Fleet: one `Standard_F16als_v6` (`instanceCount=1`), `centralindia`, two worker
containers x 8 threads, one `Standard_B2ts_v2` ingress. Production path:
Cloudflare edge -> cloudflared -> nginx `least_conn` -> workers. Image
`speechrelayacr.azurecr.io/dicon-serve@sha256:9a7467745f5b55a1865fa8709ca91a48b9eda70126f8a140f57196836c1961b9`
(ACR Task run `cu9`, 4m24s, built from commit `50245ec`; gates: amd64,
constraint pins 196/196, in-image fast tier **640 passed, 24 skipped**).
Deployment `sr-58-hostbudget`, ARM `Succeeded` in 28.6 s at capacity 0, then
scaled 0 -> 1.

Audio was 321.055125 s of concatenated Libri2Mix 2-speaker `mix_clean`, the
first 33 files sorted, sha256
`017f6cf5ee2fe7fc299fe71dcb7862940ddfcf3cea326859ac204a6c501d9b85`. It was not
looped. `scripts/soak_concurrent.py --sessions 6 --connect-stagger-seconds 2
--min-seconds 300 --bucket-seconds 15` drove the arm. The stagger is new and
deliberate: a simultaneous burst makes nginx `least_conn` split nondeterministically
(#82), and this arm needed a balanced split so the HOST budget, not a per-worker
cap, would be the binding constraint.

Config in force, both read live from the deployed workers: `max_sessions` =
**3** per worker (`/v1/metadata`), `dicon_host_slot_budget` = **4.0** on both
workers. The budget was DERIVED on the worker from `DICON_WORKERS_PER_VM=2`,
`DICON_THREADS=8`, `DICON_MAX_SPEAKERS_PER_SESSION=2` against
`MEASURED_HOST_MAX_SESSIONS[(2, 8, 2)] = 4`. cloud-init sets NO literal budget.

Six were requested; exactly four were served:

| session | close | samples | completed | gaps | errors | p50 (s) | p90 (s) | p99 (s) | max (s) |
|---|---|---:|---|---|---:|---:|---:|---:|---:|
| 0 | 1000 | 291 | yes | 0 | 0 | 1.9224 | 2.3266 | 2.5119 | 2.5852 |
| 1 | 1000 | 288 | yes | 0 | 0 | 1.9228 | 2.3226 | 2.8862 | 4.0279 |
| 2 | 1000 | 288 | yes | 0 | 0 | 1.9220 | 2.3222 | 2.8859 | 4.0290 |
| 3 | 1000 | 291 | yes | 0 | 0 | 1.9194 | 2.3198 | 2.5122 | 2.5849 |
| 4 | **1013** | 0 | no | - | 0 | refused, `code: overload`, `retryable: true` |
| 5 | **1013** | 0 | no | - | 0 | refused, `code: overload`, `retryable: true` |

Combined slope over 18 steady buckets (warm-up before 30 s excluded):
**-6.0526e-04 s per audio second — FLAT.** Aggregate over 1158 samples: p50
1.9220 s, p90 2.3238 s, p99 2.5457 s, max 4.0290 s. First steady bucket p50
2.0836 s, last 1.6879 s.

Worker-side counters sampled with `az vmss run-command invoke` during the run
and again after it:

| worker | `sessions_created_total` | `active_sessions` (mid-run) | `host_slots_held` (mid-run) | `host_slot_rejections_total` | `session_rejections_total` | `host_slots_held` (after) |
|---|---:|---:|---:|---:|---:|---:|
| `127.0.0.1:8000` | 2 | 2 | 2 | **1** | 1 | **0** |
| `127.0.0.1:8001` | 2 | 2 | 2 | **1** | 1 | **0** |

nginx split the staggered connects **2+2**. **Each worker's own cap is 3 and
each held only 2, so the per-worker cap CANNOT have fired.** Both refusals are
counted in `host_slot_rejections_total`, which only the shared host budget
increments. The host budget refused, and it refused across process boundaries.
`/run/dicon/slots` on the host held exactly four files `0 1 2 3`, mode 0640,
owner uid 1000, and both workers returned `host_slots_held 0.0` after the
clients left, so reconciliation released every slot.

### What this does not prove

* One run, one client host, one Cloudflare edge, `instanceCount=1`, **no repeat**
  (#52 still stands).
* **No accuracy claim.** Nothing was scored; only latency and admission.
* No RTF or cost-per-session claim.
* The `2+2` split was what nginx produced with a 2 s stagger; the arm did not
  characterise the split distribution.
* The harness printed **FAIL**. That is CORRECT and expected: two sessions
  closed 1013, and its rule "any close other than 1000 fails" is right. Read the
  bucket series and the worker counters, not the verdict line.
* `app.py:355` sends a GENERIC refusal message ("session creation failed") for
  every admission limit, so the CLIENT cannot tell which limit refused it. Only
  the worker's counters can. Do not claim otherwise.
* Fleet up **08:40:36Z to 09:00:51Z, 20 min 15 s, about $0.23**; both scale sets
  confirmed back at capacity 0 at 09:00:51Z, `centralindia` 0/20 vCPU, endpoint
  back to 530.

## 27. The first end-to-end playground session a user has run — 2026-09-18

**Not a measurement.** No capacity, accuracy, RTF or latency figure comes from
this; it is the record of a fleet run and what it proved qualitatively.

The owner ran a live playground session through the production path — Cloudflare
edge → cloudflared → nginx → one worker — and reported it works. It is the first
time a signed-in user has reached a transcript, and it was only possible after
two defects found the same day: unapplied database migrations that made token
issuance return 500 for every user (#198), and `WORKER_HEALTH_URL` being unset
so the playground could never report the fleet's state (#200).

- **Fleet up 08:30:43Z, down 08:37:47Z — 7 minutes 4 seconds, about $0.08** at
  the recorded ~$0.68/hr for both scale sets. `dicon-workers`
  (`Standard_F16als_v6`) and `dicon-ingress` (`Standard_B2ts_v2`), both
  `centralindia`, each scaled 0 → 1 and confirmed back at **capacity 0** at
  08:37:47Z.
- **Readiness: `/ready` answered 200 at 08:34:19Z, 3 minutes 36 seconds after
  the scale command.** That is VM boot plus model load together, measured from
  the outside through the tunnel, and it is not comparable to §24's
  service-readiness figures, which timed the process alone on a warm host.
- Raising `dicon-ingress` above zero is what makes `api.speechrelay.online`
  publicly reachable. It was raised on the owner's explicit instruction and
  returned to zero in the same session, as the standing rule requires.

The session's ending — what happens after the microphone stops — was not
reviewed while the fleet was up, and reading the code afterwards found that the
`finishing` state has no timeout. That is #201.

## 28. A bounded live pass with the owner's long session — 2026-09-23

**Not a measurement.** No capacity, accuracy, RTF or latency figure comes from
this.

- Approved in session (DECISIONS 2026-09-23, "A bounded live pass with the
  ingress tier up"): both tiers for at most two hours.
- **Up 10:14:59Z, down 12:15:32Z — 2 h 0 min 33 s, about $1.37** at ~$0.68/hr.
  `dicon-workers` and `dicon-ingress` each went 0 → 1. They were returned to
  capacity 0 by a timer set at the two-hour cap, not by a manual step, because
  the session was still investigating when the cap arrived.
- `/ready` answered 200 through `api.speechrelay.online` at 10:18:26Z, 3 min
  27 s after the scale command.
- The deployed www, docs, play and control were checked signed out at 375, 768
  and 1440 px, with no console errors and no failed requests.
- The owner ran one signed-in two-speaker session of about 100–120 s. The UI
  worked, but lag grew as the session went on, and the last few words were
  missing after Finish. That is **#233**.
- **The session's worker logs were lost.** Only `session.created` (10:24:24Z)
  had been read before scale-in destroyed the instance. Container logs do not
  outlive a scale-set instance. Read them before scaling down, until #233 ships
  them somewhere durable.

## 29. A scripted website pass for #233 — 2026-09-23

**Not a capacity measurement.** One client, one session at a time, on the
deployed image, which does not have the #233 end-of-stream fix.

- Approved in session (DECISIONS 2026-09-23, "A second bounded live pass for
  #233"): both tiers for at most three hours.
- **Up 15:42:23Z, down 16:12:26Z — 30 min 3 s, about $0.34.** `/ready`
  answered through `api.speechrelay.online` at 15:45:02Z. Both scale sets were
  returned to 0 by hand and confirmed at 0 instances; the safety timer was
  then stopped.
- Headless Chromium on the login node played real recordings as the
  microphone into play.speechrelay.online, signed in from a session file the
  owner saved on their own machine. The file was deleted after the pass.
- **Five sessions of about 120 s** (AMI TS3003b from 1045 s three times, MLC
  American from 1165 s twice). The sixth was refused: the account had used
  that day's playground sessions. Mid-speech endings could therefore not be
  run live.
- Every session ended "Session complete" with no "audio dropped" message and
  no console error. The page sent audio in step with the microphone (send wall
  time over audio 0.9974–0.9978). Partial lag, from the page having sent the
  audio to the partial arriving, had per-10 s medians of 1.26–2.07 s and grew
  by at most 0.13 s. No partial was missed. Finish to completion took
  0.61–1.05 s. Against the offline decode of the same audio, no word of the
  last 10 s was lost except one short "yeah" in both American runs, which the
  padded offline decode also lacks.
- Worker logs were saved before scale-in with `scripts/capture_worker_logs.sh`:
  five `session.created`, matching the five sessions. The deployed image
  predates the `session.completed` log line.
- Evidence: the workspace's `docs/planning/2026-09-23/session-tail/`.

## 30. The #233 fix rolled to the fleet and checked live — 2026-09-24

**Not a capacity measurement.** One client, one session at a time.

- Approved (DECISIONS 2026-09-23, "Roll the #233 fix to the fleet"; the
  in-session answers are in the 2026-09-24 entry).
- **Image:** CI run 35894312411 (ACR `cuf`) pushed
  `dicon-serve@sha256:63ab7c43db52901330d28f7c577c8aaabf7408dc206e9b5182f92c4ded5f5002`
  from `bc9846e`. The first attempt (run 35893157483) failed its in-image test
  step on a test that read `docs/`, which the image does not carry; fixed in
  `bc9846e`.
- **Roll:** deployment `sr234-image-cuf` at capacity 0, the 2026-09-07
  deployment's parameters with only the image changed, on the template as
  then deployed (`ef80747^`). `what-if` beforehand: no creation or deletion,
  ingress resources untouched.
- **Up 01:33:11Z, down 02:18:18Z — 45 min 7 s, about $0.51.** Both scale sets
  confirmed at 0 instances; the 59-minute safety timer was then stopped.
- Three website sessions ending in continuous speech, headless from a session
  file the owner saved (deleted after the pass). Every worker logged
  `session.completed` — the line only this image has — with `end_of_stream`
  and finalization 1.26, 1.38 and 1.38 s, no slow consumer.
- **Tails:** each live transcript's last 10 s matches the fixed engine's
  decode of exactly the audio that session sent (Slurm 14073): 0 of 18, 26 and
  25 words missing. One session ended inside a word ("nowadays"); two ended
  within 40 ms of the next word's start.
- Worker logs were saved with `scripts/capture_worker_logs.sh` before
  scale-in. Evidence: the workspace's `docs/planning/2026-09-24/rollout/`.

## 31. #239 rolled to the fleet, and the #93 acceptance pass — 2026-09-24

**Not a capacity measurement.** One client; the busy check held four idle
sessions.

- Approved (DECISIONS 2026-09-24, "Roll #239's worker fix…" and "The
  overnight session builds #93 launch readiness…").
- **Image:** CI run 36027665978 (ACR `cuh`) pushed
  `dicon-serve@sha256:9517c8220fcc778dde92ebe102194bf446f913f6a6723f2a04a0adfa9018a0a4`
  from `b10a2cf`: amd64, 196/196 pins, in-image tier 746 passed / 26 skipped /
  30 deselected.
- **Roll:** deployment `sr239-image-cuh` at capacity 0 with the parameters of
  `sr107-versions` and only the image changed; the template was unchanged
  since that deployment. `what-if`: 12 Modify entries of the known platform
  noise, no Create or Delete. Both worker containers then ran `9517c822…`
  (`docker inspect`, read-only run-command).
- **Up 16:45:18Z, down 17:01:23Z — 16 min 5 s, about $0.18.** Both scale
  sets confirmed at 0 instances; public `/ready` 530 afterwards.
- A session asking to store for 12345 s got `error` `validation`
  (retryable false) and close 4400. Recorded sessions still complete
  (`end_of_stream`, about 25 s each) and appear in history.
- Host cap: four sessions admitted, the fifth refused `overload` / 1013, and
  a new session was accepted 0.7 s after the four were released.
- Evidence: the workspace's `docs/planning/2026-09-25/launch-93/`.

## 32. Capacity repeats on three machines and a one-hour soak (#52, #53) — 2026-09-24

**Evidence only; no capacity figure or SLA is published from it.** Plan and
approval: workspace `docs/planning/2026-09-24/capacity-52-53/PLAN.md`
(DECISIONS 2026-09-24). Full write-up and raw reports: workspace
`docs/planning/2026-09-25/capacity-52-53/`.

- Throwaway group `sr-capacity-5253`, `centralindia`, 17:43–20:29Z, deleted
  the same day (about $1.7 of worker time). Three `F16als_v6` created one
  after another (EPYC 9V74, 16 cores, SMT off) running image `cuh`
  (`9517c822…`), the `2026-08-19-amd64` model (hash-checked) and
  production's container layout; a `B2ts_v2` driver ran production's ingress
  nginx and `scripts/soak_concurrent.py`. Static credential instead of the
  table key store; no tunnel.
- **Four two-speaker sessions, 900 s, clip `cfaaec21…`, on each machine:**
  lag p99 2.31–2.45 s, drift −0.05 to −0.01 s, no gaps, host about 65 %
  busy. The fifth session was refused `overload` (1013) before any audio,
  and a new session was admitted about 0.5 s after the four ended.
- **Four sessions, 3600 s, clip `bfcc333d…`:** lag p99 2.36–2.42 s, drift
  −0.05 to −0.04 s, container memory within 2 % over the hour. **But the
  second speaker's words are about 90 % missing from minute 25 to minute 50,
  then return under a new label**, identically in all four sessions (#245).
  No long-session claim may be made until #245 is resolved. The public
  playground's 300 s grants cannot reach it.
- One clip, one run per machine, one SKU and image: nothing about
  four-speaker sessions, accuracy or other hardware.

## 33. #245 and #246 rolled to the fleet, with a one-hour production soak — 2026-09-25

**Not a capacity measurement.** One soak session beside short checks.

- Approved (DECISIONS 2026-09-25, "Roll out the #245 and #246 worker fixes…").
- **Image:** CI run 36089274812 (ACR `cuj`) pushed
  `dicon-serve@sha256:3cb29e556c1ab3dd6079442ea5be09c1dbfc64a5881b8e0d235a114f41ba737a`
  from `172af1a`: amd64, 196/196 pins, in-image tier 751 passed / 26 skipped /
  34 deselected.
- **Roll:** deployment `sr246-image-3cb` at capacity 0 with the parameters of
  `sr239-image-cuh` and only the image changed (the template's only change
  since was the default-image pin). `what-if`: 12 Modify entries of the known
  platform noise, no Create or Delete. Both worker containers then ran
  `3cb29e55…`.
- **Up 03:22:36Z (ready 03:25:24Z), down 04:31:07Z — 68 min 31 s, about
  $0.78.** Both scale sets at 0 instances; the closed-state probe passed.
- **#246:** one limited-user token (300 s grant) on two sockets 2 s apart:
  the second got `overload`, close 1013, before any audio and with no
  session; the first was warned at 300 s and cancelled at 375 s.
- **#245:** the 3600 s two-speaker soak clip (`bfcc333d…`) through
  `api.speechrelay.online` as the exempt test user, 3501 s streamed, lag flat
  (slope 1e-6 s/s). Second reference speaker's words per 5 minutes from minute
  25 on: 400, 428, 476, 521, 396, 473 (18–60 with `cuh` on 2026-09-24); it
  continues as `speaker_2` from minute 25. First speaker unchanged.
- Evidence: the workspace's `docs/planning/2026-09-25/rollout-245-246/`.

## 34. HEAT4 + N3 rolled to the fleet as one 16-core worker per VM — 2026-09-27

**Not a capacity measurement.** One session at a time, one clip each.

- Approved (DECISIONS 2026-09-27, "HEAT4 with N3 is the served default…" and
  "HEAT4 ships as a pre-quantized int8 artifact…"; #251).
- **Model bundle:** `dicon-serve/2026-09-27-heat4-amd64`: `se_dicon_int8/`
  copied byte for byte from `2026-08-19-amd64`, `heat4_int8/` (built on Slurm
  15861 by `scripts/build_prequant_artifact.py --heat4`; on the 24 held-out
  windows it gave the same words, speakers and timings as load-time int8,
  15895–15897), N3 as `sortformer.nemo` (`867c53f5…`), regenerated
  `SHA256SUMS`; every hash checked on the worker.
- **Image:** CI run 36294457782 (ACR `cuk`) pushed
  `dicon-serve@sha256:1f9987f8f0e25c80c2f29e21e6960a029c63c5565018903fd835f4e63442e70e`
  from `5a78f51`: amd64, 196/196 pins, in-image tier 789 passed / 26 skipped /
  35 deselected.
- **Roll:** deployment `sr251-heat4-cuk` at capacity 0: the parameters of
  `sr246-image-3cb` plus the new bundle and image, `asrEngine=heat4`, one
  16-core worker, an 8-speaker cap, and the Cloudflare tunnel parameters of
  `sr-58-hostbudget` so the ingress upstream was re-rendered for port 8000
  only. `what-if`: rule-8001, probe-8001 and the 8001 NSG rule deleted, the
  rest known platform noise. The worker ran one container `dicon-serve-0`
  (24 GiB, cores 0–15, `heat4`, `/models/heat4_int8`); ASR load 4.3 s, RSS
  2.28 GB after load.
- **Up 04:39:57Z (ready 04:43:42Z), down 04:54:27Z — 14.5 min, about $0.17.**
  Both scale sets at 0 instances; the closed-state probe passed.
- **Backend:** the synthetic eight-speaker 120 s clip through
  `api.speechrelay.online` as the exempt test user, `expected_num_speakers` 8:
  completed, no errors, client-observed lag p50 0.86 s, p99 1.19 s, max 1.83 s,
  flat; seven of the eight source voices returned (as in the demo).
- **Playground:** the same clip with 5 s of leading silence through
  `play.speechrelay.online` in headless Chromium as the exempt user, started
  from the keyboard: 125.3 s, `end_of_stream`, close 1000, no errors, five
  speakers plus an `unknown` final, shown as "Unknown speaker".
- Evidence: the workspace's `docs/planning/2026-09-27/rollout-251/`.


## 35. The optimised CPU pipeline on the fleet, and what two sessions do — 2026-09-28

**Change (#258, core `6c63d5d`, image `cum` `sha256:bf54b3ee…`, CI run
36385960579).** N3's CPU attention as dense masked matrix products instead of
eager FlexAttention, the HEAT4 ASR's cached positional projections and greedy
decoding on raw logits (the same words on the 24 Slurm held-out windows), and HEAT4's
N3 FIFO 192 with update period 200 (owner, 2026-09-28). Deployed as
`sr258-stack-cum` with `sr251-heat4-cuk`'s parameters and only the image
changed, at capacity 0; `what-if` showed only its usual noise.

**Window 06:42:48Z–07:56:28Z (73.7 min, about $0.84), closed, both tiers 0,
probe closed: pass.** Worker instance 28, Standard_F16als_v6, **AMD EPYC
9V74**, image `cum` confirmed.

Engine alone, in a one-off container of the serving image on cores 0–15
(workspace `docs/planning/2026-09-28/fleet-258/vmconc.py`): N copies of a
600 s eight-speaker clip (the synthetic 120 s clip five times), lockstep, with
simulated real-time arrivals (a virtual clock; the harness does not pace) and
work queued behind them. "Compute per audio s" is engine seconds per second
of stream, all sessions together.

| sessions | compute per audio s | queue lag p50 / p99 / max | slope s/s | verdict |
|---|---|---|---|---|
| 1 | 0.53 | 0.21 / 0.58 / 3.1 s | 0.0001 | real time |
| 2 | 0.92 | 0.46 / 2.73 / 3.7 s | 0.0002 | real time, about 8% headroom |
| 3 | 1.42 | 123 / 246 / 248 s | 0.42 | collapses |

Through the service and `api.speechrelay.online` (exempt test token,
`soak_concurrent.py`, eight speakers requested, 600 s each):

- **One session:** lag p50 0.77 s, p99 2.49 s, max 3.76 s, slope 0, completed,
  no errors, close 1000.
- **Two sessions** (test only: the worker restarted on this instance with the
  one-session guard lifted in a mounted copy of `server.py` and
  `DICON_MAX_SESSIONS=2`; image and template unchanged; the instance was
  deleted at scale-in): both completed with no errors, but lag **rose
  steadily** from 1.6–2.1 s in the first minute to about 53 s in the last
  (slope 0.093 s/s). **Two sessions do not hold through the service** on this
  CPU, although the engine alone stayed flat (and failed the stricter gates
  of workspace REPORT.md: 0.92 > 0.85, p99 2.7 > 1 s). Why is a hypothesis
  tested in #259: serialized pushes build a backlog outside the scheduler's
  queue, unaligned sessions split batches, and every batch waited 8 ms.

The served layout stays one session per VM. `/ready` answered 504 for a few
minutes while the test worker was being started; the #41 monitor may have
mailed "api down" and "recovered". No capacity figure is published.

## 36. Review fixes, decoder CPU exit and early collection on the fleet — 2026-09-28

**Change (#259, core `28da53e`, image `cun` `sha256:25cec937…`, CI run
36399853586).** From the Codex review (workspace
`docs/planning/2026-09-28/n3-efficiency/review-3/REVIEW-3.md`): N3's dense
attention returns zeros for an empty row and is taken only for fp32 RoPE
inference; the positional cache is bypassed under autocast and cleared on
`train()`; the RNNT label loop leaves once no row is active on the CPU; the
scheduler stops collecting once every streaming session has supplied audio.
On Slurm: the same words, speakers and word times as `6c63d5d` in 24/24
held-out windows; through the in-process scheduler (two sessions, Xeon 6132,
ABBA) decoder time about −23% and engine time −1 to −4%. Deployed as
`sr259-cun` (parameters of `sr258-stack-cum`, only the image changed).

**Window 09:11:31Z–09:53:16Z (41.7 min, about $0.47), closed, probe closed:
pass.** Instance 29, AMD EPYC 9V74. Through `api.speechrelay.online`, 600 s
eight-speaker sessions (the 120 s clip five times), exempt test token:

| run | lag p50 / p99 / max | slope s/s | outcome |
|---|---|---|---|
| 1 session, served configuration | 0.75 / 2.65 / 3.33 s | 0.0002 | flat, completed |
| 2 sessions, test worker, 16 threads | 17–18 / 33–36 / 38 s | 0.060 | rising (was 0.093 with `cum`, §35), both completed |
| 2 sessions, test worker, 14 threads | 27–30 / 72–74 / 74 s | 0.16 | rising; both closed 1011 near 470 s of audio, no worker error logged |

The two-session runs lifted the one-session guard on that instance only
(a patched copy of `server.py` mounted into site-packages, `DICON_MAX_SESSIONS=2`);
image and template unchanged; the instance was deleted at scale-in. **Two
sessions still do not hold through the service**; fewer model threads made
it worse. The served layout stays one session per VM. No capacity figure is
published.

## 37. Two 8-core HEAT4 workers per VM: two sessions hold — 2026-09-28

**Change (#259, core `1cdc2ba`, image `cup` `sha256:b9c9c9b6…`, CI run
36416153221: amd64, 196/196 pins, in-image tier 810 passed).** The worker
accepts HEAT4 as one session per worker with one worker per VM, or two
workers of at most 8 threads; the host slot budget follows the worker count;
two HEAT4 workers get a 12g memory cap each. Why: one session on 8 cores keeps
pace with 16 on Slurm (24 held-out windows, 16242–16245: pipeline RTF 0.4012
vs 0.4017, tcpWER 30.41 vs 31.19%, within the thread-count noise; workspace
`docs/planning/2026-09-28/engine-259/`), while two sessions sharing one
16-core worker fell behind (§36). N3 fp32, unchanged. Deployed as
`sr259-2x8-cup`: `sr259-cun`'s parameters with `workersPerVm=2`,
`workerCores=8` and the new image; `what-if` differed from an unchanged
redeploy only in the second port's NSG and load-balancer rules.

**Window 11:44:23Z–12:08:24Z (24.0 min, about $0.27), closed, probe closed:
pass.** AMD EPYC 9V74, `dicon-serve-0` and `dicon-serve-1` both healthy on
`cup`. Two concurrent 600 s eight-speaker sessions (the 120 s clip five
times) through `api.speechrelay.online`, exempt test token; nginx placed one
on each worker:

| session | lag p50 / p99 / max | slope after 30 s | first / final minute median | engine s per audio s | queue delay |
|---|---|---|---|---|---|
| 0 | 0.75 / 1.11 / 4.87 s | −0.0001 s/s | 0.65 / 0.76 s | 0.576 | all 1,878 ≤ 0.1 s |
| 1 | 0.77 / 0.89 / 1.92 s | +0.0001 s/s | 0.67 / 0.75 s | 0.566 | all 1,878 ≤ 0.1 s |

Every REVIEW-3 gate passes for both sessions: slope ≤0.001 s/s, final-minute
median within 0.25 s of the first minute, queue p99 ≤1 s, and 42–43%
processing headroom (engine time from `scheduler_batch_seconds_sum`). Peak RSS
3.06 and 3.13 GB. Both completed, no errors. By the owner's conditional
approval (DECISIONS 2026-09-28), **two sessions per VM is the served layout**;
the template defaults to it. Also in the window: one live eight-speaker
playground session showed #252's side-by-side lanes (#260). Known residual:
two users starting at the same instant can both reach one worker, and one is
refused before audio while the other worker is free (#82). Evidence: workspace
`docs/planning/2026-09-28/fleet-2x8/`. No capacity figure is published.

## 38. A full worker's upgrade is retried on the other worker; a 3600 s pair on 2×8 — 2026-09-28

**Change (#82, core `2872cfc`, image `cuq` `sha256:a9d231dd…`, CI run
36433954230; 196/196 pins, in-image tier 811 passed / 26 skipped / 35
deselected).** nginx keeps its `least_conn` counters in a shared `zone`, and
on `/v1/stream` marks its tries with `X-SpeechRelay-Upstream-Retry`. A worker
that is full or not ready refuses a marked upgrade with 503 before 101, and
nginx tries the other worker. The last try is unmarked, so with every worker
full the client still gets `overload` and close 1013. `max_fails=0` keeps a
full worker from being marked down. Deployed as `sr82-cuq`: `sr259-2x8-cup`'s
parameters with the new image; `what-if` matched an unchanged redeploy exactly
(the image and the ingress config live in customData, which `what-if` does not
show).

**Window 14:25:11Z–16:37:53Z (2 h 12.7 min, about $1.50; it also carried an
owner demo), closed, probe closed: pass.** The ingress's `nginx -T` showed
the new config with `worker_processes auto` on 2 vCPUs.

- **#82:** 10 rounds of two simultaneous connects through
  `api.speechrelay.online`, exempt test token: 20/20 admitted, 10 on each
  worker, no rejection. With both workers busy, a further pair got `overload`
  and 1013; each worker counted 2 upgrade refusals and 1 create refusal, and
  `/ready` stayed 200. Locally, with real nginx and two one-session echo
  workers, the old config admitted 32/40 burst connects and the new one 40/40.
- **#261, two concurrent 3600 s HEAT4 sessions** asking for eight speakers (`mix_2spk_3600s`,
  one per worker, 15:34–16:34Z). A first attempt at 14:33Z was stopped after
  32 minutes to free the fleet for the demo and is not scored.

| session | lag p50 / p99 / max | slope after 30 s | first / final minute median | lag stalls over 10 s |
|---|---|---|---|---|
| 0 | 1.60 / 23.96 / 29.11 s | −0.0004 s/s | 0.88 / 1.61 s | four (minutes 5, 15, 20, 40; peaks 16.7–29.1 s) |
| 1 | 0.97 / 1.74 / 3.58 s | +0.0001 s/s | 0.67 / 1.00 s | none |

Both completed with `end_of_stream`, no errors, no coalesced partials, no
slow consumer. Neither drifts: each settles by minute 5–10 (session 0 near
1.6 s, session 1 near 1.0 s) and stays there. Word counts per 5 minutes are
identical in the two sessions, and both pass #245's second-speaker rule in
every bucket. Container `memory.peak` 1.90 and 2.00 GB (cgroup peak, not
comparable with §37's RSS). **The first/final-minute gate fails for both**
(+0.73 s and +0.33 s over a first minute that is still warming up), and
session 0's stalls are unexplained. The client ran on the shared login node;
the workers' cumulative engine time also includes the stopped attempt and the
demo, so engine headroom for this pair was not measured. #261 stays open for
a rerun with per-worker time series. Evidence: workspace
`docs/planning/2026-09-28/burst-82/` and `soak-261/`. No capacity figure is
published.

## 39. #261 rerun passes every gate; #87 checks live; ship units bump worker 0 — 2026-09-28

**Image `cuq` (`sha256:a9d231dd…`) on both workers, unchanged since §38. Window
16:56:55Z–18:10:15Z (1 h 13 min, about $0.83), closed ingress first, capacity
0/0, probe closed: pass.** Evidence: workspace `docs/planning/2026-09-29/`
(`soak-261/`, `entitlements-87/`, `window/`).

- **#261:** two concurrent 3600 s HEAT4 sessions (eight speakers requested,
  `mix_2spk_3600s`, 17:03–18:03Z) with the client on a Slurm compute node.
  Session 0 was on `dicon-serve-0`, session 1 on `dicon-serve-1`. Lag p50
  0.69 / 0.69 s, p99 2.01 / 0.85 s, max 3.33 / 1.84 s. Slope +0.00002 s/s for
  both, first/final-minute medians 0.66 / 0.72 s for both, no stall over 5 s,
  #245's word rule in every bucket. A 5 s sampler on the VM showed each
  worker using about 4.1 of its 8 cores, with no steal or interrupt time.
  Worker 0's own partial latency bumped to 1.5–2.4 s at every one of the 13
  ship-unit runs; worker 1 did not move; apart from those runs the workers
  were identical (p99 703 / 713 ms). Cause: the ship units start the full
  image and `cli.py` imports the model stack (#265). Memory was not sampled.
- **#87:** TS create, a speaker count above the eight allowed, and `store_content` without the scope
  refused on `/v1/stream`, `POST /v1/sessions` and `POST /v1/transcriptions`.
  Another account's attach to a live session is byte-identical to an unknown
  id (one `session_ownership_rejections` on the worker holding it). Resume is
  disabled on the fleet. The admin routes answer 403 to a playground token.

## 40. Ship units without the model stack (image `cur`); worker logs whole — 2026-09-28

**Image `cur` (`sha256:66c0212e…`, core `c1d8520`, CI run 36470195500)
deployed as `sr265-cur` at capacity 0 with `sr82-cuq`'s parameters and only
the image changed; `what-if` matched an unchanged redeploy exactly (64
entries each). Window 19:48:14Z–20:29:34Z (41 min, about $0.47), closed
ingress first, capacity 0/0, probe closed: pass.** Evidence: workspace
`docs/planning/2026-09-29/window-265/` and `ship-265/`.

- **#265:** one ship dry-run on a compute node (Slurm 16534): 1.81 → 0.08 CPU
  seconds and about 400 → 23 MB RSS; torch is no longer imported. On the
  fleet, two concurrent 1200 s HEAT4 sessions (one per worker, client on a
  compute node, both `end_of_stream`, flat) ran across four ship runs. Each
  worker's own partial latency within 20 s of a ship run peaked at
  585–650 ms (worker 0) and 582–650 ms (worker 1), against medians of
  619 / 618 ms away from them; CPU outside both workers at ship times was
  0.00–0.02 cores. On `cuq` (§39) worker 0 reached 1.5–2.4 s with 0.4–0.7
  cores outside. The content ship unit still uploads: a recorded playground
  session reached history after the 19:58 run.
- **#266:** `capture_worker_logs.sh` saved both containers whole: 3 of 3 and
  5 of 5 filtered lines (140 and 142 in the container logs), the same counts
  an independent `docker logs | wc -l` on the VM gave, and a run forced into
  200-byte pieces produced byte-identical files.

## 41. Stored sessions keep their turns (image `cus`) — 2026-09-29

**Image `cus` (`sha256:33d1eb60…`, core `69c0ed4`) deployed as `sr268-cus`
at capacity 0 with `sr265-cur`'s parameters and only the image changed;
`what-if` matched an unchanged redeploy (22 entries each, identical after
payloads). Actions was refusing jobs for billing, so the image was built by
the same `scripts/acr_build.sh --push` ACR Task from the clean `69c0ed4`
checkout (run `cus`, 4 min 47 s), after the fast tier, governance, hygiene and
deploy-asset checks passed locally. Window 02:23:20Z–02:36:58Z (13 min 38 s,
about $0.16), closed ingress first, capacity 0/0, probe closed: pass.**
Evidence: workspace `docs/planning/2026-09-29/window-268/` and
`turns-270/live/`.

- **#268:** one 75 s playground session in a real browser (exempt test
  user, two-speaker mix with overlap) stored 2 `transcript.final` and 32
  `transcript.turn` lines. Control's text download of the stored session,
  with its start times removed, is byte-identical to the playground's own
  download of the same session (1435 characters, five "Speaking at the same
  time" stretches). The session reached history about 4.7 min after it
  ended (ship timer).

## 42. Stored turns carry their spoken span (image `cuv`) — 2026-09-30

**Image `cuv` (`sha256:5eab01cd…`, core `dbfe581`) deployed as `sr271-cuv`
at capacity 0 with `sr268-cus`'s parameters and only the image changed;
`what-if` matched an unchanged redeploy (22 entries each, identical after
payloads), as it did for the two intermediate images `cut` (`52f2f4f`,
`sr271-cut`) and `cuu` (`f3853b5`, `sr271-cuu`). Actions was refusing jobs
for billing, so each image was built by `scripts/acr_build.sh --push` from a
clean, pushed `main` after the fast tier, governance, hygiene and deploy-asset
checks passed locally (DECISIONS 2026-09-29). Three windows: 05:36:32Z–
06:00:50Z, 06:08:58Z–06:25:28Z and 06:42:49Z–06:56:09Z (54 min 8 s, about
$0.61), each closed ingress first, capacity 0/0, probe closed: pass.**
Evidence: workspace `docs/planning/2026-09-30/` (`turns-271/`,
`play-272/live/`, `cancel-273/`, `drain-273/`, `window-271/`).

- **#271:** a 128 s session of two LibriSpeech speakers taking turns with
  2 s pauses, cut from the #245 mix at forced-alignment word boundaries so
  each turn's first-word onset is known (`turns-271/make_clip.py`,
  `onsets.py`; the recording lines up with the clip at offset 0.000 s). On
  `cut`, 12 of 14 turns started 2 to 19 s early: HEAT4 held each speaker's
  last word or two until they spoke again and published them with the next
  turn (#274). On `cuv`, which leaves out words lagging their turn's median
  by more than 3 s, every turn with a matched reference starts 0.14 to
  0.51 s after its first word's aligned onset (median about 0.3 s: RNNT
  emission timing), and 1.18 s for a turn whose first three words the ASR
  did not recognise.
- **#272:** on production control `9651bf7`, the stored session's page:
  pressing a turn's time played from 12.667 s against a first-word onset of
  12.54 s; after a 75 s pause the next press re-signed the audio link and
  played from 111.86 s against 112.02 s. No overflow at 375/768/1440, Enter
  on a focused time plays, no console errors.
- **#273:** a recorded session whose client closed the socket after 45 s
  (no finals) stored 16 `transcript.turn` lines and no `transcript.final`,
  and its page shows them. A session drained by scaling the workers in
  (06:23:17Z notice, `cancelled` at 06:24:03Z) never reached history: the
  spool ships only on the 5-minute timer and the scale-in deleted the VM
  (#275). That drain makes the #41 monitor mail "api down" and then "api
  recovered"; the mails were not checked from here.


## 43. Recordings ship at shutdown; last words no longer wait (image `cux`) — 2026-09-30

**Image `cux` (`sha256:f7cb9c40…`, core `c3244ca`) deployed as `sr275-cux`
at capacity 0 with `sr271-cuv`'s parameters and only the image changed, on
the template that adds `dicon-spool-flush.service` (core `7ffebf7`, #275).
`what-if` matched an unchanged redeploy of the previous template (22 entries
each, identical after payloads; `customData`, which carries the image and the
new unit, is masked by what-if). Actions was refusing jobs for billing, so the
image was built by `scripts/acr_build.sh --push` from a clean, pushed `main`
after the fast tier, governance, hygiene and deploy-asset checks passed
locally (amd64, 196/196 pins, in-image tier 821 passed, 26 skipped, 35
deselected). `cuw` (`7ffebf7`, #275 only) was built first and never deployed.
Window 08:41:11Z–09:06:10Z (24 min 59 s, about $0.28), closed ingress first,
capacity 0/0, probe closed: pass.** Evidence: workspace
`docs/planning/2026-09-30/` (`flush-275/`, `held-274/live/`, `window-275/`).

- **#274:** the #271 turns clip (128 s, two speakers taking turns with 2 s
  pauses) streamed over the worker WebSocket as the exempt test user. Each
  run's last word was published 1.77 to 2.44 s after the run ended (14 of 15
  runs matched; the last run's final word was recognised differently), none
  over 3 s. On `cuv` the same clip held "no" 21 s and "continually" 36 s.
  Offline replay (Slurm 17626) gave the same 2.44 s maximum on this clip.
- **#275:** session A (the same recording, ended normally at 08:50:11Z) was
  kept in the spool by stopping `dicon-content-ship.timer` 30 s before it
  would have fired; session B (a playground browser session) was streaming
  when the workers were scaled in at 08:52:14Z with ingress up. A probe unit
  on the worker answered the ingress VM once a second through the shutdown:
  it began 08:52:19Z with 2 sessions in the spool; the idle worker stopped at
  08:52:21Z; the page got `drain.notice` at 08:52:20Z and `cancelled` at
  08:53:07Z; worker 0 stopped and the flush ran at 08:53:06–07Z, when all six
  blobs of A and B were written (the flush's usage upload at 08:53:07Z); the
  spool was then empty. Both sessions are in history with their audio (A
  129.0 s, 12 turns and 2 finals; B 90.6 s, 5 turns). The probe unit held the
  shutdown on purpose; the VM kept answering until 09:02:19Z, 600 s after the
  shutdown began, and the scale-in call returned at 09:04:34Z. The drain made
  the #41 monitor mail "api down" and then "api recovered"; the mails were not
  checked from here.

## 44. A 3600 s soak on `cux`, and the crash and hash-mismatch drills — 2026-09-30

**Image `cux` (core `c3244ca`, the template default), one `F16als_v6` with two
8-core workers, no deployment. Window 09:52:12Z–11:13:17Z (81 min 5 s, about
$0.92), closed ingress first, capacity 0/0, probe closed: pass.** Evidence:
workspace `docs/planning/2026-09-30/soak-276/` and `drill-277/`.

- **#276, one 3600 s two-speaker session** through `api.speechrelay.online`
  (`mix_2spk_3600s`, HEAT4 with eight speakers requested, client on a compute node,
  09:56:41Z–10:56:46Z, on `dicon-serve-0`): lag p50 0.72 s, p99 0.88 s, max
  1.58 s, slope +0.00002 s/s, first/final minute median 0.69/0.75 s, no
  partial over 5 s; #245's word rule in every 5-minute bucket. Scored per word
  against the LibriSpeech forced alignments, words were published p50 2.12 s
  and p99 2.77 s after they ended, 5 genuine words over 3 s (at most 3.69 s).
  The idle word close (#274) split **4 words** of about 10,900 into fragments
  (`ing`, `ly`); an offline replay of the whole clip reproduces them, and
  without the idle close gives none but 425 words over 3 s late against 5
  (Slurm 17671/17672). Follow-up #279. One run, one clip: evidence, not a
  published long-session figure.
- **#277, worker crash:** `docker kill dicon-serve-1` with no session open,
  three times. systemd restarted the unit after 5 s, the start re-copied the
  whole 2.2 GB bundle in about 2 s and passed the hash check 14 s after the
  kill, and the worker was ready 39.6, 44.8 and 39.6 s after it. Worker 0 kept
  answering `/ready` 200 throughout, and afterwards two concurrent 120 s
  sessions, one per worker, completed with identical output.
- **#277, local hash mismatch:** one byte of `se_dicon_int8/manifest.json`
  changed on the VM made the host `sha256sum -c` report `FAILED` for that file
  and exit 1; the worker's restart re-copied the bundle over it before the
  check, so the file healed and the worker started normally.
- **Ingress during a worker restart (#278):** from about 15 s after a kill
  until shortly after the worker returned, the public `/ready` missed a
  3-second check about once every 5 s, and one request took 36.25 s. The
  private load balancer's probe marks the dead port down, its connections then
  go unanswered, and nginx has no `proxy_connect_timeout` (default 60 s).

## 45. The ingress fails over in seconds; late word pieces dropped (image `cuy`) — 2026-09-30

**Image `cuy` (`sha256:86aaf37c…`, core `6d31920`) deployed as `sr278-cuy`
at capacity 0 with `sr275-cux`'s parameters and only the image changed, on
the template whose ingress nginx sets `proxy_connect_timeout 2s` in every
location (#278). `what-if` matched an unchanged redeploy of the previous
template (22 entries each, identical after payloads; `customData`, which
carries the image and the nginx config, is masked). Built by
`scripts/acr_build.sh --push` from a clean, pushed `main` after the fast
tier, governance, hygiene and deploy-asset checks passed locally (Actions
billing-blocked): amd64, 196/196 pins, in-image tier 822 passed, 26 skipped,
35 deselected. Window 16:16:51Z–16:37:15Z (20 min 24 s, about $0.23), closed
ingress first, capacity 0/0, probe closed: pass.** Both containers ran `cuy`;
the ingress's rendered config carried the directive in `location /`,
`= /v1/stream` and `@stream_last_try`, and `nginx -t` passed. Evidence:
workspace `docs/planning/2026-09-30/ingress-278/`.

- **#278:** `docker kill dicon-serve-1` twice with ingress up and no session
  open; worker 1 was ready again after 39.6 s both times and worker 0 stayed
  200. During the second kill `probe.py` sent a public `/ready` every second
  and a public `/v1/stream` `session.create` every 5 s. From the kill until
  10 s after worker 1 was back, 49 `/ready` answered 200 in at most 2.49 s
  and 10 `/v1/stream` starts were all `session.accepted` in at most 3.57 s
  (connection open 2.32–2.96 s on the three slow ones). The slow answers,
  from 11.7 s to 55.7 s after the kill, are the 2 s timeout plus a normal
  answer (the other 94 `/ready` and 19 stream starts, sent before the kill or
  over 56 s after it: at most 1.09 s and
  1.75 s). The ingress's `error.log` recorded `upstream timed out … while
  connecting to upstream`. In the first kill the same stream probe (17
  starts) peaked at 1.77 s; its `/ready` probe was refused 403 at Cloudflare's
  edge for Python's default user agent and is not counted, and a separate
  `curl` with a 3 s limit missed twice (23 s and 32 s after the kill). On
  `cux` (§44) one request waited 36.25 s.
- **#82 unchanged:** three concurrent 120 s sessions from a compute node
  (Slurm 17850): two completed (close 1000, 186 partials, identical words,
  lag flat) and the third was refused `overload` with 1013.
- **#279:** the #271 turns clip over the worker WebSocket as the exempt test
  user: each run's last word published within 2.44 s of the run's end (14 of
  15 runs matched, the last recognised differently, as on `cux`), none over
  3 s, no lone word piece; the 251 published words, speakers and times are
  identical to `cux`'s run of the same clip. The fragment itself is rare
  (four in an hour) and was verified on the offline 3600 s replay (workspace
  `docs/planning/2026-09-30/idle-279/`, Slurm 17838): none, against four.

## 46. Lower latency: N3 `6:2`, ASR `[70, 6]`, and a narrower publication hold (#337) — 2026-10-07

**One `F16als_v6`, two 8-core workers, ingress up for each window. Four
windows: 03:42:02–04:27:17Z (`cuy`), 04:29:31–04:43:43Z (`[70,1]`/`3:1`),
04:44:58–06:39:47Z (`cuy`, open for owner use), 08:16:53–08:29:17Z (the new
image); 3 h 6 min 40 s in all, about $2.12. Each closed ingress first, capacity
0/0, probe closed: pass.** Evidence: workspace
`docs/planning/2026-10-07/latency-337/`. Client: `soak_concurrent.py` on a
compute node, `mix_2spk_120s`, eight speakers requested, exempt token, one
session; word delay scored by `word_lag.py` against the forced alignments.

| image | partial lag p50 / p99 / max | trend | word published after its end p50 / p95 / max |
|---|---|---|---|
| `cuy` (`8:2`, `[70,9]`, fixed 2 s hold), Slurm 20973 | 0.66 / 0.78 / 1.14 s | flat | 2.12 / 2.58 / 2.92 s |
| `717131c2…` (`3:1`, `[70,1]`, `sr337-lowlat`), Slurm 20978 | 15.6 / 36.2 / 37.0 s | rising 0.35 s/s | (audio-time scorer, not meaningful while behind) |
| `6cf66b9c…` (`6:2`, `[70,6]`, replay-floor hold, `sr337-hold`), Slurm 21056 | 0.73 / 1.06 / 1.83 s | flat (slope 0.005) | **0.93 / 1.43 / 1.88 s** |

`[70,1]` with `3:1` computed about 1.35 s per audio second on one 8-core
worker and was rolled back to `cuy` (`sr337-rollback-cuy`). The Slurm study
that chose the shipped profile (24 held-out windows, 8 and 16 cores, all arms
paired on one node) and the 24/24 identical-words check of the publication
hold are in the workspace folder and `DECISIONS.md` (2026-10-07). The Slurm
`3:1`/`[70,1]` arm needed 1.40 s/s on 8 Xeon cores against about 1.35 live,
so the cluster tracked the fleet here. 16 cores were barely faster than 8 on
any arm. One run, one clip, two speakers: evidence, not a published latency or
capacity figure; sessions with three or four speakers were not measured on the
new image.
