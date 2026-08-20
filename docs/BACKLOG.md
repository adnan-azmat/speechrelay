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
licence. **Commercial API serving is permitted.** SR-006 (corpus provenance) and
SR-007 (notices) are both now closed too; the only residual licensing work is
the model-card attribution in SR-084, which blocks nothing.

### SR-006 · Confirm the fine-tuning corpus provenance `P0` `DONE`
**DONE 2026-08-20 — and the assumption this ticket was built on was WRONG.**

*Finding.* The owner read the fine-tuning manifest on 2026-08-20:
**NOTSOFAR-1 IS in the SE-DiCoN-en fine-tuning corpus**, listed at weight 6 at
`se_dicon_ml_v1.yaml:53-54`. That file lives in the DiCoNe training tree,
**outside this repository**, so nothing here cites it; the read is the owner's
on that date, not an agent verification in this repo.

*What that overturns.* From 2026-08-19 this ticket carried an owner decision to
work on the assumption that NOTSOFAR-1 was **not** in the corpus. It was
labelled an assumption, and it was wrong. Reading the source refuted it. Recorded
plainly because the failure mode — a recollection propagating through six
documents until someone opened the file — is what to avoid.

*Verdict: commercial use is permitted.* **NOTSOFAR-1 is CC BY 4.0**, verified
from the dataset's `DATA_LICENSE` and the `LICENSE.txt` shipped with the data on
Hugging Face. So the obligation is **attribution, not permission**, and the
licensing risk that this ticket existed to size does not materialise.
`LICENSING.md` §6 records the finding, the evidence and the verdict, and no
longer describes itself as open.

*Residual.* Attribution in `NOTICE` §4 is shipped; the `Adnan256/SE-DiCoN-en`
model card attribution is **not** — that is **SR-084**.

**Owner direction, 2026-08-20: licensing is not a launch blocker, and corpus and
model licence questions are not to be investigated further. Do not reopen this.**
(`DECISIONS.md`, "Owner decisions — product and programme".)

### SR-007 · Ship LICENSE and NOTICE files `P1` `DONE`
Done 2026-08-19, commit `721ed10`. Root `LICENSE` is the verbatim Apache-2.0
text (Copyright 2026 Adnan); root `NOTICE` names TS-ASR-Whisper and NeMo with
the modified files listed, and carries the NVIDIA line
(`Licensed by NVIDIA Corporation under the NVIDIA Open Model License`) for both
checkpoints and for SE-DiCoN-en as a Derivative Model. `docker/Dockerfile`
copies both into the image at the documented path `/usr/share/doc/dicon-serve/`.
**Verified in the artefact, not asserted:** the licence layer of the job-2457
OCI archive contains `usr/share/doc/dicon-serve/LICENSE` and `.../NOTICE`, and
re-verified in the current authoritative build — layer `baee3af592f3…` of
`dicon-serve-2733.oci.tar` holds both, and that `NOTICE` now carries the
NOTSOFAR-1 §4 attribution the 2457 image predated. `LICENSING.md`
§7 records all three items done. The licence precondition on publishing an image
or source package is therefore satisfied.

### SR-084 · Attribute NOTSOFAR-1 on the SE-DiCoN-en model card `P1` `TODO`
Filed here beside SR-001/SR-006/SR-007 because it is the last open licensing
obligation, not because of its number.

NOTSOFAR-1 fed the SE-DiCoN-en fine-tune and is **CC BY 4.0** (SR-006), so
attribution is owed wherever the model is distributed. `NOTICE` §4 carries it in
the repository, and **as of build job `2733` the image carries it too** —
verified by unpacking the archive's licence layer. The **Hugging Face model card for
`Adnan256/SE-DiCoN-en` does not**, and that card is where a downstream user of
the weights actually looks. Not a blocker for building or serving; it is a real
licence condition and must not be silently dropped.

**Done when:** the `Adnan256/SE-DiCoN-en` card names the NOTSOFAR-1 Meeting
Transcription dataset, Microsoft, CC BY 4.0, with the licence URL, alongside the
existing NVIDIA Open Model License line; `LICENSING.md` §7 item 4 is marked done.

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

