# SpeechRelay — current-state handoff

Current state, for a session starting with no prior context. **Not a diary** —
chronology is in [`JOURNAL.md`](JOURNAL.md), settled reasoning in
[`DECISIONS.md`](DECISIONS.md). The ticket queue is **GitHub Issues**
(<https://github.com/adnan-azmat/speechrelay/issues>); [`BACKLOG.md`](BACKLOG.md)
is only an SR-number-to-issue index. Read the queue first, then this, then say
which issue you are taking and why before writing anything.

---

## Priority reset (2026-08-24) — read this before picking a ticket

**Phase-1 engineering polish is STOPPED.** The commercial critical path is now
the work: **#31** (SR-040, ingress/TLS/DNS) and **#21** (SR-021, API keys).
Both are labeled `P1` on GitHub — the owner is prioritizing them over the
remaining `P0` backlog by direct instruction, not by relabeling. Do not treat
GitHub's label alone as the priority signal right now.

**Open `P0` on GitHub** (`gh issue list --label P0 --state open`, verified
2026-08-24): **#12** (SR-004, owner says done — see below, issue still open on
GitHub), **#47**/**#46** (SR-061/SR-060, privacy/retention — legal drafting,
likely the owner's own work), **#10**/**#9** (SR-003/SR-002 — deferred by
owner), **#59** (SR-091 — see below, PARKED, not being worked).

### #59 — MT accuracy on AMD: PARKED, not the live ticket

**Do not chase the int8 divergence.** This was the live ticket as of
2026-08-24 morning; the owner parked it that same day as a known limitation.
The measurement record is unchanged and still governs the quoting freeze
below — only its status changed, from "being worked" to "documented limit,
not being worked." Full account: `docs/ACCURACY.md` §9b, `docs/DECISIONS.md`,
issue #59 comments.

* Harness: `scripts/evaluate_mt_accuracy.py` (drives `Pipeline.transcribe()`
  so ASR sees **live** Sortformer STNO — the older `diagnose_asr_batch.py`
  pins an all-target mask and never covered this).
* Corpus: full LibriSpeechMix `test-clean-2mix`, 2620 cuts / 523.2 min.
* Verdict: **Δ +0.173 pp cpWER**, 95% CI **[−0.019, +0.378] pp** against the
  +0.10 pp rule → `failed_noninferiority`. Intel 9.1865% vs AMD 9.3597%, 861
  of 2620 sessions differ in text. Honest N for the difference distribution
  is 596 discordant sessions, not 2620.
* Attribution is resolved: **the AMD host**, specifically int8 ASR. Two
  matched Intel reruns are bit-identical (0/2620 differ), ruling out torch
  build, lhotse, node and artifact rebuild. DER is bit-identical across all
  2620 sessions on both hosts, so the fp32 diarizer is not the source.
* Reusable assets if this is picked back up: matched venv
  `/home3/adnan/venvs/dicon-cpu-matched` (torch 2.6.0+cpu, lhotse 1.33.0,
  meeteval 0.4.3), Intel int8 artifact at
  `.../mt_accuracy/artifact-intel-cpu`. `dicon_serve/prequant.py:322` — FBGEMM
  artifacts are torch-VERSION-specific, not just architecture-specific.
* Still unmeasured: the TS arm (only MT was measured), and an oracle-STNO
  arm to separate diarizer cost from int8 cost.

### #21 (SR-021) — API keys: LANDED, minimum viable

Commit `728afb6` (base issuance), **committed on `perf/engine-efficiency`, not
pushed** — see Repository state below for the full unpushed set. Tokens
`srk_<key_id>_<secret>`,
160-bit secret, SHA-256 + per-key salt — deliberately **not** a slow KDF:
these are high-entropy generated secrets, and a slow hash would spend CPU
that competes with inference for no real gain against an offline attacker.
Behind a `KeyStore` interface (`dicon_serve/service/keystore.py`): a
`FileKeyStore` (stdlib, atomic write, `fcntl` lock) and a `TableKeyStore`
(Azure Table, in the storage account `main.bicep` already provisions — no new
billable resource). Administration is CLI only (`dicon_serve key
issue|revoke|list`), not HTTP — issuance runs a few times a month and was not
worth new privileged surface on every instance.

