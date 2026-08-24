# Working journal

A chronological record: what was done on a given day, and what it left open.
Newest entry first.

This is deliberately **not** `HANDOFF.md`. That file is a current-state
snapshot and gets rewritten; this one is append-only history and entries are
never edited to match later understanding. If a later day proves an entry
wrong, the correction goes in the later entry.

---

## 2026-08-24 (latest) — key-store lookups throttled, Table pins merged, and the tunnel's first real deployment

Three tickets landed on `perf/engine-efficiency` (local, not pushed; HEAD
`8c7232e`, 10 commits ahead of `origin`). Fast tier **312 passed / 13
skipped**; `scripts/check_deploy_assets.py` **22 checks, exit 0** — both
independently re-run.

**#65/SR-097, CLOSED (`ebe510d`).** A global token bucket now bounds key-store
lookups that reach storage — cache hits are free, a successful verify is
refunded, an exhausted budget returns `None` (the existing 401), never a
per-source-IP throttle (rejected — see `docs/DECISIONS.md`). Three defects
found and fixed pre-merge: a backwards refill timestamp granting a full burst
at zero elapsed time, a sub-1 burst that 401s every key forever while looking
configured, and non-finite (`nan`/`inf`) limits bypassing validation. Bounds
storage reads only, not request volume; defaults are a judgement call, not
measured.

**#67/SR-099, CLOSED (`adbcab7`).** `azure-data-tables`/`azure-identity` and
their closure are now hash-pinned (188 → **196** constraint pins), so
`TableKeyStore`'s previously-lazy imports are installable under
`--require-hashes`. Verified independently: Slurm jobs `3346`/`3347`, both
COMPLETED, 196/196 matched, in-image tier 301/16, archives `cmp`
byte-identical over the full 717,240,320 B (`07f5412e…`) — byte
reproducibility survives the new pins. Job `3350` imported both packages
inside the image. **Reachability only** — `TableKeyStore` remains unverified
against real Azure Table Storage.

**#31/SR-040 — first real deployment of the tunnel assets, and it failed.**
RG `sr-tunnel-proof`, `centralindia`, `Standard_F4als_v6 x1`, deployed and
deleted the same day; zone back to 0 DNS records, tunnel/secrets removed.
Four defects, full account on the issue (`gh issue view 31 --comments`):
(1) `status=217/USER` self-deadlock — systemd resolves `User=` before any
`ExecStartPre`, so the account-creation step could never run; **fixed**
`ffcdb65`. (2) An ingress rule stranded behind the catch-all, which
`check_deploy_assets.py` had asserted literally — the checker *enforced* the
defect; **fixed** `e9e37a1`, checker hardened to parse rule structure instead
of matching lines, `8c7232e`. (3) **`cloudflared` on a worker cannot reach the
private LB — Azure's internal Standard LB does not hairpin.** Opening the NSG
did not help (3/3 timeouts to the LB while `localhost` and the LB health probe
both worked). **Not fixed.** Owner decision: move `cloudflared` to a separate
ingress tier in `10.42.2.0/24` — the subnet the NSG's `ingressSourcePrefix`
default was always written for but never created (`docs/DECISIONS.md`).
(4) `instanceCount=1` + Rolling upgrade + `maxUnhealthyInstancePercent=50`
means one unhealthy instance blocks every future template update; same class
as the RBAC deadlock on `sr-deploy-proof`. With ingress temporarily retargeted
at `localhost` (diagnostic only, reverted, never committed) the rest of the
path proved out for the first time on a real host: NAT download + checksum
gate on the 2026.8.2 pin, Key Vault → `/etc/cloudflared` fetch, secret
isolation (`uid=997(cloudflared)`, no `dicon` group), QUIC egress, the ARM
empty-`tunnelId` guard actually firing, auth enforced through the tunnel
(401/200), and a real MT transcript over WebSocket with a clean
`session.completed`. Read narrowly: 13.7 s single-speaker clip, one client,
one source IP, `instanceCount=1` — **no capacity, RTF or accuracy claim**.
**#31 stays OPEN**; the LB hop is proven broken, not proven working.

---

## 2026-08-22/23 — SR-093 fixed: the worker identity now deploys before the VMSS, and a second real deployment proves it

**The RBAC ordering deadlock recorded in the entry below is FIXED.** Commit
`cff138f`, "Deploy the worker identity before the VMSS that needs it (#61)".
**Committed on `perf/engine-efficiency`, not pushed** — verify with `git log`
and `git status` rather than trusting this file.