**Owner decision, 2026-08-20: UN-DEFERRED, scoped.** The 2026-08-19 deferral
framed this as an *operations* question — "no traffic, one VM, no autoscaling,
so re-measurement buys nothing today". **That framing was wrong.** It is a
**pricing** question, and pricing sits upstream of EPIC C (metering and billing)
and EPIC D (web presence): neither can be built on numbers nobody is allowed to
quote. The deferral is reversed because its rationale was misframed, not because
circumstances changed.

*Scope, deliberately narrower than the original ticket:* **one 16-core host**
(`F16als_v6`, `centralindia`), **MT and TS arms**, sessions of **at least
120 s**, worker widths swept **down to 2 cores**, and lag confirmed **FLAT, not
merely small**. The one question it must answer: **does density improve with
worker width** — does a 16-core host do materially more than 4x what the 4-core
host does? The 4-core measurement to beat is 2 MT sessions as 2x2-core workers,
2.29 s lag p99, flat, $0.079 per MT session-hour (`AZURE_VALIDATION.md` §15).

> 🚨 **UN-DEFERRING IS NOT APPROVAL TO PROVISION.** An `F16als_v6` is a
> **billable resource** and **the owner must be asked before it is created**.
> *Estimate, not a measurement:* at roughly 4x the `F4als_v6` rate of $0.157/hr,
> `F16als_v6` is on the order of **~$0.63/hr**, so a few hours of benchmarking is
> a few dollars. That number is an **estimate** and must be confirmed against
> actual Azure pricing before anyone quotes it. `az vm deallocate` stops billing;
> `az vm stop` does **not** — deallocate the moment the arms finish. (16 vCPU
> fits inside the current 20-vCPU regional cap; a second such host does not —
> SR-003.)

> ⚠️ **CONSEQUENCE, AND IT STILL BINDS: quote NO capacity figure and NO price
> figure to anyone — customer, investor, landing page or README — until this
> measurement actually lands.** Un-deferring the ticket does **not** lift the
> freeze. **Only completing it does.** Every existing sessions-per-host and
> cost-per-session-hour number in this repository descends from 12-second
> benchmark arms that hide accumulated lag. The only long-session measurement
> that exists is 2 MT sessions on the 4-core dev VM. Reversing the deferral does
> not promote the old numbers to usable; until the re-measurement is in hand
> there is still nothing publishable to say about capacity or price at all. See
> also SR-033.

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

**Owner decision, 2026-08-19: DEFERRED while there is no customer traffic** —
the subscription supplies roughly $150/month of credit and there is no reason to
give that up during Phase 1. **This does not stop being a launch blocker.** The
moment any customer traffic is served, running it on VS Enterprise is a terms
breach, so this must be closed before the first external user, not after.
**Done when:** a pay-as-you-go or CSP subscription exists, billing alerts are
set, and production resources live only there.

### SR-003 · Raise regional vCPU quota `P0` `TODO`
Current limit is **20 vCPU per region**. One `F16als_v6` is 16. Two are 32 —
over the cap. Request 100+ vCPU on `Standard Falsv6 Family` in the launch
region. Lead time is days, so file early.
**Done when:** quota is granted and verified with `az vm list-usage`.

### SR-004a · Build the container image on Slurm, gated `P0` `DONE`
Done 2026-08-19, commit `7e3ad8a`. **The claim that the Dockerfile "has never
built successfully anywhere" was false and is withdrawn** — it survived in this
file, `CLAUDE.md` and `HANDOFF.md` after the build already existed.

**Superseded as the authoritative build on 2026-08-21 by job `2733`**
(SR-014/SR-086 changed the `ENV` block and the console-script target). Job 2457
stays named here as the previous authoritative build and its figures stay
readable as history; quote `2733`'s. Job 2733: amd64, 2,357,747,514 B / 2.196
GiB, 13 layers, 221 s, 188/188 pins, 138 passed / 15 skipped in-image, all five
gates true, digest `sha256:7b2ffee9e78a7f05…`. Record in `OPEN_ITEMS.md`.

Authoritative build at the time: Slurm job **2457** on `node01`, elapsed 00:04:52. amd64,
2,357,684,848 B (2.196 GiB), **13 layers**, production build 220 s (development
+37 s from cache), manifest digest `sha256:10b923ba168c6ab2…`, import check
`1.1.0 2.6.0+cpu x86_64`, fast tier in-image **111 passed / 13 skipped**,
**188 of 188** constraint pins matched with 0 mismatched and 0 absent, 0
`__pycache__` under `/opt/dicon_serve`, **all five gates true**. `complete` in
`result.json` is derived from those gates, not asserted; job 2456 was rejected
by the build-context hygiene gate the same day, which is the worked proof the
gate is not decorative. Full record and the superseded 2451/2452/2453 figures:
`OPEN_ITEMS.md`.