Purely **additive**: static credentials are still checked first by the same
non-short-circuiting constant-time loop, so the SR-092 fleet credential is
unchanged and the SR-020 startup fence still keys on static credentials only.

Verified 2026-08-24: fast tier **312 passed / 13 skipped** (independently
re-run on the merged tree). Also verified end-to-end: issued token accepted,
bogus / well-formed-unknown / missing / empty / bare-scheme all rejected,
revocation effective, store file mode `0600`, no plaintext secret in storage.

Failed-lookup storage reads are now throttled (SR-097, #65, CLOSED,
`ebe510d`) — a global token bucket, deliberately **not** per-source-IP (the
tunnel ingress hides the real client address behind `CF-Connecting-IP`, which
is unvalidated client input). See `docs/DECISIONS.md`.

**Not verified:** `TableKeyStore` against real Azure Table Storage. It IS now
reachable in the shipped image (SR-099, #67, CLOSED, `adbcab7`) —
`azure-data-tables`/`azure-identity` and their closure are hash-pinned
(188 → **196/196** pins, re-verified byte-reproducible, `docs/DEPLOYMENT.md`)
— but its coverage is still a merge-faithful in-memory fake only; nothing has
talked to real Azure Table Storage. Revocation is bounded by cache TTL
(default 5 s) plus propagation, not instant; `last_used_at` coalesces at
~60 s. **#21 stays open** — per-project scoping is deliberately deferred.

### #31 (SR-040) — ingress: DECIDED, MERGED default-off, deployed once and NOT working

**Decision, recorded on the issue 2026-08-24: Cloudflare Tunnel, not public
443.** Public 443 was authorized as a fallback and not taken. Measured on a
real two-replica tunnel against the live `speechrelay.online` zone, then torn
down completely (zone back to 0 records, tunnel deleted, no credential files
left):

* **Tunnel replicas do not load balance** — 28 of 28 connections (12
  sequential, 16 concurrent) went to one replica, zero to the other, both
  healthy with 4 edge connections each. Replicas are failover/HA only.
* Graceful `SIGTERM` drains ~30 s, then the WebSocket ends 1006 ("no close
  frame"). Hard `SIGKILL` closes in-flight WebSockets in ~5 s, also 1006.
  New-connection failover to the survivor works within ~3 s and stayed
  stable over 35 s.
* Because replicas don't balance, `cloudflared` must target the **existing
  private LB** (`main.bicep`'s `loadBalancerPrivateIp`, default `10.42.1.10`,
  `/ready` probe on 8000) — pointing it at localhost would funnel every
  session onto one instance and break the one-session-per-two-physical-cores
  capacity model.
* Read narrowly: one client, one source IP, one Cloudflare edge; both
  replicas ran on the same host, so cross-host/cross-region replica
  selection is untested; origins were trivial echo servers — **no capacity,
  RTF or accuracy claim** comes from this.

**Implementation status: MERGED, default OFF, deployed once — and it did NOT
work.** First real deployment 2026-08-24, RG `sr-tunnel-proof` (`centralindia`,
`Standard_F4als_v6 x1`), deployed and deleted the same day. Four defects, three
fixed:

1. `status=217/USER` self-deadlock (systemd resolves `User=` before any
   `ExecStartPre`, so the account-creation step could never run) — **fixed**
   `ffcdb65`.
2. An ingress rule stranded behind the catch-all, a shape
   `check_deploy_assets.py` had asserted literally — the checker *enforced*
   the defect rather than catching it — **fixed** `e9e37a1`, checker rewritten
   to parse rule structure `8c7232e`.
3. **`cloudflared` on a worker cannot reach the private LB — Azure's internal
   Standard LB does not hairpin a backend back to itself.** Opening the NSG
   did not help (3/3 timeouts to the LB while `localhost` and the LB health
   probe both worked). **NOT fixed.** Owner decision: a separate ingress-tier
   subnet, `10.42.2.0/24` — the subnet the NSG's `ingressSourcePrefix` default
   was always written for but never created. Not yet implemented. See
   `docs/DECISIONS.md`.
4. `instanceCount=1` + Rolling upgrade + `maxUnhealthyInstancePercent=50`
   means one unhealthy instance blocks every future template update — same
   class as the RBAC deadlock on `sr-deploy-proof`.

With ingress temporarily retargeted at `localhost` (diagnostic only, reverted,
never committed) the rest of the path proved out for the first time on a real
host: NAT download + checksum gate on the cloudflared 2026.8.2 pin, Key
Vault → `/etc/cloudflared` fetch, secret isolation
(`uid=997(cloudflared) groups=2001(cloudflared)`, no `dicon` group), QUIC
egress, the ARM empty-`tunnelId` guard actually firing, auth enforced through
the tunnel (401/200), and a real MT transcript over WebSocket with a clean
`session.completed`. **Read narrowly: 13.7 s single-speaker clip, one client,
one source IP, `instanceCount=1` — no capacity, RTF or accuracy claim.** The
LB hop is proven BROKEN, not merely unproven. Full account: issue #31
(`gh issue view 31 --comments`), `docs/JOURNAL.md` 2026-08-24.

Fixed but unchanged in shape: `enableCloudflareTunnel` still defaults to
false; the off state still differs from the twice-proven SR-092 cloud-init by
comment lines only; the credential cross-read fix (tunnel credential in
`/etc/cloudflared`, GID 2001, cloudflared holds no `dicon` group) stands.
`api.speechrelay.online` does not exist and must not be created until ingress
actually serves. New offline check count: **22**, all passing.

**Also opened from this work: #66 (SR-098, P1)** — every in-flight WebSocket
dies 1006 when its serving path goes away (SIGTERM drains ~30 s then 1006,
SIGKILL closes in ~5 s then 1006); no session resume exists.

**Cloudflare state:** zone `speechrelay.online` active, nameservers
ashley/greg.ns.cloudflare.com, **0 DNS records**. A DNS-edit-scoped API token
lives in `.env`, gitignored as of `765400e` (`.gitignore:17`) — never commit
or print it. Owner is pinning SSL/TLS to Full (strict); HSTS deliberately off
until the path is verified end to end.

Notable `P1`s not on the critical path: **#58** (SR-090, no graceful
degradation at the overload boundary), **#64** (SR-096, short-tail crash —
fixed, ticket open for the service-level test), **#63** (SR-095,
design-partner proposal awaiting an owner decision), **#30** (SR-033, pricing
— unblocked since SR-008 landed), **#66** (SR-098, no session resume — see
above).