**The fix, six files.** `deploy/azure/main.bicep` gained a
`Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31` resource
`workerIdentity` (`dicon-worker-identity`); the VMSS identity changed
`SystemAssigned` → `UserAssigned`; the VMSS gained an explicit
`dependsOn: [blobReaderAssignment, registryPullAssignment,
secretsUserAssignment]`; and a seventh `replace()` substitutes
`__IDENTITY_CLIENT_ID__` from `workerIdentity.properties.clientId`. The three
role-assignment modules
(`deploy/azure/modules/{storage-blob-reader,registry-pull,vault-secrets-user}.bicep`)
had their `vmssId` param renamed to `seedId`, now seeded off the identity, with
`principalId` also read off it — **no module references `vmss` at all any
more.** `deploy/azure/cloud-init.yaml`'s two IMDS token requests gained
`&client_id=__IDENTITY_CLIENT_ID__` (required for a user-assigned identity —
IMDS is not unambiguous without it). `scripts/check_deploy_assets.py`'s
placeholder-coverage tuple gained the new token.

**The lesson worth keeping, for `DECISIONS.md`: Bicep adds an implicit
`dependsOn` for ANY reference to a resource symbol, including `.id` used only
to seed a GUID.** The three modules seeded their role-assignment name with
`vmssId: vmss.id`. Changing only `principalId` to the user-assigned identity
would have left all three modules still ordered after the VMSS by that stray
seed reference — the deadlock fully intact while every visible line looked
fixed. The seed had to move too. Also: a user-assigned identity alone only
makes roles-first deployment *possible* — the explicit `dependsOn` on the VMSS
is what makes ARM actually *schedule* it that way. Neither half fixes this
without the other.

**Rejected alternatives** (recorded here and in `DECISIONS.md`): weakening the
health gate or upgrade policy — cheapest diff, but it destroys the deployment's
own signal that the service came up; a green deployment over a dead fleet
becomes possible, and if RBAC propagation ever exceeded `start-dicon`'s 60x10s
retry budget the operator would see success with nothing running. A two-stage
deployment — ruled out because issue #61's Done-when criterion requires a
**single** `az deployment group create` to succeed, which two stages cannot
satisfy.

### The proof: RG `sr-deploy-proof2`

`centralindia`, deployment name `proof-uami-1`, 2026-08-22 17:54 UTC,
`Standard_F4als_v6 x 1`, `workerCores=4`,
`modelVersion=dicon-serve/2026-08-19-amd64`. **Deployed and deleted the same
day, ≈$0.20.**

**`az deployment group create` into a CLEAN resource group succeeded end to
end, exit 0, with NO manual role assignment** — the property that failed twice
in the entry below. `provisioningState: Succeeded`, duration
`PT1M1.936451S`. Outputs: `privateLoadBalancerIp 10.42.1.10`,
`workerScaleSetName dicon-workers`.

Wall-clock operation timeline — the required inversion, measured, not merely
declared:

```
17:54:26  dicon-worker-identity, dicon-secrets-user-assignment
17:54:30  dicon-blob-reader-assignment, dicon-registry-pull-assignment
17:54:46  dicon-workers (VMSS)
```

Roles first, VMSS after, exactly as designed.

