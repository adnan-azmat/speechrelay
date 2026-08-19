# SpeechRelay platform backlog

Ticket log for turning `dicon_serve` into a commercial streaming ASR API at
`speechrelay.online`. Tickets are sized to be a few days of focused work each —
small enough to finish and review, large enough to be worth a branch.

**Status keys:** `TODO` · `DOING` · `BLOCKED` · `DONE`
**Priority:** `P0` ship-blocker · `P1` needed for launch · `P2` needed to scale · `P3` later

Work top-down within a priority. Do not start an epic's later tickets before its
`P0`s are green.

---

## EPIC 0 — Blockers that stop everything else

### SR-001 · Resolve model and code licensing for commercial use `P0` `DONE`
Determination recorded in [`docs/LICENSING.md`](LICENSING.md) on 2026-08-19.
Both NVIDIA checkpoints are under the NVIDIA Open Model License, which grants
royalty-free commercial use, sale and distribution with no user or revenue cap;
the ASR card states it is ready for commercial use. FDDT/enrollment (from
TS-ASR-Whisper) and NeMo are Apache-2.0. Outputs are unencumbered — NVIDIA
claims no ownership. Our own code and the SE-DiCoN-en derivative are ours to
licence. **Commercial API serving is permitted.** Residual work is SR-006 and
SR-007, neither of which blocks building.

### SR-006 · Confirm the fine-tuning corpus provenance `P0` `TODO`
The only licensing question that can still block launch. `LICENSING.md` §6:
the checkpoint's *training* manifests are not recorded here, and corpus terms
differ — LibriSpeech and AMI are CC-BY-4.0 and safe to monetise, NOTSOFAR-1
carries Microsoft's own dataset terms. Evaluating on a set is not training on
it. Read the DiCoNe training manifests, list every corpus that fed the
fine-tune, and record each one's terms in `LICENSING.md` §6.
**Done when:** §6 names every training corpus with its licence and a
commercial-use verdict, and §6 no longer says the item is open.

### SR-007 · Ship LICENSE and NOTICE files `P1` `TODO`
Mechanical follow-through on `LICENSING.md` §7: an Apache-2.0 `LICENSE` for our
code, a `NOTICE` naming TS-ASR-Whisper and NeMo and marking modified files, and
the NVIDIA attribution line (`Licensed by NVIDIA Corporation under the NVIDIA
Open Model License`) shipped both in the repo and inside the service image.
**Done when:** all three exist, and the built image contains the notices at a
documented path.

### SR-008 · Re-measure capacity with realistic session lengths `P0` `TODO`
`AZURE_VALIDATION.md` §15: every capacity number in §7 and §13 was measured on
**12-second sessions**, and lag accumulates whenever a worker runs below
realtime. The same host reads 3.13 s lag at 12 s of audio and 11.02 s at 30 s
under identical load — so short-clip arms understate steady-state lag.

Measured directly on a 4-core host with 120 s streams: **2 MT sessions** as
2x2-core workers (2.29 s lag p99, flat), against the 3 §13's profile implies.
One 4-core worker manages only 1 — the density lever matters more, not less,
than §13 says. Measured cost is **$0.079**/MT session-hour, not $0.052.

Re-run the MT and TS density arms on a 16-core host with sessions of **at least
120 s**, sweeping worker widths down to 2 cores, confirm lag is flat rather than
merely small, and correct §7, §13, `DEPLOYMENT.md` §4 and the cost tables.
Until then, quote no capacity number sourced from a 12-second arm.
**Done when:** long-session density is measured for MT and TS across worker
widths, the affected tables are corrected in place with the old figures marked
superseded, and `DEPLOYMENT.md` capacity guidance matches.

### SR-010b · Preload-and-fork to share model memory `P3` `TODO`
Investigated 2026-08-19. Each worker's true physical footprint is ~2.4 GB, of
which ~1.27 GB is *already* shared (the artifact is loaded `mmap=True` +
`assign=True`, so the fp32 remainder stays file-backed). The unshared remainder
is dominated by **FBGEMM prepacked int8 buffers**, which are private anonymous
memory created at load and cannot be mmap-shared — `prequant.py` says as much.

A fork-from-preloaded-parent prototype measured **74% memory saving**, with
FBGEMM buffers staying fully `Shared_Dirty` across children. Two blockers:
(a) GNU libgomp has no `KMP_INIT_AT_FORK`, so a child hangs on its first
multi-threaded forward unless the **parent loads at `threads=1` and skips
warmup**; (b) HF `tokenizers` may spawn rayon threads before the fork point —
unverified and the highest-risk unknown.