Historical failures were on **compute nodes**, not everywhere. The old
"the cluster denied rootless Podman six ways" framing was wrong; the original
cause of jobs `617766`-`617784` is **unverifiable** because the Slurm accounting
records are purged.

### SR-004 · Publish and smoke-test the container image `P0` `TODO`
The build half is SR-004a, above, and it is done. **The service smoke test is
now also done** (see below). Everything else here is **not** done and must not
be reported as done:

- ~~**No service smoke test.**~~ **DONE.** The current authoritative run is
  Slurm job **`2734`** (2026-08-21, `node01`, 00:01:37, **all 21 gates true**)
  against `dicon-serve-2733.oci.tar`, re-confirmed with bare defaults by job
  **`2735`**. The first run, which established the entrypoint works at all, was
  **job `2509`, 2026-08-20, `node01`, elapsed 00:01:25, all 10 gates true**:
  `slurm/smoke_container.sbatch`
  restored `dicon-serve-2457.oci.tar` with `podman load`, started
  `dicon-serve-api` from it against the **Intel** int8 artifact (state SHA-256
  `60b2ea76…`, invariant 7 — the published Azure artifact is the AMD build and
  this cluster cannot fetch it) and the real Sortformer checkpoint, reached
  `/ready`, served `/v1/metadata` (`protocol_version 1.0`, `service_version
  1.1.0`), and returned **two non-empty `transcript.final` events for two
  separated speakers** over a real WebSocket from a 32.79 s MT clip, with
  `session.completed reason=end_of_stream audio_seconds=32.789875`, zero `error`
  events, zero `[gap]` markers and a clean SIGTERM shutdown (exit 0). Evidence:
  `/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/container_smoke/`.
  **It ran as `--user 0`** (this cluster has no `/etc/subuid` range, so rootless
  podman is in single-mapping mode), so it does **not** close the UID-1000 item
  below. It is a functional proof only: the clip is far under the 120 s that
  CLAUDE.md requires for any capacity claim, and it says nothing about accuracy.
  It also surfaced a **production-blocking finding about `--read-only`** —
  `OPEN_ITEMS.md`.
- **No CI.** Every build so far was a hand-submitted `sbatch`.
- **No registry push, no digest-pinned deploy.** There is no registry and no
  remote. The `gh` token does now carry `write:packages` (2026-08-19), so the
  blocker is the missing repo and registry, not the credential.
- **Not byte-reproducible.** No `SOURCE_DATE_EPOCH`-style normalisation; a
  single-mapping build diverges from a subuid-capable one in two ownership
  places (`OPEN_ITEMS.md`).
- **Nothing is hash-pinned.** `--require-hashes` is unused; `==` pins constrain
  the version, not the file, across two indexes.
- **Never run as UID 1000**, and built on exactly one host type. Job `2509`
  did not change this: it ran `--user 0` because rootless single mapping cannot
  start a container as an unmapped UID.

**Its remaining scope is now joined by SR-085 as a hard precondition for any
real deploy.** CI, registry push, digest-pinned deploy, byte reproducibility,
hash-pinning and UID 1000 are all still open here — and on top of them, the
production run command itself cannot start the service (**SR-085**, `P0`). A
digest-pinned deploy that will not boot is not a deploy.

**Done when:** CI builds the image, pushes it by digest to a registry, and a
smoke test starts the service from that digest and transcribes a real clip.
The last clause is now satisfied **from an OCI archive, not from a digest in a
registry** (job `2509`); the CI and registry clauses are still open.

### SR-085 · The production run command could not start the service `P0` `DONE`
Filed 2026-08-20, closed 2026-08-20 by smoke job **`2600`**, `node01`, **all 17
gates true**. `deploy/azure/cloud-init.yaml`'s hardened `docker run` had never
started the service and, as written, could not. Two of its three startup defects
are fixed here; read the scope note at the end before quoting this as closed.

*The defect, from smoke job `2509`, `node01`, arm 2.* Production's flags
(`--read-only --tmpfs /tmp:rw,noexec,nosuid,size=256m`) **never reached
`/ready`**; uvicorn logged `Application startup failed. Exiting.`

