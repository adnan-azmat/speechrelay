# Working journal

A chronological record: what was done on a given day, and what it left open.
Newest entry first.

This is deliberately **not** `HANDOFF.md`. That file is a current-state
snapshot and gets rewritten; this one is append-only history and entries are
never edited to match later understanding. If a later day proves an entry
wrong, the correction goes in the later entry.

---

## 2026-08-21 (later) — SR-008, and the VM is gone

**The capacity measurement landed, and the answer is "no".** `sr-bench-16`
(`Standard_F16als_v6`, centralindia, AMD EPYC 9V74, 16 cores, SMT off,
**$0.6260/hr** confirmed against the Azure retail price API), venv not
container, published AMD artifact verified `sha256sum -c` exit 0, 25 arms, every
one verified at **120.0 s**. Full record `AZURE_VALIDATION.md` §16; raw JSON in
`sr008-20260821/`. **VM created, used and deleted the same day** — VM, disk,
NIC, public IP and NSG all removed, quota back to 4/20, `sr-mt-01` untouched and
still deallocated. Total spend ~**$1.10**.

**Density is not a lever.** 8 MT sessions per 16-core host as eight 2-core
workers, against 2 on the 4-core host: **one session per two physical cores**,
identical at both sizes. **$0.078/MT-session-hour vs the 4-core $0.079** — unit
cost is flat with host size. §13's "12 MT per host" is wrong by 3x; that layout
diverges at 8 and collapses at 12.

**TS is not 3x MT.** Same 8 sessions at the same layout, same $0.078, on a
*cleaner* lag curve than MT (slope 0.0015 vs 0.0035). A product assumption that
had been driving pricing plans is now contradicted by measurement.

**Two process notes worth keeping.**

*The truncation trap was live.* `benchmark_service.py:_load_pcm` truncates
(`audio[:int(seconds*rate)]`) and does not loop, so `--seconds 120` against the
32.79 s clip would have silently produced a 33 s session reported as a long one
— reproducing the exact 12-second-arm error inside the ticket created to fix it.
A 150 s stream was built specifically to avoid it, and every arm now carries its
own `audio_seconds_per_session` as proof.

*RSS nearly produced a false finding.* Summed RSS at `8x2` read 25.9 GB of
31 GB, which looks like RAM about to bind and would have overturned the recorded
"cores bind, RAM never does". True `Pss` from `/proc/*/smaps_rollup` is
**16.22 GB** — RSS double-counts the shared mmap'd artifact across workers. The
invariant survives. `AZURE_VALIDATION.md:681` already documented this trap; it
was still nearly walked into.

**Also found, unlooked-for: there is no graceful degradation.** At the overload
boundary a worker drops every session it holds (WebSocket 1011) rather than
slowing. `rejected = 0` on every collapsed arm — sessions were admitted and then
failed, not refused. Co-tenants are unaffected, so isolation works. Filed as
**SR-090** (`P1`).

**The quote-freeze partially lifts.** Publishable: the 8-session MT and TS
figures at `8x2`, the $0.078 rate, the linear-scaling rule. Still frozen: §7/§13
entirely, anything beyond 120 s, any 4-speaker figure (all audio was
two-speaker), any accuracy claim on the AMD bytes (SR-070 open), reserved
pricing, and any other SKU, region or fleet number. Detail in `DECISIONS.md`.

---

## 2026-08-21

**SR-014 and SR-086 — CPU pinning moved into the image, cache redirections baked
in.** Commits `3301085`, `263516b`, `310a213`, `74f37ed`. Build job **2733**
(five gates, `complete` derived), smoke jobs **2734** and **2735** (21 gates
each). Fast tier 128 → **153 collected, 140 passed / 13 skipped**;
`tests/test_cpuset.py` is the first test coverage the deployment surface has
ever had.