**Deprioritised to P3 because it buys no throughput on the SKUs we buy.** A
worker needs 2 cores and ~2.4 GB, so memory binds only below ~1.2 GB/core and
every `F*als_v6` ships 2 GB/core. Its real value is **cold start** (fork is
~18 ms against 21-63 s of load) which serves SR-051 autoscaling, and headroom
for very wide density layouts later.
**Done when:** the 30-minute fork probe in the investigation runs on production
torch 2.6.0 with the real tokenizer, and the result — hang or clean identical
transcript, with `Pss` numbers — is recorded in `DECISIONS.md`.

### SR-011b · Re-verify the "fork from a warm parent" claim `P2` `TODO`
`DECISIONS.md:337-339` states *"fork() from a warm parent works instead: each
extra child is ready in 17.8-19.3 ms with exactly matching transcripts."*
An independent probe found that a child forked from a parent which has already
run a **multi-threaded** parallel region **hangs** on its first inference under
GNU libgomp, and that bit-exactness is thread-count-dependent. The original
experiment may have run children single-threaded or on a different OpenMP
runtime. That probe used torch 2.4.1 on a different host, so it does not
disprove the claim — but the claim should not be built on until re-run.
**Done when:** the claim is reproduced or corrected in `DECISIONS.md` on
torch 2.6.0+cpu, with the child thread count stated explicitly.

### SR-009 · Profile the diarizer as the fixed per-session cost `P2` `TODO`
`AZURE_VALIDATION.md` §15: a realistic conversation (32 turns, 7% overlap, 38%
near-silence) cost essentially the same as continuous full overlap, because
Sortformer processes every frame regardless of speech activity. **Silence buys
no capacity.** That makes the fp32 diarizer, not the int8 ASR, the dominant
fixed cost of an idle session — and therefore the highest-leverage target for
raising sessions-per-core. Measure the split, then evaluate whether the diarizer
can be quantized or gated on activity without moving DER.
**Done when:** the per-session CPU split between diarizer and ASR is measured at
realistic speech density, and a recommendation with evidence is recorded in
`DECISIONS.md`.

### SR-002 · Move off the Visual Studio Enterprise subscription `P0` `TODO`
VS Enterprise is dev/test-only under Microsoft's terms and carries a monthly
credit plus a spending limit. A customer-facing API on it risks the
subscription being disabled mid-traffic and breaches the terms.
**Done when:** a pay-as-you-go or CSP subscription exists, billing alerts are
set, and production resources live only there.

### SR-003 · Raise regional vCPU quota `P0` `TODO`
Current limit is **20 vCPU per region**. One `F16als_v6` is 16. Two are 32 —
over the cap. Request 100+ vCPU on `Standard Falsv6 Family` in the launch
region. Lead time is days, so file early.
**Done when:** quota is granted and verified with `az vm list-usage`.

### SR-004 · Build and publish the container image `P0` `TODO`
The pinned `docker/Dockerfile` has never built successfully anywhere
(`OPEN_ITEMS.md`). Everything cloud-agnostic depends on a working image.
**Done when:** CI builds it reproducibly, pushes by digest to a registry, and a
smoke test starts the service from that digest.

### SR-005 · Publish the model artifact to object storage `P0` `TODO`
Build the int8 artifact **once**, publish with `SHA256SUMS` to a versioned,
immutable prefix. Per-host rebuilds are not byte-identical
(`AZURE_VALIDATION.md` §4), so one canonical artifact is mandatory.
**Done when:** a versioned prefix exists and a fresh host can provision from it
with hash verification passing.

---

## EPIC A — Cloud-agnostic serving

### SR-010 · Abstract artifact fetch behind a storage interface `P1` `TODO`
`deploy/azure/cloud-init.yaml` hard-codes `azcopy` + Azure Blob + managed
identity. Replace with a small fetcher supporting S3-compatible, GCS and Azure
Blob, selected by URL scheme, with checksum verification built in.
**Done when:** the same image provisions from `s3://`, `gs://` and `az://`.

### SR-011 · Helm chart for the worker `P1` `TODO`
One worker pod per pinned CPU allocation. Readiness gate on `/ready`,
`PodDisruptionBudget`, `preStop` calling `/v1/admin/drain`, termination grace >
drain timeout. CPU manager static policy so pods get whole cores, not shares —
this workload is core-bound and CPU shares will destroy the latency profile.
**Done when:** `helm install` yields a serving worker on any conformant cluster.

### SR-012 · Terraform modules replacing Bicep `P1` `TODO`
Bicep is Azure-only. Provide Terraform for: network, node pool, registry,
object storage, ingress, DNS. Keep provider-specific detail in thin per-cloud
modules behind one interface. Retain `main.bicep` until parity is proven.
**Done when:** `terraform apply` stands up a working cluster on two clouds.

