# Deployment

The deployment candidate, its measured component costs, service ownership, and
cloud layout. The default admission ceiling is the conservative operating point
from the genuine WebSocket benchmark; historical row-capacity measurements are
retained only as component bounds.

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
| **RAM, after production load/warm-up** | **2.63 GB** |
| RAM, 8 streams | 2.73 GB |
| RAM, 24 streams | 3.42 GB |
| RAM, 32 streams | 3.85 GB |
| peak during load | 7.05 GB from `.nemo`, **3.80 GB** from the artifact |
| model on disk | 1117 MB ASR (int8) + 471 MB diarizer |
| **threads** | **16 physical cores** |
| service readiness | **21.1 s warm-cache; 63.2 s in the final capacity runs** |
| pipeline RTF, 2 speakers | **0.31** |
| **algorithmic latency** | **2.40 s** (diarizer 1.28 + ASR 1.12) |

The production CPU artifact figures above are from jobs `617815`, `617832`, and
`617833` on 16 physical cores. Shared-filesystem state materially affects load
time, so readiness—not a fixed sleep—must gate traffic. The historical
widened-row probe grew about **50 MB per ASR row**: weights are
fixed, working memory is not. This is not a per-network-session slope because a
session may own one to four rows. (An earlier "RAM is flat" claim was measured
only to 32 rows at one point and was too strong.)

## 3. Capacity

Current pre-quantized artifact, 16 physical cores, sized on the worst observed
step plus the measured diarizer RTF:

| ASR batch rows | mask-only MT-ASR | enrolled TS-ASR | verdict |
|---:|---:|---:|---|
| 4 | 0.313 | 0.437 | safe |
| 8 | 0.355 | 0.496 | safe |
| **16** | 0.484 | **0.693** | safe for both |
| **24** | **0.619** | 0.845 | MT recommended; TS too tight |
| 32 | 0.748 | 0.993 | MT edge; no operating margin |

Values in this first table are historical worst-step pipeline RTF (ASR plus
diarizer), not session capacity or an accuracy-safe forward width. The component
timing ceilings are **24 mask-only rows or 16 enrolled rows per 16 physical
cores**. A later full-corpus accuracy gate found that dynamic-int8 forward
batches wider than two rows are not non-inferior at the predeclared +0.10 pp
margin. Production therefore admits up to 16 aggregate MT rows but schedules
them as forward batches of at most two; genuine network benchmarks govern the
smaller 4/1 MT/TS session limits.
Enrollment used a 12 s clip and added a one-time setup cost of 0.25 s
for one row, 2.16 s for 16, and 3.28 s for 24.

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
> The service scheduler batches both models across independent sessions, with
> separate 0.96 s and 1.12 s clocks. This does not retroactively turn the table
> into session capacity. The measured service limit is four sessions below.

### Actual WebSocket service capacity

Slurm job `617832` drove independent, real-time-paced WebSocket clients through
the real server and scheduler on `node01`, a Xeon Gold 6238R with 16 pinned physical
cores. Each client streamed 12 seconds from the same two-speaker recording;
expected counts cycled through 1--4. Sortformer was fp32 and ASR used
the CPU-runtime prequantized per-channel dynamic-int8 artifact. Each ASR
forward was capped at the accuracy-qualified two rows. Clients used the
production single-connection `/v1/stream` handshake.

| sessions | throughput (audio-s/s) | CPU capacity | partial lag p99 | final p99 |
|---:|---:|---:|---:|---:|
| 1 | 0.96 | 26.3% | 1.51 s | 0.47 s |
| 2 | 1.85 | 44.2% | 1.72 s | 0.97 s |
| **4** | **3.32** | **77.3%** | **2.32 s** | **2.42 s** |
| 8 | 4.56 | 88.7% | 10.05 s | 9.01 s |
| 12 | 4.43 | 92.9% | 20.71 s | 20.49 s |
| 16 | 5.10 | 93.1% | 27.52 s | 25.60 s |

Four sessions retain model-step and CPU margin; at eight, partial lag already
reaches ten seconds and grows further at 12 and 16. The safe default is
therefore **four concurrent MT sessions per 16 physical cores**. This
workload discovered two speaker rows per session; four simultaneous four-row
meetings were not measured and remain protected by the aggregate 16-row limit.
The same campaign covered burst input, mixed durations, and cancellation;
four cancellations cleaned up in at most 96 ms. Raw results are under
`network_mt_batch2_cpu/results.json` in the dated evaluation output tree. At a
requested 20 sessions the bounded command/admission path rejected one session;
the 19 accepted sessions accumulated 33.96-second p99 partial lag, confirming
overload.

TS-ASR has a separate safe limit. Job `617833` used independent enrollment and
10.435-second mixtures through the same single-connection network stack. One TS
session used 39.4% of 16-core capacity with 1.55-second partial-lag p99. Two
used 76.0%, and four fell behind with 5.75-second partial-lag p99 and 4.91-second
finalization p99. The default enrolled-row budget is therefore **one**, even though the
component-only encoder probe can fit a wider enrolled batch. Enrollment prefill
is part of the measured cost and is serialized by the model owner.

An earlier linear extrapolation from batch ≤ 8 predicted ~45 streams. That was
wrong: marginal cost per stream is 0.039 RTF at batch 4 but 0.217 at batch 16,
because the cheap-batching regime ends once the weights stop fitting in L3.
Measure, do not extrapolate.

## 4. Sizing a machine

> ✅ **SR-008 landed 2026-08-21. Size from the table immediately below**, which
> is measured on **120 s** sessions. The 16-thread row table and the Xeon
> profile table further down descend from **12-second arms** and are retained
> for history only — **do not size from them and do not quote them.**

### Measured long-session capacity (`AZURE_VALIDATION.md` §16)

`Standard_F16als_v6`, AMD EPYC 9V74, **16 physical cores, SMT off**, 31 GB RAM,
$0.6260/hr, sessions of 120 s, `max_asr_batch_rows=2`, full 12 s TS enrollment.

| workload | layout | **sessions/host** | lag p99 | rise over stream | host CPU | true Pss | $/session-hr |
|---|---|---:|---:|---:|---:|---:|---:|
| **MT** | **8 x 2 cores** | **8** | 2.34 s | 0.32 s (marginal) | 81.0% | 16.22 GB | **$0.078** |
| MT, clearly flat | 4 x 4 cores | 4 | 1.94 s | 0.15 s (flat) | 53.9% | — | $0.157 |
| **TS** | **8 x 2 cores** | **8** | 2.43 s | 0.14 s (flat) | 90.3% | 17.65 GB | **$0.078** |
| TS, single worker | 1 x 16 cores | 3 | 2.13 s | 0.01 s (flat) | 75.0% | — | $0.209 |

**The rule this replaces every earlier estimate with: one session per two
physical cores.** It holds identically at 4 cores (2 sessions, §15) and at 16
(8 sessions), so **capacity scales linearly with cores and a larger host buys no
unit-cost discount.** MT and TS cost the same at the winning layout — TS is not
3x MT.

**A 2-core worker sustains exactly 1 session and collapses at 2.** Load 8x2
above one session per worker and precisely the over-loaded workers drop every
connection they hold (WebSocket 1011); their co-tenants are unaffected. Set
`DICON_MAX_SESSIONS=1` per 2-core worker and let admission control reject —
**the service has no graceful degradation at the overload boundary.**

**Configure each worker `DICON_THREADS=4`, `DICON_MAX_SESSIONS=1`,
`DICON_MAX_SORTFORMER_SESSIONS=1`, `DICON_MAX_ASR_BATCH_ROWS=2`, pinned to a
disjoint group of FOUR cores. That is four backends per 16-core VM.**