**The finding that shaped the design, and it was nearly missed.** `import torch`
under the image's own baked `OMP_PROC_BIND=close` collapses the process
affinity mask to a single CPU, unrecoverably — measured directly:
`pre=[0,1,2,3] → post=[0]` with the flag set, unchanged without it. Because
`server.py:9` imports the pipeline at module scope, the obvious implementation
(pin inside `server.main()`) would have read one CPU, pinned to one core and set
threads to 1 — and a 1-core worker was measured at 28.36 s lag p99 with dropped
connections. The obvious design was a service-destroying bug that a 32.79 s
smoke clip would not have caught.

**It was already known and never written down.**
`scripts/diagnose_asr_batch.py:422` carries a comment describing the same
collapse. It lived in a script, never reached `DECISIONS.md`, and so was not
where a design would find it. That is the process failure worth remembering from
today, more than the fix itself. Now recorded in `DECISIONS.md`.

**Confirmed live, unexpectedly.** Both smoke arms logged
`allowed=[0..15], available_cores=16, width=16` while the same worker's
`/v1/metadata` reported `cpu.n_cpus: 56` — `sched_getaffinity` saw the cgroup
cpuset, anything topology-derived saw the host. That reproduces job 2725's
finding inside a running container. Real `core_id`s also turned out not to be
dense (gaps at 7 and 15); nothing assumed density, but the fixtures were more
benign than the hardware.

**Also:** the in-image skip count rose 13 → 15 because the two live-pinning
tests skip inside the image — pytest imports torch during collection, so the
mask has already collapsed. The image reproduces SR-014's own trap in its own
test run. `main.bicep` gained a `workerCores` parameter (`@minValue(2)`), which
the brief had not anticipated: `cloud-init.yaml` uses placeholder substitution,
so parameterising the worker width required a fifth `replace()`.

**Build 2733 supersedes 2457** as the authoritative image; 2457 stays named as
the previous one. `LICENSING.md:113` said the `NOTICE` edit would be picked up
"on the next build" — this was that build, and it was verified by unpacking the
layer rather than asserted.

**Left open.** The SMT-collapsing branch is exercised by unit tests alone (every
cluster node and every AMD `Fasv6`/`Fasv7` is SMT-off). `docker --cpuset-cpus`
on cgroup v2 stays unproven — the smoke run narrowed the mask via Slurm's own
cgroup, same code path, different imposer. `USER 1000` is still unexercised.
And **the performance question is not answered**: a 32.79 s clip cannot confirm
the latency profile survived pinning. That is SR-008's ≥120 s arms, which must
now be run with this entrypoint in place. Next ticket is SR-008 — and
provisioning its 16-core host is billable and needs the owner.

---

## 2026-08-20

### Corrections to the 2026-08-19 entry

**SR-006 — the NOTSOFAR-1 assumption below is WRONG and is withdrawn.** The
2026-08-19 entry records the owner decision to work on the assumption that
NOTSOFAR-1 was *not* in the SE-DiCoN-en fine-tuning corpus. The owner read the
fine-tuning manifest today: **NOTSOFAR-1 is in it, at weight 6**, at
`se_dicon_ml_v1.yaml:53-54` — a file in the DiCoNe training tree outside this
repository, so the read is his, not an agent verification here.

It blocks nothing. **NOTSOFAR-1 is CC BY 4.0**, verified from the dataset's
`DATA_LICENSE` and the `LICENSE.txt` shipped with the data on Hugging Face, so
commercial use is permitted and what is owed is **attribution**. SR-006 is
**DONE**. `NOTICE` gained a §4 attributing the dataset; the Hugging Face model
card for `Adnan256/SE-DiCoN-en` does **not** carry it yet — new ticket
**SR-084**, the only residual licensing obligation. **Owner direction: licensing
is not a launch blocker and corpus/model licence questions are not to be
investigated further.**

**Artifact storage — "nothing created yet" below is superseded.** SR-005
published on 2026-08-19 to `speechrelayartifacts` / `models` /
`dicon-serve/2026-08-19-amd64`, 8 blobs / 1,588,535,117 B, verified by a
managed-identity download on `sr-mt-01` (all 7 `SHA256SUMS` entries, exit 0).
`DEPLOYMENT.md` §9.

