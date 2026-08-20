# SpeechRelay — current-state handoff

Current state, for a session starting with no prior context. **Not a diary** —
chronology is in [`JOURNAL.md`](JOURNAL.md), settled reasoning in
[`DECISIONS.md`](DECISIONS.md). Read [`BACKLOG.md`](BACKLOG.md) first (the ticket
system and single source of truth for what to work on), then this, then say which
ticket you are taking and why before writing anything.

---

## Take this ticket next: SR-014, then SR-008

**SR-085 is DONE** (2026-08-20, smoke job `2600`, **17/17 gates**). The service
now starts under production's own hardening flags — `--read-only` retained —
and returns a real transcript. Fix: `NUMBA_CACHE_DIR`, `MPLCONFIGDIR`, tmpfs
`mode=1777,size=768m`. No image rebuild, no engine default changed.

**But `deploy/azure/cloud-init.yaml` still does not work end to end**, and this
is the thing most likely to be misread. It had **three** independent startup
defects. SR-085 fixed two. The third is `cloud-init.yaml:49`:

```bash
test "$(awk -F, '{print NF}' <<<"$cpuset")" -eq 16
```

It demands **exactly 16 whole cores**, so it cannot start on the 4-core dev VM
`sr-mt-01` at all; `16` is hard-coded again at `:56` (`DICON_THREADS=16`) and
`:57`. That is **SR-014** (`P1`, EPIC E) — make the worker width configurable
and move the selector into the entrypoint. **No host has ever executed
`cloud-init.yaml` end to end**, and SR-085 closing does not change that.

Then **SR-008** (`P0`) — un-deferred and scoped 2026-08-20 — but **do not
provision the 16-core VM without asking the owner.** It is billable.

Also newly actionable, and both `P0`: **SR-008** (capacity re-measurement) was
**un-deferred and scoped** on 2026-08-20 — but **do not provision the 16-core
VM without asking the owner**, and the quote-freeze below stays in force until
the measurement lands. **SR-070** (paired accuracy gate on the serving CPU) is
untouched and still open.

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
  **`perf/engine-efficiency`**, working tree clean, HEAD **`26ce0bb`**. Eight
  commits landed 2026-08-19 (`0222a80` … `4bd1a38`) and seven more on 2026-08-20
  (`6975cdb` … `26ce0bb`) — artifact publication, the container service smoke
  test (`26ce0bb`), and doc corrections.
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
- **SR-005 — the model artifact is published.** 2026-08-19, to
  `speechrelayartifacts` / `models` / `dicon-serve/2026-08-19-amd64`
  (`centralindia`): 8 blobs, **1,588,535,117 B**, the **AMD** hash-complete
  `2.6.0+cpu` build (`model_int8.pt` SHA-256 `32e7ef59…`), reproduced
  byte-identically by two AMD builds. Private container, **RBAC only — no
  account keys, no SAS**; `sr-mt-01` holds a system-assigned managed identity
  with Blob Data Reader scoped to the container. Proof: a fresh-directory
  download on `sr-mt-01` using only that identity verified **all 7 `SHA256SUMS`
  entries, exit 0**. The Intel job-`617810` build (`60b2ea76…`) was deliberately
  **not** published — every target host is AMD EPYC. Full record
  `DEPLOYMENT.md` §9, which also carries the caveats: these bytes are **not**
  accuracy-validated on AMD (**SR-070**, P0, open), the prefix predates
  `fe5884c` so 2 of its 7 `SHA256SUMS` lines can no longer be reproduced by
  rebuild, and "immutable" is convention, not a storage policy.

**Any doc claiming the Dockerfile "has never built" is stale and wrong.** The
failures were on *compute nodes*, not everywhere; the "cluster denied rootless
Podman six ways" framing was wrong; and the cause of jobs `617766`-`617784` is
**unverifiable**, the accounting records are purged. See `OPEN_ITEMS.md`.

## Explicitly UNPROVEN — do not report any of this as done

The build and smoke-test halves of SR-004 are done. The rest is not:

- **`cloud-init.yaml` has never run end to end on any host.** SR-085 (job
  `2600`) proved the image serves under production's `--read-only` hardening
  flags, but `cloud-init.yaml:49` still demands exactly 16 whole cores and so
  cannot start on the 4-core dev VM. **Ticket: SR-014, `P1`.**