```
RuntimeError: cannot cache function '__o_fold': no locator available for file
'/usr/local/lib/python3.10/site-packages/librosa/core/notation.py'
→ hydra InstantiationException on AudioToMelSpectrogramPreprocessor
→ scheduler.py:206 RuntimeError: inference worker failed during startup
→ uvicorn: Application startup failed. Exiting.
```

*The fix — `--read-only` KEPT.* Two environment variables and one number in
`deploy/azure/cloud-init.yaml`'s `docker run`. No image rebuild, no change under
`dicon_serve/`. (The two environment variables moved into the image's `ENV`
under SR-086 on 2026-08-21 and are no longer passed by the run command; the
tmpfs number stays there.):

```
--tmpfs /tmp:rw,noexec,nosuid,mode=1777,size=768m
-e NUMBA_CACHE_DIR=/tmp/numba-cache
-e MPLCONFIGDIR=/tmp/matplotlib
```

`numba/core/caching.py:376-382` tries five locators in order.
`UserProvidedCacheLocator` is **first** and its only condition is a non-empty
`NUMBA_CACHE_DIR`; its cache path does not depend on the source file's
directory. The two that would otherwise apply both write-probe with
`tempfile.TemporaryFile`, and `site-packages` and `$HOME` are both read-only, so
`from_function` swallows the `OSError`, no locator remains, and numba **raises**.
Cost is ≈ zero: `import librosa.filters` measured 0.80 s cold vs 0.78 s warm,
because librosa's `cache=True` functions compile lazily. librosa is the only
`cache=True` surface in the image (11 files); NeMo has none, `warprnnt_numba`
uses plain `@jit`.

*A build-time `__pycache__` pre-warm was tested and REJECTED.* On a read-only
rig with a fully warmed cache and no env vars, the identical RuntimeError still
reproduces — the locator is chosen in `CacheImpl.__init__` before any read/write
distinction exists. It is a fix that silently does nothing. Do not retry it.

*The second defect — the 256 MB `/tmp` — was real and is fixed by `size=768m`.*
The extracted `sortformer.nemo` tree is **471,356,465 B = 449.5 MiB**. The
archive streams from the `:ro` mount and is not copied in, so it is not held
simultaneously; 768m leaves ~318 MiB headroom and `size=` is a cap, not a
reservation. **Do not shrink `--memory 6g`**: peak cgroup charge during the
diarizer restore is ≈ 3.94 GB (2.55 GB ASR resident + 0.45 GB tmpfs + 0.47 GB
`torch.load` heap + 0.47 GB Sortformer params). `mode=1777` is insurance for the
production `USER 1000` path, which has never run anywhere. `MPLCONFIGDIR` is
**cosmetic** — matplotlib already fell back to a tempdir successfully; it only
removes a warning and is not part of the fix.

*The smoke test now GATES on it.* `slurm/smoke_container.sbatch` was refactored
so both arms run through one `run_arm` function; arm 2 became a real production
arm carrying the hardening flags **plus production's full `DICON_MAX_*`
admission set**, which `COMMON_ENV` had omitted entirely, so the old arm proved
"production hardening flags", not production flags. Seven `prod_`-prefixed gate
keys were added alongside the three shared run-level gates; `complete` is still
derived once from `all(gates.values())`. The prod gate also asserts that
`server-prod.log` contains no `cannot cache function` and no `No space left on
device` / `Errno 28`. The `diagnostics.arm2_readonly_tmpfs` block was deleted —
it would have been a lie once the arm gated. Arm 1 keeps its unsuffixed
filenames so job `2509`'s layout stays referenceable.

*Result, job `2600`.* All 17 gates true. **No third failure appeared** — the
diarizer restore, RNNT decoder/joint, `warprnnt_numba`, FDDT fusion and
`malloc_trim` all ran clean under `--read-only`, which the source audit had
predicted but had not executed. The production arm's `transcript.final` text is
**byte-identical** to the unhardened arm's. `MPLCONFIGDIR` removed matplotlib's
warning; lhotse still warns it cannot create `/root/.lhotse/tools` (non-fatal,
as before). Output:
`/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/container_smoke/sr085-20260820/`.

*No performance figure is produced or quoted.* The clip is 32.79 s; SR-008's
freeze is in force. The startup numbers in `result.json` are labelled
diagnostics.

