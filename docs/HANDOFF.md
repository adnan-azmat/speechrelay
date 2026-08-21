# SpeechRelay — current-state handoff

Current state, for a session starting with no prior context. **Not a diary** —
chronology is in [`JOURNAL.md`](JOURNAL.md), settled reasoning in
[`DECISIONS.md`](DECISIONS.md). The ticket queue is **GitHub Issues**
(<https://github.com/adnan-azmat/speechrelay/issues> — `gh issue list --label P0
--state open`); [`BACKLOG.md`](BACKLOG.md) is now only an SR-number-to-issue
index. Read the queue first, then this, then say which issue you are taking and
why before writing anything.

---

## Take this ticket next

**The open `P0` queue, 2026-08-22** (`gh issue list --label P0 --state open`):

| issue | ticket | what |
|---|---|---|
| **#60** | SR-092 | **no supported way to deliver an auth credential** — hard precondition for opening TCP/8000 |
| #47 | SR-061 | data retention and deletion |
| #46 | SR-060 | privacy policy, ToS, DPA |
| #12 | SR-004 | remnants — CI, registry push, digest-pinned deploy, byte reproducibility, hash pinning, UID 1000 |
| #10 | SR-003 | raise regional vCPU quota — **deferred by owner** |
| #9 | SR-002 | move off VS Enterprise — **deferred by owner** |

**Recommended: #60 (SR-092).** SR-020 built the fence; #60 is the one thing
standing between that and a reachable, authenticated endpoint — the docs now
tell operators to set `DICON_AUTH_HEADER` before opening a port, and nothing in
the deployment path can deliver one. With SR-002/SR-003 deferred and #46/#47
being legal drafting rather than engineering, it is also the only open `P0` that
unblocks other work (SR-021 key issuance, SR-040 TLS, the rest of EPIC B).
**A recommendation, not a decision** — say which issue you are taking before you
write anything.

### Security posture: the fence holds, the lock does not exist yet

That is an adversarial security review's summary of the state after SR-020, and
it is the sentence to carry into any conversation about exposing this service.

**What holds.** A non-loopback bind with no credential **refuses to start**
before the app is built, so no model loads and no socket opens; the review could
not bypass that fence with 41 hostile inputs, confirmed `main()` is the only
entry point, and confirmed the 401 reaches the wire.

**What does not exist.** `_authorize()` is still **one shared static secret**.
There is no issuance, rotation or revocation (**SR-021**, #21), **no supported
way to deliver a credential to a deployed host at all** (**SR-092**, #60), and
**no TLS** — `main.bicep:136` is plain TCP/8000 (**SR-040**, #31).

**Nothing was exposed.** No port was opened and no NSG touched. `main.bicep`'s
TCP/8000 rule is still restricted to `ingressSourcePrefix` (default
`10.42.2.0/24`, private) and the template has still **never been deployed**.
`cloud-init.yaml` sets no `DICON_HOST`, so it would now bind loopback and be
unreachable from its peer subnet rather than silently open — the safe failure.
Whoever opens the port needs `DICON_HOST=0.0.0.0` **and** `DICON_AUTH_HEADER`
together, or the worker refuses to start.

**Quoting rule: the quote-freeze is PARTIAL.** Publishable: the 8-session MT/TS
figures at `8x2`, **$0.078/MT-session-hour**, the one-session-per-two-cores
rule, and the **single-speaker ASR** accuracy result on the AMD bytes with its
diarizer-bypass caveat attached. **Still frozen:** `AZURE_VALIDATION.md` §7/§13
entirely, anything beyond 120 s, any **4-speaker** figure, any **MT/TS**
accuracy claim on AMD, reserved pricing, any other SKU/region/fleet number.
`DECISIONS.md` states the split precisely — read it before quoting anything.

**Owner directions — do not re-litigate.**

- **2026-08-22:** **SR-091 (#59) stays `P1`**, not `P0`. Asked and decided — MT
  and TS accuracy on AMD being ungated blocks *quoting* an MT/TS number, which
  the freeze already forbids, not serving.
- **2026-08-22:** **SR-020 closes as scoped** (in-process enforcement) rather
  than staying open pending credential delivery; that gap is **#60**.
- **2026-08-21:** stay on **VS Enterprise** for now (SR-002 deferred); **no
  regional vCPU quota raise** (SR-003 deferred); autoscaling and fleet work come
  **last**; licensing is closed and corpus/model licence questions are **not to
  be investigated further**.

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
  **`perf/engine-efficiency`**, **HEAD `6970560`** (SR-020), **tree clean, all
  pushed**. Verify with `git status` and `git log --oneline -5` rather than
  trusting this line.
- **Remote: `origin` → `https://github.com/adnan-azmat/speechrelay`** (private,
  created 2026-08-21, default branch `perf/engine-efficiency`). Only that branch
  is pushed; `se_dicon_en`, `spike/cow-lanes` and `spike/per-token-quant` are
  still local-only. **Keep it private** and keep secrets out of history — the HF
  token and any Azure subscription/tenant ID.