### SR-013 · Workload identity abstraction `P2` `TODO`
Azure managed identity, AWS IRSA and GCP Workload Identity all differ. Wrap
credential acquisition so the app never knows which cloud it is on.

### SR-014 · Pin worker CPU sets portably `P1` `TODO`
The `taskset` core-selector lives in Azure cloud-init. Move it into the
container entrypoint so it works under Kubernetes, Nomad or a bare VM.
Must keep the fail-closed behaviour when it cannot find whole cores.

---

## EPIC B — API product surface

### SR-020 · API gateway with authentication `P0` `TODO`
Terminate TLS, enforce auth before traffic reaches a worker. Today
`_authorize()` is a no-op when `DICON_AUTH_HEADER` is unset, so workers are
open to anything that can reach them. Route only `/health`, `/ready`,
`/v1/stream` and chosen compatibility paths; keep `/metrics` on an ops-only
route; block `/v1/admin/drain` externally.
**Done when:** an unauthenticated WebSocket handshake is rejected at the edge.

### SR-021 · API key issuance and management `P1` `TODO`
Create, list, roll and revoke keys, scoped per project, with hashed storage and
a visible last-used timestamp. Revocation must take effect within seconds.

### SR-022 · Session routing by mode `P1` `TODO`
Mode is chosen in the first WebSocket message, not the URL, so an L7 gateway
cannot route MT versus TS. Either expose distinct endpoints per mode, or move
mode into the handshake path/subprotocol so the gateway can steer to the right
pool. **This is a prerequisite for separate MT and TS pools.**

### SR-023 · Public parameter surface with safe defaults `P1` `TODO`
Expose only what a customer should choose: `mode`, `max_speakers` (1–4),
`language`, and a latency tier. Hide diarizer/ASR internals, thread counts,
batch rows and mask modes entirely. **Read `SR-024` before designing tiers.**

### SR-024 · Decide the latency-tier product `P1` `TODO`
The proposed tiers do not survive contact with the measurements:

| tier | ASR lookahead | `att_context` | real total | measured cost |
|---|---:|---|---:|---|
| A | 1.12 s | `[70,13]` | **2.40 s** | shipped default |
| B | 0.56 s | `[70,6]` | 1.84 s | +0.58 pp cpWER, *slower* |
| C | 0.08 s | `[70,1]` | 1.36 s | +1.76 pp cpWER, **RTF 4.7x worse** |

The fixed diarizer floor is **1.28 s**, not 1.04 s, so every proposed total was
optimistic by 0.24 s. And lower latency costs *more* compute here, not less —
`[70,1]` would cut capacity roughly fivefold while degrading accuracy. Making
it the default would be the worst available choice.
**Recommendation:** launch with tier A only. If a low-latency tier is
commercially necessary, price it **higher** and label its accuracy cost.
**Done when:** the tier list and pricing are decided and measured, not assumed.

### SR-025 · Batch transcription endpoint `P2` `TODO`
`/v1/transcriptions` already exists. Productise it: presigned upload, async job
queue, webhook on completion. Natural spot-instance workload (~80% cheaper)
since a re-run is cheap.

### SR-026 · Client SDKs `P2` `TODO`
Python and TypeScript, wrapping the WebSocket protocol, reconnect, and partial
revision semantics. `scripts/client.py` is the reference implementation.

---

## EPIC C — Metering, billing, subscriptions

### SR-030 · Usage metering pipeline `P1` `TODO`
Meter **audio-seconds processed** per key per mode — the unit that maps to
cost. Emit from the worker, aggregate durably, make it idempotent across
reconnects and cancellations. Billing correctness starts here; get it right
before pricing.

### SR-031 · Subscription and payments `P1` `TODO`
Stripe (or Razorpay for India-first). Plans, metered overage, invoices, dunning,
tax. Sandbox first; never take card data yourself.

### SR-032 · Quota and rate limiting `P1` `TODO`
Per-key concurrent-session caps and monthly audio-second quotas, enforced at
the gateway. Must degrade to a retryable overload response, matching the
service's existing admission semantics rather than fighting them.

### SR-033 · Pricing model `P1` `TODO`
Measured floor: **$0.052/MT-session-hour** and **$0.157/TS-session-hour** at
pay-go, before gateway, storage, egress, support and margin. Price per
audio-minute. TS costs ~3x MT — reflect that. Model gross margin at 30/60/90%
utilisation; idle pre-warmed workers still bill.

---

## EPIC D — Web presence

### SR-040 · Domain, DNS and TLS `P1` `TODO`
`speechrelay.online` is registered at Spaceship. Delegate DNS (Cloudflare
recommended: free proxy, WebSocket support, DDoS protection), issue certs,
enforce HSTS. Plan subdomains now: `www`, `api`, `app`, `docs`, `status`.