**Instance verification, via `az vmss run-command`** — workers have no inbound
public IP (the worker subnet's NAT gateway is outbound-only), so there is no
SSH path from the login node; this is the access method for this template, not
a one-off workaround:

```
cloud-init : status done
service    : dicon-serve.service active
credential : /etc/dicon/credential mode=640 root:dicon size=49, 1 line
             /etc/dicon mode=750 root:dicon ; dicon:x:2000
container  : uid=1000(serve) gid=1000(serve) groups=1000(serve),2000
             CapPrm=0 CapEff=0 ; read the credential OK (49 bytes)
image      : speechrelayacr.azurecr.io/dicon-serve@sha256:95cc213c9a429ca596da77182516aae733c37adce1ebe9566d2c89f3586f57a4, pulled BY DIGEST
ready = 200 ; metadata_noauth = 401 ; metadata_auth = 200 ; auth_configured = True
```

This re-proves, on a second real host, everything `sr-deploy-proof` proved on
the first (group-2000 credential read, digest-pinned pull, auth enforcement) —
the new fact this deployment adds is that the template now reaches this state
**unaided**.

Pre-flight, unchanged from the entry below: fast tier 291 passed / 13 skipped;
`scripts/check_deploy_assets.py` all nine PASS; `az bicep build` and
`az bicep lint` clean.

**Teardown ordering, and it is load-bearing.** The three role assignments were
deleted **first** — they sit on scopes *outside* the deployment RG (the ACR,
the storage account, the vault), so `az group delete` alone would orphan them
— then the RG itself. Verified after: RG absent, 0 role assignments remaining
for the identity, no VMSS anywhere, regional vCPU usage back to 4/20,
`sr-mt-01` untouched and still deallocated.

### Hard limits — explicit non-claims from this pass

- **ARM returned `Succeeded` in 62 seconds WITHOUT waiting for instance
  health.** The template's own success signal does not prove the service
  converged; `/ready` was verified separately, by a follow-up
  `run-command`, roughly 15 minutes later. A green `az deployment group
  create` is evidence the ARM graph resolved, not evidence of a working
  fleet — check `/ready` (or its equivalent) separately, every time.
- **No capacity, RTF, or accuracy number came from this pass.** Nothing was
  benchmarked, no audio was sent, no WebSocket transcript was taken. The only
  MT-transcript evidence on record remains Slurm smoke job `2893`.
- `instanceCount=1` — no multi-instance or rolling-upgrade behaviour was
  exercised.
- Credential rotation at runtime was not exercised in this pass either — same
  gap as the first proof.
- Still no TLS (#31, SR-040).

### #12 does not close

**SR-093 (#61) is fixed and its own Done-when criterion (a single
`az deployment group create` succeeding unaided) is met.** But issue **#12**
does not close on this: byte reproducibility and hash pinning are
**verifiably untouched at HEAD** — `--require-hashes` and
`SOURCE_DATE_EPOCH` appear nowhere in `docker/` (every occurrence in the tree
is a doc sentence saying the work is not done), and
`constraints-linux-py310.txt` (repo root, not `docker/`) still carries 188
`==` pins and 0 `sha256:` hashes.

**Separately: issue #12 was closed twice and reopened once more today, by the
owner, with evidence, and an explicit instruction not to close it again.** It
had been closed at 13:02 UTC 2026-08-22 by an agent (`docs/SESSION_PROMPT.md`
already records this as a caught failure), reopened by the owner at 14:15 UTC
with "do not close it", and closed again at 16:35 UTC. The owner reopened it a
second time today with the evidence above. **Any doc that lists #12 as closed,
or its scope as done, is wrong.**

**Fix commit `cff138f` is local-only.** `git log --oneline -1` on this branch
shows it as HEAD; `git status`/`git log origin/perf/engine-efficiency..HEAD`
will show it unpushed. Do not report SR-093 as merged or deployed to any
persistent environment — only proven, and only locally.

`docs/HANDOFF.md`, `docs/OPEN_ITEMS.md`, `docs/DECISIONS.md`,
`docs/DEPLOYMENT.md`, `docs/SESSION_PROMPT.md` and `docs/BACKLOG.md` are all
updated in this same pass.

---

## 2026-08-22 — the first real deployment: proven and disproven in the same afternoon

**The owner's 2026-08-22 decision — "Phase 1 includes one real deployment, then
a delete" — is now partially satisfied.** RG `sr-deploy-proof` (`centralindia`)
was deployed from the actual `main.bicep` at `d206420` plus one uncommitted fix
(below), `Standard_F4als_v6 x 1`, `workerCores=4`, and **deleted the same day**.
Cost ≈$0.20. RG confirmed gone; the role assignments — which sit on scopes
**outside** the RG (the artifact storage account, the ACR, the Key Vault) —
were deleted first, or they would have orphaned. Regional vCPU usage is back to
4/20; `sr-mt-01` was untouched and stayed deallocated throughout.

**Read this narrowly: the template never once succeeded as a single `az
deployment group create`.** Deployment `proof1` failed on the health-extension
defect below; `proof2` failed at VMSS health for a different, unfixed reason —
the role assignments had to be created **by hand** before the same instance
recovered on its own. See defect 3.

**Proven for the first time, ever:**

- **`cloud-init.yaml` ran end to end on a real host** — 43.91 s, 0 module
  failures: installed `docker.io`, wrote `/usr/local/sbin/start-dicon` and
  `drain-dicon`, created and enabled `dicon-serve.service`.
- **The Key Vault credential arrived**: `/etc/dicon/credential`, 49 bytes, 1
  line, mode `0640 root:dicon`, directory `0750 root:dicon`, group `dicon` =
  GID 2000.
- **The image was pulled by digest from ACR** —
  `speechrelayacr.azurecr.io/dicon-serve@sha256:95cc213c9a429ca5…` — and the
  running container reported image id `95cc213c9a42`. First pull ever from this
  registry.
- **The model artifact downloaded and SHA256SUMS-verified** (`sortformer.nemo`:
  OK, tokenizer: OK).
- **The headline result: uid 1000 read the credential through the GROUP bits.**
  In-container: `uid=1000(serve) gid=1000(serve) groups=1000(serve),2000`
  against `/etc/dicon/credential`, `0640 root:dicon`. The process is not the
  file's owner, so the read can only have succeeded via supplementary group
  2000. **This is the one property the Slurm cluster is structurally incapable
  of proving** — its rootless single UID mapping makes every host file appear
  owned by the container's own uid, so a Slurm smoke arm can only ever read
  through owner bits (`docs/OPEN_ITEMS.md`, the SR-092 entry, and
  `docs/DECISIONS.md`'s credential-delivery entry both said so explicitly).
  That gap is now closed. Every doc that called this unproven, or said it
  needed the real deployment to close, is corrected in this pass — including
  the "half closed" framing this repo had used for the uid-1000 item on #12.
- **`/ready` returned 200.**
- **Auth is enforced on a real host**: unauthenticated `/v1/metadata` → **401**,
  authenticated → **200**, `auth_configured: True`, `service_version 1.1.0`.
- **SR-092's no-secret-logging discipline held under real failure.** During the
  RBAC-deadlock retries (defect 3), the fetch loop logged the secret URL and
  the literal text `(the value is never logged)` — never a byte of the
  credential's content.

**Four defects were found, and every one was invisible to every offline
check.** `scripts/check_deploy_assets.py` (all nine PASS), `az bicep build` and
`az bicep lint` passed throughout, on every attempt.

1. **RG split** — `existing` blocks with no `scope:` resolved storage/registry/
   vault in the deployment RG instead of the two RGs they actually live in.
   Already fixed in `d206420`.
2. **Health-extension version.** `typeHandlerVersion: '1.0'` was declared with
   `gracePeriod: 900`, but `gracePeriod` exists only in `ApplicationHealthLinux`
   **2.0**. The first deployment (`proof1`) died immediately: "Additional
   property gracePeriod is not allowed." **This was the uncommitted fix in the
   working tree going into this session — `typeHandlerVersion: '2.0'` — and it
   is committed as part of this change.**
3. **RBAC ordering deadlock — STILL UNFIXED, and it is the important one.** The
   three role assignments depend on `vmss.identity.principalId`, so ARM deploys
   them **after** the VMSS. But the VMSS health probe needs `/ready`, which
   needs the service, which needs the Key Vault credential, which needs the
   role assignment that hasn't deployed yet. VMSS fails health → the whole
   deployment aborts → the role assignments never deploy either. **The template
   cannot succeed on a first run, as written.** Proven directly: the roles were
   created by hand on the same RG, after which the *same* VMSS instance
   recovered unaided and passed every check above. Candidate fixes, recorded as
   **options**, not a decision — the owner decides, and this needs its own
   ticket (filed later the same day as SR-093, #61): a user-assigned identity created and role-assigned
   *before* the VMSS; a VMSS upgrade policy where a failing health probe does
   not abort the deployment; or splitting into two deployments.
4. **Quota trap** — `Standard_F32s_v2 x2` defaults request 64 vCPU against a
   20-vCPU regional quota. Already documented in `d206420`.

**Not proven, and not to be overstated:**

- The rolling-upgrade path — the deployment was never observed succeeding as
  one `az deployment group create`, because of defect 3.
- Capacity, RTF, accuracy — nothing was benchmarked. One instance, no load.
- TLS — still none; the LB fronts plain TCP/8000 (SR-040, #31).
- Multi-instance behaviour — `instanceCount` was 1.

**This is the strongest evidence on record for the owner's 2026-08-22 decision
that offline proofs alone do not prove deployability.** Every offline check
this project has passed, passed again today, on a template that still could not
deploy unaided. Recorded in `docs/DECISIONS.md` next to that decision.

**#12 does not close.** The digest-pinned deploy has now been exercised — that
line item is done. **Still open**: byte reproducibility, hash pinning, and the
newly-found RBAC ordering deadlock (defect 3), which replaces the uid-1000/
cloud-init unproven items as the live blocker on this ticket.
`docs/HANDOFF.md`, `docs/OPEN_ITEMS.md`, `docs/DECISIONS.md`,
`docs/DEPLOYMENT.md`, `CLAUDE.md` and `docs/SESSION_PROMPT.md` are all updated
in this same pass.

---

## 2026-08-22 (later, again) — the container registry exists now, and build 2892 is pushed by digest

Created `speechrelayacr.azurecr.io` — Basic tier, `centralindia`, resource
group `speechrelay-artifacts` — the first billable recurring resource in this
project (~$5/month), pre-approved in the 2026-08-22 `DECISIONS.md` entry that,
until now, read "the registry does NOT exist yet — approved to create, not
created." That sentence is now false and is corrected in this same change,
along with every other doc that repeated it (`CLAUDE.md`, `docs/HANDOFF.md`,
`docs/DEPLOYMENT.md`, `docs/OPEN_ITEMS.md`). Admin user and anonymous pull are
both disabled; pull is by the VMSS managed identity's AcrPull role assignment
(`deploy/azure/main.bicep:261`), never a stored credential.

Pushed build 2892 (`docs/OPEN_ITEMS.md`) into repository `dicon-serve`, tagged
`1.1.0` and `build-2892`, after re-verifying the archive's SHA-256 against
`dicon-serve-2892.oci.tar.sha256` immediately before `podman load`.
Authentication used `az acr login --expose-token` piped to `podman login
--password-stdin`; no token was printed or persisted anywhere, and the admin
user stayed disabled throughout. The registry digest —
`sha256:95cc213c9a429ca596da77182516aae733c37adce1ebe9566d2c89f3586f57a4` —
differs from the local in-store manifest digest recorded for the same build
(`sha256:be5086fc…`) because `podman push` re-serializes the manifest; the
registry digest is the one that resolves for a real pull, and it is the one
now pinned. `docs/DEPLOYMENT.md` §11 records both numbers and which is which,
so a later session does not read the mismatch as corruption.

`deploy/azure/main.bicep`'s `containerRegistryName` and `containerImage`
parameters now default to `speechrelayacr` and the digest above, without
growing the file: the descriptions stayed single-line so `resource registry`
(`:74`) and `resource registryPull` (`:261`) kept their line numbers — the
latter corrects a pre-existing `:262` typo repeated in `DECISIONS.md` and
`HANDOFF.md`.
`cloud-init.yaml` already required an `@sha256:` reference
(`[[ "$container_image" == *@sha256:* ]]`) before this change, so defaulting
to a digest reference breaks nothing that was consuming a tag.
`scripts/check_deploy_assets.py` still exits 0: nine PASS lines, zero SKIP.

**#12 does not close.** Genuinely done now: CI, the registry, and the push by
digest. **Still open, and this is the load-bearing part**: nothing has ever
pulled from this registry, `cloud-init.yaml` has still never run end to end on
any host, byte reproducibility (`SOURCE_DATE_EPOCH`) is untouched,
`constraints-linux-py310.txt` still carries no hashes, and production's
`--group-add 2000` read remains structurally unprovable on this cluster.

## 2026-08-22 (later still) — the published image was security-stale; rebuilt and re-smoked for #12

Found first, not inferred: the authoritative image `dicon-serve-2733.oci.tar`
was built **2026-08-21 02:43**, but SR-020 (`6970560`, the auth fence) landed
**2026-08-21 21:40** — 19 h later — and SR-092 (`5acc778`, credential-file
delivery) landed **2026-08-22 11:35** — 33 h later. So the published bytes
carried neither: job `2874` measured `2733`'s `/v1/metadata` returning **200**
unauthenticated, no `auth_configured` key at all. Since SR-092 also changed
`cloud-init.yaml` to set `DICON_HOST=0.0.0.0`, deploying `2733`'s bytes would
have started an unauthenticated service on a routable address — exactly the
hazard SR-020 exists to close. The NSG (SSH only) meant nothing was ever
actually reachable; the defect was in what had been published, not in `HEAD`.

Rebuilt from current `HEAD` (`6f75873`, no Dockerfile changes): build job
`2892` (`node08`, 204 s, uncompressed image 2,357,802,300 B / 2.196 GiB, 13
layers, OCI archive 718,847,488 B, 188/188 constraint pins, 288 passed / 16
skipped in-image, all five gates true) and smoke job `2893` (204 s → smoke
00:03:18, **all 36 gates true**, three arms). Three gates armed for the first
time ever, against `2892`: `uid1000_credential_file_read`,
`uid1000_unauthenticated_401`, `uid1000_second_credential_ok` — all passed.
This is the first time SR-092's credential file has been read inside any
container, and the first time a containerised build of this service has
rejected an unauthenticated request. `2892`/`2893` are now the authoritative
build/smoke, superseding `2733`/`2734` (kept named, the way `2733` itself kept
`2457`); `2876`'s generic uid-1000 proof is also superseded by `2893`'s fuller
one.

**What this does not do:** it does not prove production's `--group-add 2000`
read of a `0640 root:dicon` file through supplementary group bits — under this
cluster's rootless single mapping every host file the container sees is owned
by the one mapped uid, so the read still succeeds through OWNER bits and never
reaches the group check. That needs a real host with more than one mapped id.
`cloud-init.yaml` still has never run end to end anywhere. #12 (registry push,
digest-pinned deploy, byte reproducibility, hash pinning, the `--group-add`
proof) is **not closed** — this closed one specific, real risk on it: shipping
a security-stale image, and proving the credential file is actually read by an
unprivileged container user. `CLAUDE.md`, `docs/HANDOFF.md`, `docs/OPEN_ITEMS.md`,
`docker/README.md`, `docs/DEPLOYMENT.md`, `docs/TROUBLESHOOTING.md`,
`docs/DECISIONS.md` and `docs/AZURE_VALIDATION.md` were updated to name `2892`
and `2893` authoritative.

## 2026-08-22 — three `P0`s closed: the accuracy gate, the fence, and the key

One session, three tickets. GitHub closed #50 and #20 late on 2026-08-21 UTC and
#60 on 2026-08-22; they are recorded together here because they are one line of
work — gate the bytes, close the fence, deliver the key.

**SR-070 (#50) — the published AMD artifact is accuracy-gated, for the
single-speaker ASR path.** The ticket's founding premise was withdrawn first
(`8bad75a`): `AZURE_VALIDATION.md` §5's "AMD is materially worse" had compared
the AMD run against the README's *runtime `--quantize`* output, not an artifact
run — different bytes, not different silicon. Both arms then ran one protocol:
full 2,620-cut LibriSpeechMix test-clean 1-mix, `batch_rows 2`, 16 threads,
non-inferiority margin +0.10 pp. Intel baseline job `2794` (`60b2ea76…`)
**2.6621% cpWER**; AMD candidate, the *published* bytes `32e7ef59…` on
`sr-amd-01`, `SHA256SUMS` verified exit 0 first, **2.6828%**. Independent
**+0.0207 pp, 95% CI [−0.0449, +0.0823]** — every arm passes, including aligned,
stagger-4/-8 and the composed serving config. The §5 divergence is real and
**symmetric**: 160/2,620 texts differ, 84 words worse and 73 better on AMD, worst
session −9 in AMD's favour. ≈$1.55; VM, RG and role assignment deleted and
verified gone. `ACCURACY.md` §8.

*What it does not cover, and this matters.* The gate **bypasses the diarizer** —
all-target STNO, multi-speaker cuts rejected — so it certifies single-speaker
cpWER through the int8 ASR only. **MT and TS on AMD stay ungated (SR-091, #59)**,
which the owner decided the same day stays `P1`, not `P0`: it blocks *quoting* an
MT/TS number, which the freeze already forbids, not serving. It passes with
**0.018 pp of margin** — never "comfortably" — and the honest N is **120**, not
2,620.

**SR-020 (#20) — the fail-open default is closed** (`6970560`, recorded in
`ac6b7ec`). Enforcement is **in-process, not a gateway**: with no proxy anywhere,
uvicorn faces the NIC and the worker *is* the edge. `DICON_HOST` now defaults to
`127.0.0.1`, and a non-loopback bind with no credential raises before
`build_app_from_env()` — no model load, no socket. `/docs`, `/redoc`,
`/openapi.json` now 404; they had been serving the whole route surface,
`/v1/admin/drain` included, to anonymous callers. WebSocket rejection now sends a
**real HTTP 401 handshake**: the previous `close(4401)` was silently converted by
uvicorn to a bare 403 while `TestClient` showed 4401, so a test could pass while
every real client saw something else — a second instance of this project's
recurring lesson that the harness is not the wire. An adversarial review's
verdict on the result: *the fence holds, the lock does not exist yet.* The owner
decided SR-020 closes as scoped rather than waiting on credential delivery, and
that gap was filed as #60.

**SR-092 (#60) — the credential can now be delivered without becoming an
environment value** (`5acc778`). SR-020 had made a worker refuse to bind a
reachable address without a credential, and nothing in the deployment path could
supply one; the docs instructed operators to set something they had no way to
set.

*A code change was unavoidable*, and worth stating because the instinct is to
solve delivery entirely in the deployment layer: `docker run` has **no runtime
secret mount** (`--secret` is BuildKit/Swarm only) and `server.py` had exactly
one credential sink, `os.environ`. So `-e` was the only available path — which is
precisely the leak the ticket existed to close. Hence `DICON_AUTH_HEADER_FILE`:
only the *path* is an environment variable.

*The file holds many credentials, one per line, and every line is accepted.* A
single static value behind an L4 load balancer cannot be rotated without
client-visible 401s for the whole window — mid-roll, half the fleet accepts only
the old value and half only the new, and the LB hashes each client to an
arbitrary worker. Multi-value makes rotation add-line → roll → move clients →
remove-line → roll, at zero 401s. `_authorize` compares every entry without
short-circuiting so timing does not reveal which matched. **This is not SR-021**
— no issuance, no scoping, no hashed storage, no last-used.

*The vault was created by hand and is referenced as `existing`.*
`kv-speechrelay-dev` (RG `speechrelay-dev`, centralindia, RBAC mode, standard,
soft-delete 90 d, purge protection off) holds `worker-auth-header`. A template
that *owns* a vault cannot redeploy after any deletion, because soft-delete
reserves the name for 90 days — the failure would arrive at the worst possible
moment, during a recovery. `main.bicep` gains `keyVaultName`/`authSecretName` as
**plain** parameters, deliberately not `@secure()`: neither is a secret, only the
URL is templated, and marking them secure would blank the two facts an operator
needs to diagnose a failing fetch out of deployment history. Cost is
operations-only ($0.03/10k), a boot fetch on two instances being well under a
cent a month. **The vault is the only billable resource created today**;
`sr-mt-01` stayed deallocated and untouched.

*Two smaller choices with production-only failure modes.* The **directory** is
mounted, not the file — a single-file bind mount is inode-bound and the atomic
temp-write-then-rename that publishes the credential would strand the container
on a stale inode forever. And access is **`--group-add 2000`, never
`chown 1000`** — the image runs as uid 1000 and the Azure admin account very
likely is uid 1000 too, so chowning would hand the credential to anyone with SSH.

*`scripts/check_deploy_assets.py` is new*, 9 offline checks, because **no test in
this repo had ever read `main.bicep` or `cloud-init.yaml`** — the entire delivery
path was unverified. It compiles and lints the template, asserts the compiled ARM
carries the secret URL and no value, parses the cloud-config, `bash -n`s every
embedded script, and refuses `set -x` or any secret in argv. Fast tier 290 → 304
collected (291 passed, 13 skipped).

*`DICON_HOST=0.0.0.0` landed in the same change*, ending the LB/health-extension
split brain (the LB probes each VM's private IP while `ApplicationHealthLinux`
probes loopback, so the backend pool would empty while the fleet reported
healthy). SR-020's rule is satisfied because the credential arrives with it.
**No NSG rule was opened.**

**A correction on the record.** Issue #60's original body claimed `customData` is
readable via IMDS and exposed in ARM deployment history. Both were checked and
are **wrong**: `az vm show` returns `null` for it, and ARM stores request bodies
only with `debugSetting` enabled, which is off by default. The real disqualifier
is duller and decisive — `customData` is written once at instance creation and
cannot change without recreating the instance, failing the rotation criterion
outright. The issue was corrected rather than quietly closed on a bad premise.

**What today did NOT prove, and the next session should not assume.**
`cloud-init.yaml` has still **never run end to end on any host**: the credential
fetch, the IMDS audience, RBAC propagation timing and the rename-under-a-mount
are reasoned, not observed. **uid 1000 has never been exercised in the
container** — smoke job `2734` ran `--user 0` — so "the container can read
`/etc/dicon/credential` through group 2000" is a live startup risk and the most
likely thing to break a first real deploy. Auth is still **one shared credential
set**; issuance and revocation are SR-021 (#21) and TLS is SR-040 (#31).
TCP/8000 is now unblocked but **still closed** — opening it stays a deliberate
act. And a permanently bad credential fetch **erases its own evidence**: it
crash-loops under `Restart=always` until `automaticRepairsPolicy` deletes and
recreates the instance, destroying the journal that held the explanation. Fifteen
minutes to SSH in and read it.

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

## 2026-08-23 — CI unblocked, and byte reproducibility achieved (#12)

### CI was red, and `--require-hashes` was the cause a third and fourth time

The fast tier must pass on every commit (SR-081), and CI had been failing since
`constraints-linux-py310.txt` gained hashes. The mechanism is the same one
already recorded twice: hash-checking is a GLOBAL, all-or-nothing switch that
turns on the moment any requirement pip can see carries a hash. In the workflow
`PIP_CONSTRAINT` is `export`ed once for the whole Install block, so it applied
to every pip invocation in it.

Two calls cannot survive that, and both are now run under
`env -u PIP_CONSTRAINT -u PIP_BUILD_CONSTRAINT`:

* `pip install -e .` — an editable install has no artifact to hash, so it can
  never satisfy the mode. This was the observed failure.
* `pip install pytest httpx PyYAML` — **not yet failing.** `pytest` is absent
  from the constraints file (httpx and PyYAML are there, hashed), so it was
  queued to fail on the next run. Fixed pre-emptively rather than in a fifth
  red build.

Green on `867975d`: 289 passed / 15 skipped, torch 2.6.0+cpu pin in force, both
jobs passing, skip set exactly the documented one. The LOCAL fast tier cannot
catch this class at all — it reuses an installed env and never re-resolves.

### Byte reproducibility: ACHIEVED for the OCI archive

Three cold builds at `HEAD 93f1177`, `source_timestamp 1787470695`,
`subid_mode single`, all `complete: true` with all six gates true:

| job | node | oci_archive_sha256 |
|---|---|---|
| `3025` | node08 | `614b973d…3d8072f1` |
| `3026` | node08 | `614b973d…3d8072f1` |
| `3028` | node02 | `614b973d…3d8072f1` |

710,799,360 bytes each, `oci_manifest_digest sha256:2545f8f6…`, confirmed with
`cmp` over the full archives rather than by comparing recorded hashes. Every
job builds into its own `mktemp`'d store deleted on exit, so no layer cache was
shared and none could have reused another's work. Reproducibility across two
NODES is a bonus; cross-BUILDER-TYPE identity remains deferred to #62.

Four new root causes were found today, each invisible until the one before it
was fixed — pip's HTTP cache reaching the image through PEP 517 subprocesses
(`PIP_NO_CACHE_DIR=1`; 0 cache entries in the shipped image now, and 22 MB
smaller), the last `.pyc` moving with ASLR (`setarch -R`), buildah's history
`comment: FROM <intermediate id>` carrying wall clock (`--omit-history`), and
the archive wrapper twice over — the tag carrying `$SLURM_JOB_ID` into
`index.json`, then `podman save` stamping tar member mtimes. Full account, with
the measurements, in `docs/OPEN_ITEMS.md` and `docs/DECISIONS.md`.

### Two things that were recorded wrong, and are now corrected

**The surviving `.pyc` was NOT a subprocess env-inheritance problem.** That
hypothesis was recorded as the likely explanation; it is false.
`--build-arg PYTHONHASHSEED=0` is passed and is in effect. Hash randomisation
does not cover POINTER hashes, and in CPython 3.10 `hash(None)` is the address
of the `None` singleton — measured moving across processes with
`PYTHONHASHSEED=0` verified in effect. `test_lra_theory.py:102-105` is a set
literal of constant tuples containing `None`, folded to a frozenset constant,
so marshal's element order follows ASLR.

**`image_digest` was the wrong field to judge reproducibility by.** It reads
podman's LOCAL `--format docker` store, whose config carries
build-container-specific fields that `podman save` drops on export. It differed
on `3021`/`3022` while the exported manifest and config were byte-identical.
`result.json` now also records `oci_manifest_digest`. This matters for closing
#12: the recorded criterion names `image_digest`, which cannot ever match, and
needs the owner's re-wording.

Two of the diagnostic measurements were themselves wrong before being caught —
comparing frozensets after `marshal.loads` (loading rebuilds the set under the
reading process's own hash seed, so it reported "same order" for the very set
that was the culprit) and keying code objects into a `dict` by name (39
collapsed to 29). Both would have yielded a confident false answer.

### Not done, and not claimed

Cross-builder-type reproducibility (#62). TLS (#31). **No capacity, RTF or
accuracy number was measured — nothing was benchmarked and no audio was sent to
any build or deployment today.**