- **Accuracy from the image is unmeasured.** Job `2509` gates that a transcript
  comes back, not that it is right, and it served the **Intel** artifact.
- **No CI** (every build was a hand-submitted `sbatch`), **no registry push**, no
  digest-pinned deploy, no remote.
- **Not byte-reproducible** (no `SOURCE_DATE_EPOCH`-style normalisation; a
  single-mapping build diverges from a subuid-capable one in two ownership
  places) and **nothing is hash-pinned** (`--require-hashes` unused; `==` pins
  constrain the version, not the file, across two indexes).
- **Never run as UID 1000**, and built on exactly **one host type**. Job `2509`
  ran `--user 0`: this cluster has no `/etc/subuid` range, so rootless podman is
  in single-mapping mode and cannot start a container as an unmapped UID.

## Standing decisions (full text in `DECISIONS.md`)

- **Artifact storage: Azure Blob, `centralindia`** — same region as the dev VM,
  so intra-region egress is free. **Executed: SR-005 is DONE and the artifact is
  live** (see above). The prefix is write-once **by convention only** — there is
  no immutability policy and no legal hold; versioning plus 7-day soft delete
  give recovery, not prevention. Do not overwrite it.
- **SR-008 capacity re-measurement: UN-DEFERRED and scoped (2026-08-20).** The
  2026-08-19 deferral framed it as an operations question ("no traffic, one VM,
  no autoscaling"); that framing was wrong — it is a **pricing** question, and
  pricing is upstream of EPIC C and EPIC D. Reversed because the rationale was
  misframed, not because circumstances changed. New scope: **one 16-core host**
  (`F16als_v6`, `centralindia`), MT and TS arms, sessions **≥ 120 s**, worker
  widths swept down to 2 cores, **lag confirmed FLAT not merely small** — does
  density improve with worker width, i.e. does 16 cores beat 4x the 4-core host?
  **Un-deferring is NOT approval to provision** — an `F16als_v6` is billable and
  the owner must be asked first (**estimate only**, unconfirmed: ~4x the
  `F4als_v6` $0.157/hr, so on the order of ~$0.63/hr; `az vm deallocate` stops
  billing, `az vm stop` does not).
  > ⚠️ **The quote-freeze STANDS until the measurement lands: quote NO capacity
  > figure and NO price figure to anyone.** Every such number here descends from
  > **12-second benchmark arms** that hide accumulated lag. **Un-deferring the
  > ticket does not lift the freeze; only completing it does.** Until then there
  > is nothing publishable to say about capacity or price at all.
- **EPIC A (cloud-agnostic serving) is DEMOTED to `P3` (2026-08-20).** Helm,
  Terraform and multi-cloud abstraction are over-engineering for a product with
  no customers, one 4-core dev VM, no CI, no registry and no auth — SR-010,
  SR-011, SR-012 and SR-013 all drop to `P3`. **Deferred, not rejected**; nothing
  was deleted. Re-entry trigger: a second host, a Kubernetes target, or a second
  cloud actually being adopted. **SR-014** (pin worker CPU sets portably) was
  pulled **out** of EPIC A into **EPIC E at `P1`** — its `taskset` selector lives
  in the very `cloud-init.yaml` whose remaining defect (`:49`, the hard-coded
  16-core gate) still stops it starting on the 4-core VM, so
  moving it into the container entrypoint is a correctness fix in shipped code,
  not portability speculation.
- **Staying on the Visual Studio Enterprise subscription — DEFERRED** (~$150/mo
  of credit), but **still a launch blocker (SR-002)**: VS Enterprise is
  dev/test-only under Microsoft's terms, so move off it before the first customer.
- **First market: self-serve developers, anywhere. No data-residency guarantee** —
  the public position is that we do not offer data residency (SR-062, SR-060).
- **NOTSOFAR-1 IS in the fine-tuning corpus — and it blocks nothing. SR-006 is
  CLOSED (2026-08-20).** The earlier position — that it was absent — was an
  owner assumption and it was **refuted**: the owner read the fine-tuning manifest on
  2026-08-20 and found NOTSOFAR-1 at weight 6 (`se_dicon_ml_v1.yaml:53-54`, in
  the DiCoNe training tree **outside this repo** — his read, not an agent
  verification here). NOTSOFAR-1 is **CC BY 4.0** (dataset `DATA_LICENSE` and
  the `LICENSE.txt` shipped with the data on HF), so commercial use is permitted
  and what is owed is **attribution**. `NOTICE` §4 ships it; the
  `Adnan256/SE-DiCoN-en` **model card does not yet — SR-084, the only residual
  licensing obligation**. **Owner direction, 2026-08-20: licensing is not a
  launch blocker and corpus/model licence questions are not to be investigated
  further — do not reopen this.** ([`LICENSING.md`](LICENSING.md) §6.)
- **Licensing otherwise resolved (SR-001).** Both NVIDIA checkpoints are under
  the NVIDIA Open Model License — royalty-free commercial use, sale and service
  hosting, no user or revenue cap, no ownership of outputs; FDDT/enrollment and
  NeMo are Apache-2.0. What is owed is **attribution, not permission**.

## The container image now runs as a service — and production's run command does not

**SR-004's smoke-test half is DONE (Slurm job `2509`, `node01`, 2026-08-20,
elapsed 00:01:25, all 10 gates true).** `slurm/smoke_container.sbatch` restores
`dicon-serve-2457.oci.tar`, starts `dicon-serve-api` from it against the
**Intel** int8 artifact (state SHA-256 `60b2ea76…`) and the real Sortformer
checkpoint, reaches `/ready`, serves `/v1/metadata` (`protocol_version 1.0`,
`service_version 1.1.0`), and gets **two non-empty finals for two separated
speakers** back over a real WebSocket from a 32.79 s MT clip —
`reason=end_of_stream`, `audio_seconds=32.789875`, zero errors, zero `[gap]`
markers, clean SIGTERM exit 0. The client runs on the **host**, because
`scripts/` is not in the production target, which makes it the better proof.

