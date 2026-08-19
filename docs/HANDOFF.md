# SpeechRelay — session handoff prompt

Paste the block below into a new chat to continue. Keep this file updated as
state changes; it is the fastest path back into context.

---

I'm Adnan. I'm turning `dicon_serve` into a commercial streaming speech-AI API
at **speechrelay.online** (domain registered at Spaceship, nothing pointed at it
yet). The repo is at `/home3/adnan/repos/SpeechRelay/dicon_serve`, branch
`perf/engine-efficiency`. Read `docs/BACKLOG.md` first — it is the ticket system
and the single source of truth for what to work on. Then read this whole prompt
before doing anything.

## What the product is

A CPU-only streaming ASR pipeline that does two things off-the-shelf APIs mostly
don't: **multi-talker** transcription (MT — separate simultaneous speakers from a
single mixed stream) and **target-speaker** transcription (TS — transcribe only
an enrolled voice, ignoring everyone else).

Architecture: streaming Sortformer diarizer (fp32, 4 speaker slots) → STNO masks
→ DiCoN encoder + RNNT ASR (dynamic per-channel int8). Fine-tuned checkpoint is
`Adnan256/SE-DiCoN-en` on Hugging Face (gated; my HF token is at
`~/.cache/huggingface/token` — use it, never print it).

## What is already live

**`sr-mt-01`** — a running dev VM, provisioned and verified 2026-08-19:

- Azure `Standard_F4als_v6`, centralindia, resource group `speechrelay-dev`
- Public IP `40.80.83.96`, 4 physical EPYC 9V74 cores (SMT off), 8 GB RAM
- $0.157/hr = **$114/month** at 24×7
- SSH helper: `~/speechrelay_dev/vm '<cmd>'`. Note `~/.ssh/config` has
  `Host * IdentityFile ~/.ssh/cluster`, so ssh **must** be given
  `-i ~/.ssh/id_ed25519 -o IdentitiesOnly=yes` or the Azure key is never offered.
- Service runs as `dicon.service` (systemd, enabled, restart-on-failure),
  **two** workers via a templated unit `dicon@0` / `dicon@1`, `DICON_THREADS=2`,
  `DICON_MAX_SESSIONS=1` each, pinned `taskset -c 0-1` and `2-3`, ports 8001/8002
- Models in `~/models/` on the VM: `se_dicon.nemo`, `sortformer.nemo`,
  `se_dicon_int8/` (the built artifact)
- Test audio in `~/audio/` (LibriSpeech dev-clean, 2-speaker overlapped mixture)
- Verified: 111 tests pass in 7 s; `/ready` 200; a real 2-speaker overlapped
  30 s clip transcribes with both speakers cleanly separated

**Security posture, deliberate:** the service binds `127.0.0.1` and the NSG opens
only SSH, so port 8000 is unreachable from the internet. `DICON_AUTH_HEADER` is
unset, and `service/app.py` makes auth a **complete no-op** when unset — so
exposing the port without first setting a token would publish an open
unauthenticated transcription service. Reach it via
`ssh -L 8000:127.0.0.1:8000`. Setting auth + opening the port is ticket SR-021.

**Cost stop:** `az vm deallocate -g speechrelay-dev -n sr-mt-01` stops billing.
`az vm stop` does **not**. This VM should be deallocated when not in use.

## Measured economics — these are measurements, not estimates

From two full benchmark campaigns on real Azure hardware
(`docs/AZURE_VALIDATION.md` is the complete record, including the mistakes):

- **`sr-mt-01` sustains 2 concurrent MT sessions**, measured over 120 s streams
  at 2.29 s lag p99 (flat). That requires **two 2-core workers**; one 4-core
  worker manages only 1. Small pinned workers win all the way down to 2 cores.
- **Cores cap this box, not memory, and 2 cores is the worker floor.** RSS
  double-counts: `Pss` says the two workers cost 4.82 GB true physical, not the
  6.10 GB RSS suggests, because ~1.27 GB is already shared (the artifact loads
  `mmap=True` + `assign=True`). A third worker would fit in RAM but has no cores.
  A 1-core worker was measured and fails outright — lag p99 28.36 s.
- **Sharing model weights buys nothing on the SKUs worth buying** (SR-010b). A
  fork-from-preloaded-parent prototype saves 74% of memory, but a worker needs
  2 cores and ~2.4 GB, so memory binds only below ~1.2 GB/core and every
  `F*als_v6` ships 2 GB/core. Its real value is cold start (~18 ms fork vs
  21-63 s load), which matters for autoscaling, not for capacity today.
- **The older per-VM capacity figures are not trustworthy** (SR-008). §7 and §13
  of `AZURE_VALIDATION.md` claim 12 MT / 4 TS per 16-core host, but were measured
  on **12-second sessions**. Lag accumulates whenever a worker is below realtime,
  so short clips hide the deficit — the same host reads 3.13 s lag at 12 s of
  audio and 11.02 s at 30 s under identical load. Judge capacity by whether lag
  is *flat* over a long stream, never by a small number on a short one.
- **Cost per session-hour: MT $0.079 measured** (2 sessions on a $0.157/hr box).
  Market rate is ~$0.45/audio-hour, so gross margin is ~5.7x on pay-go.
- **Silence does not buy capacity.** A realistic conversation (32 turns, 7%
  overlap, 38% near-silence) performed the same as continuous full overlap,
  because the Sortformer diarizer processes every frame regardless of speech.
  Most of the per-session cost is fixed — the diarizer, not the ASR, is what an
  idle session costs. That is where optimisation effort should go.
