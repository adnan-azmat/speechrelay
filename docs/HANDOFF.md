# SpeechRelay — current-state handoff

Current state, for a session starting with no prior context. **Not a diary** —
chronology is in [`JOURNAL.md`](JOURNAL.md), settled reasoning in
[`DECISIONS.md`](DECISIONS.md). Read [`BACKLOG.md`](BACKLOG.md) first (the ticket
system and single source of truth for what to work on), then this, then say which
ticket you are taking and why before writing anything.

---

## The product

A **CPU-only streaming speech-AI API**, becoming a commercial service at
`speechrelay.online`. It does two things off-the-shelf ASR APIs mostly don't:
**MT (multi-talker)** — separating simultaneous speakers out of one mixed stream
— and **TS (target-speaker)** — transcribing only an enrolled voice and ignoring
everyone else. Pipeline: streaming Sortformer diarizer (fp32, **4 speaker slots,
hard**) → STNO masks → DiCoN encoder + RNNT ASR (dynamic per-channel int8) →
FastAPI/WebSocket, 320 ms chunks. English only. Checkpoint `Adnan256/SE-DiCoN-en`
on Hugging Face (gated; token at `~/.cache/huggingface/token` — use it, **never
print it**).

**Honest state: a working, heavily measured engine with no product around it.**
No customers, no traffic, no public endpoint, no billing, no CI, no registry.
**Current phase: Phase 1 — foundation and reproducibility** — make it buildable,
publishable and provable from a clean host. Not scaling, not selling: the
product surface (EPIC B), metering (EPIC C) and web presence (EPIC D) all wait.

## Repository state

- `/home3/adnan/repos/SpeechRelay/dicon_serve`, branch
  **`perf/engine-efficiency`**, working tree clean, **8 commits landed
  2026-08-19** (`0222a80` … `4bd1a38`).
- **There is no git remote.** The owner has chosen a **private GitHub repo**; it
  **does not exist yet**. Do not create it, add a remote, or push without him.
- `gh` is authenticated as `adnan-azmat`, scopes `gist, read:org, repo,
  workflow, write:packages` — granted 2026-08-19, verified with `gh auth status`.
  `repo` is enough to create the private repo and push; `write:packages` covers
  GHCR. No scope work is outstanding.

## Done, with evidence

- **SR-080 — repo conventions for agents.** `ca1382f`. `CLAUDE.md` at the root
  plus six subagent definitions under `.claude/agents/`.
- **SR-007 — LICENSE and NOTICE.** `721ed10`. Apache-2.0 `LICENSE` and a `NOTICE`
  naming TS-ASR-Whisper, NeMo and the NVIDIA Open Model License line. Shipped in
  the repo **and verified inside the image**: layer 12 of the job-2457 OCI
  archive holds `usr/share/doc/dicon-serve/LICENSE` and `.../NOTICE`. The licence
  precondition on publishing an image or source package is satisfied.
- **SR-004a — the container image builds.** `7e3ad8a`. Authoritative build:
  **Slurm job 2457** (`node01`, 00:04:52) — amd64, **2,357,684,848 B / 2.196 GiB,
  13 layers**, production 220 s, digest `sha256:10b923ba168c6ab2…`, import check
  `1.1.0 2.6.0+cpu x86_64`, in-image fast tier **111 passed / 13 skipped**,
  **188/188** constraint pins matched, **all five gates true** with `complete`
  derived from the gates, not asserted. Job 2456 was rejected the same day by the
  build-context hygiene gate — the gate is not decorative.

**Any doc claiming the Dockerfile "has never built" is stale and wrong.** The
failures were on *compute nodes*, not everywhere; the "cluster denied rootless
Podman six ways" framing was wrong; and the cause of jobs `617766`-`617784` is
**unverifiable**, the accounting records are purged. See `OPEN_ITEMS.md`.

## Explicitly UNPROVEN — do not report any of this as done

The build half of SR-004 is done. The rest is not, and the gap is wide:

- **The service has never been started from the image** — the entrypoint has
  never executed. No `/models` artifact exists on this host to mount, so nothing
  has opened a WebSocket or transcribed anything from the image.
- **No CI** (every build was a hand-submitted `sbatch`), **no registry push**, no
  digest-pinned deploy, no remote.