- `gh` is authenticated as `adnan-azmat`, scopes `gist, read:org, repo,
  workflow, write:packages` — granted 2026-08-19, verified with `gh auth status`.
  `repo` is enough to create the private repo and push; `write:packages` covers
  GHCR. No scope work is outstanding.

## Done, with evidence

- **SR-080 — repo conventions for agents.** `ca1382f`. `CLAUDE.md` at the root
  plus six subagent definitions under `.claude/agents/`.
- **SR-007 — LICENSE and NOTICE.** `721ed10`. Apache-2.0 `LICENSE` and a `NOTICE`
  naming TS-ASR-Whisper, NeMo and the NVIDIA Open Model License line. Shipped in
  the repo **and verified inside the image**: the licence layer
  (`baee3af592f3…`) of `dicon-serve-2733.oci.tar` holds
  `usr/share/doc/dicon-serve/LICENSE` and `.../NOTICE`, and that `NOTICE` now
  carries the NOTSOFAR-1 §4 attribution the job-2457 image predated. The licence
  precondition on publishing an image or source package is satisfied.
- **SR-004a — the container image builds.** `7e3ad8a`. Authoritative build:
  **Slurm job 2733** (`node01`, 2026-08-21, 00:04:30) — amd64,
  **2,357,747,514 B / 2.196 GiB, 13 layers**, production 221 s, digest
  `sha256:7b2ffee9e78a7f05…`, import check `1.1.0 2.6.0+cpu x86_64`, in-image
  fast tier **138 passed / 15 skipped**, **188/188** constraint pins matched,
  **all five gates true** with `complete` derived from the gates, not asserted.
  It supersedes job **2457** (2026-08-19), which stays named as the previous
  authoritative build; SR-014/SR-086 changed the `ENV` block and the
  console-script target. Job 2456 was rejected by the build-context hygiene gate
  — the gate is not decorative.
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
  `DEPLOYMENT.md` §9, which also carries the caveats: these bytes are
  accuracy-gated on AMD for the **single-speaker ASR path only** (SR-070; MT/TS
  still ungated, **SR-091**, #59), the prefix predates
  `fe5884c` so 2 of its 7 `SHA256SUMS` lines can no longer be reproduced by
  rebuild, and "immutable" is convention, not a storage policy.

- **SR-070 — the published AMD artifact is accuracy-gated, for the
  single-speaker ASR path.** Issue #50 closed 2026-08-21. Its founding premise
  was withdrawn first (`8bad75a`): `AZURE_VALIDATION.md` §5's "AMD is materially
  worse" compared the AMD run against the README's *runtime `--quantize`*
  output, not an artifact run. Both arms then ran one protocol — full 2,620-cut
  LibriSpeechMix test-clean 1-mix, `batch_rows 2`, 16 threads, margin +0.10 pp.
  **Intel baseline** job `2794`, `60b2ea76…`, **2.6621% cpWER**; **AMD
  candidate**, the **published** bytes `32e7ef59…` on `sr-amd-01` (`F16als_v6`,
  EPYC 9V74), `SHA256SUMS` verified exit 0 on all 7 files first, **2.6828%**.
  **Every arm passes:** independent **+0.0207 pp, 95% CI [−0.0449, +0.0823]**;
  aligned +0.0094; stagger-4/-8 +0.0113; the composed serving config (Intel rows
  1 vs AMD rows 2) +0.0075. The §5 divergence is real and **symmetric** — 160 /
  2,620 texts differ, 120 discordant sessions, 84 words worse and 73 better on
  AMD, worst session −9 *in AMD's favour*; within-host batching divergence on
  Intel alone is larger. Cost ≈$1.55; VM, RG and role assignment deleted and
  verified gone. Record `ACCURACY.md` §8.
  **Three load-bearing caveats.** (1) The gate **bypasses the diarizer** — it
  hard-codes an all-target STNO and rejects multi-speaker cuts, so it certifies
  single-speaker cpWER through the int8 ASR only; **MT and TS on AMD remain
  ungated, SR-091 (#59)**, and MT/TS on Intel is unscored by this harness too.
  (2) It passes with **0.018 pp of margin** — never write "comfortably".
  (3) The honest N is **120**, not 2,620, and threads were 16 while production
  serves 2, where cpWER is unmeasured.

- **SR-008 — capacity is measured, and density is not a lever.** Issue #5,
  2026-08-21. `sr-bench-16` (`Standard_F16als_v6`, centralindia, AMD EPYC 9V74,
  16 cores SMT off, **$0.6260/hr** confirmed against the retail price API), venv
  not container, 25 arms, **every one verified at 120.0 s**. VM created, used
  and **deleted the same day**; ~$1.10, quota released, `sr-mt-01` untouched.
  **8 MT sessions per 16-core host** as **eight 2-core workers** (2.34 s lag
  p99, 81% CPU), and **8 TS** at the same layout on a flatter curve.
  **One session per two physical cores**, identical at 4 cores (2) and 16 (8) —
  scaling is linear. **$0.078/MT-session-hour** vs the 4-core host's $0.079, so
  a bigger host buys no discount. **§13's "12 MT per host" was wrong by 3x**,
  and **TS is not 3x MT** — same capacity, same price. Record
  `AZURE_VALIDATION.md` §16.

- **SR-020 — the fail-open default is closed.** Issue #20, commit `6970560`,
  2026-08-21. **Enforcement is in-process, not a gateway** — with no proxy
  anywhere, uvicorn faces the NIC and the worker *is* the edge; the reasoning
  and the three alternatives rejected are in `DECISIONS.md`. `DICON_HOST` now
  defaults to **`127.0.0.1`**, and a non-loopback bind with no
  `DICON_AUTH_HEADER` **raises before `build_app_from_env()`** — no model load,
  no socket. The escape hatch `DICON_AUTH_DISABLED` is deliberately **not named
  in the refusal text** and logs an `error`-level event on every start.
  `auth_configured` is in `/v1/metadata` and on `/metrics`, so an
  unauthenticated worker is externally readable. `/docs`, `/redoc`,
  `/openapi.json` and `/docs/oauth2-redirect` now **404** — they had been
  serving the whole route surface, `/v1/admin/drain` included, to anonymous
  callers. WebSocket rejection now sends a **real HTTP 401 handshake response**;
  the previous `close(4401)` was silently converted by uvicorn to a bare 403
  while `TestClient` showed 4401, so a test could pass while every real client
  saw something else. Drain requires the credential from **every** origin once
  one is configured, and uvicorn's default trust of `127.0.0.1` for forwarded
  headers is **off** unless peers are named. Fast tier **290 collected — 277
  passed / 13 skipped**. Protocol, knobs and operator steps are in `API.md`,
  `CONFIGURATION.md`, `DEPLOYMENT.md`, `TROUBLESHOOTING.md`,
  `deploy/azure/README.md` and `docker/README.md`.
  **This is the fence, not the lock** — see the security-posture section above
  before treating it as permission to expose anything.

**Any doc claiming the Dockerfile "has never built" is stale and wrong.** The
failures were on *compute nodes*, not everywhere; the "cluster denied rootless
Podman six ways" framing was wrong; and the cause of jobs `617766`-`617784` is
**unverifiable**, the accounting records are purged. See `OPEN_ITEMS.md`.

## Explicitly UNPROVEN — do not report any of this as done

The build and smoke-test halves of SR-004 are done. The rest is not:

- **`cloud-init.yaml` has never run end to end on any host.** Smoke job `2734`
  proves its `docker run` FLAGS, and SR-014 fixed its hard-coded core count, but
  the surrounding script is still unexecuted. Open: **SR-087** (#38, two workers
  per VM cannot be expressed — one port, one health signal) and **SR-088** (#39,
  the 16-core admission set is applied at any width).
- **There is no graceful degradation at the overload boundary — SR-090** (`P1`,
  #58, found by SR-008). Past capacity a worker drops **every** session it holds
  rather than slowing, and `rejected = 0` while it happens: sessions were
  admitted and then failed. Do not assume the measured 8-session ceiling
  degrades gently if it is exceeded.
- **Accuracy from the image is unmeasured.** The smoke jobs gate that a
  transcript comes back, not that it is right, and they served the **Intel**
  artifact.
- **Pinning's effect on latency is unmeasured.** A 32.79 s clip cannot show it.
  SR-008's >= 120 s arms, run with the new entrypoint, are where this is settled.
- **The SMT branch of the core selector is exercised by unit tests only** — every
  `defq` node is SMT-off and `Fasv6`/`Fasv7` ship SMT-disabled — and
  **`docker --cpuset-cpus` on cgroup v2 is unproven**: rootless podman here
  cannot enforce it, so the smoke run narrowed the mask via the Slurm step's own
  cgroup cpuset instead. Same code path, different imposer.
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
- **SR-008 capacity re-measurement: COMPLETE (2026-08-21).** Deferred 08-19,
  un-deferred 08-20 (the deferral had framed a *pricing* question as an
  operations one), measured and closed 08-21 on a 16-core host that was created,
  used and deleted the same day for ~$1.10. The rate **$0.6260/hr** is confirmed
  against the Azure retail price API — no longer an estimate.
  > ⚠️ **The quote-freeze is now PARTIAL, not lifted.** Publishable: **8 MT and
  > 8 TS sessions per 16-core host** at `8x2`, **$0.078/MT-session-hour**, and
  > the **one-session-per-two-physical-cores** rule. **Still frozen — quote
  > none of these:** anything in §7/§13 (12-second arms, superseded), any figure
  > beyond a **120 s** session, any **4-speaker** figure (all audio was
  > two-speaker), any **MT/TS** accuracy claim on the AMD bytes (SR-091 open —
  > the SR-070 gate covers the single-speaker ASR path only),
  > **reserved** pricing, and any other SKU, region, host size or fleet number.
  > `DECISIONS.md` carries the exact split — read it before quoting anything.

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

## The container image runs as a service, pinned, under production's flags

**Current authoritative smoke run: Slurm job `2734`** (`node01`, 2026-08-21,
00:01:37, **all 21 gates true**) against `dicon-serve-2733.oci.tar`, with a
bare-defaults re-run as job `2735`. Both arms — bare, and under production's
`--read-only` hardening plus its full `DICON_MAX_*` admission set — start the
service, transcribe, and shut down clean, and their transcript text is
**byte-identical**. Four of the 21 gates are SR-014's: the worker reports
`threads = 16`, equal to the whole-core count derived host-side from the Slurm
step's cpuset, and the entrypoint's pin-decision line is in both server logs.
The logged line reads `"allowed":[0,…,15],"available_cores":16` while the same
worker's `/v1/metadata` reports `cpu.n_cpus: 56` — in-container proof that
`sched_getaffinity` sees the cgroup cpuset and anything topology-derived does
not. SR-086 is proven subtractively in the same run: neither arm passes
`NUMBA_CACHE_DIR` or `MPLCONFIGDIR`, and the `--read-only` arm logged zero
writability markers.

The first run, which established the entrypoint works at all, was **job `2509`,
2026-08-20, all 10 gates true.** `slurm/smoke_container.sbatch` restored
`dicon-serve-2457.oci.tar`, started `dicon-serve-api` from it against the
**Intel** int8 artifact (state SHA-256 `60b2ea76…`) and the real Sortformer
checkpoint, reaches `/ready`, serves `/v1/metadata` (`protocol_version 1.0`,
`service_version 1.1.0`), and gets **two non-empty finals for two separated
speakers** back over a real WebSocket from a 32.79 s MT clip —
`reason=end_of_stream`, `audio_seconds=32.789875`, zero errors, zero `[gap]`
markers, clean SIGTERM exit 0. The client runs on the **host**, because
`scripts/` is not in the production target, which makes it the better proof.

Read that narrowly. It is a **functional** proof: the clip is 32.79 s, so the
job records no RTF, lag or capacity number at all, and it says nothing about
**accuracy** — no reference, no cpWER in that job (corpus accuracy is gated
separately under SR-070, `ACCURACY.md` §8). It ran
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

**What is still open under SR-004 (#12):** CI, a registry push, a digest-pinned
deploy, byte reproducibility, hash-pinning, and running as UID 1000. The private
GitHub repo those three needed now exists (see Repository state), so the
blocker on them is work, not access. SR-014 was on this list
as a hard precondition — a digest-pinned deploy that will not boot is not a
deploy — and is now closed.

## Hard constraints — violating these is a regression, not a tradeoff

- **Read [`DECISIONS.md`](DECISIONS.md) before changing any configuration
  default.** If you change a knob anyway, say what evidence overrides the
  recorded evidence.
- **Measurement discipline.** Sessions **≥ 120 s** for any capacity claim; lag
  must be **flat**, not merely small; **never extrapolate**, and measure the
  worker layout too; **never quote a number from a 12-second arm**; always say
  where a number came from and what it does not cover.
- **Never expose the service publicly without a credential**, and do not treat
  SR-020 as permission to — it fenced the hazard, it did not remove it.
  `_authorize()` is **still a complete no-op when `DICON_AUTH_HEADER` is
  unset**; what changed is that the worker will not *bind a routable address* in
  that state. On `sr-mt-01` the service listens on `127.0.0.1:8000` with the NSG
  as a second layer rather than the only one — reach it with
  `ssh -L 8000:127.0.0.1:8000`. Opening a port means setting `DICON_HOST` and
  `DICON_AUTH_HEADER` in the same change, and **nothing delivers a credential to
  a deployed host yet: SR-092, #60** (`OPEN_ITEMS.md`). Full posture in the
  security section above. (`slurm/smoke_container.sbatch` sets
  `DICON_HOST=127.0.0.1` explicitly; that is now the default rather than a
  correction.)
- **Never print the HF token or any Azure subscription/tenant ID.** Ask before
  creating billable cloud resources or exposing anything publicly.
- **Podman's default NFS graphroot under `/home3` hangs** on compute nodes. Use a
  node-local `--root`/`--runroot` under `$TMPDIR`; `/run/user/$UID` does not exist
  there. Never run checkpoint tests or benchmarks on a login node — use `slurm/`.
- **Test tier:** `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q`
  → **277 passed / 13 skipped = 290 collected**, 113 s on a cluster login node
  (measured 2026-08-21 on the SR-020 tree, now committed as `6970560`). Login-node
  runtime is variable — 65 s and 169 s were both seen on a 153-test tier the
  same day. That interpreter, not the base conda python (3.9, cannot import the
  stack). It must pass on every commit.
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
