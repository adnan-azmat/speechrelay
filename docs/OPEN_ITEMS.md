# Open items, known limits, and what to do next

These are the honest edges of what has been measured, ordered roughly by value.

**What this file is, and is not.** It records measured limits, what each proof
did and did not establish, and the evidence behind them. It is not a task list
and not a status board: work status is the
[issue queue](https://github.com/adnan-azmat/speechrelay/issues), sequencing is
[`ROADMAP.md`](ROADMAP.md), and settled trade-offs are
[`DECISIONS.md`](DECISIONS.md). Entries are corrected by marking them
superseded, not by deleting them, so an entry marked SUPERSEDED or CLOSED is
history. Check the issue before treating any "worth doing next" item as open.

---

## Known limits

### Dangling SpeechRelay role assignments ([#76](https://github.com/adnan-azmat/speechrelay/issues/76), CLOSED — SUPERSEDED)

**SUPERSEDED: #76 is closed and verified, so the "not fixed" status below no
longer holds. The original text is preserved as history; the issue record is
authoritative.**

Eight role assignments on SpeechRelay scopes name deleted principals. Removal
was blocked on tooling and tracked in #76; at the time of writing this was
**not fixed**.

### Ingress throttle keys are live-verified (#75, CLOSED, 2026-09-05)

Two deliberately wrong credentials from two distinct public source addresses
were read from the worker's own logs with `az vmss run-command invoke`:

| source | its real public IP | `throttle_source` the worker charged |
|---|---|---|
| the login node | `155.69.170.60` | `155.69.170.60` |
| the ingress VM's egress | `20.192.10.200` | `20.192.10.200` |

Each client received its own bucket key, not the ingress peer; a broken
forwarded-header path would have charged both to a `10.42.2.0/24` peer. An
unauthenticated request with no credential was also bucketed rather than
collapsing to `<unknown-client>`. **Not measured:** nobody drove a source to
`throttle_exhausted: true` on the live fleet; the 120-token burst and 1/s refill
remain unit-tested only.

### Four-worker Azure template health is only instance-level (#38, 2026-08-30)

The template expresses four workers on ports `8000..8003`, but Azure's
ApplicationHealthLinux extension reports one signal per VM instance and keys
auto-repair off worker 0 (`8000`). Workers 1..3 can be dead while the instance
still reports healthy; per-worker load-balancer probes keep traffic off their
ports. This has not been deployed to Azure or proven on a real host, so it is
not a capacity, RTF, or accuracy result.

### The playground's credential path is proven; the playground is not (#33, 2026-08-29)

The worker half was proven on a real Azure host (see `HANDOFF.md`): the
subprotocol credential, scope enforcement, expiry, a real two-speaker MT
transcript, and per-project attribution in the usage record — 11/11 gates on a
120 s clip, on the existing dev VM, deallocated the same day.

**What that did NOT cover, and none of it is close to covered:** no browser, no
microphone, no deployed control plane, no `play` origin, no DNS, no TLS, no
proxy. The token was minted by the worker's own CLI with the same fields the
control plane writes, so **the control-plane `/api/playground/token` path has
never run on a host**. The observed lag figures in `HANDOFF.md` came from one
session, one client, through an SSH tunnel, and are **not** a capacity, RTF or
accuracy claim.

* **Every WebSocket refusal was unparseable to strict clients until 2026-08-29.**
  uvicorn's sansio path sets `Content-Length`/`Content-Type` on the denial and
  websockets' `Headers.update` *appends* ours, so both arrived — a duplicate
  length and a `Content-Type` claiming `text/plain` and `application/json` at
  once. Starlette's `TestClient` is lenient and never caught it; a real client
  did, immediately. **The lesson generalises: the in-process test client is not
  a client.** The fix costs one thing, recorded in code — uvicorn labels the
  JSON body `text/plain`.

### Still true of the playground itself (#33, 2026-08-29)

`speechrelay-play` is built and its checks are green, but **nothing is
deployed**: no `play` DNS record, no running worker fleet, and the control
plane's token endpoint is disabled by default. There has been no browser, no
microphone, no worker connection and no proxy in the loop. Treat every part of
it as unexercised against reality.

* **A WebSocket credential rides in a handshake request header.** Browsers
  cannot set `Authorization` on a WebSocket, so the worker also accepts
  `bearer.<token>` inside `Sec-WebSocket-Protocol`. That is materially better
  than a URL query string, which reaches access logs and referrers — but **any
  intermediary that logs full request headers captures it**. It is one reason
  playground tokens are short-lived and scope-limited. This has never been
  observed through a real proxy, and Cloudflare's logging behaviour for this
  header is unverified.
* **`scopes == ""` means UNRESTRICTED**, on both sides of the vendored seam.
  That is a deliberate backward-compatibility choice — every key issued before
  the field existed decodes that way — but it means a bug that drops the field
  silently *widens* a token rather than narrowing it. The file-store projection
  test exists precisely because `file-store.ts` rebuilds records field by field.
* **Playground TTL 600 s, credit 300 s, 5 grants per user per day are defaults
  chosen by an agent, not product decisions the owner has made.** Same standing
  as the unset trial credit.
* **The daily grant limit is per-organization for a user who belongs to several.**
  The endpoint picks an arbitrary membership, so such a user can exceed five
  grants a day across orgs. Bounded by the TTL and the per-token audio credit.
* **`TableKeyStore` consumption writes are ETag-conditional and verified
  against real Azure Table Storage, including the falsification arm.** The
  storage-contract blocker for a paid tier is lifted; this was 12 calls across
  four instances in one process on one host, not a fleet or multi-worker test.


**Four speakers per session, hard.** Sortformer v2.1 has four slots. On NOTSOFAR
that is the difference between 48.0% tcpWER overall and 31.4% on ≤4-speaker
sessions — most of the gap is speakers the diarizer simply cannot represent.
There is no larger checkpoint.

**Target matching is conservative, not perfect.** Enrollment now pre-fills the
Sortformer arrival-order cache, and only that reserved slot can earn a target
ASR row through a bounded rolling activity gate. On 32 present and eight absent
non-leaky Libri2Mix sessions (job `617791`) it produced
29 correct locks, three explicit false rejections, no misidentifications, and no
absent false accepts. The absent sample is small (zero of eight is not proof of
zero population FAR), and far-field external-enrollment validation remains.

**Same-instance resume shipped default OFF, and cross-instance resume is NOT
solved (SR-098, #66).** What landed: an intentional drain now emits
`drain.notice` and closes live sessions with WebSocket 1001 instead of the
measured 1006 (SIGKILL and host loss still end abruptly — no close frame can
exist then), and behind `DICON_SESSION_RESUME` a client may reattach to the
SAME worker within `DICON_RESUME_GRACE_SECONDS` and receive everything after
the `seq` it holds. Default off deliberately: a detached session keeps holding
its worker slot, the capacity model is one session per two physical cores, and
nothing in the fast tier can measure that cost. **Not solved, and not claimed:
resuming on a different instance.** That would require serialising live
Sortformer diarizer state, RNNT decoder state and TS enrollment across hosts;
none of that exists, so instance replacement remains a hard client-visible
failure and #66 stays open for it. The three env knobs are parsed
(`config.resume_config_from_env`) but `server.build_app_from_env` does not read
them yet — another lane owns that file — so until wired, resume is enabled
programmatically.

**The control plane's coupling to `keystore.py` has two pinned limits (SR-100,
issue #68).** `speechrelay-control` (a separate repo) vendors
`dicon_serve/service/keystore.py` byte-for-byte and writes key records this
worker must parse; `tests/test_control_plane_vendor_pin.py` pins both. (1)
**Timestamps must be `+00:00` with exactly 6 fractional digits, never `Z`.**
The image is `python:3.10-slim-bullseye`, and 3.10's `datetime.fromisoformat`
rejects a `Z` suffix and accepts only 0/3/6 fractional digits; JavaScript's
`Date.prototype.toISOString()` emits `Z` with 3, which this worker cannot
parse — `speechrelay-control`'s CI deliberately pins `setup-python` to 3.10 so
this trap stays covered (3.11+ accepts `Z` and would silently stop testing
it). (2) **Unknown extra fields survive verification but not a `FileKeyStore`
mutation.** `_decode` ignores unknown keys, so the `plan_code`/quota fields
#27/#29 will attach do not break auth — but `FileKeyStore` rewrites the whole
record through `_encode` on every mutation, including the routine
`last_used_at` flush, and drops them; `TableKeyStore` patches with MERGE and
preserves them. Production is Azure Table, so this is safe today; the file
backend is **not** a faithful stand-in for production. The control plane's
OAuth login (GitHub/Google, wired but no real OAuth app credentials exist —
tests seed a session row instead) remains unverified; `TableKeyStore`'s storage
contract is verified. Full account: `docs/DECISIONS.md`'s "Control plane"
entry, `docs/HANDOFF.md`, issue #68.

**MT and TS accuracy on AMD are ungated (SR-091, issue #59).** SR-070 closed
2026-08-21: the published AMD artifact (`32e7ef59…`) is non-inferior to the
Intel build over the full 2,620-cut corpus — worst arm +0.0207 pp, 95% CI
[−0.0449, **+0.0823**] against a +0.10 pp margin, every arm `passed`
(`ACCURACY.md` §8). **That gate bypasses the diarizer**:
`scripts/diagnose_asr_batch.py:74-75` hard-codes an all-target STNO mask and
`:168` rejects multi-speaker cuts, so what is certified is **single-speaker
cpWER through the int8 ASR encoder + RNNT** on AMD. **MT and TS accuracy have
now run on the identical protocol against Intel baselines: MT at +0.173 pp
(2026-08-24) and TS at +0.274 pp (2026-09-05), both failing the +0.10 pp
non-inferiority rule, so MT and TS accuracy on AMD remain ungated — now by
measurement rather than by absence of measurement.** Overlapped speech and
Sortformer slot assignment on AMD ARE now scored, and they agree exactly: DER
is bit-identical on all 2620 MT sessions including its `miss`, `false_alarm`
and `confusion` components (§9b), and every TS locking metric is bit-identical
across the two silicons (§9d). The `AZURE_VALIDATION.md` §5 Intel/AMD
transcript divergence therefore does not come from the fp32 diarizer; it comes
from the quantized int8 ASR, which is the only stage that moves between hosts.
Closing SR-070 does not validate them. It also passed with only **0.018 pp of
margin** on **120** discordant sessions (not 2,620 — the rest contribute exact
zeros), at **16 threads while production serves 2**, where cpWER is
unmeasured. The multi-speaker reference corpus and diarizer-running harness
now exist and have both run: MT `scripts/evaluate_mt_accuracy.py`, 2620 cuts,
2026-08-24; TS `scripts/evaluate_ts_accuracy.py`, 3000 cuts, 2026-09-05.
**SR-091** (#59) is no longer blocked on instrumentation: both AMD arms failed
the +0.10 pp non-inferiority rule, and it remains open for the owner's decision
on what to do about that.

**English only.** A multilingual backbone (`nemotron-3.5-asr-streaming-0.6b`)
and a matching model line exist in the research repo. `load_dicon_model` rejects
a prompt-conditioned checkpoint rather than silently loading it into the English
class.

**Inference profiles are resolved at `12:4`.** Soft masks plus blank bias `0.5`
improved enrolled target-speaker cpWER by 3.272 pp and are recommended there.
For meetings, raw soft was neutral-to-slightly favorable, hard + blank bias
`0.5` was the best arm (−0.476 pp tcpWER), and gamma `0.7` was wrong-signed.
The meeting sweep has only six sessions and its intervals cross zero. Details in
[`CONFIGURATION.md §6`](CONFIGURATION.md#6-choosing-a-configuration).

**On the hardest meeting condition, the ceiling is diarization.** At 44.5%
baseline tcpWER on NOTSOFAR-online the error budget is dominated by missed
speakers, slot confusion and the 4-slot cap. No ASR-side calibration reaches
those; several were tried and all came out within noise. AMI-sdm at 30.3% still
has recoverable error in it. That boundary is real and is where future effort
belongs.

**`Pipeline` is not thread-safe.** It holds mask and enrollment state on the
model. One pipeline per process.

**NUMA is not controlled.** On a 2-socket box, pinning a worker to one socket
would plausibly help. Untested.

**The production image builds on both node types; the compute-node story is
narrower than previously recorded.** The earlier claim here — that the image
"could not be built on this cluster account" — was wrong. Podman store metadata
under `~/.local/share/containers/storage/overlay-images/images.json` holds **26
image records**: the `python:3.10-slim-bullseye` base, created
2025-06-03T21:49:13Z, plus an unbroken **25-record** build chain from
2026-08-03T07:28:14Z to `localhost/dicon-serve:1.0.0` at 07:41:43Z — a
successful 13 m 29 s build on the **login node**, at repo commit
`05c6f88`/`fc78e1a`. (An earlier revision of this paragraph said "28-record
chain". The file has 26 records; counted with `json.load`, not by eye.)

**Why the six compute-node jobs failed is unverifiable.** Slurm jobs `617766`,
`617768`, `617770`, `617771`, `617774` and `617784` ran on **compute** nodes and
none produced an image. This document previously blamed a `cd` to
`/home3/adnan/repos/dicon_serve`, a path that does not exist, in
`slurm/build_container.sbatch`. That explanation is anachronistic and is
withdrawn: `git log -S` puts the first appearance of that line — indeed of the
whole file — in commit `84f3ebd`, dated **2026-08-06**, while the
`constraints-linux-py310.txt` header dates job `617787` to **2026-08-05**, so
617766-617784 predate the script they were blamed on. `sacct -j 617766,...`
now returns no rows; the accounting records have been purged and the job output
is gone. No cause is asserted here. Replacing one unverified claim with another
would be the same failure mode that produced the first one.

What is actually true per node, measured 2026-08-19:

* **Login node (`ntu-speechlab`)** — `/etc/subuid` and `/etc/subgid` both
  contain `adnan:2459296:65536`, and `newuidmap`/`newgidmap` do carry
  `cap_setuid=ep` / `cap_setgid=ep` here. The "missing mappings" diagnosis was
  simply wrong for this host. Building here is nonetheless against policy
  (`docker/README.md`): it is network- and CPU-heavy and the login node is
  shared.
* **Compute nodes (checked on `node01`)** — genuinely have **no** `/etc/subuid`
  or `/etc/subgid` entry and no `/run/user/$UID`. But `setgroups` reads `allow`,
  unprivileged user namespaces are permitted (`unshare -U -r id` succeeds), and
  podman 4.9.4 runs, falling back to *rootless single mapping*. In that mode a
  build needs `--storage-opt overlay.ignore_chown_errors=true` — otherwise layer
  extraction dies on `lchown /etc/gshadow: invalid argument` — and a plain
  `--user 1000` fails (`cannot setgid to unmapped gid 1000`), so build and
  verification runs use `--user 0`. Both are handled in
  `slurm/build_container.sbatch`. **Corrected 2026-08-22:** the second of those
  does *not* mean uid 1000 is out of reach here. Single mapping supplies exactly
  one id and does not dictate which container id it is spent on;
  `--runtime crun --uidmap 1000:0:1 --gidmap 2000:0:1 --user 1000:2000` spends
  it on container 1000/2000 and works (job `2876`: `uid=1000(serve)
  gid=2000(2000)`, and PID 1's `CapEff`/`CapPrm` both `0000000000000000`,
  gated). `runc` refuses such a mapping;
  `crun` accepts it. See the SR-004 entry below for what that does and does not
  settle.
* **`newuidmap`/`newgidmap` are unprivileged on the compute nodes.** An earlier
  revision of this file said they carried `cap_setuid=ep`/`cap_setgid=ep` "on
  either node type". That is false for compute nodes: on `node01` both are
  plain `-rwxr-xr-x`, with no setuid bit and **no file capabilities at all**.
  Job `2452`'s own preflight log contradicted the claim in the same artefact
  that made it — lines 2-3 read `caps=`, empty. The preflight reported a pass
  because it tested only that the binaries were on `PATH`, and because
  `getcap X || echo none` can never print `none`: `getcap` exits 0 while
  printing nothing for a file with no capabilities. Both bugs are fixed. The
  preflight now tests the setuid bit or the specific capability, prints the
  real per-node verdict, and treats an unprivileged helper as fatal **only**
  when subordinate ranges exist to apply (in single-mapping mode podman maps
  the caller's UID with `unshare(2)` and never invokes these binaries at all,
  which is why `node01` builds fine without them).

**A node-local `--root` is mandatory for `sbatch` builds — the earlier blanket
claim was too strong.** This file used to say flatly that the default
`/home3` graphroot hangs, three lines after citing a successful login-node
build that used exactly that graphroot. Both cannot be unconditionally true,
and the resolution is that `/home3` is not the same filesystem on the two node
types: `findmnt --target /home3` reports `/dev/sdd1 ext4` on the login node and
`10.200.0.254:/home3 nfs4` on `node01`. The 2026-08-03 build ran on the login
node, where the default graphroot is on **local** ext4, and it completed. The
hangs (`podman info` and `podman unshare id`, killed at >120 s and >180 s on
two separate attempts) are recorded against NFS-backed access to that path,
which is what every compute node sees. The exact node and date of those two
hang observations were not recorded at the time, so the statement is scoped to
the condition — NFS-backed graphroot — and not to the path. Point `--root` and
`--runroot` at node-local disk (`$TMPDIR`); `/run/user/$UID` does not exist on
these compute nodes. `slurm/build_container.sbatch` now resolves `$TMPDIR` and
refuses to build if it lands on a network filesystem or under a shared home
tree, instead of trusting it.

**The authoritative build is Slurm job `2892` (2026-08-22).** Every image
figure quoted in this repository must come from that one job and no other. It
is a straight rebuild of the same Dockerfile from newer source (`git rev-parse
HEAD` = `6f75873`, branch `perf/engine-efficiency`) — this rebuild was
triggered because the published `2733` bytes turned out to be
**security-stale**: see the dedicated note below this table for the full
account (timestamps and the job-`2874` measurement). It supersedes job `2733`
(2026-08-21), which was authoritative until this rebuild. Job `2733` in turn
superseded `2457` (2026-08-19), which was authoritative until SR-014 repointed
the `dicon-serve-api` console script at `dicon_serve.service.entrypoint:main`
and SR-086 added `NUMBA_CACHE_DIR` and `MPLCONFIGDIR` to the `ENV` block. `2457`
in turn superseded `2452`/`2453`, whose figures described a Dockerfile that no
longer exists (`COPY LICENSE NOTICE /usr/share/doc/dicon-serve/` was added
afterwards under SR-007, and the `.dockerignore`, NeMo-layer and `python -B`
changes recorded below moved them again). **All pre-2892 figures are superseded
and must not be quoted.** Job `2892` ran on `node08`, elapsed 00:04:26 wall
(`sacct`), and produced:

| | job `2892` (authoritative) | job `2733` (superseded) |
|---|---|---|
| image id | `75ab2079890d0c85…` | `6d6bfc42b8724280…` |
| manifest digest (docker format, in-store) | `sha256:be5086fc57acfa0a…` | `sha256:7b2ffee9e78a7f05…` |
| size (**uncompressed image**, not the archive below) | 2,357,802,300 B (2.196 GiB), **13 layers** | 2,357,747,514 B, 13 layers |
| OCI archive (`dicon-serve-<job>.oci.tar`) | 718,847,488 B, SHA-256 `5a6513746359fecc…` | 718,823,424 B, SHA-256 `6c0694f06961e601…` |
| build time | `production` **204 s**, `development` +13 s from the layer cache | 221 s, +6 s |
| import check | `1.1.0 2.6.0+cpu x86_64` | same |
| fast tier, in the `development` target | **288 passed, 16 skipped**, 12.73 s | 138 passed, 15 skipped, 7.78 s |
| resolved package set | **188 of 188** constraint pins matched exactly; 0 mismatched, 0 absent | 188 of 188 |
| build-context hygiene | 0 `__pycache__` under `/opt/dicon_serve`, 0 non-`cpython-310` `.pyc` anywhere | same |
| derived verdict | all five gates true, `"complete": true` | all five true |

**Do not conflate the two size figures.** "Size" above is the uncompressed
image (sum of layer contents, what `podman images`/`image inspect` reports);
"OCI archive" is the compressed `.tar` that `podman save` produces and that
`slurm/smoke_container.sbatch` hash-checks and loads. They are different
numbers by design (roughly 3.3x) and neither substitutes for the other; three
docs (`CLAUDE.md`, `docker/README.md`, `docs/AZURE_VALIDATION.md`) previously
quoted the image size next to the archive filename without saying which one it
was — fixed as part of this rebuild.

The fast tier grew hugely between `2733` and `2892` — from 153 collected tests
(138 passed/15 skipped in-image) to 304 (288 passed/16 skipped in-image) —
because roughly a day and a half of unrelated feature and test work landed on
`HEAD` in between (SR-070, SR-020, SR-092, SR-004's CI workflow, among others).
This is expected growth, not a build defect; `constraints_matched` staying
188/188 and the bytecode audit staying clean show the rebuild mechanism itself
did not change.

**The skip counts are not a regression, and they are evidence.** At least two
of the `tests/test_cpuset.py` tests pin the live process and are skipped when
fewer than two whole cores are visible. In-image they skip *because the image
bakes `OMP_PROC_BIND=close`*: by the time they run, pytest has already imported
torch and the process affinity mask has collapsed to one CPU. The image
reproduces the exact trap SR-014 exists to avoid, inside its own test run. On
the host interpreter (`/home3/adnan/conda-envs/dicon-cpu/bin/python`, measured
the same day as this rebuild), the fast tier is **291 passed / 13 skipped** —
so 2892's in-image run has **3** extra skips over the host figure, one more
than 2733's **2**. Two of those three are explained by the mechanism above; the
job's evidence does not identify the third, and one plausible but *unverified*
cause is that `2892` built on `node08` while `2733` built on `node01` — the
same `test_cpuset.py` tests self-skip on topology/whole-core conditions
(`pytest.skip(f"host allows only {available} whole core(s)")`, etc.) that could
plausibly differ per node. This paragraph records the discrepancy rather than
asserting a cause it has not measured.

Full evidence, including `result.json`, `pip-freeze.txt`, `bytecode-audit.txt`
and the OCI archive, is at
`/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/image_build/gh12-20260822/`.
Job `2733`'s evidence remains at `.../image_build/sr014-20260821/`, job
`2457`'s at `.../image_build/sr004a-final-20260819/`, and the rejected job
`2456` beside it under `rejected-2456/` as the worked example of the gate
firing.

The only packages present that the constraints file does not pin are
`dicon-serve` itself, `pip` (pinned in the Dockerfile) and `wheel` (from the
base image). The tier is 304 collected either way in job `2892` — 288/16 in the
image, 291/13 on the host — so the image is not skipping tests silently.

Independently re-checked at the time, by unpacking `dicon-serve-2457.oci.tar`
layer by layer: the `COPY dicon_serve` layer holds exactly 42 entries, all of them
source files and directories, and **zero** `__pycache__` entries — against 68
in the job-`2453` archive. Every `__pycache__` that remains anywhere in the
image lives under `usr/local/lib/python3.10/`, is `cpython-310`, and was
produced by pip byte-compiling inside the image; that is wanted, because it is
what keeps container start-up from paying compilation cost.

**The current authoritative smoke run is Slurm job `2893`** (`node08`,
2026-08-22, elapsed 00:03:18, **all 36 gates true**), against the rebuilt
`dicon-serve-2892.oci.tar`. It supersedes job `2734` (`node01`, 2026-08-21,
elapsed 00:01:37, all 21 gates true, two arms, against `dicon-serve-2733.oci.tar`)
and job `2876` (2026-08-22, all 33 gates true, added the uid-1000 arm but still
against the pre-rebuild `2733` archive, so its three credential gates stayed
unarmed — see below). All three arms — bare, production's `--read-only`
hardening, and uid 1000 with a mounted SR-092 credential file — reached
`/ready`, returned two non-empty `transcript.final` events for two separated
speakers, and shut down cleanly, and **all three arms' transcript text is
byte-identical**. Job `2734` had added four gates over job `2600`'s seventeen;
job `2893` adds fifteen `uid1000_…` gates over `2734`'s (nine unsuffixed + nine
`prod_…` = eighteen non-uid1000 gates, unchanged in kind from `2734`), three of
which — `uid1000_credential_file_read`, `uid1000_unauthenticated_401`,
`uid1000_second_credential_ok` — **armed and passed for the first time ever**
in this run, because `2892` is the first image built after SR-092 landed. See
the dedicated section below for what that does and does not prove.

* `threads_match_pinned_cores` / `prod_…` / `uid1000_…` — `/v1/metadata`'s
  `model.config.threads` is **16**, equal to the whole-core count the job
  derived host-side from the Slurm step's cpuset.
* `entrypoint_pinned_before_torch` / `prod_…` / `uid1000_…` — the entrypoint's
  decision line is in every server log.

**That decision line is the direct in-container confirmation of job `2725`'s
finding, and job `2893` reconfirms it on different hardware.** Job `2734`'s
line read `"allowed":[0,…,15],"available_cores":16,"width":16,"width_source":
"DICON_THREADS"` — while the same worker's `/v1/metadata` reported
`cpu.n_cpus: 56`, `node01`'s host count. Job `2893` ran on `node08`
(`cpu.n_cpus: 28`) and produced the identical `width: 16`,
`width_source: "DICON_THREADS"` decision, with `selected_cores` again
non-contiguous (`(0,0)…(0,6),(0,8)…(0,14),(1,0),(1,1)`, skipping core 7).
`sched_getaffinity` saw the cgroup cpuset on both nodes; anything
topology-derived would have seen each node's own (different) core count. This
is why the selector keys on `(physical_package_id, core_id)` pairs and never
assumes dense ids.

**SR-086 is proven subtractively in the same run.** No arm passes
`NUMBA_CACHE_DIR` or `MPLCONFIGDIR` any more; the production and uid1000 arms
still ran `--read-only` with **zero** writability markers in their logs. The
image's own `ENV` supplied them.

The earlier run — Slurm job `2509`, `node01`, 2026-08-20, elapsed 00:01:25, all
10 gates true — is what first established that the entrypoint runs at all,
against `dicon-serve-2457.oci.tar`. `slurm/smoke_container.sbatch` verified the
archive against its `.sha256`, `podman load`ed it, and ran `dicon-serve-api`
from it. What that job established, and nothing more:

| | |
|---|---|
| image id **as loaded from the archive** | `1324f7d3d5aa4e2b…` |
| image digest as loaded | `sha256:920a789be09de7c3…` (the OCI-archive manifest digest, as expected) |
| architecture / OS | `amd64` / `linux` |
| artifact served | the **Intel** build, state SHA-256 `60b2ea76…`, asserted as a gate against `/v1/metadata` |
| `/v1/metadata` | `protocol_version 1.0`, `service_version 1.1.0`, `max_asr_batch_rows 2`, `att_context [70,13]`, `diar_chunk [12,4]`, `fifo_len 188` |
| transcript | **2 non-empty `transcript.final` events for 2 separated speakers**, 47 partials, 0 `error` events, 0 `[gap]` markers |
| session end | `session.completed`, `reason=end_of_stream`, `audio_seconds=32.789875` |
| shutdown | `podman stop -t 60` → container exit code **0** |

The image ID that comes back from `podman load` (`1324f7d3d5aa…`) is **not**
the in-store ID build job `2457` recorded (`853f7730d434…`), for the same
reason the digests differ: `podman save --format oci-archive` rewrites the
manifest and config into OCI form, and the ID is the hash of the config blob.
Neither is a discrepancy; both are recorded as diagnostics, and only the
architecture is gated, because invariant 8 makes it load-bearing.

**What job `2509` does NOT establish, and must not be quoted as establishing.**
The clip is **32.79 s**, far below the ≥ 120 s that CLAUDE.md's measurement
discipline requires, so the job records **no** RTF, lag, capacity or
sessions-per-host figure and `result.json` labels every timing it does carry as
a diagnostic. It also says nothing about **accuracy** — there is no reference
transcript and no cpWER in that job at all, and these are the Intel bytes, not
the published AMD ones. (Corpus accuracy for both builds is now gated separately
under SR-070 — `ACCURACY.md` §8 — but that is a different harness, and it does
not make a smoke run an accuracy measurement.) And it ran **`--user 0`**,
as did job `2734` after it.

**The "never run as UID 1000" gap is now MOSTLY closed (job `2876`,
2026-08-22, generic; job `2893`, 2026-08-22, against the rebuilt SR-092-carrying
image).** The reason both older jobs used `--user 0` was recorded as "this
cluster has no `/etc/subuid` range, so rootless single mapping cannot start a
container as the image's unmapped UID 1000". The premise is right and the
conclusion was wrong. A plain `--user 1000` does fail; single mapping supplies
exactly **one** id, but nothing says that id must be spent on container root.
`--runtime crun --uidmap 1000:0:1 --gidmap 2000:0:1 --user 1000:2000` spends it
on container 1000/2000 instead, and `slurm/smoke_container.sbatch` carries a
third gated arm that does so: the production run command, as `uid=1000(serve)
gid=2000(2000)`, with PID 1's `CapEff`/`CapPrm` both `0000000000000000` read
back out of the live container and gated, under `--read-only`, returning a real
transcript with no permission error in its log. `runc` refuses
the mapping ("no mapping found for uid 0"); `crun` accepts it, and the arm is
gated behind a probe so a node without `crun` records a skip rather than a red
job.

**The published image was security-stale, and this is a fact about the
project's history, stated plainly.** `dicon-serve-2733.oci.tar` (`Created
2026-08-20T18:42:37Z`) was built **before** two security commits landed on
`perf/engine-efficiency`: SR-020, the auth fence (`6970560`,
**2026-08-21T13:40:55Z**, 19 h later), and SR-092, the credential-file delivery
(`5acc778`, **2026-08-22T03:35:24Z**, 33 h later). So the published image
contained **neither** the auth fence **nor** credential delivery: its
`/v1/metadata` carried no `auth_configured` key at all, it ignored
`DICON_AUTH_HEADER_FILE` entirely, and job `2874` measured it answering an
**unauthenticated** `/v1/metadata` with **200**. Because SR-092 also changed
`deploy/azure/cloud-init.yaml` to set `DICON_HOST=0.0.0.0`, deploying those
exact bytes would have started an unauthenticated service on a routable
address — the precise hazard SR-020 exists to close. The NSG (SSH only)
restricted what that could reach, so nothing was ever actually exposed; the
defect was in what had been **published**, not in the code on `HEAD`, and it is
now fixed by rebuilding: build job `2892` (source commit `6f75873`,
**2026-08-22T11:58:35Z**) and smoke job `2893` are the current authoritative
build and smoke, and both close this specific gap.

**Job `2893` proves that closure directly, and it is significant: this is the
first time SR-092's credential file has ever been read inside a container, and
the first time an unauthenticated request has ever been rejected by a
containerised build of this service.** Its three credential gates — unarmed in
job `2876`, because that job ran against the pre-rebuild `2733` archive — armed
and passed against `2892`: `uid1000_credential_file_read` (the mounted file was
read and `auth_configured` came back `true`), `uid1000_unauthenticated_401` (a
request with no credential got a real `401`), and
`uid1000_second_credential_ok` (a request with only the file's *second* line
got `200` — SR-092's rotation property, that every accepted line works, not
just the first).

**One thing this still did not settle, at the time — until the real deployment
later the same day.** The two bullets below record what closed and what
replaced it.

* **The `--group-add 2000` read path is now PROVEN.** RG `sr-deploy-proof`
  (`centralindia`, `Standard_F4als_v6`, deployed and deleted the same day,
  2026-08-22) ran the production container on a real Azure host under rootful
  Docker, where uid 1000 is a genuine host uid with no mapping involved:
  `uid=1000(serve) gid=1000(serve) groups=1000(serve),2000` against
  `/etc/dicon/credential`, `0640 root:dicon`. The process is not the file's
  owner, so the read could only have succeeded through supplementary group
  2000, and it did. This is the property the Slurm cluster's rootless single
  UID mapping could never exercise (every host file there appears owned by the
  container's own uid, so a Slurm arm can only ever read through owner bits).
  Full account: `docs/archive/JOURNAL.md`, 2026-08-22 entry.
  Still unproven for a different reason — the arm's own server reads the file
  once at startup, before any model load, so credential ROTATION at runtime
  was not observed in this proof either.

* **The registry has now been pulled from.** `speechrelayacr.azurecr.io`
  (created 2026-08-22, Basic tier, RG `speechrelay-artifacts`) holds build
  2892, pushed by digest —
  `sha256:95cc213c9a429ca596da77182516aae733c37adce1ebe9566d2c89f3586f57a4`
  (the registry digest; it differs from the LOCAL in-store manifest digest
  `sha256:be5086fc…` recorded for the same build above, because `podman push`
  re-serializes the manifest — see `docs/DEPLOYMENT.md` for both numbers and
  which one to pin). `main.bicep`'s `containerImage`/`containerRegistryName`
  parameters default to it. **First pull ever from this registry**: RG
  `sr-deploy-proof` (2026-08-22) fetched this exact digest via the VMSS
  managed identity's `AcrPull` role assignment (`main.bicep:261`), running
  container image id `95cc213c9a42` — the first time that role assignment has
  been exercised by a real `docker pull` rather than only `az bicep lint`.

**The RBAC ordering deadlock that replaced both of the above as the live
blocker is now FIXED.** The three role assignments (storage, registry, key
vault) used to depend on `vmss.identity.principalId`, so ARM deployed them
*after* the VMSS — but the VMSS health probe needs `/ready`, which needs the
running service, which needs the Key Vault credential, which needs the role
assignment that had not deployed yet. VMSS fails health → the whole deployment
aborts → the role assignments never deploy either. **The template could not
succeed on a first run as written** — proven directly: in `sr-deploy-proof`,
the roles were created by hand, after which the same VMSS instance recovered
unaided and passed every check above.

**Fixed 2026-08-22/23, commit `cff138f` (committed on `perf/engine-efficiency`,
not pushed).** A user-assigned managed identity (`dicon-worker-identity`) is
now created before the VMSS and seeds all three role assignments; the VMSS
takes that identity instead of a system-assigned one; and an explicit
`dependsOn` on all three assignments makes ARM actually schedule them first.
**Re-proven on a second real deployment**, RG `sr-deploy-proof2` (2026-08-22,
`centralindia`, `Standard_F4als_v6 x1`, deployed and deleted the same day): `az
deployment group create` into a clean RG succeeded end to end, exit 0, **with
no manual role assignment** — roles deployed 17:54:26–30, VMSS 17:54:46,
`provisioningState: Succeeded` in `PT1M1.936451S`. Ticketed as **SR-093,
[#61](https://github.com/adnan-azmat/speechrelay/issues/61)** (`P0`) — issue
still open (not mine to close in a docs pass), but its own Done-when criterion
is met. Full account and the two-part lesson (Bicep's implicit `dependsOn` on
any `.id` reference; a user-assigned identity alone only makes roles-first
*possible*, the explicit `dependsOn` is what makes it *scheduled*):
`docs/DECISIONS.md`, `docs/archive/JOURNAL.md` 2026-08-22/23. Like the RG-split and
health-extension defects found the same day, the original deadlock was
invisible to `scripts/check_deploy_assets.py`, `az bicep build` and
`az bicep lint`, all of which passed on every attempt including the two that
failed to deploy — a fact that stands regardless of the fix.

**This does not close #12.** Byte reproducibility remains open (hash pinning
is now DONE — see below) — see below and `docs/DECISIONS.md`.

**The production run command under `--read-only` is FIXED and now GATED
(SR-085, job `2600`).** Job `2509` had found it broken: a non-gating arm with
production's hardening — `--read-only --tmpfs /tmp:rw,noexec,nosuid,size=256m`
— failed during startup, container exit code 3, `/ready` never reached, with
`RuntimeError: cannot cache function '__o_fold': no locator available` out of
`librosa/core/notation.py`. Numba tries five cache locators
(`numba/core/caching.py:376-382`); the two that would otherwise apply both
write-probe their directory, `site-packages` and `$HOME` are both read-only, so
numba ended up with no locator and **raised** instead of degrading to no
caching.

The fix is two environment variables and one number in
`deploy/azure/cloud-init.yaml`'s `docker run`, with `--read-only` **kept**.
(Under SR-086, 2026-08-21, the two environment variables moved into the image's
own `ENV` block and the run command no longer passes them; the tmpfs number
stays.)

```
--tmpfs /tmp:rw,noexec,nosuid,mode=1777,size=768m
-e NUMBA_CACHE_DIR=/tmp/numba-cache
-e MPLCONFIGDIR=/tmp/matplotlib
```

`UserProvidedCacheLocator` is tried **first** and its only condition is a
non-empty `NUMBA_CACHE_DIR`, so setting it skips the failing search entirely. A
build-time `__pycache__` pre-warm was ruled out on evidence, not taste: on a
read-only rig with a fully warmed cache and no env vars, the same RuntimeError
still reproduces, because the locator is chosen in `CacheImpl.__init__` before
any read/write distinction exists. Startup cost of the redirection is ≈ zero —
librosa's `cache=True` functions compile lazily, so nothing is written at import.
librosa is the only `cache=True` surface in the image (11 files); NeMo has none
and `warprnnt_numba` uses plain `@jit`.

**The 256 MB `/tmp` hypothesis was correct and is now also fixed.** The
extracted `sortformer.nemo` tree is **471,356,465 B = 449.5 MiB**; the archive
streams from the `:ro` mount and is not copied in, so 768m leaves ~318 MiB of
headroom, and `size=` is a cap rather than a reservation. `--memory 6g` must not
shrink: peak cgroup charge during the diarizer restore is ≈ 3.94 GB (2.55 GB ASR
resident + 0.45 GB tmpfs + 0.47 GB `torch.load` heap + 0.47 GB Sortformer
params).

**Job `2600`, `node01`, 2026-08-20 — all 17 gates true.**
`slurm/smoke_container.sbatch` now runs the production arm as a real gated arm
(`prod_*` gate keys) rather than a diagnostic, with production's full
`DICON_MAX_*` admission set, and asserts that `server-prod.log` carries no
`cannot cache function` and no `No space left on device` / `Errno 28`. The
worker reached `/ready`, served `/v1/metadata`, and returned a transcript whose
`transcript.final` text is **byte-identical** to the unhardened arm's. **No
third failure appeared**: the diarizer restore, RNNT decoder/joint,
`warprnnt_numba`, FDDT fusion and `malloc_trim` all ran clean under
`--read-only`. `MPLCONFIGDIR` removed matplotlib's warning; lhotse still warns
that it cannot create `/root/.lhotse/tools`, which remains non-fatal.

**SR-085 closing does NOT mean `cloud-init.yaml` works.** Only its `docker run`
FLAGS are proven. The surrounding script has still never been executed on any
host.

Its third defect — the hard-coded worker width — **is now closed (SR-014,
2026-08-21).** `test ... -eq 16` demanded exactly 16 whole cores and so could
not start on the 4-core dev VM `sr-mt-01` at all, and `16` was hard-coded again
in `DICON_THREADS=16`. Both now come from one `__WORKER_CORES__` substitution
driven by `main.bicep`'s `workerCores` parameter (`@minValue(2)`), the
fail-closed `test` is kept against it, and a `>= 2` floor was added. The
selector's host-side `awk` deliberately stays on the host: inside a container
`lscpu` reports host topology and ignores the cgroup cpuset (job 2725). The
container does its own selection from `sched_getaffinity` in
`dicon_serve/service/entrypoint.py`.

**One of two related `cloud-init.yaml` defects is now fixed (#58/#39,
2026-08-28).** The file used to apply the 16-core admission value
(`DICON_MAX_SESSIONS=4`) unchanged to whatever `workerCores` said — which is
why SR-008's overload arms above true capacity showed `rejected = 0` while
sessions were silently admitted and then dropped. `DICON_MAX_SESSIONS` now
derives from worker width using ONLY measured points (2 cores -> 1 session,
4 cores -> 1 session); any other width keeps the legacy default of 4 and logs
`admission.width_unmeasured`. New code: `dicon_serve/service/config.py`'s
`MEASURED_MAX_SESSIONS` and `resolve_max_sessions()`. Capacity above 4 cores
is still not extrapolated — there is no trustworthy number for any width
above 4 cores. `DICON_MAX_ASR_ROWS=16` is untouched by this fix. **Still
open:** the 2x2-core layout that a 4-core VM actually wants cannot be
expressed at all, because `main.bicep` hard-codes port 8000 and gives one
health signal per VM.

**Security finding for SR-020 — closed by the bind default, replaced by a
different open edge.** `deploy/azure/main.bicep:24,75,78` opens TCP/8000 from
`ingressSourcePrefix` (default `10.42.2.0/24`, a private range). When that was
written, `server.py` bound `0.0.0.0` and `_authorize()` was a no-op with
`DICON_AUTH_HEADER` unset, so the template would have placed an
**unauthenticated** transcription service in front of a peer subnet. SR-085
deliberately did not paper over that by adding `DICON_HOST=127.0.0.1` to the run
command, on the grounds that the opened port stated the intended topology.

**That rationale is now moot.** SR-020 made `127.0.0.1` the *default* bind and
made a non-loopback bind without a credential refuse to start, so
`cloud-init.yaml` no longer needs a corrective flag — it inherits the safe
behaviour by omission. The template had still **never been deployed** at the
time of writing (the now-deleted dev VM ran pinned systemd workers, not
cloud-init). *(SUPERSEDED 2026-09-05: deployments through this template have
since run on real hosts — see `AZURE_VALIDATION.md` §§24–26. Preserved as
history.)*

What replaced it is a *functional* defect in the same unused template, in the
safe direction: `main.bicep:129,136-143` probes and routes port 8000 at each
VM's private IP, where nothing now listens, so the backend pool would empty —
while `main.bicep:213`'s `ApplicationHealthLinux` extension probes over the VM's
own loopback and keeps reporting the fleet healthy. A silent split brain.
Deliberately left unfixed here, because fixing it means opening the listener,
which is SR-020's decision to make. SR-092 has since fixed it, in the only
way allowed: `DICON_HOST=0.0.0.0` and a delivered credential landed in the same
change.

`slurm/smoke_container.sbatch` still sets `DICON_HOST=127.0.0.1` for its arms
and records the divergence in `does_not_prove`; that line is now explicit rather
than corrective.

**Credential delivery is built (SR-092,
[#60](https://github.com/adnan-azmat/speechrelay/issues/60)); what it does not
cover is below.** The value lives in an existing RBAC-mode Key Vault, the VMSS
identity holds Key Vault Secrets User scoped to it, `main.bicep` passes only the
secret's **URL** through `customData`, and `start-dicon` fetches the value at
boot into `/etc/dicon/credential` (`0640 root:dicon`, GID 2000) which the
container reads through `DICON_AUTH_HEADER_FILE` off a read-only mount of the
**directory**. The file accepts one credential per line, so a rotation costs no
401s. `docker run` now also sets `DICON_HOST=0.0.0.0`, which ends the split
brain described above; the NSG is unchanged and still admits 8000 only from
`ingressSourcePrefix`.

Three honest limits, two of them closed 2026-08-22:

* **`cloud-init.yaml` HAS now run end to end, on a real host.** RG
  `sr-deploy-proof` (2026-08-22, deployed and deleted the same day) ran the
  file in full: 43.91 s, 0 module failures — installed `docker.io`, wrote
  `/usr/local/sbin/start-dicon` and `drain-dicon`, created and enabled
  `dicon-serve.service`. What is still checked only offline is that plus a
  rolling upgrade: `scripts/check_deploy_assets.py` compiles and lints the
  template, asserts the compiled ARM carries the secret URL and no value,
  parses the cloud-config, `bash -n`s every embedded script, and refuses
  `set -x` or any secret in argv.
* **uid 1000 now reads the file through GROUP bits, the way production
  actually will.** Slurm smoke jobs `2876`/`2893` (2026-08-22) had already run
  the image as uid 1000 and read a mounted credential file — but only under
  this cluster's rootless single mapping, where the read succeeds through
  OWNER bits and never reaches supplementary group 2000, because single
  mapping makes every host file appear owned by the container's own uid. RG
  `sr-deploy-proof` (2026-08-22) closed that gap on a real Azure host running
  rootful Docker, where uid 1000 is a genuine host uid with no mapping
  involved: `uid=1000(serve) gid=1000(serve) groups=1000(serve),2000` against
  `/etc/dicon/credential` (`0640 root:dicon`), and the read succeeded through
  group 2000, since the process is not the file's owner. Full account:
  `docs/archive/JOURNAL.md`, 2026-08-22.
* **One SHARED credential per fleet, in addition to any issued keys.**
  SR-021 (#21) landed 2026-08-24 (`728afb6`): issuance, revocation, hashed
  storage and last-used now exist behind a `KeyStore`, purely **additive** to
  this fleet credential, which is unchanged and is still what the SR-020
  startup fence keys on. Still open on #21: **per-project scoping** (deferred
  by the owner), and revocation is bounded by the cache TTL plus propagation
  rather than instant.

**The RBAC ordering deadlock that replaced the two closed limits above as the
live blocker is now FIXED — see the dedicated section above (the
`--group-add 2000` paragraph) for the fix, the lesson, and the second proof
deployment (`sr-deploy-proof2`).** In short: a user-assigned identity now
deploys before the VMSS and seeds all three role assignments, with an
explicit `dependsOn` forcing roles-first scheduling; commit `cff138f`,
committed on `perf/engine-efficiency`, **not pushed**; re-proven end to end
with no manual role assignment. SR-093/#61 remains open as an issue but its
Done-when criterion is met. This does not close #12 — byte reproducibility
remains open (hash pinning is now DONE — see below).


**Credential strength is checked; credential entropy is not.**
`ServiceConfig.__post_init__` rejects a credential whose secret is shorter than
16 characters after an optional scheme word, and rejects non-ASCII, control
characters and surrounding whitespace (all of which fail closed — such a value
can never be presented, because request headers arrive latin-1-decoded, so the
worker would 401 100% of callers while looking correctly configured). That is a
**length floor only**. `DICON_AUTH_HEADER="Bearer correcthorse"` passes. Nothing
generates credentials, nothing measures their entropy, and nothing rate-limits a
failed authorization — all SR-021.

**Follow-up filed as `SR-086`, `P2`:** bake `NUMBA_CACHE_DIR` and `MPLCONFIGDIR`
into `docker/Dockerfile` on the next legitimate rebuild. That is the more
durable home and would fix `compose.yaml` and the README examples at once, but a
rebuild means a new digest, a republish and re-verification of 188 constraint
pins — too much to attach to a `P0` that blocks every deploy.

**Host bytecode was being baked into the image, and `.dockerignore` was the
cause.** OCI ignore patterns are matched against the whole path relative to the
context root; they are *not* re-applied per directory the way `.gitignore`
patterns are. The file therefore excluded only `./__pycache__`, `./*.wav`,
`./*.pt` and `./*.nemo` — the repository-root instances — and every nested one
was shipped. Unpacking the OCI archive of job `2453` shows **68 `__pycache__`
entries in the `COPY dicon_serve` layer**, among them `cpython-311` and
`cpython-39` bytecode, which a Python-3.10-only image cannot have produced: it
came from the developer's working tree. That matters beyond tidiness. `COPY`
preserves mtimes, and CPython validates a cached `.pyc` by magic number plus
source mtime and size, so a host-built `cpython-310.pyc` passes validation
inside the container and is executed **in preference to** the copied source.
The published digest was a function of the builder's bytecode cache, which is
the opposite of what this ticket exists to guarantee. Fixed two ways: every
pattern that can occur at depth is now written `**/name`, and
`slurm/build_container.sbatch` asserts the property from inside the built image
rather than trusting the ignore file — it fails the job if any `__pycache__`
survives under `/opt/dicon_serve` or any non-`cpython-310` `.pyc` exists. That
gate is not decorative: it rejected job `2456`, which still carried one
`__pycache__` directory created *in-image* by the post-install verification
import running with the source tree on `sys.path`. The Dockerfile now runs that
import with `python -B`.

**`result.json` is now gated, and `complete` is derived.** The script computed
`constraints_mismatched`, `constraints_absent_from_image` and
`packages_not_in_constraints`, serialised them, and then wrote
`"complete": true` unconditionally — so a future resolve that pulled an
unpinned version would have recorded the drift and still exited 0. Under
CLAUDE.md invariant 7 (build once, publish once) that has to be fail-hard.
`complete` is now `all()` of five explicit gates — fast tier rc 0, image
architecture `amd64`, zero constraint mismatches, zero constrained packages
missing from the image, and zero host bytecode — the failing gate names are
serialised alongside, and the job exits non-zero when any of them fails.

**But no gate reads `packages_not_in_constraints`, so an unpinned transitive
dependency would land silently.** `slurm/build_container.sbatch:313` computes
`extra` — every package frozen in the image that has no entry in
`constraints-linux-py310.txt` — and line 361 serialises it as
`packages_not_in_constraints`. None of the five gates at lines 322-328 consults
it. Today the set holds exactly the three intended entries (`dicon-serve`,
`pip`, `wheel`), so the current record is clean and job 2457's five-true verdict
stands. The gap is prospective: if a future resolve pulls in a new transitive
dependency that is not in the constraints file, it appears in that dictionary
and every gate still returns true, so `complete` stays true and the job exits 0.
The fix is a sixth gate asserting the set equals a small allow-list, but that is
a change to a build script this pass is not permitted to touch, so it is
recorded rather than fixed.

**The rootless preflight can die silently on a host without `libcap`.**
`slurm/build_container.sbatch:92` is
`tool_caps=$(getcap "$tool_path" 2>/dev/null | head -1 | cut -s -d' ' -f2-)` —
a bare assignment under `set -e -o pipefail`. If `getcap` is not installed the
shell returns 127, `pipefail` propagates it, and `set -e` kills the script at
that line, *before* the `PREFLIGHT_FATAL` logic that exists to explain a
preflight failure ever runs. The job fails closed, which is the safe direction,
but it fails with no diagnostic — an operator sees a dead job and no reason.
Recorded, not fixed **in `build_container.sbatch`**. The same preflight was
copied into `slurm/smoke_container.sbatch` (job `2509`) with the guard applied
— `tool_caps=$( { getcap … || true; } | head -1 | cut -s -d' ' -f2- || true)` —
so the two files now differ on this one line by intent, not by accident.

**MT accuracy on AMD is NOT gated — the paired run FAILED (2026-08-24, #59).**
The first MT measurement through the real diarizer returned
`failed_noninferiority`: Δ **+0.173 pp** cpWER, 95% CI **[−0.019, +0.378] pp**
against the **+0.10 pp** rule, on the full 2620-cut LibriSpeechMix
`test-clean-2mix` set (Intel 9.1865% vs AMD 9.3597%, 861 of 2620 sessions
differing in text). **No MT accuracy claim may be published for AMD hosts, and
every target host is AMD.** #59 stays open at `P0`. Full account:
`docs/ACCURACY.md` §9b; decision: `docs/DECISIONS.md`.
The TS arm has the matching failure; see `docs/ACCURACY.md` §9d.

Three things to keep straight about it:

* **Attribution is RESOLVED: it is the AMD host.** The torch/lhotse skew was
  ruled out by re-running Intel fully matched (torch `2.6.0+cpu`, lhotse 1.33.0,
  and a rebuilt artifact quantized under `+cpu`). The two Intel runs are
  bit-identical — different node, different torch build, different artifact,
  **0 of 2620 sessions differ** — and the verdict is unchanged to every digit.
* **DER is bit-identical across all 2620 sessions**, components included, so the
  fp32 diarizer is deterministic across these two x86 hosts and the whole
  divergence is in the int8 ASR.
* **tcpWER from this harness is unusable** — utterance-level references against
  a 5 s collar. cpWER and DER are unaffected.

**Byte reproducibility — ACHIEVED for the OCI archive (2026-08-23, #12),
within the scope the owner set on 2026-08-22.** "Byte identical across builder
types" (rootless single-mapping vs. subuid-capable) remains deferred to
SR-094/#62 and is NOT covered by anything below.

**The evidence.** Three independent cold builds at `HEAD 93f1177`, all
`source_timestamp 1787470695`, all `subid_mode single`, all `complete: true`
with all six gates true:

| job | node | oci_archive_sha256 |
|---|---|---|
| `3025` | node08 | `614b973d…3d8072f1` |
| `3026` | node08 | `614b973d…3d8072f1` |
| `3028` | node02 | `614b973d…3d8072f1` |

710,799,360 bytes each, `oci_manifest_digest`
`sha256:2545f8f6047b88a5bef97cca6a95b3938e115ef6ddf5e28b1…` on all three.
Verified with `cmp` over the full archives, not by comparing recorded hashes —
`result.json` was not trusted for this. Each job builds into its own
`mktemp`'d podman store which is deleted on exit, so no layer cache is shared
and none of the three could have reused another's work.

**Read the scope narrowly.** This says two things and no more: the archive is
reproducible, and it is reproducible ACROSS these two nodes (which the earlier
`3006`/`3007` cross-node pair was not — that pair's layer-13 member-ORDER
divergence is gone). It is NOT a claim about a different podman version, a
different distro, a subuid-capable builder, or a non-Slurm host. It says
nothing about capacity, RTF or accuracy: no benchmark was run.

**`image_digest` still differs between builds, and structurally cannot match.**
It is `podman image inspect .Digest` on the LOCALLY STORED image, which is
built `--format docker`, so it is a Docker v2s2 manifest whose config carries
build-container-specific fields; `podman save --format oci-archive` converts
on export and drops them. On jobs `3021`/`3022` `image_digest` differed
(`a2fc51ea…` vs `1a65258d…`) while the exported OCI manifest and config blobs
were byte-identical. It describes a local storage object that is never
published — the ACR digest comes from the pushed manifest. `result.json` now
records **`oci_manifest_digest`**, taken from the archive itself; compare that
and `oci_archive_sha256` across builds, never `image_digest`.

> **Note for whoever closes #12.** `docs/DECISIONS.md`'s recorded criterion
> says "an identical `image_digest`/`oci_archive_sha256`". That wording predates
> the discovery that those are two different objects. `oci_archive_sha256` and
> `oci_manifest_digest` match; `image_digest` cannot. The criterion needs the
> owner's re-wording, or a deliberate decision to switch the build to
> `--format oci` (which changes the manifest type pushed to ACR — not a side
> effect to accept silently).

**Seven root causes, in the order they were found. Every one was found by a
diffing build, none by reasoning ahead of time.** Each was invisible until the
one before it was fixed.

1. **Job `2997` FAILED outright.** pip's hash-checking mode turns on for the
   whole install the moment any requirement carries a hash; scoping
   `--require-hashes` to individual `RUN` lines does not isolate it, because
   `PIP_CONSTRAINT` is a global `ENV`. Fixed by clearing
   `PIP_CONSTRAINT`/`PIP_BUILD_CONSTRAINT` on the two `RUN` lines that cannot
   be hash-checked. This same mechanism went on to break CI twice more (see
   the Hash pinning entry).
2. **`2998` vs `2999`: 409 differing `.pyc`.** `--timestamp` normalises file
   mtimes at layer commit but cannot reach inside a `.pyc`, whose header
   embeds the SOURCE mtime captured when CPython compiled it. Fixed with
   `SOURCE_DATE_EPOCH` (a build `ARG`), switching CPython to hash-based
   invalidation. **409 → 30.**
3. **`3004` vs `3005`: 30 differing `.pyc`.** Headers identical; the first
   difference was inside the code-object body — frozenset constant marshalling
   order, following randomised STRING hashing. Fixed with `PYTHONHASHSEED=0`,
   a build `ARG` and deliberately never a persistent image `ENV`. **30 → 6.**
4. **`3008` vs `3009`: 5 pip HTTP cache files** under `/root/.cache/pip/`,
   despite every `pip install` passing `--no-cache-dir`. That flag applies to
   the parent pip process; PEP 517 build-isolation subprocesses never see it.
   Proven by distribution: cache files existed only in the two sdist layers (4
   in layer 8, 5 in layer 11) and in ZERO of the wheel-only layers 6 and 7.
   Fixed with `ENV PIP_NO_CACHE_DIR=1`, which propagates where a flag cannot.
   **Verified on the shipped bytes: 0 pip cache entries across all 14 layers.**
   Also a hygiene fix — image size fell from 2,357,802,300 B (job `2892`) to
   2,335,748,177 B.
5. **`3008` vs `3009`: the last `.pyc`,
   `sympy/logic/tests/__pycache__/test_lra_theory.cpython-310.pyc`.** The
   previously recorded hypothesis — "compiled by a subprocess that did not
   inherit the `ARG`" — was WRONG. `--build-arg PYTHONHASHSEED=0` is passed and
   is in effect. Hash randomisation does not cover POINTER hashes, and in
   CPython 3.10 `hash(None)` is the address of the `None` singleton. Measured
   with `PYTHONHASHSEED=0` verified in effect (`hash('abc')` identical across
   processes), `hash(None)` still moved every run: `5874997430674`,
   `5873367270546`, `5868519079826`. `test_lra_theory.py:102-105` is a set
   literal of constant tuples, four containing `None`; the compiler folds it to
   a frozenset, tuple hashes derive from element hashes, so marshal's element
   order follows ASLR. The whole diff was 20 bytes: `"_s1"`/`"_s2"` transposed
   with later back-references shifted by one; the two code objects are
   otherwise structurally identical and re-marshal to identical bytes.
   Reproduced on that exact file (sympy 1.13.1, CPython 3.10) — ASLR on: 3
   compiles, 3 distinct hashes; ASLR off: 5 compiles, 1 hash. Fixed by running
   both `podman build` invocations under `setarch $(uname -m) -R`. This is a
   BUILD-PROCESS personality, inherited by children and never recorded in the
   image — it does not weaken ASLR for the shipped service, which is the
   crucial difference from `PYTHONHASHSEED`. **All 14 layers then byte-identical,
   zero differing files.**
6. **`3019` vs `3020`: identical layers, different config.** Exactly one field
   differed anywhere in the config: the per-step history `comment`, written by
   buildah as `FROM <intermediate image id>` (`FROM 4c7a47e353dc` vs
   `FROM 3dae308ad3af`). `--timestamp` normalises the FINAL commit, but the
   intermediate images `--layers` creates still take `created` from the wall
   clock, so their ids differ and leak into the final config. Fixed with
   `--omit-history`. **Cost: `podman history` on the shipped image no longer
   lists per-instruction steps.** Nothing in this repo reads image history
   (checked across `scripts/`, `tests/`, `deploy/`), and
   `scripts/check_deploy_assets.py:112` exists to keep secrets OUT of image
   history, so this helps there. If that trade is ever judged wrong, the
   fallback is to keep history and verify at the `diff_id` level.
7. **`3021`/`3022` then `3023`/`3024`: the archive wrapper, twice.** First, the
   image TAG carried `$SLURM_JOB_ID` and `podman save` writes it into
   `index.json` as `org.opencontainers.image.ref.name`, so two byte-identical
   images produced different archives; the tag is now fixed (safe — each job
   has its own private store). Then, with manifest AND config byte-identical
   and all 20 members present in the same order with identical content hashes,
   `oci_archive_sha256` STILL differed: `podman save` stamps each tar member's
   mtime with the wall clock as it writes. 15 of 20 members differed in mtime
   and nothing else, one second apart. The archive is now repacked with
   `--sort=name` and `--mtime=@$SOURCE_TIMESTAMP`, and a new gate
   **`oci_archive_reloadable`** loads it back — repacking a tar podman cannot
   read would be a worse defect than the one being fixed.


The two ownership divergences under rootless *single mapping* remain
untouched, by the same 2026-08-22 decision — **do not attempt to fix them
under #12**, they are SR-094/#62:

1. `useradd --create-home --uid 1000 serve` cannot chown the home directory, so
   `/home/serve` is emitted `0/0`. The mapped build emitted it as host
   `2460295:2460295`, i.e. container `1000:1000`.
2. The same `useradd` layer **re-emits `etc/shadow` and `etc/gshadow` as
   `0/0`, regressing them from the base image's `0/42`.** The base layer of the
   archive reads `-rw-r----- 0/42 501 etc/shadow`; the `useradd` layer of the
   job-`2453` archive reads `-rw-r----- 0/0 528 etc/shadow`, and the same for
   `gshadow`, `shadow-` and `gshadow-`. The mapped build kept them at host gid
   `2459337` = container gid `42`, so this is a consequence of
   `overlay.ignore_chown_errors=true` swallowing the failed chown, not of
   anything in the Dockerfile. It is harmless — nothing in the image reads
   those files, the entrypoint does not authenticate, and they are already
   mode `0640` — but it is a second unrecorded divergence, and a byte-identical
   image still requires a builder with real subordinate ID ranges: CI, or any
   host with `/etc/subuid` populated. **The currently-published production
   image (job `2892`, the one whose digest is in ACR and `main.bicep`) recorded
   `subid_mode: "single"`, so it already carries both divergences.**

**Hash pinning — DONE (2026-08-23, #12), proven by a real build, not just
code.** `pip install --require-hashes` was unused everywhere, and
`constraints-linux-py310.txt` carried `==` version pins only. A `==` pin
constrains which *version* a resolver picks; it does not constrain which
*file* that version resolves to, and with more than one index in play — the
torch layer uses `download.pytorch.org/whl/cpu`, everything else uses PyPI —
the same `name==version` could in principle be served by either host with pip
unable to notice a substitution.

What changed: `constraints-linux-py310.txt` now carries a
`--hash=sha256:...` on 187 of its 188 pins, generated by the new
`scripts/generate_hashed_constraints.py` (`pip download` + `pip hash`,
resolved through the SAME two-index configuration — PyTorch CPU index plus
PyPI — that `docker/Dockerfile`'s torch layer uses, so the recorded hash is
for the `+cpu` build, not whatever plain PyPI would resolve `torch==2.6.0` to).
Every non-torch hash was independently spot-checked against PyPI's JSON API
(`absl-py`, `numpy`, `fastapi`, `sympy` all matched one of PyPI's published
digests for that exact version). `nemo-toolkit==2.8.0rc0` is the one
unhashed pin — it was never published to any index (confirmed: `pip download`
lists every other 2.x release but not this rc), so `pip download` cannot
fetch a file to hash. It doesn't need one: `docker/Dockerfile` installs it
from a direct GitHub source-archive URL, and a direct-URL requirement's hash
comes from a `#sha256=...` fragment on the URL itself, not from the
constraints file — a `--hash=` line there would not even be consulted for it.
That fragment (`#sha256=491f50f441c4097b95417a93286171a9fc92582acca71c7492d00d500247f9f0`)
was computed from the actual archive bytes at the pinned commit
(`curl -sL .../8cad3a635a36782cb91571edcb4d1c4ec07b836e.tar.gz | sha256sum`), not asserted.
pip itself is hashed too, off its own new one-line
`pip-bootstrap-requirements.txt` — necessary because `pip install --hash=...`
is not accepted as a bare CLI flag outside a requirements/constraint file
(verified: pip 26.1.2 replies "no such option: --hash").

**Enforcement mechanism, corrected after a real build failure (job `2997`,
2026-08-23) — pip's hash-checking mode is a GLOBAL, automatic switch, not
something `--require-hashes` flags scope per line.** The original plan here
was wrong: it assumed `--require-hashes` on individual `RUN pip install`
lines (the pip bootstrap, torch/torchaudio, NeMo) would enable hash-checking
only for those lines, leaving everything else — the production stage's final
`pip install --no-deps .` and the development stage's `pytest` install —
unaffected. Job `2997` failed on the first of those:

```
ERROR: Can't verify hashes for these file:// requirements because they
point to directories:
    file:///opt/dicon_serve
```

pip's own error text explains why: hash-checking mode "turns on
automatically when any package has a hash." `PIP_CONSTRAINT`/
`PIP_BUILD_CONSTRAINT` are `ENV`, set once for the whole image, and the
moment `constraints-linux-py310.txt` gained 187 hashes, EVERY `pip install`
able to see that file — which, via `ENV` inheritance across `FROM runtime AS
...`, is every stage — entered hash-checking mode, regardless of whether
`--require-hashes` was passed. The flags on the bootstrap/torch/NeMo lines
were never what turned hashing on; they are left in place as assertions ("I
expect this to already be true") that fail loudly if the constraints file
ever loses its hashes. Reproduced locally with `pip install --dry-run`
before touching the fix (a throwaway local package under a hashed
`PIP_CONSTRAINT` hits the identical error), and the development stage's
`pytest==9.1.1` install was confirmed to have the same problem for a
different reason: `pytest` and its transitive deps (`iniconfig`, `pluggy`,
`exceptiongroup`, `tomli`, …) aren't in `constraints-linux-py310.txt` at all,
so hash-checking mode (auto-enabled by the file's other 187 hashes) has
nothing to check them against. **Fix, verified with `--dry-run` before
resubmitting a build:** clear both variables for exactly those two `RUN`
lines — `PIP_CONSTRAINT= PIP_BUILD_CONSTRAINT= pip install ...` — which is
safe because neither line resolves anything the constraints file would have
covered (the local install is `--no-deps`; pytest was never meant to be
governed by that file).

**What did NOT break, contrary to this ticket's original risk analysis:**
the PEP 517 isolated build environments for every sdist this image installs
(NeMo, `antlr4-python3-runtime`, `sox`, `kaldi-python-io`, `docopt`, `wget`)
built their wheels successfully in job `2997`, even though `wheel` has no
hash anywhere in the tree and the brief predicted a global hash requirement
would propagate there and hard-fail. It didn't, in this build. Treat that as
an observation about these specific sdists, not a general proof that
isolated build environments are exempt from the auto-enable rule.

**What is hash-verified, stated exactly, so this doesn't quietly become
"everything except pip and the build env" without saying so:** the pip
bootstrap, the torch/torchaudio install, and the NeMo extra plus its six named
companions (`numpy`, `omegaconf`, `soundfile`, `fastapi`, `uvicorn`,
`websockets`) and their full transitive closures are hash-checked.
**Not hash-verified:** the PEP 517 build environments for the NeMo sdist and
for `pip install .` (their `setuptools`/`wheel` fetch is governed only by
`PIP_BUILD_CONSTRAINT`'s version pin, not a hash — now confirmed empirically
not to need one for this image's specific sdists, not proven safe in
general); the final `pip install --no-deps .` of the local source tree
(which, since the fix clears `PIP_BUILD_CONSTRAINT` for that command too,
also loses the `setuptools==83.0.0` version-pin coverage it had before
hashing existed — a small, accepted regression, since `--no-deps` means it
resolves nothing else); and the development stage's `pytest==9.1.1` (not
part of `constraints-linux-py310.txt` at all — it is a CI/dev-only
convenience install with its own unpinned transitive deps (`iniconfig`,
`pluggy`, …), out of scope for this pass).

**Validated locally before any build, per the mechanism this ticket's brief
required:** `pip install --dry-run` reproduced the real hard-fail on a
deliberately wrong hash ("THESE PACKAGES DO NOT MATCH THE HASHES"). The torch
layer's exact command (`--require-hashes --constraint ... --index-url
download.pytorch.org/whl/cpu --extra-index-url pypi.org/simple torch==2.6.0+cpu
torchaudio==2.6.0+cpu`) was installed for real (not `--dry-run`) into a throwaway
venv and succeeded, including its full transitive closure (`filelock`,
`typing-extensions`, `networkx`, `jinja2`, `fsspec`, `sympy`, `mpmath`,
`MarkupSafe`) resolved entirely from constraint-file hashes despite none of
them being named on the command line. Against that same populated venv, the
NeMo layer's exact command (with the URL fragment) was then run with
`--dry-run` and resolved its ~180-package extra end-to-end with every hash
satisfied, and correctly did NOT re-download torch/torchaudio (already
installed, satisfying the requirement) — reproducing the two-layer install
order the real image build depends on, not just the packages in isolation.
That same dry-run discipline is what caught the two lines above BEFORE a
second failed Slurm build, once job `2997`'s actual failure pointed at them.
`scripts/generate_hashed_constraints.py` is also the (previously entirely
absent) regeneration path for future version bumps.

**Proof, not just a plan: job `2998` built the image with hash-checking mode
ACTIVE end to end and passed.** `complete: true`, all five gates true, and
`constraints_matched` **188 of 188** — the same count and the same 188
package versions as every pre-hashing build, diffed version-for-version
(**zero version drift** introduced by hashing). Hash-checking mode being
active means a single wrong hash hard-fails the build; `2998` is evidence
that did not happen, not an assertion that it can't. Every Slurm build since
— `2999`, `3004`, `3005`, `3008`, `3009` (see the byte-reproducibility entry
above, where these same jobs are used to chase down remaining nondeterminism)
— has repeated the identical `188/188` match.

**Redistribution is cleared, and the notices now ship.** The review is
done: [`LICENSING.md`](LICENSING.md) records that both NVIDIA checkpoints are
under the NVIDIA Open Model License (royalty-free commercial use, sale and
service hosting) and that the TS-ASR-Whisper and NeMo code is Apache-2.0. The
mechanical half is done too, under SR-007 (commit `721ed10`): root `LICENSE`
(Apache-2.0) and root `NOTICE` (TS-ASR-Whisper, NeMo, and the NVIDIA Open Model
License line for both checkpoints and for SE-DiCoN-en as a Derivative Model)
exist in the repository, and `docker/Dockerfile` copies both into the image.
**Verified inside the artefact, not merely asserted:** layer 12 of the job-2457
OCI archive contains `usr/share/doc/dicon-serve/LICENSE` and
`usr/share/doc/dicon-serve/NOTICE`. This paragraph previously said the notices
“are not shipped yet” and told the reader to withhold publication until they
existed; that was stale as of SR-007 and contradicted the job-2457 record above.
The SR-007 precondition on publishing an image or source package is satisfied.

**The corpus-provenance limit is removed (SR-006, closed 2026-08-20).** It was
recorded here as the one licensing question that could still block launch, on
the assumption that NOTSOFAR-1 was absent from the SE-DiCoN-en fine-tuning
corpus. **That assumption was wrong.** The owner read the fine-tuning manifest
on 2026-08-20 and found NOTSOFAR-1 present at weight 6
(`se_dicon_ml_v1.yaml:53-54`, in the DiCoNe training tree outside this repo —
the owner's read, not an agent verification here). It blocks nothing: NOTSOFAR-1
is **CC BY 4.0**, verified from the dataset's `DATA_LICENSE` and the shipped
`LICENSE.txt`, so commercial use is permitted and what is owed is
**attribution**. `NOTICE` §4 carries it; the Hugging Face model card for
`Adnan256/SE-DiCoN-en` does not yet — the only residual obligation, **SR-084**.
See `LICENSING.md` §6.

**Promote the verified CPU artifact to deployment storage.** The historical
`prequant_current` artifact was built with PyTorch `2.6.0+cu124` and remains
only for reproducing earlier measurements. Slurm job `617810` built the
hash-complete `2.6.0+cpu` replacement and matched every speaker transcript and
word timestamp on the paired 32.8-second overlapped sample. Its state file is
1,116,878,104 bytes with SHA-256
`60b2ea76330598212b5f534674e1a866b56f5470eba4e1bdfb269ab8d0bafdc6`.
Job `617815` also loaded this exact artifact through the actual network service
and completed paced, burst, mixed-duration, and cancellation sessions.

**DONE 2026-08-19 — but the published artifact is the AMD build, not job
`617810`.** Job `617810` was built on Intel; every target host is AMD EPYC, and
`AZURE_VALIDATION.md`:113-118 records two independent AMD builds agreeing
byte-for-byte, so the AMD artifact is the one that remains rebuild-verifiable on
the fleet that runs it. Published to
`speechrelayartifacts` / `models` / `dicon-serve/2026-08-19-amd64`, state file
1,116,878,104 B, SHA-256
`32e7ef5975fa877c6be2e946816fd359ed41b9fe17a16c9a693a72141b2bb198`. The Intel
artifact (`60b2ea76…`, same size) was deliberately **not** published. See
`DEPLOYMENT.md` for the published blob list and the auth model.

**The production service cannot run in this cluster's `dicon-cpu` env.** That
environment has torch `2.6.0+cu124`; the artifact records the build that packed
it, and quantized packed parameters are not portable across builds. So the
hash-complete `2.6.0+cpu` artifact will not load there, while the only artifact
that will load there (`prequant_current`) has no per-file hashes and is
refused by `require_artifact_hashes=True`. Every service job therefore runs in
the `+cpu` virtualenv from `slurm/build_cpu_artifact.sbatch`. Jobs `617857` and
`617860` failed on exactly this before the sbatch defaults were corrected — the
committed defaults had never been the configuration that was measured. A
long-lived `+cpu` environment, or a CI-built image, would remove the trap.

**`torch.compile` was never attempted.** FDDT and enrollment are applied through
the encoder's explicit conditioning callback, which `torch.compile` would have
to trace through. Now that they are real forward arguments rather than hooks
this is more tractable than it was, but nobody has tried it.

**Multi-hour identity drift remains unverified.** Job `617858` ran one full
3600-second session through the real scheduler: RSS flat at 4.12 GB and CPU per
audio second flat at 7.816 +/- 0.075 across a 10x growth in transcript length,
so neither memory nor per-step cost grows with session length. That is a
*resource* result. Sortformer still carries identity state, and whether the
same speaker keeps the same slot over hours needs a suitable annotated corpus;
this run had no reference to score against.

**`main.bicep` could not have deployed as committed, and no offline check
ever caught it (found 2026-08-22, while preparing a real deployment, refs
[#12](https://github.com/adnan-azmat/speechrelay/issues/12)).** `storage`,
`registry` and `vault` were each declared `existing` with no `scope:`, so all
three resolved in the DEPLOYMENT's resource group. The real subscription
splits them across two: `speechrelayartifacts` (storage) and `speechrelayacr`
(registry) both live in RG `speechrelay-artifacts`; `kv-speechrelay-dev`
(vault) lives in RG `speechrelay-dev` — verified read-only with
`az storage account show`, `az acr show`, `az keyvault show`. No single
resource group holds all three, so no value of a single implicit scope could
have worked. `az bicep build`, `az bicep lint` and
`scripts/check_deploy_assets.py` all passed throughout — the template is
syntactically and semantically valid Bicep, so nothing offline can see that
its RG topology is wrong. Only a real `az deployment group create` (or a
`--what-if` against the real resource groups, which was not tried here either)
would have failed, with three resources not found. Fixed by adding
`storageResourceGroupName`/`registryResourceGroupName`/
`keyVaultResourceGroupName` parameters (each defaulting to
`resourceGroup().name`, so a co-located deployment is unchanged) and scoping
`registry`'s `existing` block and the three role-assignment modules to them.
`storage` and `vault` no longer have top-level `existing` declarations in
`main.bicep` at all: BCP139 forbids an inline `Microsoft.Authorization/
roleAssignments` from targeting a cross-resource-group `existing` reference,
so each role assignment moved into its own module
(`deploy/azure/modules/storage-blob-reader.bicep`,
`registry-pull.bicep`, `vault-secrets-user.bicep`) deployed with `scope:
resourceGroup(<param>)`, and once that was the only use of `storage`/`vault`
in the parent file, keeping them as unused top-level `existing` resources
would itself have failed `az bicep lint`'s `no-unused-existing-resources`
rule — an offline check catching a problem the fix itself introduced, which is
exactly the kind of thing worth verifying by actually running the tool rather
than reasoning about it. `registry` stays at the top level because
`registry.properties.loginServer` is still read there to build the
`__REGISTRY_SERVER__` cloud-init substitution.

**This is direct evidence for the owner's 2026-08-22 decision that offline
proofs alone do not prove deployability.** `scripts/check_deploy_assets.py`
exists specifically because nothing had ever read `main.bicep` or
`cloud-init.yaml` before it did, and its own docstring already says what it
does not prove: "that any of it works on a host." This defect sat inside that
gap — a template that compiles, lints clean, and has never been deployed even
once, anywhere, against its real target resource groups.

**RESOLVED 2026-08-30.** The owner settled the fleet shape, so the reason for
leaving the defaults alone no longer holds: the template now defaults to
`Standard_F16als_v6 x1` with `workerCores=8`, `workersPerVm=2` and
`maxSpeakersPerSession=2` — 16 vCPU, inside the 20-vCPU `centralindia` quota,
and the layout `MEASURED_MAX_SESSIONS[(8, 2)] = 3` was measured on
(`AZURE_VALIDATION.md` §23). `check_deploy_assets.py` now fails if the
template ever declares a `(cores, speaker cap)` pair with no measured point.
The defaults had still **never been deployed** at the time of writing.
*(SUPERSEDED 2026-09-05: the `Standard_F16als_v6 x1`, `workerCores=8`,
`workersPerVm=2` defaults have since been deployed end to end — see
`AZURE_VALIDATION.md` §§24–26. Preserved as history.)* The original entry follows.

**The default `vmSku`/`instanceCount` pair also cannot deploy into the
current quota, and is unrelated to the RG-split defect above.**
`Standard_F32s_v2 x2` requests 64 vCPU; the `speechrelay-dev` subscription's
`centralindia` regional quota is **20 total vCPUs**, with **4 already in use**
elsewhere (checked 2026-08-22 via `az vm list-usage --location centralindia`).
`docs/DEPLOYMENT.md` §8 already flagged in prose that "its defaults exceed a
20 vCPU regional quota"; that warning is now also on the `vmSku` and
`instanceCount` parameters themselves in `main.bicep`, where a deployer
actually sees it before typing `az deployment group create`. The defaults were
deliberately **not** changed: no entry in `DECISIONS.md` settles a fleet SKU
or instance count, `AZURE_VALIDATION.md` §16 (SR-008) measured only
single-host capacity on `Standard_F16als_v6`, and its own record explicitly
freezes "any... fleet or autoscaled figure" pending further work. Silently
substituting a default that merely happens to fit today's quota would invent
an evidenced production choice that has not actually been made.

### SR-021 issued-key store limits

`TableKeyStore`'s storage contract is verified against real Azure Table
Storage. Revocation remains bounded by the configured cache TTL plus
propagation, and `last_used_at` is coalesced at roughly 60 seconds rather than
real time.

When `DICON_KEYSTORE=table` is exposed on a routable address, the global token bucket now bounds storage-hitting verification lookups from syntactically valid random tokens. It does not limit request volume, and its faster throttled path is externally distinguishable by timing. The storage contract is verified against real Azure Table Storage, but the static-vs-keystore timing distinction in `_authorize` is documented but not measured.

### The zone publishes no DMARC (SR-040, #31) — SPF and DKIM now exist

**Updated 2026-08-30.** `speechrelay.online` is no longer bare. Cloudflare Email
Routing was enabled that day and the zone now carries **five records**: three
`MX` to `route1/2/3.mx.cloudflare.net`, an SPF `TXT`
(`v=spf1 include:_spf.mx.cloudflare.net ~all`), and a DKIM `TXT` at
`cf2024-1._domainkey`. Four addresses — `contact@`, `privacy@`, `security@`,
`support@` — forward to one verified destination; the catch-all is disabled
(drop), which is the safe default.

**DMARC now exists, at `p=none`** (added 2026-08-30, verified resolving over
public DNS): `v=DMARC1; p=none; rua=mailto:dmarc@speechrelay.online; fo=1`,
with a `dmarc@` routing rule forwarding aggregate reports to the verified
destination. `rua` deliberately points at an address ON this domain: a report
address at an external domain would need that domain to publish an
authorisation record we cannot create.

**`p=none` observes; it does not enforce.** A spoofed message still gets
delivered — what changes is that receivers now report it. **Do not raise to
`quarantine` or `reject` until the reports show every legitimate sender
aligned**, or #68's login mail and Stripe receipts will start disappearing.
That is the remaining work on this item; the zone is no longer bare.

**One trap for whoever wires transactional email (#68):** the SPF record
authorises **only** Cloudflare's mail servers. Auth.js login mail and Stripe
receipts sent through any other provider will **fail SPF** until that provider
is added to the record. Adding a sender means editing this SPF record, not
creating a second one — a domain with two SPF records fails outright.

### `TableKeyStore` storage contract verified against the real service (SR-030, #27)

`TableKeyStore._add_consumption` now uses the ETag read in the same attempt for
a conditional update, with at most five jittered retries; exhaustion or a
backend with no ETag raises rather than falling back to an unconditional write.
The 2026-08-29 real-Azure run against the dedicated throwaway table
`apikeysverifykvtd5pgk` passed all 11 gates: all fields, salt, and digest
round-tripped exactly; empty scopes, `None` quota/project values, MERGE
revocation, 404 mapping, and teardown behaved as expected; and REPLACE
**observably** preserved accrued state. Four `TableKeyStore` instances made 12
concurrent distinct `add_consumption` calls and summed exactly to 19.5 s. Its
deliberately unconditional writer lost 14.0 of those 19.5 s on the real
service, confirming the ETag fix prevents a real race. This lifts the paid-tier
blocker for the storage contract only: it was one process on one host, not a
multi-worker fleet or load test; no worker, service, HTTP, session, audio,
capacity, RTF, or accuracy result came from it. It used the existing
`speechrelayartifacts` account (`centralindia`), created no new billable
resource, and cost table transactions only.

The run required a temporary Storage Table Data Contributor assignment scoped
to that account, because subscription Owner does not grant table data-plane
access; it was revoked afterwards, returning the account to its prior Blob
roles. An earlier attempt failed all 11 gates during RBAC propagation with
`AuthorizationPermissionMismatch`; its orphaned table was deleted during
teardown. Zero `apikeysverify*` tables remain.

Revocation under load remains bounded by `DICON_KEYSTORE_CACHE_SECONDS`
(default 5 s) plus storage propagation, not instant. The soft quota's
one-session overrun is unchanged: it comes from admission-time balance checks,
not the accounting write. When `DICON_KEYSTORE=table` faces a routable address,
syntactically valid random tokens defeat the negative cache and force one Table
point read per request on a CPU-bound host. It is inert while the setting is
unset by default and partly mitigated by the lookup throttle, but needs
per-source failed-lookup throttling or a rate-limiting layer before exposure.

### #27 aggregation is offline only; Lago push is absent

`scripts/usage_aggregate.py` is a deterministic, idempotent stdlib reducer over
shipped batches: it bills the maximum `cumulative_audio_seconds` per
`session_id` and fails conflicts rather than resolving them silently. There is
no Lago push — no HTTP client, SDK or API shape — and nothing has run against
real shipped blobs: every test input is a synthetic `tmp_path` batch. Metering
remains OFF by default (`usage_journal_path=None`) and has never run on a
production host.

### #62 ACR build has run; cross-builder byte identity and service proof remain open

The ACR Tasks path ran for the first time 2026-08-29 — validation arm `cu4`
then push arm `cu5`, both `Succeeded`, all gates passed, none weakened — and
pushed
`dicon-serve@sha256:eb5a67e70442b3d21ecc98b2b37a03d617a5c4ef790c9ee19cc432cd77196a56`
(tag `cu5`). Full record in `DEPLOYMENT.md` §13. What stays open:

* **No byte identity with any cluster build.** The builder differs
  (BuildKit/Moby 23.0.7 vs podman/buildah) and possibly the host
  microarchitecture; invariant 7 makes the int8 artifact
  build-architecture-specific, and no `oci_archive_sha256` comparison against
  jobs 2892 / 3025-3028 was made. Cross-builder reproducibility remains open.
* **A built image is not a proven service.** No model was loaded, no audio
  sent, no WebSocket served; `slurm/smoke_container.sbatch` (job 2893,
  36 gates) remains the authoritative service proof.
* The run's durations are pipeline timings on a 2-vCPU ACR agent — no
  capacity, RTF or accuracy number comes from them, and one ACR Basic run
  within its limits is not a capacity statement.

### The usage journal is unbounded on disk (SR-030, #27)

`UsageJournal` has a separate-process rotation/ship command, but it limits
growth only when an operator actually schedules it. This lane supplies no
schedule outside the Azure cloud-init template; without one the file remains
unbounded, with no proactive free-space or file-size check.

Write failures themselves are survivable by design: they are counted and
swallowed, so accounting degrades without touching inference.

**The scheduler-stall hazard this entry used to describe is FIXED** (2026-08-28).
`security-reviewer` found that the write was a synchronous `fsync` on the single
model-owning scheduler thread, where a *stalled* filesystem — a hung network
mount, a FIFO with no reader — would have blocked every session on the worker,
not just the one being metered. Writes now happen on a dedicated writer thread
behind a bounded queue; `emit` formats the record on the caller and enqueues it
without blocking, and a queue too full to accept is counted as a dropped record.
The cost is a narrower durability guarantee: a queued but not-yet-fsynced record
is lost if the process dies. `Scheduler.shutdown` drains the queue with a bounded
join, so an orderly shutdown loses nothing and a stalled writer delays shutdown
rather than preventing it. Pinned by a test that was verified to HANG (timeout,
exit 124) against the synchronous version.

---

## Worth doing next

### 1. Broaden multi-session capacity coverage

The scheduler and versioned service are implemented, and the Sortformer join
test matches independent execution within `7.75e-7`. With the final two-row ASR
forward ceiling, jobs `617832` and `617833` measured paced loads plus burst,
mixed-duration, and cancellation arms through the real WebSocket service. Four
MT sessions and one TS session are the shipped safe points on 16 physical cores;
eight MT sessions and four TS sessions fell behind.

A same-node density follow-up (jobs `617876`, `617878`, `617879`) found that
the single 16-thread process is not the best host layout: two pinned eight-core
MT workers served eight total sessions at 6.59 audio-s/s and 2.61-second worst
p99 partial lag, while four pinned four-core TS workers served four total TS
sessions at 1.83-second worst p99 lag. The cost was 6.96 GB and 13.64 GB total
RSS respectively. Treat these as opt-in deployment profiles until they are
repeated across nodes and real three/four-speaker traffic; the conservative
per-worker defaults remain unchanged.

The paired ASR diagnostic found an important precision boundary: fp32 staggered
rows were transcript-identical, while dynamic-int8 rows changed with the batch
cohort because PyTorch chooses an activation scale over the current tensor.
Caches remain isolated, but int8 output is not bit-independent of co-tenants.
Job `617802` completed the 2,620-cut, 53,116-word paired gate at a 16-row
ceiling. Observed cpWER deltas were only +0.041 to +0.081 pp, but every 95%
upper bound exceeded the predeclared +0.10 pp non-inferiority margin (worst
upper bound +0.225 pp). Sixteen-row cross-session int8 batching therefore
failed the gate. Full batch-2/4/8 reruns were jobs `617823`, `617821`, and
`617822`. Batch 2 passed every schedule (worst 95% upper bound +0.059 pp);
ceilings 4 and 8 failed. The two-row forward ceiling is adopted separately from
the 16-row admission budget. The final capacity reruns retained the four-MT and
one-TS defaults. Remaining coverage gaps are simultaneous four-real-speaker MT
meetings, mixed MT+TS traffic, deployment-corpus variation, and repeated runs
for confidence intervals; do not raise admission from the single campaigns.

### 2. Sortformer enrollment prefill — resolved for full enrollments

Job `617862` measured the enrollment key/value cache (−6.8% session CPU, −27.4%
ASR worst step, bit-identical) and, more usefully, split enrollment setup into
its two serialized halves for the first time:

| phase | worst | sliceable? |
|---|---:|---|
| ASR enrollment memory | 0.440 s | no — chunking changes the attention context |
| **Sortformer prefill** | **1.458 s** | **yes — already a chunked streaming loop** |

Job `617906` resolved this without scheduler slicing. A full 12-second clean
enrollment now uses one 192-frame prefill step, while live audio restores the
accuracy-qualified 12-frame cadence. Sortformer prefill fell from 1.874 s to
0.181 s and total setup from 2.327 s to 0.636 s on four cores. A 40-session
end-to-end gate preserved 29 correct admissions, three false rejections, zero
wrong-speaker admissions, and zero absent-target accepts. Short enrollments
keep the original cadence.

An optional exact-PCM cache reduced a repeated enrollment setup to 0.043 s at
~10.2 MiB per cached entry. It remains opt-in because derived voice state is
retained in process memory.

Two further TS costs remain:

* **A lone TS session never batches.** With `max_asr_batch_rows=2` and one
  enrolled row, every forward pays the full fixed per-step cost. The model
  supports mixing enrolled and unenrolled rows in one pass (`active_mask`
  zeroes the update for rows with no enrollment), but `_pack_enrollment`
  forbids it, and mixing would make MT rows pay the enrollment FFN. Measure
  before relaxing.
* **A single paired run cannot resolve a 5% effect here.** In job `617862` the
  untouched Sortformer gauges moved −3.5% RTF and −21.4% worst step between
  arms. Any future change of this size needs repeated runs, not one campaign.

### 3. Decide the mixed MT+TS limit on a second campaign

Job `617864` ran the mixed arms and the specific fear behind
`max_sessions_with_enrollment=1` did not materialise: MT and TS partial lags
tracked each other within 0.3 s at every load, and enrollment setup stayed at
its solo ~1.5 s until a second TS session contended for the model owner.
**1 TS + 2 MT** measured 81.2% CPU at 2.35 s partial-lag p99 — comparable to
the shipped four-MT operating point. 1 TS + 3 MT (92.3%) has too little margin;
two enrolled sessions saturate.

The default is deliberately **not** raised on this evidence. It is one
campaign, one node, one corpus, 12-second sessions producing at most two real
speaker rows — and this project's own rule is not to raise admission from a
single campaign. To justify `max_sessions_with_enrollment=3`:

1. repeat `slurm/benchmark_service_mixed.sbatch` on at least two nodes for a
   confidence interval;
2. include sessions with three and four genuine speakers, which is the
   coverage gap that also blocks item 1;
3. re-run with the wide-prefill implementation above, since it changes the
   interaction being measured.

### 4. Broaden the target profile to additional enrolled domains
The current `12:4` result is decisive on 150 non-leaky enrolled Libri2Mix
mixtures. A real far-field corpus with clean external enrollment would establish
how much of the gain transfers beyond read-speech mixtures. This is validation
of scope, not a blocker: both the older 750-mixture campaign and the current int8
CPU run agree strongly.

Do not replace enrollment-prefilled Sortformer with ReDimNet2-B0/B1 based on
clean-speaker verification EER. The paired causal screen in jobs
`617848`--`617852` found no accuracy gain over TitaNet: both models identified
only 7/30 present targets at zero observed absent accepts. If speaker embeddings
are revisited, the next experiment is a new candidate-extraction mechanism—not
another encoder swap. Use fixed-duration causal buffers, separate calibration
and held-out speakers, far-field/noisy enrollment, and enough absent trials for
the desired FAR bound (about 299 zero-accept trials for a one-sided 95% upper
bound near 1%). Only then run an end-to-end live-engine comparison measuring
target WER, lock latency, worst-step CPU time, and genuine concurrent sessions.

Mixed MT+TS traffic is measured by job `617857`
(`slurm/benchmark_service_mixed.sbatch`), which runs paced 1+1, 1+2, 1+3 and
2+2 TS+MT arms and reports each mode's latency separately — the question is
whether MT sessions degrade while a TS session occupies the model owner with
enrollment, which an aggregate would hide. Do not relax
`max_sessions_with_enrollment=1` until those arms are read.

### 5. Try a Sapphire Rapids or newer CPU
AMX-INT8 should accelerate the shipped int8 path with no code change, and would
make bf16 a real option for the first time. `cpu_features()` reports what a host
has. Ice Lake was already 1.8x Cascade Lake at identical precision; the
generation gap has been worth more than any precision choice so far.

### 6. Static (QDQ) quantization
Only *dynamic* int8 was tried. Static quantization with a calibration set could
plausibly do better, at the cost of curating calibration audio that matches
deployment audio. Untried.

### 7. NUMA pinning, and a socket-per-worker layout
Cheap to test, plausibly several percent on a 2-socket host.

### 8. SR-099 (#67): azure packages are hash-pinned into the image — reachable, NOT verified against Azure

`TableKeyStore` (`dicon_serve/service/keystore.py`) imports
`azure-data-tables` and `azure-identity` lazily, and neither was installed in
the image: an install under hash-checking mode cannot pull an unhashed package,
so `DICON_KEYSTORE=table` had no code path in production. Fixed by adding both,
plus their complete transitive closure, as fully hash-pinned entries:

* New pins (8), resolved with `pip download` against the image's exact target —
  **CPython 3.10.20, linux-x86_64, pip 26.1.2** — from PyPI:
  `azure-data-tables==12.7.0`, `azure-identity==1.25.3`, `azure-core==1.41.0`,
  `cryptography==50.0.0` (`cp39-abi3-manylinux_2_28_x86_64`, the wheel both
  glibc 2.28 and the image's glibc 2.31 select), `isodate==0.7.2`,
  `msal==1.38.0`, `msal-extensions==1.3.1`, `pyjwt==2.13.0`. The rest of the
  closure reconciled against pins that already existed with **zero version
  conflicts** (`yarl`, `multidict`, `propcache` were already pinned via NeMo's
  aiohttp subtree; `cffi`, `pycparser`, `typing_extensions`, `requests`,
  `idna`, `urllib3`, `certifi` likewise; msal-extensions' `portalocker` is
  extra-gated and azure-core's `aiohttp` extra is not pulled). The constraints
  file now carries **196 pins, 195 of them hashed** (nemo-toolkit still hashed
  via its direct-URL fragment), up from 188/187.
* Both packages are NAMED on install lines — `requirements.txt` for bare
  installs, and a new `docker/Dockerfile` RUN line on the NeMo layer — because
  a constraints pin alone installs nothing and the build gate
  `no_constraints_absent_from_image` fails if a pinned package is missing.
* `slurm/build_container.sbatch` grew a `DICON_BUILD_ROOT` override (default
  unchanged: the main checkout) so a lane worktree can be built without
  touching any other checkout.

Evidence, cold builds at this tree's content state on node01, rootless single
mapping, same podman/builder type:

| | job `3346` | job `3347` |
|---|---|---|
| gates | all six true | all six true |
| `constraints_matched` | **196 of 196**, 0 mismatched, 0 absent | same |
| fast tier in-image | 301 passed / 16 skipped | 301 passed / 16 skipped |
| OCI archive bytes | 717,240,320 | 717,240,320 |

The two archives are **byte-identical**: `cmp` over the full bytes returned
equal (not merely matching recorded hashes); sha256
`07f5412e070e0e81d8ea63ca9578f0b76b7da0e68f38e7cd1a0b6befd3e007f0`,
`oci_manifest_digest sha256:981097b5…`. Same scope as the 2026-08-23 result:
same builder type only; cross-builder-type identity remains deferred to #62.
Job `3350` then loaded job `3346`'s archive into a fresh store on node01 and
ran both lazy imports inside the image: `from azure.data.tables import
TableServiceClient, UpdateMode` and `from azure.identity import
DefaultAzureCredential` succeeded, versions matching the pins.

What this does NOT prove: adding the SDK makes the import reachable, nothing
more. The storage contract was subsequently verified against real Azure Table
Storage; no capacity, RTF, or accuracy claim came from either result.

---

## Deliberately closed — do not revisit without a new mechanism

Each of these was measured, not guessed. The evidence is in
[`DECISIONS.md`](DECISIONS.md).

* Quantizing the diarizer (no speedup, real accuracy cost)
* `fifo_len < 188` (+11.1 pp DER, all speaker confusion)
* Shorter ASR lookahead or diarizer right context (worse on both axes)
* bf16 / fp16 on pre-Sapphire-Rapids CPUs (kernel dispatch, not cast overhead)
* fp8 anywhere (no CPU silicon until 2027)
* ONNX Runtime as the backend (+14 to +20 pp cpWER)
* CRIU checkpointing (no capability under Slurm; warm-fork works instead)
* Lazy Linear packing (wrong trade for a pre-warmed worker)
* Diarizer flicker smoothing (non-significant, mostly wrong-signed)
* Low-rank FDDT (+12.18 cpWER against a matched control)
* RNNT beam search (non-functional on this checkpoint)

---

## Method notes worth keeping

The corrections in this project were more expensive than the successes, and all
of them share a shape.

**A proxy metric can be blind to the failure you care about.** `fifo_len=40`
looked free at 99.45% *frame agreement*. It cost +11.1 pp DER, almost entirely
speaker **confusion** — which frame agreement cannot see, because the frames are
right and the identities are swapped.

**Short-clip checks hide long-session failures.** "Identical 20 token IDs on one
10 s wav" was true of the ORT port, which then scored +20 pp cpWER end to end.
That was the third time in the project a short-clip proxy passed and the real
protocol failed.

**Divergence from another system is not accuracy.** int8 differs from fp32
transcripts by ~12% and is *more* correct against ground truth. Score against
references, never against another system's output.

**Weight aggregates by reference words.** Averaging over datasets let a 145-word
set count as much as an 8,948-word meeting and inflated one cost figure 6x.
Aggregate only over datasets every arm completed, too.

**Do not extrapolate a scaling curve past where you measured it.** Capacity
extrapolated from batch ≤ 8 predicted ~45 streams; measured, it is ~24, because
the cheap-batching regime ends when the weights leave L3.

**Cheap in compute is not cheap in accuracy.** Both the `fifo_len` and the
`right_context` mistakes had *correct* RTF reasoning and wrong conclusions.

### 9. Session content storage is built but has never touched Azure (#47)

The worker can record audio and transcripts to a local spool, and a
`dicon-serve content ship` timer can upload them. **Neither has run against
real Azure Blob Storage**; no IMDS token has been fetched for the content path
and cloud-init has not been booted with these units. Everything below the
`BlobUploader` boundary is offline-tested only.

Known edges, all deliberate:

* **The worker trusts the caller's `store_content` flag.** Routing it through
  the key record would move the vendored `keystore.py` seam, so per-project
  enforcement lives in the control plane and is not enforced at the worker. An
  API caller can therefore ask for storage of audio containing people who are
  not our users. Defaults still protect the common case: absent means off.
* ~~A session that never emits `completed` leaks its spool directory.~~
  **Closed 2026-08-30**: `reap_spool` removes manifest-less orphans older than
  `DICON_CONTENT_SPOOL_ORPHAN_SECONDS` (default 86400).
* **Spool files are not mode 0600.** The session directory is 0700, so access
  is closed, but `usage_ship.py` tightens its own files to 0600 and this path
  does not.
* ~~Parts 3, 4 and 5 of #47 do not exist.~~ **Built and PROVEN against real
  Azure Blob Storage 2026-08-30** — `scripts/verify_content_blob.py`, 18 gates,
  all passed on a throwaway container (created and deleted the same hour):
  real PUTs, real List Blobs XML paginated across **5 pages** with a real
  `NextMarker`, real DELETEs removing exactly the expired sessions, an
  idempotent second pass, and the usage prefix untouched. **Only the IMDS token
  hop is still unproven** — it exists solely on an Azure VM. Nothing has run
  under a real managed identity, and cloud-init has not been booted with the
  reap timer.
* **Storage cost and egress are still unbudgeted and unmeasured.**

### 10. The overload arm has run and PASSED — read its scope narrowly (#58)

Job **5767**, node01, 300 s, 2-speaker clip. All three arms PASS: nine of nine
attempts refused with **HTTP 503 `overload` `retryable: true`** carrying the
right cap's message, every established session completing with no 1011, p99
deltas **0.036 / 0.067 / 0.079 s** against a 0.50 s allowance, and post-attempt
slopes all **negative**.

What it does NOT cover: one established session per arm, 300 s, **Intel**, one
run, no repeat. It proves the refusal path and non-disturbance, **not** capacity
or accuracy. Arms 2 and 3 raise `--max-sessions` to 4 only so the session cap
cannot fire before the speaker cap — **not a capacity claim**. The thresholds —
0.50 s p99 delta and 0.01 s/s slope — are **CHOSEN POLICY VALUES, NOT
MEASUREMENTS.**

### 11. Re-run the service smoke gate for the shipped key-store image (#12)

**The gate has run.** Slurm job `5820`, 2026-08-31, ran
`slurm/smoke_container.sbatch` against the shipped bytes: **all 36 gates true**,
three arms, byte-identical transcripts, and `podman load` reported image id
`ef5a0b4b…` — the config digest ACR's manifest `eb5a67e7…` names. So the image
does load both models and serve a WebSocket session. **Still open**: no arm set
`DICON_KEYSTORE=table`, so this *image* reaching a real table as the deployed
worker is still unexercised. Scope: 32.79 s clip, one client, Intel artifact on
an Intel cluster — no capacity, RTF or accuracy number comes from it.

### 12. Worker automatic repairs remain off pending a passing health probe (SUPERSEDED 2026-09-04 — see the amendments section below)

Worker automatic repairs are OFF by default. Turn them on only after a published
image whose `/ready` returns `ApplicationHealthState` has been verified on a
booted instance. Nothing in this lane has run on an Azure host: it is template
and offline-render work only.

### 13. The nginx ingress fan-out is unproven (SUPERSEDED 2026-09-04/05 — it has since carried live traffic; see the amendments section below and `AZURE_VALIDATION.md` §§24–26)

The ingress nginx fan-out has never carried real traffic. The fleet is scaled to
0, and nothing in this path was deployed to a host. nginx is deliberately the
only unpinned binary on the ingress tier, from the distro archive — an explicit
exception to this repository's hash-pinning.

### 14. No worker image carries the health response (SUPERSEDED 2026-09-04 — a carrying image was published and verified on a booted instance; see the amendments section below)

`/ready` now returns `ApplicationHealthState`, but no container image carrying
that response has been built or published. The worker health probe therefore
still cannot pass, and worker automatic repairs remain off.

### 15. Deployed cloud-init remains unverifiable (#75) (SUPERSEDED 2026-09-05 — #75 is CLOSED; see `The throttle's resolved key is live-verified (#75, CLOSED)` in the amendments section below)

`az vmss show` returns the deployed VMSS model's `customData` as `null`, so the
cloud-init content it actually carries — including the throttle variables — is
unknown. A rolling upgrade does not rerun cloud-init. Confirm with
`az vmss run-command invoke` against a live instance.

### 16. TS accuracy AMD arm has run and FAILED (#59)

The AMD arm ran on 2026-09-04/05 on `sr-ts-amd-01` (`Standard_F16als_v6`, AMD EPYC 9V74, 16 physical cores) in `centralindia`, resource group `sr-ts-amd`; it was created and deleted the same day, and `centralindia` reads 0/20 Total Regional vCPUs again. Paired against Intel Slurm job `6205` with `scripts/pair_accuracy_runs.py`, the verdict is **`failed_noninferiority`**: Δ **+0.274 pp**, 95% CI **[−0.080, +0.637] pp** against the predeclared **+0.10 pp** margin — CI upper bound **6.4x the margin**; `p_batched_worse` 0.9354 over 10,000 paired bootstrap samples. The target cpWER micro is Intel 25.1137% vs AMD 25.3876%; cp errors 11,372 vs 11,496 over an identical cp length of 45,282. Divergence is 663 of 3000 sessions differing in text, **474 discordant**, with 637 words worse against 513 better, net 124.

Every locking metric is bit-identical across the two silicons: correct locks 1902, false rejections 261, wrong-speaker locks 237, target-absent false accepts 2, and mean lock time 1.550241850683491 s — the same on both hosts. Only the int8 ASR moves, exactly as §9b found for DER on the MT arm. This settles one useful point: the 9.875% wrong-speaker lock rate of **#78** is a property of the model rather than of the host. The cost was approximately **$2.9**, inside the ~$10 ceiling. Full account: `docs/ACCURACY.md` §9d.

The ticket's question is now answered, and the answer is a failure, not a pass. **TS accuracy on AMD is NOT gated, and no TS accuracy claim may be published for AMD hosts — and every target host is AMD.**

### 17. Storage remains future behaviour and unrun against the real path

The legal pages describe the storage that does not exist as future behaviour.
The content-recording machinery below `BlobUploader` has still never run
against real Azure Blob Storage.

---

## 2026-09-04 amendments from the live go-live deployment

The items below supersede the older statements in this file that the deployed
cloud-init, nginx fan-out, and worker health response had not been observed.

### Live WebSocket completion closes 1000 (#79, CLOSED)

Cause found and fixed in the worker: uvicorn's sansio
`websockets_sansio_impl.py` `run_asgi` unconditionally calls `transport.close()`
when an ASGI WebSocket handler returns. Returning without an explicit close frame
therefore made the peer see 1006, including after `session.completed`. No tunnel,
nginx, or cloudflared hop was involved.

Deployment `sr-79-75-verify` on 2026-09-05 ran image
`speechrelayacr.azurecr.io/dicon-serve@sha256:991d18ccad881a39b68e28109c2d0c0b4f4ff72e29df4afdebff88211a932079`
(ACR Tasks run `cu8`); `docker inspect` on the instance confirmed both worker
containers ran that exact digest. `/ready` returned
`{"ready":true,"reason":null,"ApplicationHealthState":"Healthy"}` and
unauthenticated `/v1/metadata` returned 401. The fleet scaled back to 0 at
03:38:28Z after ~10 minutes, about **$0.11**.

`scripts/soak_concurrent.py` ran through Cloudflare edge → cloudflared → nginx
→ worker for 90 s, one session: `close=1000 samples=110 p50=1.651 p90=2.057
gaps={} errors=0 completed=True`, `sender_drift_s=0.00140`, flatness FLAT,
slope −0.00077, exit 0. The harness exits non-zero solely on a non-1000 close
code, so exit 0 is the assertion. This is the first time the service has ever
emitted 1000. Read narrowly: one client host, one Cloudflare edge,
`instanceCount=1`, 90 s, audio looped twice — a close-code proof only, with no
capacity, RTF, or accuracy claim. SIGKILL, host loss, and network partitions
remain abrupt 1006 on the wire because no close frame can be delivered.

### Abrupt loss still closes 1006, and that is a documented limit (#66)

The owner decided on 2026-09-05 that this does not block the playground launch.
#66 is demoted from launch blocker to documented limit. **Intentional close
paths now close cleanly:** **1000** on normal completion and **1001** on drain,
proven on the live fleet 2026-09-05 through Cloudflare edge → cloudflared →
nginx → worker (#79).

**SIGKILL, host loss, and network partition are not fixed and cannot be:** a
process that no longer exists cannot deliver a close frame, so a client sees
1006. This is a property of TCP and is equally true behind an L4 load balancer;
it is not specific to Cloudflare Tunnel. Cross-instance session resume would
require serialising live Sortformer state, RNNT decoder state, and TS enrollment
across hosts. It was judged not worth it and is explicitly out of scope.

Same-instance resume already ships behind `DICON_SESSION_RESUME`, default
**OFF**, deliberately: a detached session keeps holding its worker slot, and
the capacity model is one session per two physical cores. **The accepted cost
is that on instance replacement a playground user loses an in-flight session
and must retry.** Day one is a free, registration-gated, two-speaker playground,
so that costs the user a retry and nothing else.

### The throttle's resolved key is live-verified (#75, CLOSED)

The two-source live verification is recorded above: each worker charged the
client's real public address, not the ingress peer, and the no-credential case
also retained a client bucket. This closes #75's per-source discrimination
scope. **Not measured:** live exhaustion; the 120-token burst and 1/s refill
remain unit-tested only.

### Throttle bucket scope is per host when configured (#80, P2)

The two requests landed on different worker processes (`nginx` `least_conn`).
`DICON_AUTH_THROTTLE_DIR` now shares a host-local, flock-protected bucket
between co-tenant workers, so the deployed two-worker host has one 120-token
burst rather than two. The directory is tmpfs-backed and has no fleet-wide
scope. This does not reopen #75. Nobody has driven a source to
`throttle_exhausted: true` on the live fleet; exhaustion remains unmeasured.

### The concurrent-session ceiling is measured: four (2026-09-05)

Four is **FLAT**, five is marginal, and six is below realtime through the
production path. [`AZURE_VALIDATION.md` §24](AZURE_VALIDATION.md#24-the-concurrent-session-ceiling-through-the-production-path--four-not-six--2026-09-05)
has the numbers.

The former layout-specific proxy, `MEASURED_MAX_SESSIONS[(8, 2)] = 2`, is
replaced: it could only approximate the host ceiling through a per-worker cap,
while the real shared host budget now enforces four across co-tenant worker
processes. For the `2x8` layout, per-worker admission is again 3 and the host
total remains four. The deployed worker derives that budget from
`DICON_WORKERS_PER_VM=2`, `DICON_THREADS=8`, and
`DICON_MAX_SPEAKERS_PER_SESSION=2` against
`MEASURED_HOST_MAX_SESSIONS[(2, 8, 2)] = 4`; cloud-init sets no literal budget
by design. `DICON_HOST_SLOT_DIR=/var/lib/dicon/slots` maps to host
`/run/dicon/slots`, a tmpfs created per worker start. Published capacity is
unchanged at four.

**Residual #82 limit: a `6+0` nginx split admits only 3.** The per-worker cap
fires before the host budget has anything to say. `6+0` has NEVER been observed
on a real fleet: only `5+1`, `3+3`, `3+1`, and today's `2+2` have been observed,
so no rate is claimed. This is the remaining part of #82.

**The client cannot identify the admission limit.** `app.py:355` sends the
generic "session creation failed" for every admission limit. Only the worker's
`dicon_host_slot_rejections_total` distinguishes them.

### Cloudflare settings apply only to `api`

Only `api.speechrelay.online` is Cloudflare-proxied. `www`, `app`, `play`,
`docs`, and the apex are DNS-only, straight to Vercel, so Cloudflare never sees
their traffic and a Cloudflare zone setting cannot add, remove, or alter their
headers. HSTS was already live on those Vercel hosts as
`max-age=63072000` (2 years), with no `includeSubDomains`; that is Vercel's
default and would have to be changed in each Vercel project's headers config.
The HSTS change on 2026-09-04 therefore affects `api` only. Because the apex is
DNS-only, the `includeSubDomains` sent from `api` covers only
`*.api.speechrelay.online`, which does not exist; it becomes meaningful only if
a host is ever proxied at the apex.

Two zone findings were originally read and deliberately left unchanged because
neither was part of the agreed plan; each required an owner decision and one
API call. The owner decided both on 2026-09-04 and both were applied the same
day. Before:

```
always_use_https   "off"
min_tls_version    "1.0"
http://api.speechrelay.online/ready  ->  530, no redirect
```

Applied:

* `always_use_https` -> **`on`**
* `min_tls_version` -> **`1.2`**

`1.2` was chosen over `1.3` deliberately: 1.2 is the standard security baseline
and what a review expects, while a 1.3 floor would break older client stacks
(old OpenSSL and Python SDKs) for no meaningful gain on a public API.

Verified against live traffic, not by reading the setting back:

| check | result |
|---|---|
| `http://api.speechrelay.online/ready` | **301** -> `https://api.speechrelay.online/ready` |
| TLS 1.1 handshake | **refused** (curl exit 35, SSL connect error) |
| TLS 1.2 handshake | works, reaches the edge |
| TLS 1.3 handshake | works, reaches the edge |

The `530` seen on the TLS 1.2/1.3 checks is the expected origin-unreachable
code with the fleet at capacity 0; it confirms the handshake succeeded and the
request reached Cloudflare, and is not a failure of these settings.

The five DNS-only Vercel hosts were re-checked afterwards and are
**unaffected**, as expected for hosts Cloudflare does not proxy: `www`, `app`,
`play`, `docs` and the apex each return **https 200** and **http 308**. Vercel
was already redirecting `http` -> `https` itself. **So the gap these two
settings closed was `api` alone** — which is the same shape as the HSTS finding
recorded just above: `api` was the only host missing a protection the others
already had. **The estate is now consistent** — every host redirects `http` to
`https`, and `api` additionally enforces a TLS 1.2 floor. These are no longer
open items.