### SR-041 · Marketing site `P2` `TODO`
What it does, who it is for, pricing, signup. Static, fast, cheap to host.

### SR-042 · Live playground `P1` `TODO`
Mic capture in the browser → WebSocket → live per-speaker transcript. This is
the demo that sells a multi-talker product; a screenshot cannot show it. Needs
short-lived scoped tokens, never a real API key in the page. Must convey the
~2.4 s latency honestly rather than hiding it.

### SR-043 · Customer dashboard `P1` `TODO`
Keys, usage graphs, current bill, plan management, session history.

### SR-044 · Documentation site `P1` `TODO`
Protocol reference, quickstarts, SDK docs, accuracy expectations, limits.
`docs/API.md` is the seed. Be honest about the 4-speaker cap and English-only.

### SR-045 · Status page `P2` `TODO`
Public uptime and incident history, fed by real probes.

---

## EPIC E — Operations

### SR-050 · Observability stack `P1` `TODO`
Scrape the existing Prometheus `/metrics`, ship logs, add tracing across
gateway → worker. Alert on partial-lag p99, session rejections, readiness flaps
and queue depth. The service already exposes the right gauges — wire them up.

### SR-051 · Autoscaling on the right signal `P2` `TODO`
CPU is a lagging indicator for this workload. Scale on **active sessions
against admission limit**, via KEDA. Respect the hard rules: pre-warm, never
autoscale down into live sessions, keep two warm instances, and honour the
~15 s readiness gate — a cold worker cannot take traffic.

### SR-052 · CI/CD pipeline `P1` `TODO`
Test → build image → publish by digest → deploy to staging → smoke → promote.
Must include the paired accuracy gate before any model or precision change
reaches production.

### SR-053 · Staging environment `P1` `TODO`
One worker, real artifact, synthetic traffic. Every change lands here first.

### SR-054 · Backup, DR and runbooks `P2` `TODO`
Restore path for keys, usage and billing data. Runbooks for overload, worker
crash-loop, artifact hash mismatch and region outage.

---

## EPIC F — Legal and compliance for voice data

### SR-060 · Privacy policy, ToS, DPA `P0` `TODO`
Audio is personal data. Publish policies before the first external user.

### SR-061 · Data retention and deletion `P0` `TODO`
Decide and enforce what is stored and for how long. Note the enrollment cache
retains derived voice data — it defaults to off; keep it off unless policy
covers it. Provide a deletion path.

### SR-062 · Regional data residency `P1` `TODO`
India's DPDP Act and GDPR both bite here. Decide processing regions and say so
publicly.

### SR-063 · Consent for recording `P1` `TODO`
Multi-party audio means multi-party consent in many jurisdictions. Push the
obligation to customers contractually and document it.

---

## EPIC G — Model and accuracy debt

### SR-070 · Paired accuracy gate on the serving CPU `P0` `TODO`
`AZURE_VALIDATION.md` §5 found transcripts differing from the Intel reference
on the same audio, with one speaker losing 9 words. Unresolved. **Do not sell
output from an unvalidated CPU.**

### SR-071 · Measure 4-speaker MT concurrency `P1` `TODO`
All capacity numbers used 2-speaker audio (~2 rows/session). Four genuine
4-speaker sessions is 16 rows and is unmeasured — customers *will* send it, and
`max_speakers` is a parameter we plan to expose.

### SR-072 · Confidence intervals on capacity `P2` `TODO`
Every operating point is one run of one arm. Repeat across nodes before
publishing an SLA.

### SR-073 · Long-session soak `P2` `TODO`
All arms were 12 s. Meetings are hours. Resource flatness was shown once at
3600 s; identity drift remains unverified.

---

## EPIC H — Agentic development platform

### SR-080 · Repo conventions for agents `P1` `TODO`
`CLAUDE.md` with architecture, invariants and the "read DECISIONS.md before
changing a default" rule. The single highest-leverage file for long-term agent
work.

### SR-081 · Fast deterministic test tier `P1` `TODO`
The 8-second, 111-test tier is already excellent. Keep it that way and require
it on every agent commit.

### SR-082 · Benchmark harness runnable anywhere `P1` `DONE`
Done: the Slurm-only guard now accepts `DICON_ALLOW_NON_SLURM=1`, and
`density.sh` orchestrates pinned multi-worker arms without a scheduler.

### SR-083 · Move this backlog to GitHub Issues `P1` `TODO`
A private repo plus Issues gives agents an API to read and close tickets. Needs
a decision on repo visibility given SR-001.