## Security posture: the fence holds, the key is delivered, keys can now be issued

**What holds (SR-020).** A non-loopback bind with no credential refuses to
start before the app is built — no model load, no socket.

**What is delivered (SR-092).** A credential reaches a deployed host without
ever becoming an environment value: Key Vault secret → `/etc/dicon/credential`
(`0640 root:dicon`, GID 2000) → `DICON_AUTH_HEADER_FILE`, read through a
read-only mount of the directory. Proven twice on real hosts (RG
`sr-deploy-proof`, then `sr-deploy-proof2` after an RBAC ordering fix — both
2026-08-22, deployed and deleted the same day). Full account below and in
`docs/JOURNAL.md`.

**What is new (SR-021, #21).** Individual API keys can now be issued, hashed
at rest, and revoked via CLI — see above. This is **additive**, not a
replacement: `_authorize()` still checks the static fleet credential first,
and the SR-020 startup fence still keys on static credentials only.

**What still does not exist.** Per-project key scoping (#21, remaining
scope). **No TLS** — the load balancer fronts plain TCP/8000
(`main.bicep:190`); the fix is decided and merged (#31, Cloudflare Tunnel,
default off) but its one real deployment found the private-LB hop broken —
see above.

**Nothing is exposed.** No NSG rule has been opened. `main.bicep`'s NSG rule
`service-from-vnet` (`:146-158`) restricts TCP/8000 to `ingressSourcePrefix`
(`:86`, default `10.42.2.0/24`, private). Opening a port to the internet
remains a deliberate, owner-approved act.

## Quoting rule: the freeze is PARTIAL

Publishable: the 8-session MT/TS figures at `8x2`, **$0.078/MT-session-hour**,
the one-session-per-two-physical-cores rule, and the single-speaker ASR
accuracy result on the AMD bytes with its diarizer-bypass caveat attached.
**Still frozen:** `AZURE_VALIDATION.md` §7/§13 entirely, anything beyond 120 s,
any 4-speaker figure, any MT/TS accuracy claim on AMD (unchanged by #59 being
parked — parked means "not being chased," not "resolved"), reserved pricing,
any other SKU/region/fleet number. `DECISIONS.md` states the split precisely
— read it before quoting anything.

## Owner directions currently in force — do not re-litigate

- **2026-08-24: Phase 1 engineering polish stopped; #31 and #21 are the
  critical path.** (See above.)
- **2026-08-24: #59 parked as a known limitation**, not chased further for
  now.
- **2026-08-24: #12 is done**, per the owner (issue remains open on GitHub as
  of this writing — that is a GitHub-state fact, not a claim about the
  underlying work).