- **Not byte-reproducible** (no `SOURCE_DATE_EPOCH`-style normalisation; a
  single-mapping build diverges from a subuid-capable one in two ownership
  places) and **nothing is hash-pinned** (`--require-hashes` unused; `==` pins
  constrain the version, not the file, across two indexes).
- **Never run as UID 1000**, and built on exactly **one host type**.

## Standing decisions (full text in `DECISIONS.md`)

- **Artifact storage: Azure Blob, `centralindia`** — same region as the dev VM,
  so intra-region egress is free. The SR-005 target. **Nothing created yet.**
- **SR-008 capacity re-measurement is DEFERRED** — no traffic, one VM, no quota
  raise, no autoscaling.
  > ⚠️ **Therefore: quote NO capacity figure and NO price figure to anyone.**
  > Every such number here descends from **12-second benchmark arms** that hide
  > accumulated lag. The deferral does not promote the old numbers to usable — it
  > means there is nothing publishable to say about capacity or price at all.
- **Staying on the Visual Studio Enterprise subscription — DEFERRED** (~$150/mo
  of credit), but **still a launch blocker (SR-002)**: VS Enterprise is
  dev/test-only under Microsoft's terms, so move off it before the first customer.
- **First market: self-serve developers, anywhere. No data-residency guarantee** —
  the public position is that we do not offer data residency (SR-062, SR-060).
- **NOTSOFAR-1 is ASSUMED not to be in the fine-tuning corpus** — an **owner
  assumption, not a verified finding**; the DiCoNe training manifests have not
  been read. Never restate it as fact. **SR-006 stays open**, is the only
  licensing item that can still block launch, and must be confirmed from those
  manifests before commercial launch ([`LICENSING.md`](LICENSING.md) §6).
- **Licensing otherwise resolved (SR-001).** Both NVIDIA checkpoints are under
  the NVIDIA Open Model License — royalty-free commercial use, sale and service
  hosting, no user or revenue cap, no ownership of outputs; FDDT/enrollment and
  NeMo are Apache-2.0. What is owed is **attribution, not permission**.

## Recommended next ticket — SR-005

**Publish the int8 artifact once to Azure Blob (`centralindia`) with
`SHA256SUMS`, at a versioned immutable prefix.** Why it comes first: it is **the
only thing that unblocks the SR-004 service smoke test** (the image cannot start
without an artifact to mount), it unblocks provisioning **any** additional host,
and per-host rebuilds are not byte-identical so one canonical artifact is
mandatory rather than convenient. **PUBLISHED 2026-08-19** to
`speechrelayartifacts` / `models` / `dicon-serve/2026-08-19-amd64`: the **AMD**
hash-complete `2.6.0+cpu` artifact (state file 1,116,878,104 B, SHA-256
`32e7ef59…`), reproduced byte-identically by two AMD builds. The Intel job
`617810` build (`60b2ea76…`, same size) was deliberately not published — every
target host is AMD EPYC. A fresh-directory download on `sr-mt-01` using the VM's
managed identity verified all 7 `SHA256SUMS` entries.

> **APPROVED by the owner, 2026-08-19.** Creating the Azure Storage account in
> `centralindia` and the versioned blob prefix is authorised — you do not need
> to ask again. Cost is a few cents/month: the serve set is **1.589 GB**, about
> $0.03/mo at Hot LRS rates. (An earlier "~3.5 GB" here counted the fp32
> `se_dicon.nemo`, which the container never mounts and which is deliberately
> not published.) Intra-region pulls to `sr-mt-01` are free. Keep it to storage only:
> this approval does **not** extend to VMs, quota raises, or anything public.

## Hard constraints — violating these is a regression, not a tradeoff

- **Read [`DECISIONS.md`](DECISIONS.md) before changing any configuration
  default.** If you change a knob anyway, say what evidence overrides the
  recorded evidence.
- **Measurement discipline.** Sessions **≥ 120 s** for any capacity claim; lag
  must be **flat**, not merely small; **never extrapolate**, and measure the
  worker layout too; **never quote a number from a 12-second arm**; always say
  where a number came from and what it does not cover.
- **Never expose the service publicly before SR-020.** `_authorize()` in
  `dicon_serve/service/app.py` is a **complete no-op when `DICON_AUTH_HEADER` is
  unset**; it is safe today only because it binds `127.0.0.1` and the NSG opens
  only SSH. Opening the port without auth would publish an open, unauthenticated
  transcription service. Reach it with `ssh -L 8000:127.0.0.1:8000`.