**Four cores, not two — owner decision 2026-08-30.** The 2-core layout below
carried eight sessions and is where the $0.078 figure comes from, but it
**collapses on 4-speaker audio** (§17) and cannot be made safe by
configuration: `expected_num_speakers` defaults to `"auto"`, and how many
people actually talk is not known until the diarizer has run, so admission
cannot refuse the sessions that kill it. A caller who declares two speakers
and sends four kills a 2-core worker just the same. A worker must survive
whatever a caller sends, up to the four speakers this product advertises, and
**four cores is the narrowest width that does**.

The cost is density: four sessions per 16-core VM instead of eight, so
**$0.157 per session-hour, not $0.078**. That $0.078 was never available to a
service offering four speakers. Four-core workers are also *safer* on ordinary
2-speaker traffic — FLAT at 53.9% CPU (§16) where the 2-core layout is only
MARGINAL.

**TS is not an exception — measured 2026-08-30 (§17).** A target-speaker
session reserves one ASR row regardless of room size, and the reasoning that it
should therefore be immune to speaker count is **wrong**. On 4-speaker audio
`8x2` goes from FLAT (the best arm in §16, 0.14 s drift on 2-speaker audio) to
**DIVERGING at 8.34 s**. Four-core workers are the floor for TS as well as MT,
and under this fleet both modes carry four sessions per 16-core VM at the same
$0.157 per session-hour.

**Caveat on the MT price.** $0.078 rests on a *marginal* arm rising ~12.5 s per
hour of session — honest for 120 s calls, **not established for hour-long
ones**. The clearly-flat MT point is 4 sessions at $0.157. The TS figure sits on
a flat curve and is the sturdier of the two. Two-speaker audio throughout.

**4-speaker MT costs exactly 2x, measured on AMD** (`AZURE_VALIDATION.md`
§17, 2026-08-30, `sr-mt-01`, same `F16als_v6` / EPYC 9V74 host type as the
table above):

| workload | layout | sessions/host | lag p99 | drift | host CPU | $/session-hr |
|---|---|---:|---:|---:|---:|---:|
| **MT, 4-speaker, flat** | **2 x 8 cores** | **2** | 1.85 s | 0.09 s (flat) | 45.2% | **$0.313** |
| MT, 4-speaker, marginal | 4 x 4 cores | 4 | 2.26 s | 0.21 s (marginal) | 76.4% | $0.157 |