**SCOPE — what this does NOT close.** `cloud-init.yaml` had **three**
independent startup defects and this ticket fixed **two**. The third —
`test "$(awk -F, '{print NF}' <<<"$cpuset")" -eq 16`, which demanded exactly 16
whole cores and so could not start on the 4-core dev VM at all — was left to
**SR-014**, and SR-014 closed it on 2026-08-21. Only the run command's FLAGS are
proven; **`cloud-init.yaml` as a whole is still not proven end-to-end on any
host**, and no host has ever executed it. Both arms also ran `--user 0`, so
`USER 1000` remains unexercised (SR-004). Two further cloud-init defects are
open as SR-087 and SR-088.

*Security finding handed to `SR-020`, latent not live.* `main.bicep:24,75,78`
opens TCP/8000 from `ingressSourcePrefix` (default `10.42.2.0/24`, a private
range) while `server.py:66` binds `0.0.0.0` and `_authorize()` is a no-op
without `DICON_AUTH_HEADER`, so the template as written would put an
**unauthenticated** transcription service in front of a peer subnet. The
template has **never been deployed** — `sr-mt-01` runs pinned systemd workers,
not cloud-init — so this is latent, not a live exposure. Adding
`DICON_HOST=127.0.0.1` to the production run command was **considered and
rejected here**: the opened port is deliberate in the template, so binding
loopback would silently break its intended topology to make a sentence true.
That choice belongs to SR-020. The smoke test keeps `DICON_HOST=127.0.0.1` for
its own arms — a shared compute node must not carry an unauthenticated listener
— and records the divergence in `does_not_prove`.

### SR-086 · Bake the cache env vars into the Dockerfile `P2` `DONE`
Done 2026-08-21, folded into SR-014, which supplied the rebuild this ticket was
waiting for. `NUMBA_CACHE_DIR=/tmp/numba-cache` and `MPLCONFIGDIR=/tmp/matplotlib`
are now in `docker/Dockerfile`'s `ENV` block — placed after every pip layer, so
no pip layer's cache key changed and the layer count stayed at 13 — and removed
from `deploy/azure/cloud-init.yaml`, `compose.yaml` and the production arm of
`slurm/smoke_container.sbatch`.

**The proof is subtractive.** Smoke job `2734`'s production arm passes *no*
cache flags at all and still came up clean under `--read-only`, with zero
writability markers in its log. Passing them again would have masked a missing
`ENV`, so their absence is the only thing that tests the baked values. The
`prod_arm_flags` record in `result.json` was updated too, and a
`prod_arm_flags_deliberately_not_passed` key added, so the record cannot claim
flags that were not passed.

Build job `2733` (all five gates true) carries the change; the image grew
**62,666 B**.

### SR-005 · Publish the model artifact to object storage `P0` `DONE`
Build the int8 artifact **once**, publish with `SHA256SUMS` to a versioned,
immutable prefix. Per-host rebuilds are not byte-identical
(`AZURE_VALIDATION.md` §4), so one canonical artifact is mandatory.

**Owner decision, 2026-08-19: the target is Azure Blob Storage in
`centralindia`** — the same region as the dev VM `sr-mt-01`, so intra-region
egress to the VM is free. This unblocked the SR-004 service smoke test and
unblocks provisioning any additional host.
**Done when:** a versioned prefix exists and a fresh host can provision from it
with hash verification passing.

**DONE 2026-08-19.** Published the **AMD** artifact (state file SHA-256
`32e7ef59…`, the build `AZURE_VALIDATION.md`:113-118 records as reproduced
byte-identically on two AMD hosts) to `speechrelayartifacts` / `models` /
`dicon-serve/2026-08-19-amd64` — 8 blobs, 1,588,535,117 B. The Intel job
`617810` build was deliberately not published; every target host is AMD EPYC.
Full record in `DEPLOYMENT.md` §9.

*What the acceptance proof shows:* on `sr-mt-01`, into a fresh empty directory,
the prefix downloaded with the VM's system-assigned managed identity holding
only Blob Data Reader — no account key, no SAS — and `sha256sum -c SHA256SUMS`
returned OK for all 7 files, exit 0. So the storage, the RBAC path, the
prefix layout and the bytes are all good, and `sortformer.nemo` published
dereferenced (471,367,680 B) rather than as a symlink.