**"No `/models` artifact is available to mount" below is superseded** by the
same publication. The image entrypoint has still never executed — SR-004's
smoke test is unmet and now unblocked.

Docs-only day: five commits (`6975cdb` … `6544310`) folded the artifact
publication into the record, and one more carries the corrections above. No
code, tests or configuration changed. Fast tier re-run to confirm that:
**115 passed / 13 skipped** (128 collected), 156 s on a busy login node.

---

## 2026-08-19

### Done

**SR-080 — repo conventions for agents. Done.** `CLAUDE.md` written: what the
service is, repo layout, the fast-tier command, the nine measured invariants,
the measurement discipline (>= 120 s sessions, flat lag, never extrapolate
capacity), which doc is authoritative for what, and the security/cost rules.
Six subagent definitions added under `.claude/agents/` — investigator,
implementer, reviewer, benchmark-reviewer, security-reviewer, docs-handoff.
`BACKLOG.md` still reads `TODO` for SR-080; the status line was not updated.

**SR-007 — LICENSE and NOTICE. Done and verified in the image.** Root
`LICENSE` (Apache-2.0, Copyright 2026 Adnan) and root `NOTICE` (TS-ASR-Whisper
and NeMo attribution with the modified files named, plus the NVIDIA Open Model
License line for both checkpoints and for SE-DiCoN-en as a Derivative Model).
`docker/Dockerfile` copies both to `/usr/share/doc/dicon-serve/`. Verified
inside the built image on Slurm build job **2453**, and again in job **2457**,
in both the `production` and `development` targets. `LICENSING.md` §7 updated
to record all three items done.

**SR-004a — container build. Partially done.** The image builds on Slurm, and
the build is now gated rather than self-asserting. Sequence today: jobs 2451,
2452 and 2453 built successfully but from a Dockerfile that predates the
licence `COPY`, the `.dockerignore` fix and the NeMo-layer index revert; job
**2456 FAILED**, rejected by the new build-context hygiene gate — the worked
example that the gate is not decorative; job **2457** is the authoritative
build.

Job 2457 (node01, elapsed 00:04:52): amd64, 2,357,684,848 B (2.196 GiB), 13
layers, digest `sha256:10b923ba168c6ab2…`, production 220 s / development
+37 s, import check `1.1.0 2.6.0+cpu x86_64`, fast tier in-image 111 passed /
13 skipped, **188 of 188** constraint pins matched with 0 mismatched and 0
absent, 0 `__pycache__` under `/opt/dicon_serve`, all five gates true.
Evidence:
`/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/image_build/sr004a-final-20260819/`
(rejected job 2456 preserved under `rejected-2456/`). **The 2451/2452/2453
figures are superseded and must not be quoted** — including the 274 s /
2.197 GiB / 12-layer numbers that circulated earlier today.

An independent review of the first cut found four blocking defects:
non-recursive `.dockerignore` patterns baking host bytecode (cpython-311 and
cpython-39 among it) into the image and making the digest depend on the
builder's working tree; a script that computed constraint drift and then wrote
`"complete": true` and exited 0 anyway; a rootless preflight that tested PATH
presence instead of capability; and inaccurate doc claims (an image-record
count, an over-broad NFS-hang generalisation, an anachronistic root cause for
Slurm jobs 617766-617784). The committed tree contains fixes for all four and
job 2457 exercises the new gates — but **the fixes have not been
independently re-reviewed**; the review predates them.

**Restore point created.** The working tree had accumulated everything above
plus the untracked licensing and Azure-validation records with no commit
behind it. Eight commits on `perf/engine-efficiency`, no push, no remote.

### Owner decisions taken today

- **Artifact storage: Azure Blob, `centralindia`.** Nothing created yet;
  publishing the versioned prefix is SR-005.
- **SR-008 capacity re-measurement is DEFERRED.** Consequence, and it binds:
  **no capacity figure and no price figure may be quoted to anyone.** The
  existing density numbers come from 12-second benchmark arms and are not
  trustworthy.