Two sessions per host flat, against four for 2-speaker; four marginal against
eight. **Price `max_speakers=4` at twice the 2-speaker rate.** The marginal
figure carries the same caveat as its 2-speaker twin: honest for 150 s calls,
not established for hour-long ones (#53). One host, one run per layout, no
repeats (#52).

> **The 8x2 configuration below does not survive 4-speaker traffic.** All eight
> workers collapsed (§17). **A 2-core worker sustains one 2-speaker session and
> cannot sustain one 4-speaker session.** A fleet configured exactly as this
> page recommends will drop 4-speaker sessions rather than degrade — the
> service has no graceful degradation at the overload boundary (#58). Until
> that is measured on AMD, either keep `max_speakers` below 4 on 2-core
> workers, or give 4-speaker traffic wider workers: the flat 4-speaker point
> found so far is `2x8`, and `4x4` is marginal.

---

**Historical (12-second arms — do not size from these):**

| physical cores | workers @16 threads | default sessions | MT / TS row budgets | RAM needed |
|---|---|---|---|---|
| 16 | 1 | 4 MT / 1 TS | 16 / 1 | ~6 GB |
| 32 | 2 | 8 MT / 2 TS | 32 / 2 | ~12 GB |
| 56 | 3 | 12 MT / 3 TS | 48 / 3 | ~18 GB |

The table above is the conservative 16-thread worker profile. A same-node,
co-located follow-up found substantially better workload-specific layouts on a
16-physical-core Xeon 6238R:

| traffic profile | pinned workers | measured host sessions | worst partial lag p99 | total RSS |
|---|---:|---:|---:|---:|
| MT | 2 x 8 cores | 8 MT | 2.61 s | 6.96 GB |
| TS only | 2 x 8 cores | 2 TS | 1.65 s | 6.77 GB |
| **TS density** | **4 x 4 cores** | **4 TS** | **1.83 s** | **13.64 GB** |

Each small worker kept the existing per-worker scheduler and accuracy-qualified
two-row forward ceiling; only its thread budget, CPU set and admission were
changed. For the four-core TS profile set `DICON_THREADS=4`,
`DICON_MAX_SESSIONS=1`, `DICON_MAX_SORTFORMER_SESSIONS=1`,
`DICON_MAX_ASR_ROWS=1`, and keep the enrolled limits at one. Expose each
single-process worker behind the load balancer and pin it to a disjoint set of
physical cores. For MT, use `DICON_THREADS=8`; four sessions per worker was the
measured density point, while three gives more tail margin.

These profiles are opt-in rather than new defaults: jobs `617876`, `617878`,
and `617879` used one short two-speaker MT clip and one Libri2Mix TS clip on one
node. Repeat on the deployment corpus and CPU generation before promotion.

Full 12-second TS enrollments use the validated wide Sortformer prefill by
default (`DICON_TARGET_PREFILL_SECONDS=12`,
`DICON_TARGET_PREFILL_GAP_SECONDS=1`,
`DICON_TARGET_PREFILL_CHUNK_FRAMES=192`). Do not lower the duration or force
the wide chunk onto short enrollments without a new target-identification gate.
Repeated byte-identical enrollment PCM can be cached with
`DICON_ENROLLMENT_CACHE_ENTRIES=N`; the default is zero. Budget approximately
10.2 MiB per entry and treat it as retained derived voice data under the
deployment's privacy and deletion policy.

**Cores bind; RAM never does.** Buy compute-optimized instances, not
memory-optimized. A 503 GB node is nowhere near memory-limited.

Re-confirmed at 16 cores with **eight** workers (`AZURE_VALIDATION.md` §16), where
it looked briefly false: summed RSS reads 25.9 GB (MT) / 27.2 GB (TS) on a 31 GB
host, but **true Pss is 16.22 / 17.65 GB** — summed RSS double-counts the shared
mmapped artifact and only ~63% of it is real. The host still had 13–15 GB free at
its CPU ceiling. Budget **~2.0–2.2 GB of true physical memory per 2-core
worker**. RAM never binds, but it does constrain SKU choice: a 16 GB 16-core SKU
could not run the TS `8x2` layout at all.

**Cloud caveat: these are *physical* cores.** A cloud "16 vCPU" instance with
SMT is 8 physical cores and is not covered by this capacity result. Re-benchmark
the exact Azure SKU; do not divide or multiply this limit mechanically.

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

**Pre-warm workers; do not autoscale on demand.** Readiness stays false while
the artifact and fp32 Sortformer load and synthetic forwards exercise ordinary
and enrolled ASR plus enrollment-prefilled diarization. Keep at least two ready
instances. `/health` is liveness;
`/ready` is the traffic gate.

**Admission-control at the limit.** Bound sessions, Sortformer sessions, ASR
rows, enrolled rows, command depth, queued audio and outbound events. Return a
retryable overload response rather than degrading every active stream.
The default also makes a TS session exclusive on its worker: one TS plus MT
traffic has not been measured, so `max_sessions_with_enrollment=1` prevents an
unsupported mixed-mode extrapolation.

**One thread budget per process, and the worker enforces it.** `threads`,
`OMP_NUM_THREADS` and `MKL_NUM_THREADS` must agree. As of SR-014 they cannot
disagree: set `DICON_THREADS` to the worker width in **whole physical cores**
and `dicon_serve.service.entrypoint` pins exactly that many whole cores out of
its allowance, then writes the same number into all three. Unset it and the
width is derived from the allowance and logged. It aborts rather than running
narrow — asking for more whole cores than the allowance holds, or for fewer
than 2, is fatal. `DICON_CPU_PIN=off` is the escape hatch.

**Still give each worker a CPU set.** `--cpuset-cpus` (or `taskset`, or the
orchestrator's cpuset) remains required: the entrypoint can narrow *within* its
allowance but cannot partition a host, so without a cpuset two co-located
workers would both select cores `0..W-1` and collide. Inside a container the
selection must come from `sched_getaffinity`, never `lscpu`, which reports host
topology and ignores the cgroup cpuset (measured, Slurm job 2725).

**NUMA is not controlled.** On a 2-socket box, pinning a worker to one socket
would likely help. Untested — measure before assuming. The core selector
deliberately introduces no NUMA policy: it orders cores by
`(package_id, core_id, cpu)` and takes the first W, which fills the first
package first only because it sorts first.

**Drain before replacement.** `POST /v1/admin/drain` removes readiness first,
stops new admission, waits up to `DICON_DRAIN_TIMEOUT_SECONDS`, then cancels
remaining sessions. It accepts unauthenticated loopback calls from the local
service manager only while no credential is configured; once one is,
every caller must present it, loopback included, because a same-host proxy makes
every peer address look like `127.0.0.1`. **A stop hook that does not carry the
credential silently stops draining** the moment one is configured; build the
header from the credential file and hand it to `curl` on stdin with `-H @-`, as
`deploy/azure/cloud-init.yaml`'s `/usr/local/sbin/drain-dicon` does — it reads
the first non-blank line of `/etc/dicon/credential` (any accepted value
authorizes, so this stays correct mid-rotation) and logs the failure rather than
`|| true`. A load balancer must stop routing new
WebSocket handshakes when readiness fails; existing connections remain pinned
to their worker. The service manager's total stop timeout must exceed the drain
timeout plus its final container-stop grace.

**Delivering the credential (SR-092).** The value lives in Azure Key Vault —
`kv-speechrelay-dev` (resource group `speechrelay-dev`, `centralindia`), RBAC
mode, secret `worker-auth-header` — and is created by hand, once. `deploy/azure/main.bicep` references the vault as `existing` and
never creates it: soft-delete reserves a deleted vault name for 90 days, so a
template that owns the vault cannot redeploy after any deletion. The template
passes only the secret's **URL** through `customData`; each instance fetches the
value at boot with its VMSS managed identity (Key Vault Secrets User, scoped to
the vault) and writes `/etc/dicon/credential`, mode `0640 root:dicon`, group GID
2000. The container gets `--group-add 2000`, a **read-only bind mount of
`/etc/dicon`** — the directory, never the file, because a single-file mount is
inode-bound and the atomic rename would leave the container reading a stale
inode — and `DICON_AUTH_HEADER_FILE=/etc/dicon/credential`. The value therefore
never appears in the unit file, in ARM `customData` or deployment history, in
`docker inspect`, in `/proc/<pid>/environ`, or in any log line. It is **one
credential per fleet, not per worker**; per-project issuance and revocation are
still SR-021.

**Usage shipping.** The worker journal is bind-mounted from
`/var/lib/dicon/usage` and a five-minute `dicon-usage-ship.timer` runs the same
image as a one-shot. Its identity receives Blob Data Contributor only on the
private `usage` container, never on the account that holds immutable models.
**IMDS from inside the container is PROVEN**, on RG `sr-usage-proof`
(`centralindia`, 2026-08-28, deployed and deleted the same day), running the
real `usage_ship.py`:

| arm | result |
|---|---|
| IMDS from the host | HTTP 200, storage token issued |
| container, `--network host`, write to `usage` | `UPLOAD_OK` |
| container, **default bridge**, write to `usage` | `UPLOAD_OK` |
| container, write to `models` | **`HTTPError 403`** |

Two things follow. The 403 is the important one: it is positive evidence that
container-scoping actually *restricts* — the same identity that writes `usage`
is refused on the container holding the immutable model and int8 artifacts, so
a compromised worker cannot overwrite them.

The default bridge also worked, so the ship unit runs **without**
`--network host` — host networking is privilege it was measured not to need.
`check_deploy_assets.py` asserts its absence, and that assertion was proved to
fail against a re-injected `--network host`. The worker unit is a separate case
and keeps host networking; it serves a port.

Read narrowly: this proves the credential path and the role scope. The timer
has **never been observed firing on a schedule**, the real `dicon-serve` image
was not used (a `python:3.11-slim` container ran the same module), and **no
capacity, RTF or accuracy number came from any of it**.

*Now proven on a real host.* Job `2876` (2026-08-22, generic) and job `2893`
(2026-08-22, against the rebuilt image `2892`) had already run this image as
uid 1000 on the Slurm cluster — `--runtime crun --uidmap 1000:0:1 --gidmap
2000:0:1 --user 1000:2000` under rootless single mapping — so "the image
cannot run as its own USER 1000" was no longer true, and job `2893` mounted a
real `DICON_AUTH_HEADER_FILE` and measured the credential read
(`auth_configured: true`), a real `401` with no credential, and a `200` with
only the file's second line (rotation). But because single mapping makes every
host file appear owned by the container's own uid, that read went through
OWNER bits, not group 2000 — the check this deployment exists to prove.

**RG `sr-deploy-proof` (`centralindia`, `Standard_F4als_v6`, deployed and
deleted the same day, 2026-08-22) closed it.** On a real Azure host running
rootful Docker, uid 1000 is a genuine host uid with no mapping involved:
`uid=1000(serve) gid=1000(serve) groups=1000(serve),2000` against
`/etc/dicon/credential` (`0640 root:dicon`), and the read succeeded — since the
process is not the file's owner, it could only have gone through supplementary
group 2000. `cloud-init.yaml` also ran end to end for the first time (43.91 s,
0 module failures). Full account: `docs/archive/JOURNAL.md`, 2026-08-22 entry.

**What that proof did NOT cover, and what closed the gap two days later.** The
deployment never once succeeded as a single `az deployment group create` — an
RBAC ordering deadlock (the three role assignments depended on
`vmss.identity.principalId` and so deployed *after* the VMSS, but the VMSS
health probe needs the credential, which needs the role assignment) meant the
roles had to be created by hand before the instance recovered unaided.
Ticketed **SR-093, #61** (`P0`).

**SR-093 is fixed.** Commit `cff138f` (committed on `perf/engine-efficiency`,
**not pushed**) adds a user-assigned managed identity that deploys before the
VMSS and seeds all three role assignments, plus an explicit `dependsOn` on the
VMSS forcing that ordering. Re-proven on a second real deployment, RG
`sr-deploy-proof2` (`centralindia`, `Standard_F4als_v6 x1`, `workerCores=4`,
deployed and deleted the same day, 2026-08-22 17:54 UTC, deployment name
`proof-uami-1`): **`az deployment group create` into a clean RG succeeded end
to end, exit 0, with no manual role assignment** —
`provisioningState: Succeeded` in `PT1M1.936451S`; roles deployed
17:54:26–30, the VMSS 17:54:46. Full account and the two-part lesson (Bicep's
implicit `dependsOn` on any `.id` reference; a user-assigned identity alone
only makes roles-first deployment *possible*, the explicit `dependsOn` is what
makes it *scheduled*): `docs/DECISIONS.md`, `docs/archive/JOURNAL.md` 2026-08-22/23.

**A hard caveat from that same proof: ARM's `Succeeded` came back in 62
seconds, before instance health was ever waited on.** The template's own
success signal does not by itself prove the service converged — `/ready` was
verified separately, by a follow-up `az vmss run-command`, about 15 minutes
later. Treat a green `az deployment group create` as proof the ARM graph
resolved, not as proof of a working fleet; check readiness separately.

**Access method, since workers have no inbound public IP.** The worker subnet
has an outbound-only NAT gateway and no SSH path from outside; instance
verification (cloud-init status, credential file mode/owner, in-container
uid/gid/groups and capabilities, image digest, `/ready`/auth checks) was done
via `az vmss run-command invoke`, not SSH. Use that path for any future
verification of a worker instance that has no public IP.

**Teardown ordering, load-bearing.** The three role assignments were deleted
**first** — they sit on scopes *outside* the deployment RG (the ACR, the
storage account, the vault), so `az group delete` alone orphans them — then
the RG. Verified after deletion: RG absent, no VMSS anywhere, and regional
vCPU usage then back to 4/20. The verification check for role assignments was
scoped to the deployment RG and therefore missed eight assignments to
now-deleted principals that were later found subscription-wide; #76 tracks
their removal. Teardown verification must enumerate assignments across the
subscription and resolve every principal, not list assignments by resource
group:

```bash
az role assignment list --all \
  --query "[?contains(scope,'speechrelay')].{p:principalId,role:roleDefinitionName,scope:scope}" -o json
# then, for each principalId: az ad sp show --id <id>   -- no output means orphaned
```

**Still not exercised by either proof deployment**: credential ROTATION at
runtime (the server reads the file once at startup, before any model load, so
a rename afterward was not observed in either pass), multi-instance behaviour
(`instanceCount` was 1 both times), and any capacity, RTF or accuracy figure
(nothing was benchmarked; no audio was sent; the only MT-transcript evidence
on record remains Slurm smoke job `2893`). If a worker exits at startup unable
to read the file, that is still the first thing to check.

**The template's defaults are now the go-live fleet:** `Standard_F16als_v6 x1`,
`workerCores=8`, `workersPerVm=2`, `maxSpeakersPerSession=2` — 16 vCPU, which
fits this subscription's 20-vCPU `centralindia` quota. `Standard_F4als_v6 x1`
with `workerCores=4` is the pair actually proven end to end on real Azure
(`sr-deploy-proof2`); the new defaults have never been deployed.

**Rotating the credential — one instance at a time, at low load.** The file
accepts every line, which is the whole point: a single static value behind an L4
load balancer guarantees client-visible 401s for the entire rotation window,
because the two halves of the fleet disagree about what is valid.

1. Add the new value as a **second line** of the `worker-auth-header` secret,
   keeping the old line first.
2. Roll one instance. Wait for `/ready`, then for the load balancer's three
   10-second probes to re-add it (`main.bicep`'s `probeThreshold: 3`). Then the
   next instance.
3. Move clients to the new value.
4. Remove the old line from the secret.
5. Roll the fleet again, the same way, one instance at a time.

**Rotate at low load, and never in parallel.** At the overload boundary a worker
drops *every* session it holds rather than shedding the marginal one (SR-090,
[#58](https://github.com/adnan-azmat/speechrelay/issues/58)), so draining one
instance can push the survivors past that boundary and cascade into dropped
established sessions. Two instances is the deployed width; taking one out halves
capacity for the duration.

**If instances reimage in a loop, you have about 15 minutes.** A permanently
misconfigured credential fetch — vault in access-policy mode instead of RBAC, a
missing role assignment, a renamed secret — fails every attempt of the
ten-minute retry loop, `start-dicon` exits, `Restart=always` restarts it
forever, `ApplicationHealthLinux` reports unhealthy after its 15-minute grace,
and `automaticRepairsPolicy` (`PT15M`) then **deletes and recreates the
instance, destroying the journal that held the only explanation**. The failure
therefore erases its own evidence on a loop. `start-dicon` emits one distinct,
greppable line for it — `dicon.provisioning_failed ... secret_url=...`, naming
the vault and secret and never the value. **SSH a freshly created instance
inside that grace period and read `journalctl -u dicon-serve`.**

**Verify each host before it takes traffic** by running the slow tier and the MT
capacity probe on it — `tests` with `DICON_RUN_SLOW=1` and the mixed-service
benchmark under `scripts/`. The capacity probe prints the worst-step RTF per
stream count and flags anything above the 0.75 margin.

`slurm/` is **not** part of this or any deployment path. Those `sbatch` wrappers
are scaffolding for the development environment only — the repository lives on a
GPU cluster login node, where heavy jobs must not run in-place. A production
host is an Azure VM with no Slurm on it. On the cluster the same two checks are
`sbatch slurm/real_tests.sbatch` and `sbatch slurm/benchmark_service_mt.sbatch`.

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

The service uses a dedicated model-owner thread. Async handlers submit bounded
immutable commands; they never touch mutable model state. The owner aligns one
ready chunk per Sortformer session and one ready speaker row per ASR session,
then splits caches immediately after each forward. Join/leave/cancel therefore
change batch membership without changing state ownership.

The real staggered join diagnostic matched independent Sortformer output to
`7.75e-7`. fp32 ASR was transcript-identical, while dynamic-int8 ASR showed
cohort-dependent token changes because activation scales are selected over the
batched tensor. That is an explicit paired-accuracy gate, not hidden as
"numerical noise".

## 8. Azure recommendation

> **Measured on Azure since this was written.** A live campaign on
> `Standard_F16as_v6` found that the AMD `Fasv6`/`Fasv7` families run with SMT
> disabled, so **16 vCPU is 16 physical cores**. It also found int8 worth
> 1.68x on that part, and no MT/TS interference. That measurement is why the
> template now defaults to `Standard_F16als_v6` at `instanceCount=1` — 16 vCPU,
> inside the 20-vCPU regional quota — rather than the `Standard_F32s_v2 x2`
> (64 vCPU) it used to ask for and could never deploy. Read
> [`AZURE_VALIDATION.md`](AZURE_VALIDATION.md) before choosing a SKU.

The Azure template expresses two 8-core workers per 16-physical-core VM:
`DICON_THREADS=8`, `DICON_MAX_SPEAKERS_PER_SESSION=2`, one worker on each port
`8000..8001`, and `max_sessions=3` per worker. The deployed worker also
enforces a per-HOST session budget: `DICON_HOST_SLOT_DIR=/var/lib/dicon/slots`
(host `/run/dicon/slots`, tmpfs, created per worker start) and
`DICON_WORKERS_PER_VM=2`; the budget is DERIVED as 4. cloud-init sets no
literal budget by design. The host total is held at four by that budget, so
published capacity is unchanged at four.

For a small or medium fleet, use two containers per Azure VM Scale Set instance,
pin each worker to eight measured physical cores, and place Application Gateway
in front for TLS, WebSocket routing and gateway health probes. The go-live
default is one instance and is not redundant: it is a deliberate choice under a
~$500/month ceiling for a hand-started on-demand VM. Move to a zonal warm pair
when availability matters. Copy the immutable model artifact from versioned Blob
Storage to instance-local SSD during provisioning; do not make every model page
a remote-filesystem read.

The compiled Bicep template and cloud-init implementation are in
[`deploy/azure`](../deploy/azure/README.md). They create one instance at the
go-live default (`instanceCount` is what to raise for a zonal warm pair),
a static private load balancer VIP with `/ready` probing, managed-identity Blob
and private-ACR access, bounded RBAC-propagation retries, local artifact copying,
physical-core selection, and rolling health replacement. Because Application
Gateway sees the shared LB VIP, service-level drain plus the LB probe—not
gateway connection draining—is the per-worker replacement mechanism.

Choose AKS only when an existing Kubernetes platform, multi-service scheduling,
or larger regional scale repays its operational cost. Use one worker pod per
pinned CPU allocation, readiness gates, a PodDisruptionBudget, `preStop` drain,
and a termination grace period longer than the service drain timeout. Azure
Container Apps supports WebSockets and minimum replicas but offers weaker
physical-core/NUMA control; pilot it only after a long-connection soak.
Azure ML online endpoints optimize request/response inference rather than
stateful bidirectional sessions and are rejected for this workload.

Never translate the 16-core measurement mechanically to "16 vCPU": on most
x86 Azure SKUs a vCPU is an SMT hardware thread. Confirm topology inside the
chosen SKU, pin only physical siblings once, and re-run the benchmark. Resource
requests/limits will be filled from measured network-session results, not the
historical row table.

## 9. The published model artifact

> **These bytes are accuracy-gated on the CPU that serves them — for the
> single-speaker ASR path only (SR-070, DONE 2026-08-21).** What was proven:
> the published artifact `32e7ef59…`, scored on `sr-amd-01` (`F16als_v6`, EPYC
> 9V74 Genoa, `avx512_bf16 true`, 16 threads) over the full 2,620-cut
> LibriSpeechMix test-clean 1-mix corpus and paired against the Intel arm
> (`60b2ea76…`, Slurm job `2794`), **passes the +0.10 pp non-inferiority rule on
> every arm** — independent **+0.0207 pp, 95% CI [−0.0449, +0.0823]**; aligned
> (the production rows = 2 schedule) +0.0094 pp; stagger-4/-8 +0.0113 pp.
> Baseline cpWER 2.6828% (AMD) against 2.6621% (Intel). Verdict JSON
> `.../asr_batch_accuracy/pair-2794-vs-sr070-amd.json`; full record and caveats
> `ACCURACY.md` §8.
>
> **What that does NOT license.** The gate hard-codes an all-target STNO mask
> and rejects multi-speaker cuts (`scripts/diagnose_asr_batch.py:74-75`, `:168`),
> so it **bypasses the diarizer**: it certifies the int8 **ASR** path on AMD for
> **single-speaker** audio. It passed with **0.018 pp of margin**, not comfortably,
> on **120** discordant sessions; and it ran at 16 threads while production serves
> at 2, where cpWER is unmeasured. The full paired gates now say what that narrow
> result does not: **MT failed** `failed_noninferiority` on 2026-08-24, over
> LibriSpeechMix `test-clean-2mix`, 2,620 cuts / 523.2 min, at **+0.173 pp, 95% CI
> [−0.019, +0.378] pp** against the **+0.10 pp** rule; **TS failed**
> `failed_noninferiority` on 2026-09-05, over Libri2Mix-max test, 3,000 cuts
> (2,400 present / 600 absent), at **+0.274 pp, 95% CI [−0.080, +0.637] pp**
> against the **+0.10 pp** rule. Full records and caveats `ACCURACY.md` §§8, 9b,
> 9d.
>
> **The operational rule that replaces "do not sell output from an unvalidated
> CPU":** single-speaker ASR output from this artifact on AMD may be sold and
> its accuracy quoted, at the numbers above and with the diarizer-bypass caveat
> stated. **MT and TS output from this artifact on AMD hosts may not be advertised,
> quoted or sold as accuracy-validated.** SR-091 (#59) has been measured; any
> future change to this rule requires a new measurement that passes, not the
> closing of a ticket.
>
> **What the failed gates do and do NOT mean.** They are cpWER regressions of
> +0.173 pp (MT) and +0.274 pp (TS) against Intel baselines on the same bytes;
> they do **not** say the output is unusable, and make no capacity, RTF or latency
> claim. The fp32 streaming diarizer is bit-identical across silicon: on MT, DER
> is bit-identical on all 2,620 sessions — zero differ — while Intel re-run job
> 3167 matched torch build, lhotse, meeteval and a rebuilt int8 artifact, with 0
> of 2,620 sessions differing from the original Intel run. On TS every locking
> metric is bit-identical: correct locks 1902 (79.25%), false rejections 261
> (10.875%), wrong-speaker locks 237 (9.875%), target-absent false accepts 2
> (0.333%); only target cpWER moves, 25.1137% (Intel) against 25.3876% (AMD).
> The failure is confined to the quantized int8 ASR. Single-speaker passed with
> 0.018 pp of margin; MT is +0.173 pp; TS is +0.274 pp. **The harder the path,
> the worse int8-on-AMD looks.** The AMD TS arm cost approximately **$2.9** for
> ~4.6 h of `F16als_v6`, inside the ~$10 ceiling the owner approved, and its
> resource group was deleted the same day. Every target serving host is AMD EPYC,
> so this applies to production, not a hypothetical platform.
>
> "Canonical" below still means *this is the artifact the fleet pulls*, decided
> on rebuild-verifiability grounds. The Intel build (`60b2ea76…`) is the one that
> went through the real network service (`OPEN_ITEMS.md` §"Known limits", job
> `617815`).

The canonical int8 artifact is published **once**, to a versioned prefix that
is treated as write-once by convention. Built on AMD, published as-is.

"Immutable" is a policy here, not a storage guarantee: `az storage container
list` reports `Immutable: False, LegalHold: False`. There is no immutability
policy and no legal hold on the container, and the owner holds Contributor at
account scope, so an overwrite or delete is possible — it is simply forbidden.
Blob versioning plus 7-day soft delete give **recovery** from an accidental
write within a week, not prevention. If this artifact ever needs to be
tamper-evident to a third party, that requires an actual immutability policy.

| | |
|---|---|
| storage account | `speechrelayartifacts` (not a secret) |
| resource group | `speechrelay-artifacts`, `centralindia` |
| container | `models`, private (no anonymous access) |
| prefix | `dicon-serve/2026-08-19-amd64` |
| total | 8 blobs, 1,588,535,117 B (1.589 GB) |

```
         779  SHA256SUMS
       1,784  se_dicon_int8/manifest.json
      20,824  se_dicon_int8/model_config.yaml
1,116,878,104  se_dicon_int8/model_int8.pt
       9,961  se_dicon_int8/tokenizer/26b131bdef564f2cbe451e9219efcbab_tokenizer.vocab
       4,929  se_dicon_int8/tokenizer/5f463a58a6f9401796aae466cbf12f7d_vocab.txt
     251,056  se_dicon_int8/tokenizer/e8dc9587bf16427491071501d9080e4e_tokenizer.model
 471,367,680  sortformer.nemo
```

Published `model_int8.pt` SHA-256:
`32e7ef5975fa877c6be2e946816fd359ed41b9fe17a16c9a693a72141b2bb198`.
Published `sortformer.nemo` SHA-256: `8abd3283…` — the full value is the
`sortformer.nemo` line of the published `SHA256SUMS` at the prefix root, which
is authoritative. Recording the prefix here pins *which* Sortformer checkpoint
was published; `SHA256SUMS` alone proves transport integrity but names nothing.

**This prefix is never to be overwritten.** A new artifact gets a new dated
prefix.

**Why AMD, not the Intel job `617810` build.** Both are 1,116,878,104 B; the
Intel one hashes `60b2ea76…`. Per-host rebuilds are not byte-identical
(`AZURE_VALIDATION.md` §4), but two independent AMD builds agree byte-for-byte
(`AZURE_VALIDATION.md`:113-118). Every target host is AMD EPYC, so the AMD
artifact is the one that stays *rebuild-verifiable* on the fleet that runs it.

**That rebuild-verifiability is now partial, and it was the whole argument.**
`fe5884c` changed the builder after this artifact was published: `manifest.json`
now carries the checkpoint basename plus `source_nemo_sha256` rather than an
absolute path, and `model_config.yaml` no longer carries `dicon_data`. An AMD
rebuild today reproduces **5 of the 7** `SHA256SUMS` lines — `model_int8.pt`,
the three tokenizer assets, and `sortformer.nemo` — and cannot reproduce
`manifest.json` or `model_config.yaml`. The 1.1 GB state file, which is what
actually carries the model, remains fully rebuild-verifiable; the two metadata
files must be compared by content instead.

**The published bytes carry the build host's username and cluster paths.**
`manifest.json` records `"source_nemo": "/home/azureuser/models/se_dicon.nemo"`
and `model_config.yaml` retains the `dicon_data` block with
`/home3/adnan/data/TS_ASR/...` paths. `fe5884c` fixed future builds only, and
this prefix is never rewritten, so the leak is permanent. The container is
private, anonymous access is disabled and shared-key access is disabled, so the
practical risk is low — but it is a fact about the shipped artifact, and the
next published prefix will be the first clean one.
The architecture is in the prefix name because the artifact is FBGEMM-packed and
build-architecture-specific (invariant 7); arm64 is ruled out (invariant 8).

**Auth model.** No account keys — shared-key access is disabled on the account,
so every data-plane call is Entra-authenticated (`--auth-mode login`).
Anonymous/public blob access is disabled, HTTPS-only, TLS 1.2 minimum. Consumers
authenticate with a **system-assigned managed identity** holding **Storage Blob
Data Reader** scoped to the *container*, not the account. The former
hand-configured dev identity had that sole role assignment. No SAS token is
issued or stored anywhere.

Only the role *definition* id `2a2b9908-6ea1-4ae2-8e65-a410df84e7d1` matches
`main.bicep`. **The IaC grant is broader than the hand-configured VM:**
`main.bicep`:214-222 assigns that role at `scope: storage` — the whole storage
account — not at container scope. Anything provisioned from the Bicep template
therefore gets read access to every container in the account. Narrow the
template to container scope before it provisions anything that matters.

**Storage tier: Hot, LRS — deliberate.** At 1.589 GB, Hot costs ~$0.03/mo. Cool
and Cold are cheaper per GB but add per-GB retrieval charges plus a 30/90-day
early-delete penalty, which bites exactly when a bad artifact has to be replaced
early. The saving is cents; the penalty is a deployment hazard. LRS is
sufficient because the artifact is rebuildable from the checkpoint on any AMD
host.

**Deliberate deferral: no IP network rules, no default-Deny.** With shared-key
access disabled and anonymous access disabled, RBAC is the real access control.
A default-Deny rule set risks locking out management-plane access for marginal
gain. Revisit if the artifact ever holds anything not already gated by RBAC.

**Verified 2026-08-19.** On `sr-mt-01`, into a fresh empty directory, the whole
prefix was downloaded with the VM's managed identity (Blob Data Reader only — no
account key, no SAS), then `sha256sum -c SHA256SUMS` printed OK for all 7 files
and exited 0. `sortformer.nemo` was published dereferenced (471,367,680 B), not
as the 182-byte symlink it is on the build host.

This proves provisioning and integrity. It does **not** prove the service starts
from these bytes — that is SR-004, and the ground is now clear for it.

## 10. Terms for operators

- A **process** is one OS program and one model copy. A **worker** here is that
  process plus its scheduler/model-owner thread.
- A **thread** is an execution lane inside the process. PyTorch uses 16 compute
  threads; the API event loop and model-owner coordination are separate, light
  threads.
- A **physical core** is actual CPU hardware. A cloud **vCPU** is usually one
  SMT thread, so two vCPUs may share one core's execution resources.
- A **session** is one client stream. A **speaker/ASR row** is one target mask
  decoded for that session; one session may consume multiple rows.
- A **batch** is ready work packed into one model forward. Batch rows share
  weights and compute, never caches or transcript state.
- **RAM** stores CPU weights, caches and queues. **VRAM** is GPU memory; this
  service normally uses no GPU and therefore no VRAM.

## 11. The container registry

Created **2026-08-22** — the first billable recurring resource in this
project (~$5/month, Basic tier, pre-approved by the owner and recorded in
`DECISIONS.md`).

```
registry        speechrelayacr.azurecr.io
name            speechrelayacr
sku             Basic
location        centralindia
resource group  speechrelay-artifacts   (same RG as the model artifact storage account)
adminUserEnabled       False
anonymousPullEnabled   False
publicNetworkAccess    Enabled   (Basic SKU has no private-endpoint option)
```

Pull is by the VMSS managed identity's **AcrPull** role assignment
(`deploy/azure/main.bicep:261`), never a stored credential — the same
no-credentials-on-host property SR-092 established for the auth header.

### What is published

```
repository       dicon-serve
tags             1.1.0, build-2892
registry digest  sha256:95cc213c9a429ca596da77182516aae733c37adce1ebe9566d2c89f3586f57a4
size in registry 718,819,057 B
manifest         application/vnd.oci.image.manifest.v1+json, 13 layers, amd64
```

These are the bytes of build **2892** (`OPEN_ITEMS.md`), whose archive
SHA-256 was verified `OK` against `dicon-serve-2892.oci.tar.sha256`
immediately before `podman load`, then pushed.

**Two digests are on record for build 2892, and the difference is expected,
not corruption.** The LOCAL in-store manifest digest recorded at build time
is `sha256:be5086fc…`; the REGISTRY digest above, `sha256:95cc213c…`, differs
because `podman push` re-serializes the manifest. **The digest to pin in a
deployment is the registry one** — it is the one a real pull resolves against
— and `deploy/azure/main.bicep`'s `containerImage` parameter now defaults to
it.

### How it was pushed

Authentication used the registry's short-lived token exchange, piped
straight into `podman login` so no token was ever printed or persisted on
disk:

```
az acr login --name speechrelayacr --expose-token --query accessToken -o tsv \
  | podman login speechrelayacr.azurecr.io \
      -u 00000000-0000-0000-0000-000000000000 --password-stdin
podman push <local-build-2892-image> speechrelayacr.azurecr.io/dicon-serve:1.1.0
podman push <local-build-2892-image> speechrelayacr.azurecr.io/dicon-serve:build-2892
```

Admin user stayed **disabled** throughout the push — authentication used a
short-lived token, not a stored password, so nothing on the build host now
holds an ACR credential. This preserves the no-credentials-on-host property
SR-092 established for the worker auth header: the VMSS pulls via its managed
identity's AcrPull role, never a stored pull secret.

### What is still open

**The digest-pinned deploy has now been exercised twice.** RG `sr-deploy-proof`
(2026-08-22, deployed and deleted the same day, see `docs/archive/JOURNAL.md`) pulled
this exact digest from `speechrelayacr.azurecr.io` via the VMSS managed
identity's `AcrPull` role, and `deploy/azure/cloud-init.yaml` ran end to end
for the first time. That same deployment found an RBAC ordering deadlock — the
three role assignments deployed *after* the VMSS but the VMSS health probe
needed the credential they unlocked, so the template could not succeed on a
first run as written (SR-093, #61). **That deadlock is now fixed**, commit
`cff138f` (committed on `perf/engine-efficiency`, not pushed), and re-proven
by a second deployment, RG `sr-deploy-proof2` (2026-08-22, deployed and
deleted the same day): `az deployment group create` into a clean RG succeeded
end to end with no manual role assignment. See above and
`docs/OPEN_ITEMS.md`/`docs/DECISIONS.md` for the fix and its two-part lesson.

**#12's two items are both DONE: hash pinning, and byte reproducibility within
a fixed builder type.** (This paragraph superseded an earlier, stale
"byte reproducibility still NOT achieved" claim — that was true only through
2026-08-22; corrected here 2026-08-24.)

**Hash pinning.** `constraints-linux-py310.txt` is consumed under pip's
hash-checking mode (`PIP_CONSTRAINT`/`PIP_BUILD_CONSTRAINT`, asserted by
`--require-hashes` on the pip-bootstrap/torch/NeMo `RUN` lines — job `2997`
proved the constraint-pointing is what turns hash-checking on, not the flag
itself; see `docs/DECISIONS.md`). Two lines that resolve nothing the file
covers — the final local-source `pip install --no-deps .` and the dev stage's
`pytest` install — clear both variables for themselves. Pin count is
**196 of 196 hashed** (`nemo-toolkit==2.8.0rc0` via its own direct-URL
`#sha256=` fragment): the original 188 plus 8 added 2026-08-24 for
`azure-data-tables`/`azure-identity` and their closure (SR-099, #67), so
`TableKeyStore`'s lazy imports are now installable in the shipped image —
reachability only, `TableKeyStore` is still **not** verified against real
Azure Table Storage. Jobs `2998`–`3009` repeated 188/188; jobs `3346`/`3347`
(2026-08-24) repeated 196/196 with zero drift on the pre-existing 188. See
`docs/OPEN_ITEMS.md` for exactly what is and is not hash-verified.

**Byte reproducibility: ACHIEVED for a fixed builder type, 2026-08-23, and
re-verified to survive the new pins, 2026-08-24.** Scope is "reproducible
within a fixed builder type" (owner-narrowed 2026-08-22, `docs/DECISIONS.md`);
cross-builder-type (rootless single-mapping vs. subuid-capable) stays deferred
to SR-094/#62. Three root causes (pip's HTTP cache reaching the image through
PEP 517 subprocesses, `.pyc` mtime headers, ASLR-affected marshalled
frozensets) were found and fixed via `PIP_NO_CACHE_DIR=1`, `SOURCE_DATE_EPOCH`
and `PYTHONHASHSEED=0` build `ARG`s — full forensic account in
`docs/archive/JOURNAL.md` (2026-08-23) and `docs/DECISIONS.md`. Three cold builds at
that fix (`3025`/`3026` node08, `3028` node02) produced the identical archive
`614b973d…3d8072f1`, confirmed with `cmp` over the full bytes. After SR-099's
8 new pins, two more cold builds (`3346`/`3347`, node01, 2026-08-24) repeated
this: 196/196 matched, in-image tier 301 passed / 16 skipped, archives
byte-identical (`cmp` over 717,240,320 B, `oci_archive_sha256
07f5412e070e0e81d8ea63ca9578f0b76b7da0e68f38e7cd1a0b6befd3e007f0`,
`oci_manifest_digest sha256:981097b5…`). **Compare `oci_archive_sha256` /
`oci_manifest_digest`, never `image_digest`** — the latter reads podman's
local `--format docker` store, which differs between identical builds by
design.

The two ownership divergences under rootless single mapping (`/home/serve`,
`etc/shadow`/`etc/gshadow`) stay deferred to SR-094/#62, and the
currently-published production image (job `2892`) predates all of this —
it still carries 188 pins and is not one of the reproducible builds above.
**No capacity, RTF or accuracy number comes from any build job cited here.**

## 12. Public hostnames

The subdomain plan for `speechrelay.online` (SR-040, #31), decided 2026-08-28.
Zone is on Cloudflare, SSL/TLS **Full (strict)**. Every record is proxied.

| hostname | serves | source | gate before the record is created |
|---|---|---|---|
| `speechrelay.online` | marketing, **canonical** | #32 | #32 ships |
| `www` | 301 → apex | — | with apex |
| `api` | **the worker fleet**, via tunnel | #69 | ingress genuinely serves production |
| `app` | control plane + dashboard | `speechrelay-control`, #34 | control plane deployed |
| `play` | live playground | #33 | #33 ships, and #27 can enforce credit |
| `docs` | documentation | #35 | #35 ships |
| `status` | status page | #36 | #36 ships |

Five properties of this map are load-bearing:

1. **`api` is the only hostname that reaches Azure.** Every other name is
   static or Node hosting with no worker, no Key Vault and no fleet
   credential. Keep it that way — it is what bounds the public blast radius.
2. **No wildcard record.** A `*` CNAME would make every unassigned name
   resolve *and* be proxied, turning a typo into a live origin and defeating
   the per-name gating above. Create names one at a time.
3. **The tunnel serves exactly ONE hostname.** `cloud-init-ingress.yaml:52`
   substitutes a single `__TUNNEL_HOSTNAME__` and `main.bicep:150`'s guard
   takes one value. A second worker-backed name (a regional `api-eu`, say) is
   **not** a DNS-only act — it needs a real change to that file.
4. **Proof deployments use disposable hostnames**, never `api` —
   `tunnel-proof` (2026-08-24) and `ingress-proof` (2026-08-28) were both
   deleted the same day. **`api.speechrelay.online` DOES exist**: a proxied
   CNAME to `7da6b5e5-...cfargotunnel.com`, created 2026-08-31 during that
   date's go-live work, corrected here 2026-09-07 after this section was found
   to be stating the opposite. It resolves but serves nothing, because both
   scale sets sit at capacity 0 and no `cloudflared` is running. **Raising the
   INGRESS tier is therefore a public-exposure act**; the worker tier is not.
   Every test deploy must pass `ingressInstanceCount=0`.
   **Before scaling either tier back to 0, save the worker logs:**
   `scripts/capture_worker_logs.sh <resource-group> <out-dir> [since]`.
   Container logs are destroyed with the instance; #233's first session was
   lost that way. Each worker logs `session.created` and `session.completed`
   (reason, audio seconds, finalization time, partials coalesced, whether the
   reader fell behind).
5. **`app`'s session cookie is host-only.** A cookie scoped to
   `.speechrelay.online` would be sent to every subdomain including `docs`
   and `status`; cross-origin access from `play` uses a short-lived scoped
   token minted by `app` (#21), never a shared cookie.

**HSTS is off** and stays off until ingress serves production. It then turns on
as `max-age=31536000; includeSubDomains`, **no preload** — preload removal takes
months and is outside our control, and `includeSubDomains` binds names that do
not exist yet, so it goes on only once the map is stable and every live name is
confirmed HTTPS-only. Creating the `api` record and enabling HSTS are the two
go-live acts, tracked together as **#69** (SR-101).

`status` cannot survive a Cloudflare outage — no subdomain of a Cloudflare-hosted
zone can, and this doc does not claim otherwise. What it must survive is an Azure
or worker-fleet outage, so `status` must never be served by the worker fleet or
share its Azure resources.

## 13. Azure-native container build (SR-094)

`deploy/azure/acr-task.yaml` defines an ACR Tasks build/test path in Azure for
`speechrelayacr.azurecr.io/dicon-serve`; `scripts/acr_build.sh` invokes it.
Run the no-push validation arm with `scripts/acr_build.sh` (or inspect its exact
offline command with `scripts/acr_build.sh --dry-run`); publishing requires the
explicit `--push` flag. The path **ran for the first time on 2026-08-29**, from
a clean checkout: validation arm `cu4` succeeded first (3m14s, no push), and
only then did push arm `cu5` run (4m26s); both `Succeeded` server-side, and the
push produced
`speechrelayacr.azurecr.io/dicon-serve@sha256:eb5a67e70442b3d21ecc98b2b37a03d617a5c4ef790c9ee19cc432cd77196a56`
(tag `cu5`, 690,267,986 B compressed, 15 layers). Gates from the run logs:
architecture **amd64**; **`constraint pins matched: 196/196`**; in-image fast
tier **`425 passed, 15 skipped`** — the same count CI reports, two more skips
than local because `test_cpuset.py` needs a whole core. ACR Basic handled it
within its limits (no timeout, no storage failure) — that is ONE run, not a
capacity statement. The registry was only added to: tags `1.1.0` and
`build-2892` are untouched. **No gate was weakened**: the architecture, pin and
test steps are textually unchanged. Two defects in the never-executed assets
were found by ~15 s probes rather than inside a 2.2 GiB build: ACR resolves
`--file` inside the UPLOADED CONTEXT, not the caller's filesystem (the
wrapper's absolute `/tmp` path for the no-push arm could never have worked),
and acr-builder's `build:` step cannot parse `FROM --platform=...` (run `cu2`),
so both builds are now `cmd` steps running `docker build` with byte-identical
flags under `DOCKER_BUILDKIT=1`.

The CI publish job (#43) runs the same wrapper, logging in with a GitHub OIDC
federated credential rather than a local `az login`. `scripts/create_publish_identity.sh`
creates that identity — the Entra app, the main-branch federated credential and
the registry roles — and sets the three repository variables the workflow
reads. Publishing stays manual (`workflow_dispatch` with `publish=true`) and a
human still deploys the resulting digest (#87/#107).

**The pipeline is proven: the first real digest was recorded 2026-09-17**
(run `35129930875`, source revision `c2dc37e`):
`speechrelayacr.azurecr.io/dicon-serve@sha256:35eec6f6eaa19e585916a4f4566f440b1cd61690e6083acbb8b1ceae9f3d171b`
(tag `cud`), matching the workflow's `image-receipt-<sha>` artifact. Nothing was
deployed, and no capacity, RTF or accuracy claim comes from the run. The first
live attempts exposed three gaps, all fixed in `c2dc37e`:

- **GitHub now issues an immutable OIDC subject** that embeds the numeric owner
  and repository ids (`repo:<owner>@<owner_id>/<repo>@<repo_id>:ref:refs/heads/main`,
  changelog 2026-04-23). A name-only credential failed `azure/login` with
  AADSTS700213. The script derives the ids from the GitHub API and migrates a
  name-only credential in place instead of refusing it.
- **AcrPush alone cannot schedule an ACR task.** `az acr run` resolves the
  registry through the control plane, where AcrPush has no `registries/read` or
  `scheduleRun`; the script also assigns **Container Registry Tasks Contributor**
  at the registry scope.
- **The interface test must not read the workflow at import time.**
  `.github/workflows/ci.yml` is absent from a shipped image, so the reads are
  fixtures that the `requires_repo_checkout` deselection skips.


The deployment template defaults to `eb5a67e7…` because it is the only
published image that can run `DICON_KEYSTORE=table`. **It has now served a
session**: Slurm smoke job `5820`, 2026-08-31, **all 36 gates true** across
three arms (bare, production `--read-only`, uid 1000 with a mounted credential),
with byte-identical transcripts. `podman load` reported image id
`ef5a0b4bc6d147be1d9b5b53f78fdbfb8919174aaa67085d5083e7f2cd1375a7` — the config
digest ACR's manifest `eb5a67e7…` names, tying the bytes tested to the bytes
shipped. Read it narrowly: a 32.79 s clip, one client, `instanceCount=1`, and
the **Intel** int8 artifact on an Intel cluster while the deployment silicon is
AMD — so **no capacity, RTF or accuracy claim** comes from it.

**Still not proven.** There is no byte identity with any cluster build: the
builder differs (BuildKit/Moby 23.0.7 vs podman/buildah) and possibly the host
microarchitecture, invariant 7 makes the int8 artifact build-architecture-
specific, and no `oci_archive_sha256` comparison against jobs 2892 / 3025-3028
was made — cross-builder reproducibility remains open. This is also not a
service proof: no model was loaded, no audio sent, no WebSocket served —
`slurm/smoke_container.sbatch` (job 2893, 36 gates) remains the authoritative
service proof, and the pushed image is unproven as a service. The durations
above are pipeline timings on a 2-vCPU ACR agent, not benchmarks: no capacity,
RTF or accuracy number comes from them. `slurm/build_container.sbatch` is no
longer the only working build, but it remains the build every published
artifact to date came from, and nothing in `slurm/` was removed.

The zone publishes no MX, SPF or DMARC. That is a real spoofing exposure but it
belongs with whoever wires transactional email (#68's Auth.js mail, Stripe
receipts), not here.

## ACR image and live deployment — 2026-09-04

Two ACR Task runs from `scripts/acr_build.sh` (Azure-native, not Slurm) settled
the image-context failure. `cu6` **FAILED**: its in-image fast tier was `9
failed, 615 passed, 15 skipped`, while the login-node tier was `626 passed, 13
skipped`. The totals reconcile exactly: 615 + 9 + 15 = 639 = 626 + 13. Those
nine tests were the only difference between checkout and image.

Root cause: `.dockerignore` lines 39-40 exclude `docs` and `slurm` from the
build context, while `docker/Dockerfile` line 356 COPYs `tests` in. Nine tests
read files from those directories via `Path(__file__).resolve().parents[1]` and
raised `FileNotFoundError: ... '/opt/dicon_serve/docs/AZURE_VALIDATION.md'` and
the same for `docs/DEPLOYMENT.md`. They pass in a checkout and can never pass
in the image. The previously published image was built 2026-08-29 and all nine
tests were added after that date, so nothing had caught it.

Commit `bf201c5` fixes this by guarding every affected test on the **directory**
being absent, never the file: a missing `docs/` directory means packaged image
(skip); present `docs/` with `DEPLOYMENT.md` missing is genuine doc-deletion
drift and still FAILS.

`cu7` **SUCCEEDED** in 4m22s, built from commit `305c63a`. Its gates were
`constraint pins matched: 196/196`, amd64 architecture, and in-image fast tier
`615 passed, 24 skipped`; the nine tests became skips (15 + 9 = 24). It pushed
`speechrelayacr.azurecr.io/dicon-serve@sha256:978e3eb4cf66b724c8e59fd87908e55f7d3845436b3143674980f9fa37f40772`.
`docker images` reported **3.23 GB** on the host.

`cu9` built from commit `50245ec` in 4m24s. Its gates were amd64, constraint
pins `196/196`, and an in-image fast tier of **640 passed, 24 skipped**. It
published
`speechrelayacr.azurecr.io/dicon-serve@sha256:9a7467745f5b55a1865fa8709ca91a48b9eda70126f8a140f57196836c1961b9`.

The image was built from `305c63a`. Later commits `2341934`, `3b1e6eb`, and
`49ad3b9` add only `scripts/soak_concurrent.py`, a benchmarking script. The
service package `dicon_serve/` is byte-identical between `305c63a` and current
HEAD, but the image does not contain the soak harness.

The image was deployed to `speechrelay-dev`, `centralindia` by
`sr-golive-20260904-imagefix` and then `sr-golive-20260904-autorepair`, both
`Succeeded`. The first ARM result was `Succeeded` in **68 seconds**; as this
document's standing caveat requires, that green result was not treated as fleet
health. Host checks separately verified `/ready`, `/health`, Azure instance
health on both scale sets, unauthenticated and authenticated metadata, a wrong
credential, both running image digests, service and protocol versions, and the
service's `max_asr_batch_rows` and `max_sessions`. See `AZURE_VALIDATION.md`
§24 for the exact results and the narrowly scoped two-session measurement.

### Cloudflare HSTS and strict TLS — 2026-09-04

The owner created a purpose-scoped Cloudflare token with **Zone Settings:Edit**
for `speechrelay.online` only. It applied both halves of #69, now **CLOSED**:
`api.speechrelay.online` now serves
`strict-transport-security: max-age=31536000; includeSubDomains`, and SSL/TLS
mode moved from `full` to **`strict`**. `preload` is off deliberately: it is
browser-baked and painful to reverse.

`full (strict)` was verified on a live origin rather than assumed. The fleet was
raised for **7m38s** (18:48:47Z-18:56:25Z, cost ~$0.09) solely for that
verification, then returned to capacity 0. Through the tunnel, `/ready`
returned **200** with body
`{"ready":true,"reason":null,"ApplicationHealthState":"Healthy"}`;
unauthenticated `/v1/metadata` returned **401**; and a real two-session
`wss://` soak completed with **61 samples each, zero dropped partials, zero
error events**, p50 **1.541 / 1.551 s**. `full (strict)` therefore does not
break the Cloudflare Tunnel origin.

The same day the owner also decided the two zone findings that had been read
and deliberately left unchanged, and both were applied. Before the change,
`always_use_https` was `"off"`, `min_tls_version` was `"1.0"`, and
`http://api.speechrelay.online/ready` returned **530** with no redirect. The
settings now in force:

* `always_use_https` -> **`on`**
* `min_tls_version` -> **`1.2`**

`1.2` was chosen over `1.3` deliberately: 1.2 is the standard security
baseline and what a review expects, while a 1.3 floor would break older client
stacks (old OpenSSL and Python SDKs) for no meaningful gain on a public API.

Verified against live traffic, not by reading the settings back:

| check | result |
|---|---|
| `http://api.speechrelay.online/ready` | **301** -> `https://api.speechrelay.online/ready` |
| TLS 1.1 handshake | **refused** (curl exit 35, SSL connect error) |
| TLS 1.2 handshake | works, reaches the edge |
| TLS 1.3 handshake | works, reaches the edge |

The `530` seen on the TLS 1.2/1.3 checks is the expected origin-unreachable
code with the fleet at capacity 0; it confirms the handshake succeeded and the
request reached Cloudflare, and is not a failure of these settings. Like the
HSTS change above, both settings apply to `api` alone — the only proxied host
— and the estate is now consistent: every host redirects `http` to `https`,
and `api` additionally enforces a TLS 1.2 floor.