*What it does not show:* the service has still never started from these bytes.
No container was run, no model loaded, no WebSocket opened. That is **SR-004**,
which this now unblocks. It also does not prove the cloud-init path end to end —
only the `azcopy`+managed-identity download it depends on. It says nothing about
**accuracy**: these bytes are the AMD build, and the paired corpus accuracy gate
has never been run on AMD (**SR-070**, P0, open) — the one build that went
through the real network service was the Intel one, job `617815`. And the
artifact predates `fe5884c`, so it still carries the build host's username in
`manifest.json` and cluster paths in `model_config.yaml`, and 2 of its 7
`SHA256SUMS` lines can no longer be reproduced by rebuild.

---

## EPIC A — Cloud-agnostic serving

> **Owner decision, 2026-08-20: this epic is DEMOTED to `P3`.** Helm, Terraform
> and multi-cloud abstraction are over-engineering for a product with no
> customers, one 4-core dev VM, no CI, no registry and no authentication.
> Nothing here is reachable until there is a second host or a paying customer.
> **Re-entry trigger:** a second host, a Kubernetes target, or a second cloud
> actually being adopted. Nothing is deleted — this work is **deferred, not
> rejected**. (SR-014 was pulled out of this epic to EPIC E at `P1`; see there.)

### SR-010 · Abstract artifact fetch behind a storage interface `P3` `TODO`
`deploy/azure/cloud-init.yaml` hard-codes `azcopy` + Azure Blob + managed
identity. Replace with a small fetcher supporting S3-compatible, GCS and Azure
Blob, selected by URL scheme, with checksum verification built in.
**Done when:** the same image provisions from `s3://`, `gs://` and `az://`.

### SR-011 · Helm chart for the worker `P3` `TODO`
One worker pod per pinned CPU allocation. Readiness gate on `/ready`,
`PodDisruptionBudget`, `preStop` calling `/v1/admin/drain`, termination grace >
drain timeout. CPU manager static policy so pods get whole cores, not shares —
this workload is core-bound and CPU shares will destroy the latency profile.
**Done when:** `helm install` yields a serving worker on any conformant cluster.

### SR-012 · Terraform modules replacing Bicep `P3` `TODO`
Bicep is Azure-only. Provide Terraform for: network, node pool, registry,
object storage, ingress, DNS. Keep provider-specific detail in thin per-cloud
modules behind one interface. Retain `main.bicep` until parity is proven.
**Done when:** `terraform apply` stands up a working cluster on two clouds.

### SR-013 · Workload identity abstraction `P3` `TODO`
Azure managed identity, AWS IRSA and GCP Workload Identity all differ. Wrap
credential acquisition so the app never knows which cloud it is on.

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

### SR-033 · Pricing model `P1` `BLOCKED`
> ⚠️ **Blocked on SR-008, which was un-deferred and scoped on 2026-08-20 but
> is not yet measured. Until SR-008 is measured, NO price figure may be quoted
> to anyone.** Un-deferring did not lift the freeze; completing SR-008 will.
> The numbers below are
> recorded only so they are not re-derived; they descend from 12-second
> benchmark arms that hide accumulated lag and they are **not publishable**.

Superseded floor figures, do not quote: $0.052/MT-session-hour and
$0.157/TS-session-hour at pay-go, before gateway, storage, egress, support and
margin. The one long-session measurement that exists gives $0.079 per MT
session-hour on the 4-core dev VM — one host, one arm, not a pricing basis.
When SR-008 lands: price per audio-minute, reflect that TS costs ~3x MT, and
model gross margin at 30/60/90% utilisation, remembering idle pre-warmed workers
still bill.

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

### SR-014 · Pin worker CPU sets portably `P1` `DONE`
Done 2026-08-21. Build job **`2733`** (five gates true), smoke job **`2734`**
(**21 gates true**, four of them new), and a defaults re-run.

**The shape of the fix was forced by one measured fact.** Under the image's
baked `OMP_PROC_BIND=close`, `import torch` collapses the process affinity mask
to a single CPU and it cannot be widened again:

| environment | before `import torch` | after |
|---|---|---|
| `OMP_PROC_BIND=close OMP_PLACES=cores taskset -c 0-3` | `[0,1,2,3]` | **`[0]`** |
| `OMP_PROC_BIND` unset, `taskset -c 0-3` | `[0,1,2,3]` | `[0,1,2,3]` |

