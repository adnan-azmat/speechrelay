# Working journal

A chronological record: what was done on a given day, and what it left open.
Newest entry first.

This is deliberately **not** `HANDOFF.md`. That file is a current-state
snapshot and gets rewritten; this one is append-only history and entries are
never edited to match later understanding. If a later day proves an entry
wrong, the correction goes in the later entry.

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