- **Cheapest region is centralindia**, ~35% below eastus for identical EPYC 9V74
  silicon. `F*als_v6` is the cheapest family per physical core ($0.0391/core-hr
  centralindia, $0.0605 eastus). Cores bind; RAM never does.
- Reservations are 38% (1-yr) / 62% (3-yr). Spot is ~80% off but **must never
  carry a live WebSocket** — model state is deliberately not migrated, so an
  evicted worker drops its sessions.

## Licensing — resolved, see `docs/LICENSING.md`

**Commercial API serving is permitted.** Both NVIDIA checkpoints (Sortformer
diarizer, Nemotron speech ASR) are under the NVIDIA Open Model License:
royalty-free commercial use, sale and service hosting, no user or revenue cap.
NVIDIA claims no ownership of outputs. FDDT/enrollment code (from TS-ASR-Whisper)
and NeMo are Apache-2.0. What is owed is **attribution, not permission**.

One item still open (**SR-006**): which corpora the SE-DiCoN-en fine-tune was
*trained* on. Evaluation terms and training terms differ — LibriSpeech and AMI
are CC-BY-4.0 and safe, NOTSOFAR-1 carries Microsoft's own terms. Answer from the
DiCoNe training manifests.

## Traps — read before changing any default

`docs/DECISIONS.md` records what was tried and rejected **with evidence**. Read it
before touching a config default. The ones that have already bitten:

1. **The latency tiers I originally proposed were inverted.** The diarizer floor
   is 1.28 s, not 1.04 s. And lower ASR lookahead is worse on *every* axis:
   `att_context [70,6]` costs +0.58 pp cpWER, `[70,1]` costs +1.76 pp **and**
   raises RTF 4.7×. The shipped default `[70,13]` (2.40 s total) is the best
   option. Ship one tier; do not offer a "faster" tier that is slower and worse.
2. **Never extrapolate capacity, and always measure the worker layout too.**
   This bit twice in one session: scaling the 16-core profile down predicted 3 MT
   sessions on 4 cores; one 4-core worker actually does 1, and two 2-core workers
   do 2. Measure on the host, with sessions **at least 120 s long**, and check
   that lag is *flat*, not merely small — a rising lag curve means the worker is
   below realtime and the number only gets worse from there.
3. **The int8 artifact is build-architecture-specific.** Three AMD builds agree
   byte-for-byte; the Intel build differs. Build once, publish once with
   `SHA256SUMS` (SR-005). Verification by rebuild works only on matching silicon.
4. **TS enrollment must be the full 12 s.** Shorter silently misses the wide
   192-frame Sortformer prefill gate and costs 3× on setup (0.251 s → 0.750 s).
5. **Don't trust proxy microbenchmarks.** An isolated `nn.Linear` test said int8
   gave no benefit on AMD; end-to-end it is **1.68× faster** than fp32. fp16 is
   3–4.5× *slower* on CPU (kernel dispatch, not memory). Keep int8.
6. **Hard limits:** Sortformer has 4 speaker slots, full stop.
   `max_asr_batch_rows=2` because dynamic int8 picks activation scales over the
   batched tensor, so larger cohorts change results.
7. Arm64 is ruled out — the artifact is FBGEMM-packed x86.

## API design decisions already made

- Expose **`max_speakers`** for MT (1–4, or `auto`).
- **Hide all internals** from users: no diarizer, no ASR, no `att_context`, no
  worker layout. The public surface is mode, language, `max_speakers`, and a
  latency/quality choice if one is ever justified.
- MT and TS are priced separately — TS costs 3× MT to serve.

## What to do next

Work `docs/BACKLOG.md` top-down within priority, one ticket at a time. Current
state: SR-001 DONE. The near-term order that matters:

1. **SR-005** — publish the int8 artifact once to object storage with
   `SHA256SUMS`. Highest value per hour: it unblocks every additional VM.
2. **SR-006** — the training-corpus provenance check (only I can answer this;
   ask me).
3. **SR-004** — get `docker/Dockerfile` building. It has *never* built anywhere
   (`docs/OPEN_ITEMS.md`); the cluster denied rootless Podman six ways. This is
   what makes the deployment reproducible and genuinely cloud-portable.
4. **SR-010** — put artifact fetch behind a scheme-driven storage interface
   (s3://, gs://, az://) so the same image runs on any cloud.
5. **SR-002 / SR-003** — pay-as-you-go subscription and a vCPU quota raise.
   Neither blocks the current 4-core box (quota is 20/region and this uses 4;
   VS Enterprise permits dev/test), but both block anything customer-facing.

**SR-008 is the most important open ticket** and is P0 for a reason: all
published pricing and every sessions-per-VM figure rests on 12-second benchmark
arms that hide accumulated lag. Re-measure MT and TS density on a 16-core host
with sessions of at least 120 s before quoting capacity or price to anyone.

## How I want you to work

- **Measure, don't assume.** This repo's whole discipline is that capacity and
  accuracy claims carry evidence. If you state a number, say where it came from
  and what it doesn't cover.
- **Correct me when I'm wrong, with the evidence.** The latency-tier error and
  the "TS max 2 sessions" error were both caught that way, and both mattered.
  Equally: when I overrule a caution of yours and I'm right, say so plainly.
- **Keep the docs authoritative.** `DECISIONS.md`, `OPEN_ITEMS.md`,
  `AZURE_VALIDATION.md`, `LICENSING.md` and `BACKLOG.md` are how future sessions
  stay oriented. Update them as part of the work, not afterwards.
- Ask before creating billable cloud resources or exposing anything publicly.
- Never print my HF token or Azure subscription/tenant IDs.

Start by reading `docs/BACKLOG.md`, then tell me which ticket you're taking and
why, before you start writing code.