`server.py` imports torch at module scope, so pinning inside `server.main()`
would have read `{0}`, picked one core and built a **1-core worker** — measured
at 28.36 s lag p99 with dropped connections. Hence a separate torch-free
entry-point module, `dicon_serve/service/entrypoint.py`, which the
`dicon-serve-api` console script now targets. No `exec`, so PID 1,
`STOPSIGNAL SIGTERM`, uvicorn's handlers and the 45 s drain are untouched, and
`server:main` still works when called directly. Full record in `DECISIONS.md`.

`dicon_serve/service/cpuset.py` does the selection: allowance from
`os.sched_getaffinity`, topology from sysfs keyed on
`(physical_package_id, core_id)` — the pair, because `core_id` is unique only
within a package. No NUMA policy. Fails closed on a narrow allowance, on fewer
than 2 whole cores, and on unreadable topology; `DICON_CPU_PIN=off` is the
documented, non-silent bypass.

**`DICON_THREADS` stays the only width knob** — no `DICON_CPU_CORES` was added.
Every measured profile has threads == pinned whole cores, and the docs already
required them to agree; a second knob's only reachable effect is to let them
disagree. It also fixed a latent bug: `server.py` defaulted `threads` to 16
regardless of the allowance.

**cloud-init keeps its host-side `awk`, deliberately**, because `lscpu` inside a
container reports host topology and ignores the cgroup cpuset (job `2725`). Its
hard-coded `16` became a `__WORKER_CORES__` substitution from a new
`workerCores` bicep parameter (`@minValue(2)`), the fail-closed `test` is kept
against it, and a `>= 2` floor added. **`--cpuset-cpus` stays**: the entrypoint
can narrow within its allowance but cannot partition a host, so without a cpuset
two co-located workers would both pick cores `0..W-1` and collide.

*In-container confirmation.* Both smoke arms logged
`"allowed":[0,…,15],"available_cores":16,"width":16` while the same worker's
`/v1/metadata` reported `cpu.n_cpus: 56`. The selected `core_id`s were
non-contiguous (`0-6, 8-14, 16, 17`).

*New test coverage — the first the deployment surface has ever had.*
`tests/test_cpuset.py`, 25 tests on sysfs fixture directories: SMT-off,
SMT-on sibling collapse, dual-socket duplicate `core_id`, narrow allowance,
sub-floor allowance, missing/unparsable topology, non-contiguous allowance,
derived width, and a guard that neither new module imports torch. Fast tier:
**140 passed / 13 skipped** (was 115/13).

**What this does NOT establish.** The SMT branch is exercised by the unit tests
alone — every `defq` node is SMT-off and `Fasv6`/`Fasv7` ship SMT-disabled.
`docker --cpuset-cpus` on cgroup v2 stays unproven; rootless podman on this
cgroup-v1 cluster cannot enforce it, so the smoke run exercised the identical
code path with the mask imposed by the Slurm step instead. `USER 1000` remains
unexercised. And **the performance question is untouched**: a 32.79 s clip
cannot confirm the latency profile survived pinning — that belongs to SR-008's
>= 120 s arms, run with this entrypoint in place.

**Two cloud-init defects remain open**, filed below as SR-087 and SR-088.

### SR-087 · Express a 2x2-core worker layout in the Azure template `P2` `TODO`
Filed out of SR-014, 2026-08-21. `workerCores` now makes the worker width
configurable, but the **4-core VM's measured best layout is two 2-core workers,
and the template cannot express it.** `deploy/azure/main.bicep:121,135,205`
hard-code port **8000** — health probe, load-balancer rule and the
application-health extension all point at it — so there is exactly **one health
signal per VM** and one backend port. Two workers on one host need two ports,
two backend-pool memberships and two health signals.

Measured background (`AZURE_VALIDATION.md` §15): on the 4-core dev VM, one
4-core worker carried **1** MT session and two 2-core workers carried **2**.
Capacity is not extrapolable and `cloud-init.yaml` also assumes one container
per host (`--name dicon-serve`, one systemd unit).

**Done when:** the template can place N workers per VM with distinct ports and
per-worker health, or the option is explicitly rejected with a reason. Note the
SR-008 freeze: no capacity figure may be quoted while designing this.