- **First market: self-serve developers.** No data-residency guarantee is
  offered at launch.
- **NOTSOFAR-1 is ASSUMED not to be in the fine-tuning corpus.** This is an
  owner assumption, explicitly **not** a verified finding. SR-006 (confirm the
  fine-tuning corpus provenance against the DiCoNe training manifests) stays
  open and is still the only licensing item that can block launch.

### Still open

- **The image has never been run as a service.** No `/models` artifact is
  available to mount, so nothing has started the app, opened a WebSocket, or
  transcribed anything from this image. SR-004's smoke-test criterion is
  unmet, and so is "pushes by digest to a registry".
- The image is not byte-reproducible (no `SOURCE_DATE_EPOCH`-style
  normalisation; a single-mapping build diverges from a subuid-capable one in
  two ownership places).
- Nothing is hash-pinned: `--require-hashes` is unused and `==` pins do not
  constrain which *file* a version resolves to across two indexes.
- No cause is asserted for Slurm jobs 617766-617784; the accounting records
  are purged.
- `docs/OPEN_ITEMS.md` still says the attribution notices "are not shipped
  yet" — stale as of SR-007, left as found.
- `BACKLOG.md` statuses lag the tree: SR-007 and SR-080 both still read
  `TODO`.

### Documentation reconciliation, later the same day

An independent verification pass checked the docs against the built image and
the repository and found four confirmed-false claims. All are now corrected in
place; nothing above this heading was edited, per this file's rule.

- `OPEN_ITEMS.md` said the NVIDIA and Apache attribution notices "are not
  shipped yet" and told the reader to withhold publication until they existed.
  **False** — layer 12 of the job-2457 OCI archive carries
  `usr/share/doc/dicon-serve/LICENSE` and `.../NOTICE`. It also contradicted the
  job-2457 record 120 lines above it. Corrected; the SR-007 precondition on
  publishing is satisfied.
- `CLAUDE.md`, `BACKLOG.md` and `HANDOFF.md` each still said the container had
  never built. **False** since job 2457, and contradicted by
  `AZURE_VALIDATION.md:347`. All three corrected, and the "cluster denied
  rootless Podman six ways" framing withdrawn — the failures were on compute
  nodes and the cause of jobs 617766-617784 remains unverifiable.
- `BACKLOG.md` statuses reconciled: SR-080 and SR-007 to `DONE`, SR-033 to
  `BLOCKED`, and SR-004 split into **SR-004a** (build and verify, done) and the
  honest remainder (no service smoke test, no CI, no registry, no remote, not
  byte-reproducible, nothing hash-pinned, never run as UID 1000, one build host).
- `CLAUDE.md` and `.claude/agents/security-reviewer.md` both pointed the
  "set auth before opening a port" rule at SR-021; per `BACKLOG.md` that work is
  **SR-020** (SR-021 is key issuance). Corrected in both.

Two new low-severity gaps were found in `slurm/build_container.sbatch` and
recorded in `OPEN_ITEMS.md` **without being fixed** (this pass was documentation
only): no gate reads `packages_not_in_constraints`, so a newly-pulled unpinned
transitive dependency would pass all five gates silently; and the `tool_caps`
assignment at line 92 dies under `set -e -o pipefail` on a host without
`libcap`, before `PREFLIGHT_FATAL` can explain why — fails closed, but mutely.

The owner decisions listed above were written into `DECISIONS.md` (a new
*Owner decisions* section), `LICENSING.md` §6 and the affected tickets.
`HANDOFF.md` was rewritten as a current-state snapshot rather than a paste-in
prompt.

Two entries in *Still open* above are closed by this pass: `OPEN_ITEMS.md` no
longer says the notices are unshipped, and the `BACKLOG.md` statuses no longer
lag. The rest of *Still open* stands unchanged. One owner decision missing from
the list above is also now recorded: **staying on the Visual Studio Enterprise
subscription is DEFERRED** (~$150/month of credit) while remaining a launch
blocker under SR-002.