- **Never print the HF token or any Azure subscription/tenant ID.** Ask before
  creating billable cloud resources or exposing anything publicly.
- **Podman's default NFS graphroot under `/home3` hangs** on compute nodes. Use a
  node-local `--root`/`--runroot` under `$TMPDIR`; `/run/user/$UID` does not exist
  there. Never run checkpoint tests or benchmarks on a login node — use `slurm/`.
- **Test tier:** `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q`
  → **115 passed / 13 skipped = 128 collected**, ~12 s. That interpreter, not the
  base conda python (3.9, cannot import the stack). It must pass on every commit.
- Engine invariants, all measured, detail in `CLAUDE.md`: 4 speaker slots;
  `max_asr_batch_rows = 2`; int8 per-channel on the ASR only and **never quantize
  the diarizer**; `att_context [70, 13]`; TS enrollment the full 12 s; the int8
  artifact is build-architecture-specific; arm64 is ruled out.

## Infrastructure that exists

- **`sr-mt-01`** — Azure `Standard_F4als_v6`, `centralindia`, RG
  `speechrelay-dev`, 4 physical EPYC 9V74 cores, 8 GB, $0.157/hr. Two pinned
  2-core systemd workers (`dicon@0`/`dicon@1`, ports 8001/8002); models and test
  audio in `~/models` and `~/audio`. SSH helper `~/speechrelay_dev/vm '<cmd>'` —
  `~/.ssh/config` forces `IdentityFile ~/.ssh/cluster`, so ssh needs
  `-i ~/.ssh/id_ed25519 -o IdentitiesOnly=yes`. **`az vm deallocate` stops
  billing; `az vm stop` does not.** Deallocate when idle.
- **`speechrelay.online`** — registered at Spaceship, **nothing pointed at it**.
  DNS, TLS and subdomain plan are SR-040.

## Measured facts, and the traps that produced them

Full record — including the mistakes — in [`AZURE_VALIDATION.md`](AZURE_VALIDATION.md)
and [`DECISIONS.md`](DECISIONS.md). These shape design; per the SR-008 deferral
above they are **not** publishable.

- `sr-mt-01` sustains **2 concurrent MT sessions** over 120 s streams at 2.29 s
  lag p99, flat — and only as **two 2-core workers** (one 4-core worker does 1; a
  1-core worker fails outright at 28.36 s lag p99). **2 cores is the worker
  floor, cores bind, RAM never does.** Scaling the 16-core profile down predicted
  3 sessions on 4 cores — **never extrapolate capacity.**
- **Silence buys no capacity.** A 32-turn conversation with 38% near-silence cost
  the same as continuous full overlap, because Sortformer processes every frame.
  The **fp32 diarizer, not the ASR, is the dominant idle cost** (SR-009).
- **Lower latency is worse on every axis.** `att_context [70,6]` costs +0.58 pp
  cpWER, `[70,1]` costs +1.76 pp **and** raises RTF 4.7x; the diarizer floor is
  1.28 s. Ship one tier — there is no faster tier to sell (SR-024).
- **Proxy metrics lie.** `fifo_len=40` looked free at 99.45% frame agreement and
  cost +11.1 pp DER in speaker *confusion*; an ONNX Runtime port matched 20 token
  IDs on a 10 s wav then scored +20 pp cpWER end to end; an `nn.Linear` probe
  said int8 bought nothing, while end to end it is 1.68x faster than fp32.
- **Spot instances must never carry a live WebSocket** — model state is
  deliberately not migrated, so an eviction drops sessions. `centralindia` is
  ~35% below `eastus` on identical silicon; reservations are 38% / 62%.

## API design already settled

- Expose **`mode`**, **`language`**, **`max_speakers`** (1-4 or `auto`), and a
  latency tier only if one is ever justified. **Hide every internal** — diarizer,
  ASR, `att_context`, thread counts, batch rows, worker layout.
- **MT and TS price separately** — TS costs ~3x MT to serve (pricing itself is
  blocked, SR-033). Be honest publicly about the **4-speaker cap**, **English
  only**, and the ~2.4 s latency.

## How to work here

Measure, don't assume, and say where a number came from. Correct the owner when
he is wrong, with the evidence — two real errors (inverted latency tiers, "TS max
2 sessions") were caught that way. Smallest complete change that meets the
acceptance criteria; update the docs as part of the work. **Never invent
completed work** — if it was not measured, say it was not measured.