Read that narrowly. It is a **functional** proof: the clip is 32.79 s, so the
job records no RTF, lag or capacity number at all, and it says nothing about
**accuracy** (no reference, no cpWER — **SR-070**, P0, open). It ran
**`--user 0`**, because this cluster has no `/etc/subuid` range, so the image's
`USER 1000` is still unexercised.

**The finding that matters most: `deploy/azure/cloud-init.yaml`'s `docker run`
would not have started.** A second, non-gating arm reproduced production's
`--read-only --tmpfs /tmp:rw,noexec,nosuid,size=256m` and the worker died during
model load — numba cannot write its in-tree cache beside
`librosa/core/notation.py` when `site-packages` is read-only, so the NeMo mel
preprocessor fails to instantiate and uvicorn exits. Container exit code 3,
`/ready` never reached. **Both that and the 256 MB-`/tmp`-vs-471 MB-`.nemo`
defect behind it were fixed under SR-085** (job `2600`, 17/17 gates):
`NUMBA_CACHE_DIR=/tmp/numba-cache`, `MPLCONFIGDIR=/tmp/matplotlib`, tmpfs
`mode=1777,size=768m`, `--read-only` kept. Worth remembering from that work: a
**build-time numba warm-up does not work** — with a fully populated
`__pycache__` present, numba still raised, because the cache locator is chosen
before any read/write distinction exists. Evidence in `OPEN_ITEMS.md` and
`DECISIONS.md`.

**What is still open under SR-004:** CI, a registry push, a digest-pinned
deploy (all needing the private GitHub repo that does not exist), byte
reproducibility, hash-pinning, and running as UID 1000. **SR-014 now joins that
list as a hard precondition for any real deploy** — a digest-pinned deploy that
will not boot is not a deploy.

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
  unset**. It is safe today **only because the NSG opens nothing but SSH** — and
  that is the whole mechanism. It does **not** bind loopback, whatever this file
  used to say: `server.py:66` defaults `DICON_HOST` to **`0.0.0.0`**, and
  `deploy/azure/cloud-init.yaml:50` runs `--network host` without setting
  `DICON_HOST`, so on `sr-mt-01` the service listens on `0.0.0.0:8000` with a
  single packet-filter rule between it and the internet. Opening the port would
  publish an open, unauthenticated transcription service. Reach it with
  `ssh -L 8000:127.0.0.1:8000`. (`slurm/smoke_container.sbatch` sets
  `DICON_HOST=127.0.0.1` explicitly — deliberately stricter than production.)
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
and [`DECISIONS.md`](DECISIONS.md). These shape design; per the SR-008
quote-freeze above they are **not** publishable — un-deferring SR-008 did not
change that, only completing it will.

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