- **2026-08-24: `cloudflared` moves to its own ingress-tier subnet,
  `10.42.2.0/24`**, after the private LB was proven unreachable from the
  workers subnet (#31). Not yet implemented. See `docs/DECISIONS.md`.
- **2026-08-22: CI covers the fast tier only** — the pytest fast tier (312
  passed / 13 skipped as of 2026-08-24) plus `scripts/check_deploy_assets.py`
  (22 checks), on GitHub Actions. The image build is not
  attempted in CI; a self-hosted Slurm runner was rejected (Slurm is local
  convenience, not part of the production story). ACR Tasks is the intended
  direction, ticketed as SR-094/#62 (`P1`), not started.
- **2026-08-22: Registry is Azure Container Registry, Basic (~$5/mo),
  created.** `speechrelayacr.azurecr.io`, `centralindia`, admin user and
  anonymous pull both disabled, pull via VMSS managed identity only.
- **2026-08-22: one real deployment, deploy-then-delete, was the Phase-1
  bar** — satisfied twice (below).
- **2026-08-22: SR-084 (#4) is the owner's own work** — do not attempt it,
  do not mark it done.
- **2026-08-21: stay on VS Enterprise for now** (#9 deferred); **no regional
  vCPU quota raise** (#10 deferred); licensing is closed and corpus/model
  licence questions are not to be investigated further.

## The product

A **CPU-only streaming speech-AI API**, becoming a commercial service at
`speechrelay.online`. It does two things off-the-shelf ASR APIs mostly don't:
**MT (multi-talker)** — separating simultaneous speakers out of one mixed
stream — and **TS (target-speaker)** — transcribing only an enrolled voice and
ignoring everyone else. Pipeline: streaming Sortformer diarizer (fp32, **4
speaker slots, hard**) → STNO masks → DiCoN encoder + RNNT ASR (dynamic
per-channel int8) → FastAPI/WebSocket, 320 ms chunks. English only. Checkpoint
`Adnan256/SE-DiCoN-en` on Hugging Face (gated; token at
`~/.cache/huggingface/token` — use it, never print it).

**Honest state: a working, heavily measured engine, with the commercial
surface now actively under construction.** No customers, no traffic, no
public endpoint yet. CI and the registry exist (the registry is the project's
first recurring bill, ~$5/month). API-key issuance exists (#21, throttled by
#65) and tunnel ingress is merged default-off (#31) — unpushed, and its one
real deployment found the private-LB hop does not work yet (see above).
Nothing has been deployed with a public path.

## Repository state

- `/home3/adnan/repos/SpeechRelay/dicon_serve`, branch
  **`perf/engine-efficiency`**. HEAD is `8c7232e` ("Check ingress rules by
  parsing them, not by matching lines (#31)"), **10 commits ahead of
  `origin/perf/engine-efficiency`, not pushed** — the RBAC-deadlock fix
  `cff138f` **is already on `origin`**; everything from `728afb6` (#21)
  through `8c7232e` (#65, #67, #31 fixes) is not. Verify with `git status`
  and `git log --oneline -12` rather than trusting any hash recorded here.
- Branches `lane-b/ingress`, `lane-c/keystore-throttle`, `lane-e/table-pins`
  were each developed in a temporary worktree on disjoint paths and merged
  (`e3386ff`, `ebe510d`, `adbcab7`); worktrees removed, branches retained.
  There is only one worktree now.
- **Remote: `origin` → `https://github.com/adnan-azmat/speechrelay`** (private,
  default branch `perf/engine-efficiency`). `se_dicon_en`, `spike/cow-lanes`
  and `spike/per-token-quant` are still local-only. Keep the repo private and
  keep secrets out of history — the HF token, any Azure subscription/tenant
  ID, any credential value, and now the Cloudflare API token in `.env`
  (gitignored as of `765400e`).
- `gh` is authenticated as `adnan-azmat`, scopes `gist, read:org, repo,
  workflow, write:packages`.

## Done, with evidence

- **API key issuance (#21) — see above.** Additive `KeyStore` behind CLI
  administration, hashed at rest, static credential untouched. Fast tier 312
  passed / 13 skipped. `TableKeyStore` reachable in the shipped image
  (SR-099, #67, CLOSED) but still unverified against real Azure Table
  Storage.
- **Key-store lookup throttle (#65, SR-097, CLOSED) — see above.** Global
  token bucket bounding storage reads; per-source-IP rejected as unsuitable
  behind the tunnel ingress.
- **Ingress path decided (#31) — see above.** Cloudflare Tunnel over the
  private LB; measured non-load-balancing, drain and failover behaviour on a
  real (then torn-down) tunnel. Implementation merged, default off, deployed
  once (`sr-tunnel-proof`, 2026-08-24) — three of four defects fixed, the LB
  hairpin defect is NOT, ticket stays **OPEN**.
- **Two real deployments — RG `sr-deploy-proof` then `sr-deploy-proof2`**
  (both 2026-08-22, `centralindia`, `Standard_F4als_v6 x1`), each deployed and
  deleted the same day, ≈$0.20 each. Together they satisfy the owner's
  "one real deployment, then delete" bar. `sr-deploy-proof` proved, for the
  first time on any real host: `cloud-init.yaml` end to end (43.91 s, 0
  module failures); the Key Vault credential arriving at
  `/etc/dicon/credential`; the image pulled by digest from ACR (first pull
  ever); `/ready` 200; auth enforced (401/200); and — the headline result —
  **uid 1000 reading the credential through supplementary GROUP bits**
  (`groups=1000(serve),2000` against a `0640 root:dicon` file), the one
  property the Slurm cluster's single UID mapping cannot exercise. It also
  found an **RBAC ordering deadlock** (role assignments deployed after the
  VMSS that needed the credential they unlock) — ticketed SR-093/#61,
  **fixed by `cff138f`** (now on `origin`), and **re-proven clean** by
  `sr-deploy-proof2`: a single `az deployment group create` succeeded end to
  end with no manual role assignment (`Succeeded` in `PT1M1.936451S`).
  Caveat carried forward: that `Succeeded` came back in 62 s, before instance
  health was waited on — `/ready` was confirmed separately ~15 min later via
  `az vmss run-command`. No capacity/RTF/accuracy number came from either
  deployment (nothing benchmarked, `instanceCount=1` both times). Full
  account: `docs/JOURNAL.md`, 2026-08-22/23; full defect list in
  `docs/OPEN_ITEMS.md` and `docs/DECISIONS.md`.
- **Byte-reproducible builds, hash-pinned, and re-verified after new pins.**
  Three cold builds (2026-08-23: `3025`/`3026` node08, `3028` node02, all
  `subid_mode single`) produced the identical OCI archive `614b973d…` at
  188/188 pins, verified by `cmp` over full bytes. SR-099 (#67, 2026-08-24)
  added 8 pins for `azure-data-tables`/`azure-identity` (188 → **196/196**);
  two more cold builds (`3346`/`3347`, node01) repeated byte-identical
  (`07f5412e…`, `cmp` over 717,240,320 B) at the new count, zero drift on the
  original 188. Cross-builder-type identity (single-mapping vs
  subuid-capable) is deferred to #62. Compare `oci_archive_sha256` /
  `oci_manifest_digest`, never `image_digest` (a local `--format docker`
  store field that differs between identical builds by design). Full detail:
  `docs/DEPLOYMENT.md`.
- **Container image builds and runs as a service.** Authoritative *published*
  build: Slurm job `2892` (2026-08-22, source `6f75873`, predates SR-099's
  pins) — amd64, 2.196 GiB uncompressed, 13 layers, 204 s, 188/188 pins
  matched, in-image fast tier 288/16, all five gates true. Authoritative
  smoke: job `2893`, all 36 gates
  true — three arms (bare, `--read-only` production hardening, uid 1000 with
  a mounted credential file) load both models, serve `/v1/metadata`, return a
  real MT transcript over WebSocket, byte-identical across arms. Read
  narrowly: 32.79 s clip, no capacity/RTF/accuracy claim; the uid-1000 arm is
  a rootless-single-mapping workaround and does not by itself prove
  production's `--group-add 2000` path (the real-host deployment above closed
  that gap separately).
- **Registry and CI exist.** `speechrelayacr.azurecr.io` (Basic tier, RBAC
  pull only) holds build 2892 pushed by digest
  (`sha256:95cc213c9a429ca596da77182516aae733c37adce1ebe9566d2c89f3586f57a4`).
  CI runs the fast tier plus `scripts/check_deploy_assets.py` on every push.
- **The credential-delivery path (SR-092).** `DICON_AUTH_HEADER_FILE` reads a
  Key Vault secret staged at boot to `/etc/dicon/credential`; every line in
  the file is an accepted credential, so rotation costs zero 401s;
  `_authorize` checks all entries without short-circuiting. This is not
  SR-021 — no per-key issuance or scoping (that's what #21 now adds on top).
- **The fail-open bind default is closed (SR-020).** `DICON_HOST` defaults to
  `127.0.0.1`; a non-loopback bind with no credential raises before the app
  is built. `/docs`, `/redoc`, `/openapi.json` now 404 instead of exposing
  the whole route surface (including `/v1/admin/drain`) to anonymous callers.
- **Licensing closed (SR-001, SR-006).** Both NVIDIA checkpoints under the
  NVIDIA Open Model License — commercial use/hosting permitted, no cap; owed
  attribution only. NOTSOFAR-1 (CC BY 4.0) is in the fine-tuning corpus,
  attributed in `NOTICE`; model-card attribution is SR-084, the owner's own
  remaining item. Not to be reinvestigated.
- **Capacity measured (SR-008).** `sr-bench-16` (`Standard_F16als_v6`,
  centralindia, AMD EPYC 9V74, 16 cores SMT off, $0.6260/hr), 25 arms, every
  one verified at 120.0 s. **8 MT sessions per 16-core host** as eight 2-core
  workers (2.34 s lag p99, flat); **8 TS** on the same layout. One session per
  two physical cores, linear from 4 to 16 cores.
  **$0.078/MT-session-hour**, no discount from a bigger host. VM created,
  used and deleted the same day.
- **Single-speaker AMD accuracy gated (SR-070).** Full 2,620-cut LibriSpeechMix
  test-clean 1-mix. Intel baseline 2.6621% cpWER; published AMD artifact
  2.6828%. Independent +0.0207 pp, 95% CI [−0.0449, +0.0823] — passes, with
  only 0.018 pp of margin. **Bypasses the diarizer** (all-target STNO), so MT
  and TS remain the ungated question (#59, parked above).

## Explicitly UNPROVEN — do not report any of this as done

- **The TS accuracy arm.** Only MT was measured for #59; TS needs its own
  harness (enrollment, target-lock, false-accept/false-reject).
- **An oracle-STNO arm** to separate real-diarizer cost from int8 cost on the
  same 2620 cuts.
- **`TableKeyStore` (#21) against real Azure Table Storage.** The SDK is now
  installed and hash-pinned in the shipped image (SR-099, #67), so the import
  path is reachable — coverage is still a merge-faithful fake only; nothing
  has talked to real Azure Table Storage.
- **The rolling-upgrade path, multi-instance behaviour, and credential
  rotation at runtime** on the Azure template — `instanceCount` was 1 in
  every real deployment, including `sr-tunnel-proof`.
- **`cloudflared` reaching the private LB from the workers subnet — proven
  BROKEN, not merely unproven** (#31, 2026-08-24). Azure's internal Standard
  LB does not hairpin. Fix decided (separate `10.42.2.0/24` ingress tier),
  not implemented.
- **Accuracy from the built container image.** The smoke jobs gate that a
  transcript comes back, not that it is right, and they served the Intel
  artifact.
- **No graceful degradation at the overload boundary (SR-090, #58, P1).**
  Past the measured 8-session ceiling a worker drops every session it holds
  rather than slowing, and `rejected = 0` while it happens. Draining one of
  two instances can push the survivor past the boundary.
- **The SMT branch of the core selector** is exercised by unit tests only —
  every Slurm node and every `Fasv6`/`Fasv7` SKU used so far is SMT-off.
  `docker --cpuset-cpus` on cgroup v2 is unproven under rootless podman here.
- **Cross-builder-type build identity** (single-mapping vs subuid-capable) —
  deferred to #62.
- **Cross-host / cross-region Cloudflare Tunnel replica selection** — the
  #31 measurement ran both replicas on one host.

## Standing decisions (full text in `DECISIONS.md`)

- **Artifact storage: Azure Blob, `centralindia`.** Write-once by convention
  only, no immutability policy. Do not overwrite it.
- **Credential delivery is one Key Vault secret per fleet (SR-092).** The
  vault is `existing`, never created by the template — soft-delete would
  block a same-name redeploy. Do not reopen this to argue for per-worker
  credentials; #21's per-key store is the answer to that need instead.
- **Ingress is a Cloudflare Tunnel against the private LB, not public 443**
  (#31, 2026-08-24) — public 443 stays authorized as a fallback, not taken.
- **EPIC A (cloud-agnostic serving) is `P3`.** Helm, Terraform,
  multi-cloud abstraction are over-engineering with no customers and one dev
  VM. Re-entry trigger: a second host, a Kubernetes target, or a second cloud
  actually adopted.
- **Staying on Visual Studio Enterprise credit — deferred, still a launch
  blocker (SR-002):** dev/test-only under Microsoft's terms; move off before
  the first customer.
- **First market: self-serve developers, anywhere. No data-residency
  guarantee** (SR-062, SR-060).
- **Licensing is closed; do not reinvestigate** (see above).

## Hard constraints — violating these is a regression, not a tradeoff

- **Read [`DECISIONS.md`](DECISIONS.md) before changing any configuration
  default.** If you change a knob anyway, say what evidence overrides the
  recorded evidence.
- **Measurement discipline.** Sessions **≥ 120 s** for any capacity claim;
  lag must be **flat**, not merely small; **never extrapolate**, and measure
  the worker layout too; **never quote a number from a 12-second arm**;
  always say where a number came from and what it does not cover.
- **Never expose the service publicly without a credential.** `_authorize()`
  is still a no-op when no credential is configured; what SR-020 changed is
  that the worker will not bind a routable address in that state. On
  `sr-mt-01` the service listens on `127.0.0.1:8000` — reach it with
  `ssh -L 8000:127.0.0.1:8000`. Opening a public port remains a deliberate,
  owner-approved act. TLS still terminates nowhere in production: #31's
  tunnel ran once diagnostically (`sr-tunnel-proof`, localhost-targeted, not
  the LB path) and the LB hop it needs is proven broken.
- **Never print the HF token, any Azure subscription/tenant ID, any
  credential value, or the Cloudflare API token in `.env`.** Vault/secret
  *names* are fine. Ask before creating billable cloud resources or exposing
  anything publicly.
- **Podman's default NFS graphroot under `/home3` hangs** on compute nodes.
  Use a node-local `--root`/`--runroot` under `$TMPDIR`. Never run checkpoint
  tests or benchmarks on a login node — use `slurm/`.
- **Test tier:** `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q`
  → **312 passed / 13 skipped** (independently re-run 2026-08-24 on the merged
  tree, 18.4 s wall this session — CLAUDE.md's 159–198 s figure is dominated by
  a cold NeMo import, not test cost). Must pass on every commit (SR-081). That
  interpreter, not the base conda python (3.9, cannot import the stack).
- Engine invariants, all measured, detail in `CLAUDE.md`: 4 speaker slots;
  `max_asr_batch_rows = 2`; int8 per-channel on the ASR only and **never
  quantize the diarizer**; `att_context [70, 13]`; TS enrollment the full
  12 s; the int8 artifact is build-architecture-specific; arm64 is ruled out.

## Infrastructure that exists

- **`sr-mt-01`** — Azure `Standard_F4als_v6`, `centralindia`, RG
  `speechrelay-dev`, 4 physical EPYC 9V74 cores, 8 GB, $0.157/hr. Currently
  deallocated. Two pinned 2-core systemd workers (`dicon@0`/`dicon@1`, ports
  8001/8002). `az vm deallocate` stops billing; `az vm stop` does not.
- **`speechrelayartifacts`** — storage account, RG `speechrelay-artifacts`,
  `centralindia`; private container `models`. RBAC only, no keys, no SAS.
- **`speechrelayacr`** — Container Registry, Basic tier, RG
  `speechrelay-artifacts`, `centralindia`, ~$5/month, the project's first
  recurring bill. Admin user and anonymous pull disabled; pull via VMSS
  managed identity's AcrPull role only.
- **`kv-speechrelay-dev`** — Key Vault, RG `speechrelay-dev`, `centralindia`,
  RBAC mode, soft-delete 90 days. Holds secret `worker-auth-header` (48
  characters — never print or commit it). Billing is operations-only.
- **`speechrelay.online`** — registered at Spaceship, DNS delegated to
  Cloudflare (zone active, 0 records). Ingress decided (Cloudflare Tunnel,
  #31), merged and deployed once (`sr-tunnel-proof`) — the private-LB hop it
  needs is proven broken, not yet fixed.
- **`.env`** at repo root holds a live Cloudflare DNS-edit-scoped API token —
  gitignored as of `765400e`. Never commit or print it.

## Measured facts, and the traps that produced them

Full record — including the mistakes — in [`AZURE_VALIDATION.md`](AZURE_VALIDATION.md)
and [`DECISIONS.md`](DECISIONS.md). Observe the partial quote-freeze above
before publishing any of these.

- `sr-mt-01` sustains **2 concurrent MT sessions** over 120 s streams at
  2.29 s lag p99, flat — only as **two 2-core workers** (one 4-core worker
  does 1; a 1-core worker fails outright at 28.36 s lag p99). Scaling the
  16-core profile down predicted 3 sessions on 4 cores — never extrapolate.
- **Silence buys no capacity.** A 32-turn conversation with 38% near-silence
  cost the same as continuous full overlap; the fp32 diarizer, not the ASR,
  is the dominant idle cost (SR-009).
- **Lower latency is worse on every axis.** `att_context [70,6]` costs +0.58
  pp cpWER, `[70,1]` costs +1.76 pp and raises RTF 4.7x. There is no faster
  tier to sell (SR-024).
- **Proxy metrics lie.** `fifo_len=40` looked free at 99.45% frame agreement
  and cost +11.1 pp DER in speaker confusion; an ONNX Runtime port matched 20
  token IDs on a 10 s wav then scored +20 pp cpWER end to end; an `nn.Linear`
  probe said int8 bought nothing, while end to end it is 1.68x faster than
  fp32.
- **Spot instances must never carry a live WebSocket** — model state is not
  migrated, so an eviction drops sessions.
- **A read-only `site-packages` breaks numba's in-tree cache** — fixed by
  `NUMBA_CACHE_DIR`/`MPLCONFIGDIR` and a 768 MB tmpfs (SR-085). A build-time
  numba warm-up does not work — the cache locator is chosen before any
  read/write distinction exists.

## API design already settled

- Expose **`mode`**, **`language`**, **`max_speakers`** (1-4 or `auto`), and a
  latency tier only if one is ever justified. Hide every internal — diarizer,
  ASR, `att_context`, thread counts, batch rows, worker layout.
- **MT and TS price separately** — though SR-008 measured identical capacity
  and cost for both, so "TS costs ~3x MT" is dead (pricing itself is blocked
  on #30/SR-033). Be honest publicly about the 4-speaker cap, English only,
  and the ~2.4 s latency.

## How to work here

Measure, don't assume, and say where a number came from. Correct the owner
when he is wrong, with the evidence — two real errors (inverted latency
tiers, "TS max 2 sessions") were caught that way. Smallest complete change
that meets the acceptance criteria; update the docs as part of the work.
**Never invent completed work** — if it was not measured, say it was not
measured.