### SR-088 · Scale the admission set with the worker width `P2` `TODO`
Filed out of SR-014, 2026-08-21. `deploy/azure/cloud-init.yaml:85-86` applies
the **16-core** admission set — `DICON_MAX_SESSIONS=4`, `DICON_MAX_ASR_ROWS=16`
— unchanged to whatever `workerCores` now says. On a 4-core VM, whose measured
capacity is 1-2 MT sessions, that admits four and degrades every stream instead
of returning a retryable overload.

SR-014 deliberately did not touch it: the *right* numbers per width are a
measurement, not an edit, and they are exactly what SR-008 is scoped to
produce. Until then the limits must be set by hand to match the SKU.

**Done when:** the admission set is derived from (or fail-closed checked
against) the worker width, using figures SR-008 measured. Not before.

### SR-089 · `README.md`'s container transcription example is wrong `P3` `TODO`
Filed out of SR-014, 2026-08-21; **pre-existing, not caused by it.**
`README.md:123-126` shows

```bash
podman run ... dicon-serve --wav /audio/meeting.wav --prequant-artifact ... --threads 16
```

but the image's `ENTRYPOINT` is `dicon-serve-api`, which reads **no argv**. Those
arguments are silently ignored and the command starts the **service** instead of
transcribing the file. It was equally wrong before SR-014 (the previous
entrypoint also ignored argv). Either point the example at
`--entrypoint dicon-serve`, or drop it and show the service invocation.

**Done when:** the example either works as written or is replaced by one that
does.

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
Audio is personal data. Publish policies before the first external user. Must
state the SR-062 position explicitly: **we do not offer data residency**, and
the first market is self-serve developers anywhere. Do not let a policy template
imply a residency guarantee we have not built.

### SR-061 · Data retention and deletion `P0` `TODO`
Decide and enforce what is stored and for how long. Note the enrollment cache
retains derived voice data — it defaults to off; keep it off unless policy
covers it. Provide a deletion path.

### SR-062 · Regional data residency `P1` `TODO`
India's DPDP Act and GDPR both bite here. Decide processing regions and say so
publicly.

**Owner decision, 2026-08-19 — current product position:** the first market is
**self-serve developers, anywhere**, and **no data-residency guarantee is
offered**. The public position to state plainly is that we do not offer data
residency. Processing is in `centralindia` today; that is a fact about where we
run, not a commitment. This scopes the ticket down to *disclosing* the position
accurately rather than engineering multi-region processing, and it bears
directly on SR-060.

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

### SR-080 · Repo conventions for agents `P1` `DONE`
Done 2026-08-19, commit `ca1382f`. `CLAUDE.md` exists at the repository root —
what the service is, repo layout, the fast-tier command, the nine measured
invariants, the measurement discipline, which doc is authoritative for what, and
the security and cost rules. Six subagent definitions live under
`.claude/agents/`.

### SR-081 · Fast deterministic test tier `P1` `TODO`
The ~12-second fast tier is already excellent — **153 collected, 140 passed /
13 skipped** (SR-014 added 25). The in-image run on build job `2733` reports
**138 passed / 15 skipped**: same 153 collected, and the two extra skips are the
live-pinning tests, which skip because the image bakes `OMP_PROC_BIND=close` and
pytest has already imported torch by the time they run — the tier reproduces
SR-014's trap inside the image. (Earlier: 128 collected on the host, 111/13
in-image on the superseded build job 2457.) Run
it with `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q`; the
base conda python is 3.9 and cannot import the stack. Keep the tier fast and
deterministic, and require it on every agent commit.

### SR-082 · Benchmark harness runnable anywhere `P1` `DONE`
Done: the Slurm-only guard now accepts `DICON_ALLOW_NON_SLURM=1`, and
`density.sh` orchestrates pinned multi-worker arms without a scheduler.

### SR-083 · Move this backlog to GitHub Issues `P1` `TODO`
A private repo plus Issues gives agents an API to read and close tickets.

**Owner decision, 2026-08-19: a PRIVATE GitHub repository. DONE 2026-08-21** —
`https://github.com/adnan-azmat/speechrelay`, private, remote `origin`, default
branch `perf/engine-efficiency`, secret-scanned before the first push. That
unblocks this ticket: the repository this needs now exists, so what remains is
migrating the tickets themselves. `gh` is authenticated as
`adnan-azmat` with scopes `gist, read:org, repo, workflow, write:packages`
(granted 2026-08-19). `repo` covers creating the private repo and pushing;
`write:packages` covers GHCR. No credential work is outstanding — what is
missing is the repository itself, which is the owner's to create.
