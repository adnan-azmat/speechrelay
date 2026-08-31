# SpeechRelay — current-state handoff

Current state, for a session starting with no prior context. **Not a diary** —
chronology is in [`JOURNAL.md`](JOURNAL.md), settled reasoning in
[`DECISIONS.md`](DECISIONS.md). The ticket queue is **GitHub Issues**
(<https://github.com/adnan-azmat/speechrelay/issues>); [`BACKLOG.md`](BACKLOG.md)
is only an SR-number-to-issue index. Read the queue first, then this, then say
which issue you are taking and why before writing anything.

---

## 2026-08-31 (latest) — the free tier has a ledger, and the key store is finally exercised

**#12's key-store gap is closed: the shipped image has now run with `DICON_KEYSTORE=table`.**
The ticket itself stays open for CI, registry push and digest-pinned deploy. A
fourth arm, `keystore`, joined `slurm/smoke_container.sbatch`: the production
run command plus a mounted static credential, `DICON_KEYSTORE=table`, and an
endpoint hostname that deliberately does not resolve. Slurm job **`5921`**,
2026-08-31, `node01`: **48/48 gates true, zero failures** (36 -> 48: 3
run-level + 9 arm1 + 9 prod + (9+3) keystore + (9+6) uid1000). Archive under
test: `image_build/cu5-20260831/dicon-serve-cu5.docker.tar`, sha256
`ecb762567c4d389c1c6df7256f8206ddd6640704bdc89d6c1a06a4cf9f179275`, verified by
the job's own `archive_sha256_verified` gate; evidence in
`container_smoke/gh12-keystore-20260831/`. The arm measured: `/ready` reached
in **19 s** with the table backend configured; an unknown well-formed token got
a **401**; the second static credential line got **200**;
`keystore.verify_failed` appeared in the server log; two transcript finals over
a real WebSocket; clean shutdown. Reaching `/ready` at all is the SDK proof —
`build_key_store_from_env` constructs `TableKeyStore` eagerly, and its
`__init__` raises `RuntimeError` without `azure.data.tables`, `azure.core` and
`azure.identity`. **What it does NOT prove:** no table read ever succeeded, no
managed-identity token was obtained, no real Azure Table Storage was
contacted; nothing about a playground token against a real table (#72). 32.79 s
clip, one client — **no capacity, RTF or accuracy claim**. The local podman
digest reads `446aad7d…`, a LOCAL-store digest not comparable to a registry
digest; per CLAUDE.md compare `oci_archive_sha256`, never `image_digest`.
Whether these bytes equal registry digest `eb5a67e7…` rests on job 5820's own
record and was not re-verified here.

**#74: the free-tier lifetime ledger is built** (`speechrelay-control`,
`main`). Two tables, `playground_ledger` (PK `(provider,
provider_account_id)`) and `playground_grants`, carry **no foreign key to
`users`** — so deleting and recreating the user row does not reset the budget.
That is the whole gate: `providerAccountId` survives account deletion,
`users.id` does not. Aggregates by **maximum** per key, never a sum —
key-store records are cumulative, not deltas — and the issued quota is clamped
to the remaining budget. **87 tests passed in 13 files** (baseline 79 in 12;
+8 new, none deleted); format:check, lint, typecheck and build all clean. Both
acceptance properties were proved by reinjecting the defect: summing instead
of max failed the max-not-sum test; keying on `users.id` failed the
delete-and-recreate test. **NOT verified:** the migration has never run
against a real PostgreSQL instance — only replayed into PGlite by the test
helper. No real OAuth flow.

**The delegation policy files were wrong.** `CLAUDE.md`,
`docs/DELEGATION.md` and `.claude/skills/delegating-lanes/SKILL.md` named the
retired `deepseek-v4-flash` as current and banned `qwen3.8-max`, which the
owner re-enabled. All three now carry the current table; the measured history
of the retired models is kept under a retired-models heading, not deleted.

**Azure cleanup (#76) is quantified and is the OWNER's to run.** The real
count is **nine** dangling role assignments subscription-wide — not the eight
the issue recorded — held by five service principals all gone from the
directory. Four orphaned network resources remain in `speechrelay-dev`;
`sr-mt-01VMNic` must be deleted first because it holds the public IP, the
subnet and the NSG. `sr-mt-01PublicIP` is Standard/Static and bills while it
exists. The agent cannot run either delete verb.

**#69 (the Cloudflare tunnel) is still the top blocker and is owner-only** —
nothing in ingress can proceed until the tunnel exists.

---

## 2026-08-31 — ingress is runnable, and its quota is no longer captive

**The quota blocker is cleared; ingress now has its runbook, but nothing is
deployed.** Owner chose to reuse `sr-mt-01`'s 16 vCPU, not its hand-built,
unreproducible machine: production remains the `main.bicep` worker path (digest
pin, Key Vault boot credential, table key store, metering), the path
`scripts/check_deploy_assets.py` covers. Its home was archived first on the
engineering host at `/home3/adnan/sr-mt-01-archive`: **281 files,
91,937,689 bytes, `rsync` exit 0**, excluding reproducible bulk and all
credential-bearing material. The archive holds primary evidence too:
`sr073/out/sr090-2spk-amd/2x8_n6/verdict.json` reproduces
`AZURE_VALIDATION.md` §23 exactly — **6 accepted sessions, 2.5828 s lag p99,
0.0618 s drift, `flat`, 94.68% host CPU, $0.104/session-hour** — a result for
that run, not a new deployment measurement. `az vm delete` and `az disk delete`
both exited 0; `az vm list-usage` reads `centralindia` **16/20 → 0/20 vCPU**.
Four harmless network orphans remain in `speechrelay-dev`
(`sr-mt-01PublicIP`, `sr-mt-01NSG`, `sr-mt-01VNET`, `sr-mt-01VMNic`), while
`kv-speechrelay-dev` was deliberately retained.

**`GO_LIVE.md` §2.5 is now the ingress runbook.** It separates owner and agent
work, gives the deploy command, and makes every verification rung say both what
it proves and what it does not; only `wss://` proves the playground can
transcribe. Run reachability from an **ingress** instance, never a worker: an
Azure internal Standard LB does not hairpin (#31). Owner steps 1–2 are done;
steps 3–5 — `cloudflared tunnel create`, placing its credential in Key Vault,
and the `api` CNAME — remain owner work and block go-live. The CNAME stays gated
on #69.

`ingressInstanceCount` now defaults to **1**, making worker 16 plus ingress 2
equal **18/20 vCPU** and leaving 2 vCPU for a rolling-update extra instance;
the old default of 2 requested **20/20**, so it had no update headroom. This is
not a resilience loss that replicas had demonstrated: the 2026-08-24 sample put
**28 of 28 WebSocket connections** on one replica, and the worker tier is still
single-instance. The deploy checker asserts this arithmetic rather than a magic
count and rejects unknown SKUs.

**#75 fixes the global failed-auth bucket that ingress would create, but it is
not host-proven.** Behind cloudflared plus the internal LB, `_client_source()`
used the common ASGI peer, collapsing the **120-failure per-source** bucket into
one bucket for real users; the static fleet credential is compared before that
throttle. `DICON_THROTTLE_TRUSTED_PEERS` and `DICON_THROTTLE_CLIENT_HEADER` now
opt in only the throttle key. `/v1/admin/drain` deliberately retains the raw
ASGI peer, guarded by a regression test; `DICON_FORWARDED_ALLOW_IPS` remains
absent because rewriting `request.client.host` would expose its loopback
exemption. `cloud-init.yaml` sets both variables unconditionally, preserving
the byte-identical worker path across tunnel states; with no ingress tier, no
request arrives from its subnet, so behaviour is unchanged. Neither variable
has been read on a real host, and LB destination-NAT making the worker see the
ingress address is a design expectation, **not measured** — #75 remains open.

`speechrelay-play` now says exactly what is unproven: subprotocol credentials
are implemented by `_websocket_credential()` and a `/v1/stream` test authenticates
a real token; only tunnel exercise is unproven. `NEXT_PUBLIC_WORKER_WS_URL` has
its eventual `wss://api.speechrelay.online/v1/stream` value while staying UNSET.
The orchestrator re-ran the merged trunk: fast tier **608 passed, 13 skipped**
(baseline 601/13; the seven additions are #75), and deploy assets **49 checks,
exit 0, no SKIP lines** (was 47); each new check failed against reinjected,
confirmed-applied broken input. These are handed-off results, not independently
verified in this handoff edit.

---

## 2026-08-31 — ingress is a blocker nobody had listed

**`GO_LIVE.md` listed eight blockers, and clearing all eight would still have
produced a playground that could not transcribe.** Nothing on the list gave the
playground a `wss://` endpoint. Verified, not inferred:

- `deploy/azure/main.bicep:87` — `enableCloudflareTunnel` defaults to `false`
- `main.bicep:288` via `:164` — the worker NSG admits only the ingress subnet
- `main.bicep:322` — the VMSS public IP is outbound-only
- `dicon_serve/service/server.py` and `app.py` terminate no TLS
- `speechrelay-play/src/app/playground.tsx:229` opens a browser WebSocket to
  `NEXT_PUBLIC_WORKER_WS_URL`; `:43` falls back to a `"not configured"` phase

A page served over HTTPS cannot open a `ws://` socket, so `wss://` is mandatory,
which needs a certificate, which needs a hostname. The only public path to the
worker is the Cloudflare tunnel, off by default and requiring
`api.speechrelay.online` — which #69 gates on "ingress genuinely serves
production". So `NEXT_PUBLIC_WORKER_WS_URL` has **no legal value** today. This
is now **blocker 9** in `GO_LIVE.md`.

It was found by auditing the runbook's own environment-variable table against
the code, not by working the list. **Check that the plan reaches the goal before
working the plan.**

**Owner decision: Option B — go live actually working**, not as a
demand-collector. Ingress is the critical path.

**Owner decision: the free tier is ONE HOUR of audio per account, once** — a
lifetime budget, not a daily one — gated by **OAuth-only sign-in**
(Google/GitHub), with deliberately no email-password, magic-link, phone or card
verification. The reasoning is recorded because it should not be relitigated:
cost exposure is bounded by **VM uptime** ($0.6260/hr), **not by account
count** — the host costs the same idle or saturated — so abuse crowds out real
users rather than producing a surprise bill, and expensive identity checks are a
bad trade. **It is not implemented.** The code does per-day grants
(`PLAYGROUND_GRANTS_PER_DAY=5`) with a per-session cap
(`PLAYGROUND_AUDIO_SECONDS=300`) and no lifetime accounting. The ledger it needs
must key on the OAuth provider's stable account id, **never on the email
address**, which a user can change to look like a new account.

**The quota arithmetic is exactly binding.** Before deletion, `centralindia`
read **16/20 vCPU with `sr-mt-01` deallocated**, confirming live that a
deallocated VM keeps its quota — it had to be **deleted**, not deallocated, to
free those 16. `centralindia` now reads **0/20 vCPU**. The worker
(`Standard_F16als_v6`, 16) plus the ingress default (`Standard_B2ts_v2` x 1,
2) is **18/20 vCPU, with two vCPU of headroom**. The
`scripts/check_deploy_assets.py` gate reads the compiled ARM's counts and SKU
defaults, requires the calculated total to be at most 18, and fails on an
unknown SKU.

**Three undocumented playground variables surfaced.**
`PLAYGROUND_TOKEN_TTL_SECONDS`, `PLAYGROUND_AUDIO_SECONDS` and
`PLAYGROUND_GRANTS_PER_DAY` were read by the control plane and documented
nowhere, so the free tier's shape was set by values nobody had seen.

**`speechrelay-play/.gitignore` was hiding its own example file.** The `.env.*`
pattern matched `.env.example`, so the file was invisible to git and could never
have been committed. Fixed with the `!.env.example` negation
`speechrelay-control` already used; `git check-ignore` confirms `.env` and
`.env.local` are still ignored. The lane that created the file found this and
reported it instead of reporting success.

**Still open on #12:** job 5820 returned 36/36 gates true on the shipped image
and **no arm set `DICON_KEYSTORE=table`**, the only reason that image ships.
A gate that passes can still leave the thing you cared about untested.

---

## 2026-08-31 — the three known blockers cleared, and a fourth was found

Everything found on 2026-08-30 has been fixed or measured, in five delegated lanes.

**The shipped image has served a session.** Slurm job **`5820`**, 2026-08-31,
`COMPLETED 0:0` in 2m11s: **36 gates, all true**, verified from the job's own
`result.json`. Three arms — bare, production `--read-only`, and uid 1000 with a
mounted credential — byte-identical transcripts, identical event counts. The
uid-1000 arm armed rather than skipped, so SR-092's credential gates ran on
these bytes. The image id `ef5a0b4bc6d147be1d9b5b53f78fdbfb8919174aaa67085d5083e7f2cd1375a7`
is exactly the config ACR's manifest `eb5a67e7…` names, so **the bytes tested
are the bytes shipped**. (An archive's *manifest* digest can never match the
registry's — copying converts the format. The config digest is the chain.)
**But no arm set `DICON_KEYSTORE=table`** — zero "keystore" in the job log — so
the reason this image is shipped rather than the service-proven `95cc213c…` is
still unexercised. `OPEN_ITEMS.md` item 11 stays open on that half. Scope:
32.79 s clip, one client, Intel artifact on an Intel cluster while the
deployment silicon is AMD — **no capacity, RTF or accuracy claim**.

**The `KEYSTORE_TABLE_ENDPOINT` trap is closed.** The control plane validates
the value at the seam, and the SDK gives the verdict — so "passes validation"
means "the SDK accepted it" by construction. The first implementation was a
hand-written shape check that accepted `AccountName=x;AccountKey=abc`, which the
SDK rejects; review sent it back rather than widening it. The SDK's own reason is
appended behind a runtime guard that drops it if it shares an 8-character window
with the input, so a future SDK that echoes the value cannot leak a credential.
Docs now document a connection string and recommend a **SAS** one over an
account-key one.

**Two smaller defects, both with the check that would have caught them.**
`contentBlobWriterAssignment` was missing from the worker VMSS's `dependsOn`,
alone among the role modules — the checker now reads the compiled ARM and
asserts every worker role module is gated, and it was proved by reproducing the
original defect. And `keystore.py`'s docstring claimed the Azure SDK "is not
part of this image" and that `TableKeyStore` is unverified against real Azure
Table Storage; both stopped being true in `5aa71b1` (#67) and SR-030 (#27). That
file sits on the vendored seam, so both halves moved together with
`revendor-keystore.sh` and three-way hash agreement on
`7e653be23970f1c3f4c67947adf4cec5cf20b65645093a4f7f1f473bbf39bdfe`.

**What is left is owner account work**, not engineering: Vercel projects,
managed Postgres, OAuth apps, the `apikeys` table and its credential, and DNS.
[`GO_LIVE.md`](GO_LIVE.md) has them in order. One new issue was filed rather than
fixed: **#73**, the in-memory rate limiters do not hold on Vercel and one now
guards an unauthenticated write — the honest fix trades the demand table's
"identifies nobody" property, so it is the owner's call.

Fast tier **601 passed / 13 skipped**; `check_deploy_assets` **47, exit 0, 0
skips**; control **79 tests / 12 files**; play **41 tests / 6 files**.

---

## 2026-08-30 — go-live is sequenced, and three blockers nobody had listed

**[`GO_LIVE.md`](GO_LIVE.md) is now the runbook** for putting the playground in
front of real users: eight blockers in order, owner steps separated from agent
steps, and what has and has not been proven. Read it before doing go-live work.

**Three defects found while sequencing it, none of them on the day-one list:**

1. **The deployed worker set no `DICON_KEYSTORE` at all** — `grep -rn
   DICON_KEYSTORE deploy/` returned nothing — so it accepted only the fleet-wide
   static credential and would have refused every playground token. **FIXED**
   (#72): `DICON_KEYSTORE=table`, a Storage Table Data Contributor role scoped to
   the *table* not the account, and a checker gate coupling the two.
2. **Neither published image is deployable.** `TableKeyStore` imports the Azure
   SDK at construction and raises. `sha256:95cc213c…` (188 pins) is
   service-proven by smoke job 2893 and **cannot run the table backend**;
   `sha256:eb5a67e7…` (196 pins, tag `cu5`) can, and has **never served a
   session**. The template now ships the latter because there is no third option.
   **#12 is the gate: run `slurm/smoke_container.sbatch` against the shipped
   digest before real users arrive.**
3. **`KEYSTORE_TABLE_ENDPOINT` is documented as a URL and the control plane
   passes it to `fromConnectionString`**, which throws a `TypeError` on first use
   — reproduced against the pinned SDK. The playground would look broken with
   nothing in the logs naming the cause. **Open on #72.**

**The fleet shape is now `2x8` with a 2-speaker cap.** `main.bicep` defaults to
`Standard_F16als_v6 x1`, `workerCores=8`, `workersPerVm=2`,
`maxSpeakersPerSession=2` — six concurrent 2-speaker sessions per VM by
`MEASURED_MAX_SESSIONS[(8, 2)] = 3`, against four for `4x4`. `instanceCount=1`,
so **one instance and no redundancy**, deliberately. The checker now fails if the
template ever declares a `(cores, speaker cap)` pair with no measured point.
**These defaults have never been deployed**; `Standard_F4als_v6 x1` with
`workerCores=4` is still the only pair proven end to end.

**Deallocated → `/ready` is MEASURED, not estimated: 76-87 s across three
samples** on `sr-mt-01`, 2026-08-30 (#69). `az vm start` returns in ~43-46 s,
SSH at ~45-62 s, cold checkpoint load 13.7-41.7 s (12.2 s warm). Read narrowly:
native process not the container, checkpoint on the OS disk, one worker not two,
started by hand after SSH rather than by systemd during boot. **"A minute or
two" is supportable; nothing tighter is.** No audio was sent — no capacity, RTF
or accuracy claim comes from it.

**Quota (#10) is deliberately NOT being raised.** Owner decision: reuse the 16
vCPU freed by deleting `sr-mt-01`; `centralindia` is now 0/20. A deallocated VM
keeps its quota, which is why deletion was required. The consequence, recorded
so it is not rediscovered: **no second host is possible** — no zonal pair, no
staging host, no blue/green. #10 becomes urgent the moment redundancy or #44 is
wanted.

**The playground reads honestly in three states now.** It asks the control plane
before it asks for the microphone; a fleet-down visitor is told the fleet runs on
demand and is stopped, not that their connection failed. Every arrival while the
fleet is down is **counted** (`playground_attempts`) — that count is the demand
signal the playground-first decision rests on. And a real defect is fixed: the
worker refuses by accepting the socket, sending `{"code":"overload"}`, then
closing with **1013**, so the correct "all sessions are busy" message was being
overwritten a moment later by a generic "the session ended". Both halves fixed,
tested behaviourally through a pure `closeOutcome()`.

Fast tier **601 passed / 13 skipped**; `check_deploy_assets` **46, exit 0, 0
skips**; control **67 tests / 11 files**; play **41 tests / 6 files**.

---

## 2026-08-30 — playground is the product, API is a waitlist

**Owner decision.** The API works and is **deliberately not open.** The public
product is the free playground (2 speakers). API access is a **waitlist**, to
see real demand and real playground usage first. Full text in `DECISIONS.md`
and on **#71**.

* Planned API price **stays published** — $0.90/audio-hour on audio processed,
  labelled planned, not on sale.
* **Four-speaker upgrade: built and switched OFF.** The existing 503
  `billing_disabled` gate keeps it dark. **Blocked on #28** for real keys.
* **It has a measured cost basis**, the project's first: 2-speaker sessions cost
  **$0.104/session-hour** (six per VM at `2x8`), 4-speaker **$0.313** (two per
  VM) — **almost exactly 3x**. §23 and §18.
* **Copy rules, not stylistic:** never say the API is unfinished/beta/overloaded
  (two are untrue); **never invent scarcity** — there is no seat limit.

Landed in four repos, all CI green: www pricing + `/waitlist` placeholder that
honestly does not post anywhere; docs pointing at the waitlist; playground
showing its 2-speaker limit with no purchase control; control-plane waitlist
capture plus the dark entitlement.

**Content storage is PROVEN on real Azure** (`scripts/verify_content_blob.py`,
18 gates) — real PUTs, real List Blobs XML across **5 pages** with a real
`NextMarker`, real DELETEs removing exactly the expired sessions, idempotent
second pass, usage prefix untouched. Throwaway container, deleted the same hour,
role grant removed. **Only the IMDS hop is unproven** (it exists only on a VM).

---

## 2026-08-30 — capacity is keyed by speakers now, and stored content can be deleted

**Admission was keyed by the wrong thing.** `MEASURED_MAX_SESSIONS` used worker
width alone; `2x8` carries **three** 2-speaker sessions per worker (§23) but
only **one** 4-speaker session (§18). Width-8 workers therefore fell through to
a legacy default of 4 and over-admitted on both axes. Now keyed by
**(cores, speaker cap)**, speaker cap resolved first. **The shipped `4x4` fleet
is unchanged** (1 session/worker); width 8 defaults to 1 and only reaches 3 when
the fleet declares a 2-speaker cap. `cloud-init.yaml` no longer computes
`max_sessions` in bash — that duplicate could not express the speaker axis, so
the worker derives it and the checker asserts cloud-init sets nothing.

**The `(2, 2)` entry is kept at 1 but is not a safe point.** `8x2:8` ran exactly
one 2-speaker session per 2-core worker — what that entry permits — and every
worker went below realtime. **A per-worker cap only holds at a measured FLEET
layout.** Admission is per-worker; that failure was per-host. No host-level model
was introduced on one run's evidence — that remains open.

**#47 parts 3-5 landed.** `content reap` (expiry from the MANIFEST, never from
current config) and `content delete --project-id/--session-id`. Delete order is
the reverse of upload — manifest first — so a half-deleted session reads as
incomplete. Usage records are never touched and the reaper refuses to run if the
content and usage prefixes overlap. `reap_spool` closes the orphan leak.
**Nothing in this path has ever run against real Azure Blob Storage**, and the
reaper deletes real customer content — that is the least comfortable gap.

Fast tier **601 passed / 13 skipped**; `check_deploy_assets` **44, exit 0**.

---

## 2026-08-30 — the benchmark harness was starving its own drivers

**`benchmark_mt_layouts.sbatch` wrapped the DRIVER in `taskset -c <model
cores>` and started the service as an unpinned child**, so the child inherited
the driver's mask and the eight CPUs the script reserved for drivers were never
used. Measured on job 5764: those CPUs at **0.0% busy** while the workers' cores
read 96.6-97.8%. Fixed in `4351405` — `benchmark_service.py` gained
`--service-cpus` and the sbatch now pins the SERVICE to the model mask and the
DRIVER beyond it, verified live.

**This unseats job 5746's conclusion** that the 2-speaker collapse was "the
workers, not the harness" — that rested entirely on those idle cores. §16 has
the same flaw. **§18/§19 stand**: they ran on the fixed 16-core VM where sharing
was acknowledged, with 2 and 4 drivers not 8, and both arms *passed*. Driver
starvation only makes results worse, so **a PASS under driver sharing is
trustworthy; a FAIL is uninterpretable.**

**On Intel both 2-speaker layouts COLLAPSE at 900 s** (job 5766): `8x2:8` lost
3 of 8 workers, `2x8:6` lost 1 of 2. **On AMD — the deployment silicon —
`2x8:6` is FLAT** (§23, `sr-mt-01`, byte-identical clip, 34.6 min / ~$0.36):

| layout | sessions | lag p99 | drift | verdict | host CPU | $/session-hr |
|---|---:|---:|---:|---|---:|---:|
| `8x2:8` | 8 | 10.61 s | 3.87 s | **diverging** | 96.9% | — |
| `2x8:6` | 6 | 2.58 s | **0.06 s** | **FLAT** | 94.7% | **$0.104** |

**`2x8` carries SIX 2-speaker sessions — 50% more than `4x4`, at $0.104/session-hour
against $0.157.** `8x2:8` completed on AMD but lag ROSE on every worker
(drift 2.5-8.5 s): completing is not the criterion, flat lag is.

**§16's 120 s figures still do not transfer** (`8x2` carries 8 — it does not),
and **Intel's collapse was correctly not generalised.** Before deploying `2x8`:
94.7% CPU is almost no headroom, it is one run (#52), it is **2-speaker traffic
only**, and **admission does not fence an 8-core worker** — width 8 falls to the
legacy `max_sessions=4` and a permissive `max_speakers=4`, both warning, neither
protecting. See §20, §21 and §23.

**#47 parts 1+2 landed.** The worker can record opted-in session content to a
local spool (`ContentRecorder`, mirroring `UsageJournal`) and a
`dicon-serve content ship` timer can upload it. **Nothing in that path has
touched Azure.** The toggle is OFF at every layer by default and deliberately
avoids the vendored `keystore.py` seam. See `OPEN_ITEMS.md` 9.

**#69 is blocked on a production deployment existing**, not on approval: no A
or CNAME record exists anywhere in the zone, so `api` would point at nothing and
`includeSubDomains` would bind a year-long policy over a map of zero live names.
Its "MX/SPF/DMARC — the zone publishes none" claim is **wrong**; all three are
published, and the real gap is `p=none` DMARC and `~all` SPF.

---

## 2026-08-30 (late) — the 4x4 fleet is FLAT at 900 s

#53's soak ran 900 s sessions on AMD `sr-mt-01`, six times the 150 s arms
below. **`4x4` reads FLAT where it previously read MARGINAL** (drift
0.206 s -> 0.06 s, lag p99 2.26 s -> 2.24 s, host CPU 81.5%), and `2x8` is
FLAT at 0.04 s drift and 48.5%. The marginal call at 150 s was not a worker
sitting below realtime: six times the audio would have made a real deficit
worse, not better. **This strengthens the $0.157/session-hour basis under the
$0.90 price.** One run of one arm, no repeats (#52), no accuracy measured.

**A 2-speaker cap does NOT obviously buy capacity.** At 4 sessions, halving
speakers moved host CPU 81.5% -> 61.0% — not halved — because roughly two
thirds of a 2-speaker session's cost is the per-session diarizer. Eight
2-speaker sessions collapsed. See `AZURE_VALIDATION.md` §18 and §19, including
why the AMD collapse alone is not conclusive.

**Collapse thresholds are no longer comparable with §16/§17**: `ws_ping_timeout`
is now explicitly 60 s where those campaigns inherited uvicorn's unchosen 20 s.

---

## 2026-08-30 — capacity measurement, and what it costs to trust a number

**#51 is MEASURED AND CLOSED: a genuine 4-speaker session costs EXACTLY TWICE
a 2-speaker one**, on AMD, on the deployment silicon. `sr-mt-01`
(`F16als_v6`, EPYC 9V74, 16 cores — same host type as §16), 150 s sessions,
VM started and **deallocated the same session**:

| layout | sessions | lag p99 | drift | host CPU | tier | $/session-hr |
|---|---:|---:|---:|---:|---|---:|
| `2x8` | 2 | 1.85 s | 0.090 s | 45.2% | FLAT | **$0.313** |
| `4x4` | 4 | 2.26 s | 0.206 s | 76.4% | MARGINAL | $0.157 |
| `8x2` | 8 | — | — | — | COLLAPSED (4 of 8) | — |

Against §16's 2-speaker arms: FLAT 2 sessions vs 4, MARGINAL 4 vs 8 — exactly
half, at matching CPU. An Intel sweep predicted both points first, so the
ratio is not silicon-specific. **Superseded on price:** the owner chose a
**flat $0.90/audio-hour for every speaker count**, which is correct *because*
the fleet is now 4x4 — both speaker counts occupy one worker for the same
time. **Superseded on the `4x4` tier too:** at 900 s that arm reads **FLAT**,
not marginal (§18).

**THE OPERATIONAL PROBLEM, and it is live:** `8x2` — the layout
`DEPLOYMENT.md` tells operators to configure, `DICON_THREADS=2` /
`DICON_MAX_SESSIONS=1` per 2-core worker, the one the $0.078 price rests on —
**collapses under 4-speaker traffic on AMD.** Four of eight workers died; the
four SURVIVORS were diverging at 29.03 s drift. **No 2-core worker served a
4-speaker session acceptably.** **This is now IMPLEMENTED** (2026-08-30,
`ba0b071`): admission refuses a declared speaker count above the worker's
measured cap with a retryable `overload`, and `DEPLOYMENT.md` plus the Azure
template now describe a 4x4 fleet rather than 8x2. On a 4-core worker the cap
is 4, so the shipped fleet is unaffected. See #51, #58 and #38.

**COLLAPSED means the server killed its own connections on a websocket
keepalive**, not admission control: `DICON_WS_PING_SECONDS=120` is passed as
uvicorn's `ws_ping_interval` while `ws_ping_timeout` is never set and defaults
to **20 s**, so a service whose event loop is blocked past 20 s by inference
drops every session. Collapsed workers recorded **zero** admission rejections.
That is the concrete shape of #58. An earlier diagnosis blaming benchmark
DRIVER starvation was wrong and is corrected in §17.

**The reducer behind §16's published tables does not exist** — not in this
repo, not beside the raw data. Those figures could not be recomputed by any
code we own until now, and the first cut of `analyze_capacity.py` computed a
*different* statistic (median/deciles) from the published one (mean/quartiles).
It read the campaign's best MT operating point as "rising". Fixed: the tool now
reproduces §16 field for field — **20 of 20 recomputable arms match their
published tier, 0 mismatches** — and `--pool` is required for multi-worker
layouts.

Three new tools, all on `perf/engine-efficiency`:
`scripts/make_multitalker_clip.py` (deterministic N-speaker clip, byte-identical
across nodes), `scripts/analyze_capacity.py` (the flatness rule, executable),
`scripts/benchmark_service.py --expected-speakers` (default stays `cycle`, so
no prior number is rebased), `slurm/benchmark_mt_4speaker.sbatch`.

**Harness rule learned the hard way:** `benchmark_service.py` runs the driver
in the same allocation as the service it starts. Give the service every core
and a saturating arm starves the driver until it misses the server's keepalive;
the server closes every session with 1011 and the campaign dies. Ask Slurm for
more cores than the model uses, and run **each load as its own invocation** so
a collapsing arm costs only itself.

**#30 pricing is UNBLOCKED and analysed, awaiting the owner's price.** Two
comments on the issue carry the arithmetic. The load-bearing correction: the
commodity streaming floor with diarization is about **$0.27/hr** (AssemblyAI's
entry tier is $0.15/hr, not $0.45; Deepgram is running promotions), and at that
price our raw compute alone is underwater below ~60% utilization. **SpeechRelay
cannot be sold as cheaper commodity ASR.** Recommendation $0.90/audio-hour.
Utilization moves unit cost 3.3x and is assumed, never measured.

**Also landed:** `DICON_MAX_SESSIONS_PER_KEY` (#29, per-worker, unset means no
cap, fleet credentials never capped) and a `/limits` page on the docs site
(#35). `CLAUDE.md`'s cost rule was wrong by 4x — `sr-mt-01` is a
`Standard_F16als_v6` at **$0.6260/hr**, not $0.157; it was resized and the
stale figure survived because $0.157 is also the correct per-session-hour price
at the 4x4 layout.

---

## Priority reset (2026-08-24, widened 2026-08-25) — read this before picking a ticket

**Phase-1 engineering polish is STOPPED.** The commercial critical path is
**#69** (SR-101, ingress go-live: create the `api` DNS record and turn HSTS
on — #31 CLOSED 2026-08-28, see below), **#21** (SR-021, API keys, landed)
and **#68** (SR-100, control-plane epic — sub-project 0 taken and built
2026-08-25, see below). The owner rejected the single-design-partner shortcut
(#63) on 2026-08-25 and chose to build the full self-serve stack instead —
that decision is what opened #68: metering, quotas and billing all need a
tenant, and nothing today owns one. All three are `P1` on GitHub — the owner
is prioritizing them over the remaining `P0` backlog by direct instruction,
not by relabeling. Do not treat GitHub's label alone as the priority signal
right now.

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

### #33 (SR-042) — live playground: credential path PROVEN on a real host — 2026-08-29

**The browser credential path works against a real Azure worker.** No new
billable resource was created: the existing dev VM `sr-mt-01` (F16als_v6,
`centralindia`) was started, used, and **deallocated the same day**; no proof
RG was created, and quota is back at 16/20.

Worker pinned to 4 cores (`DICON_THREADS=4`, `taskset -c 0-3`),
`DICON_MAX_SESSIONS=1`, real `SE-DiCoN-en` int8 + fp32 Sortformer, keystore and
usage journal on, bound to loopback and reached over an **SSH port-forward** so
nothing new was exposed. **All 11 gates true** on a 120 s two-speaker clip:

* a `bearer.<token>` **subprotocol** credential is accepted — the only way a
  browser can authenticate a WebSocket, and never proven before;
* the negotiated subprotocol is `dicon.v1`, never the credential;
* a real MT transcript came back with **two speakers cleanly separated**, and a
  clean `session.completed`;
* an `asr` token **403s** on `/v1/metadata`; an `admin` token **403s** on the
  stream; an **expired** token **401s** on both HTTP and the WebSocket; no
  credential **401s**;
* the usage record carries `project_id: p-proof-0001` at `schema_version: 2`
  with `cumulative_audio_seconds: 120.0`, mode `0600`, and **no token in the
  file** — per-project attribution, proven end to end.

**A defect was found and fixed that only a real client could reveal.** Every
WebSocket refusal the service has ever made carried **duplicate
`Content-Length` and two contradicting `Content-Type` headers**, because
uvicorn's sansio path sets them and websockets' `Headers.update` *appends*. The
`websockets` library — and any browser — refuses to parse the response, so
`API.md`'s "treat a 401 on the upgrade as an auth failure" silently did not work
for real clients. Starlette's `TestClient` is lenient and never saw it. Fixed by
sending no headers of our own; regression test pins it.

**Read narrowly.** Observed client-side lag was **p50 1.60 s, max 2.32 s**, and
time-to-first-partial 2.855 s — **one session, one client, through an SSH
tunnel** whose RTT is included, on 4 cores of a 16-core VM. That is **not** a
capacity, RTF or accuracy claim and must never be quoted as one. **No browser,
no microphone, no deployed control plane, no DNS and no TLS were involved**: the
token was issued by the worker's own CLI carrying the same fields the control
plane writes, so the control-plane mint path itself is still unexercised on a
host. `TableKeyStore`'s storage contract is separately verified against real
Azure Table Storage.

One disclosable change to the box: `az vm user update` was used to regain SSH,
and it **replaced** `~/.ssh/authorized_keys` with the owner's own `id_ed25519`
(it now holds exactly that one key). The `enablevmaccess` extension it installed
could not be removed while the VM is deallocated and is still present, inert.

### #33 (SR-042) — what was built, 2026-08-29

Four lanes, all reviewed and committed. New repo **`speechrelay-play`**
(private, issues disabled, `a34d7b9`) holds the playground itself; the worker
and control-plane halves are `b98e7cb` and `bdcbb79`.

* **Worker** — `KeyRecord` gains `expires_at` and `scopes`. Expiry is checked
  on **every** verify against a fresh clock, never at cache-entry time, so the
  5 s cache cannot outlive it. `scopes` is a comma-separated scalar (Azure
  Table has no list type) and **empty means UNRESTRICTED** — every key issued
  before the field existed decodes that way. `_authorize` is unchanged; a
  separate `_enforce_scope` sits beside `_enforce_quota`. `asr` guards session
  creation/streaming/transcription, `admin` guards metadata/metrics/drain. New
  `Forbidden` → 403. An expired token is **401, not 403**.
* **Browser credential** — a browser cannot set `Authorization` on a
  WebSocket, so both WS routes also accept `bearer.<token>` inside
  `Sec-WebSocket-Protocol`. The header still wins; the server still selects
  `dicon.v1` and never echoes the credential back. Honest cost, documented in
  `API.md`: it is a handshake **request header** — better than a URL, which
  reaches access logs and referrers, but an intermediary logging full headers
  still captures it. That is why these tokens are short-lived, not durable.
* **Control plane** — `POST /api/playground/token`, **disabled by default**
  (404 with no CORS header while `PLAYGROUND_ORIGIN` is unset). Cross-origin
  but same-site, so the host-only `SameSite=Lax` cookie still reaches it; **no
  cookie attribute was changed**. Exact-origin CORS, never `*`. Token returned
  once. Five grants per user per rolling 24 h, counted inside the minting
  transaction.
* **TTL 600 s, credit 300 s, 5 grants/day are DEFAULTS I chose**, marked as
  such in the config — not product decisions the owner has made.

Fast tier **378 passed / 13 skipped** (was 363); `check_deploy_assets.py` 31
checks, exit 0; control 26 tests / 6 files; play 18 tests, all five gates.

**Read narrowly.** Nothing is deployed. There has been **no** browser, no
microphone, no worker connection, no proxy and no real Azure Table Storage on
either side of the seam. **No capacity, RTF or accuracy number came from any of
it.** The playground cannot be demonstrated to anyone yet.

### #21 (SR-021) — API keys: LANDED, minimum viable

Commit `728afb6` (base issuance), on `perf/engine-efficiency` and now pushed
(see Repository state below). Tokens `srk_<key_id>_<secret>`,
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

Verified 2026-08-24: fast tier 312 passed / 13 skipped (independently re-run
on the merged tree); re-verified 2026-08-25 at **331 passed / 13 skipped**
after the #31 ingress-tier work landed, then **337 passed / 13 skipped** after
#68's vendor-pin test file was added, then **341 passed / 13 skipped** after
#58/#39's admission-width fix (see below). Also verified end-to-end: issued token accepted,
bogus / well-formed-unknown / missing / empty / bare-scheme all rejected,
revocation effective, store file mode `0600`, no plaintext secret in storage.

Failed-lookup storage reads are now throttled (SR-097, #65, CLOSED,
`ebe510d`) — a global token bucket, deliberately **not** per-source-IP (the
tunnel ingress hides the real client address behind `CF-Connecting-IP`, which
is unvalidated client input). See `docs/DECISIONS.md`.

**Verified narrowly:** `TableKeyStore`'s storage contract against real Azure
Table Storage. It IS reachable in the shipped image (SR-099, #67, CLOSED, `adbcab7`) —
`azure-data-tables`/`azure-identity` and their closure are hash-pinned
(188 → **196/196** pins, re-verified byte-reproducible, `docs/DEPLOYMENT.md`)
— and the real-service harness passed all 11 gates. That was one process on
one host, not a fleet test. Revocation is bounded by cache TTL (default 5 s)
plus propagation, not instant; `last_used_at` coalesces at ~60 s. **#21 stays
open** — per-project scoping is deliberately deferred.

### #31 (SR-040) — ingress: CLOSED 2026-08-28, private-LB hop PROVEN on a host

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

**MERGED, default OFF.** First real deployment 2026-08-24, RG `sr-tunnel-proof`
(`centralindia`, `Standard_F4als_v6 x1`), deployed and deleted the same day,
found four defects. All four now have code, and the two that mattered most —
the LB hop and the rolling-upgrade deadlock — are now **proven on a host**
(RG `sr-ingress-proof`, 2026-08-28, see below):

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
   probe both worked). Fix implemented 2026-08-25 (`3764fe6`, merged
   `4516d40`): cloudflared moves off the workers into its own ingress-tier
   subnet, `10.42.2.0/24` — the subnet the NSG's `ingressSourcePrefix` default
   was always written for but never created. From a different subnet the
   caller is not a backend of the LB, so hairpin does not apply. **PROVEN
   2026-08-28**: `https://ingress-proof.speechrelay.online/ready` returned 200
   over the path Internet -> Cloudflare edge -> `cloudflared` in
   `10.42.2.0/24` -> private LB `10.42.1.10:8000` -> worker. See
   `docs/DECISIONS.md`.
4. `instanceCount=1` + Rolling upgrade + `maxUnhealthyInstancePercent=50`
   means one unhealthy instance blocks every future template update — same
   class as the RBAC deadlock on `sr-deploy-proof`. Fixed in the same
   2026-08-25 change: the health gate now opens below three instances.
   **PROVEN 2026-08-28**: a second `az deployment group create` against the
   live scale set reached provisioningState `Running` and began a rolling
   upgrade — while both instances reported non-healthy
   (`HealthState/initializing` and `HealthState/unknown`), exactly the state
   that deadlocked `sr-tunnel-proof` — instead of being refused with
   `MaxUnhealthyInstancePercentExceededBeforeRollingUpgrade`. The tunnel kept
   returning 200 throughout.

With ingress temporarily retargeted at `localhost` (diagnostic only, reverted,
never committed) the rest of the path proved out once on a real host
(2026-08-24, `sr-tunnel-proof`): NAT download + checksum gate on the
cloudflared 2026.8.2 pin, Key Vault → `/etc/cloudflared` fetch, secret
isolation (`uid=997(cloudflared) groups=2001(cloudflared)`, no `dicon` group),
QUIC egress, the ARM empty-`tunnelId` guard actually firing, auth enforced
through the tunnel (401/200), and a real MT transcript over WebSocket with a
clean `session.completed`. **Read narrowly: 13.7 s single-speaker clip, one
client, one source IP, `instanceCount=1` — no capacity, RTF or accuracy
claim.**

2026-08-25's change also scoped Key Vault access per secret (worker reads only
`authSecretName`, ingress only `tunnelSecretName`) and was verified **offline
only** at the time: `az bicep build`/`lint` pass, `check_deploy_assets.py`
**27 checks** (was 22) exit 0 with zero SKIP.

**PROVEN end to end, 2026-08-28, RG `sr-ingress-proof`, `eastus`** (deployed
and deleted the same day). Params: `Standard_F4als_v6 x1` worker
(`workerCores=4`, `instanceCount=1`), `Standard_B2ts_v2 x1` ingress
(`ingressInstanceCount=1`), `enableCloudflareTunnel=true`, temporary hostname
`ingress-proof.speechrelay.online` (deliberately not `api.`), image pulled by
digest; ACR, Key Vault and the model blob stayed in `centralindia`
(cross-region from the `eastus` VMs). Region moved from the previously
approved `southindia` because `southindia` offers **zero VM SKUs** to this
subscription (`az vm list-skus` returns nothing, regionCategory "Other") — an
availability limit, not a quota one; `eastus`, `westus2`, `westeurope` and
`centralindia` all offer both SKUs. Findings:

1. **The private-LB hop works from the ingress subnet** (item 3 above) — the
   fix for 2026-08-24's finding 3, and the one thing this ticket existed to
   establish.
2. **The auth fence holds over the public path**: unauthenticated
   `/v1/metadata` -> 401; authenticated -> 200 with `auth_configured: true`.
   Also proves the worker itself answers through the tunnel — `cloudflared`
   serves no `/v1/metadata` and holds no credential.
3. **A real 2-speaker MT transcript over the tunnel** (`mix_2spk_30s.wav`):
   both speakers separated into `speaker_0`/`speaker_1`, clean
   `session.completed` (`reason: end_of_stream`, `audio_seconds: 30.0`),
   client exit 0.
4. **The ingress tier reached the Cloudflare edge**: 4 QUIC connections to
   `iad` (`1xiad07/10/12/16`), `linux_amd64`, cloudflared `2026.8.2`, origin IP
   = the NAT gateway. First time on a host for the ingress identity's Key
   Vault fetch and for egress from `10.42.2.0/24`.

Read it narrowly: 30 s clip, one client, `instanceCount=1`,
`ingressInstanceCount=1` — **no capacity, RTF or accuracy claim** comes from
any of this. The bandwidth funnel through whichever single `cloudflared`
replica the edge selects remains **unmeasured**. Tunnel replicas still do not
load balance (measured 2026-08-24, 28/28 to one replica) — with one ingress
replica today that property was not exercised again. The 1006-on-SIGTERM
WebSocket behaviour is unchanged, still tracked as #66.
`enableCloudflareTunnel` still defaults to **false**; `api.speechrelay.online`
still does not exist and must not be created until ingress genuinely serves
production. Full account: issue #31 (`gh issue view 31 --comments`),
`docs/JOURNAL.md` 2026-08-24/25/28.

**#31 is now CLOSED (2026-08-28).** Its last item, the subdomain plan, is
decided: apex canonical `speechrelay.online` (#32), `www` 301 to apex, `api`
the worker fleet via tunnel (#31/#69), `app` control plane and dashboard
(#34), `play` playground (#33), `docs` (#35), `status` (#36) — every record
proxied, SSL/TLS Full (strict); `api` is the only hostname that reaches
Azure, no wildcard ever; the tunnel serves exactly one hostname
(`deploy/azure/cloud-init-ingress.yaml:52`, `main.bicep:150`). Full map:
`docs/DEPLOYMENT.md` §12. The two acts #31 deliberately left undone — create
the `api` record, turn HSTS on (`max-age=31536000; includeSubDomains`, no
preload) — move to **#69** (SR-101, P1, epic-d, blocked), kept as one ticket
because `includeSubDomains` binds names that do not exist yet and `api` is
the last name in the map to be created.

**Also opened from this work: #66 (SR-098, P1)** — every in-flight WebSocket
dies 1006 when its serving path goes away (SIGTERM drains ~30 s then 1006,
SIGKILL closes in ~5 s then 1006); no session resume exists.

**A delegation failure worth keeping visible.** The first attempt at the
`check_deploy_assets.py` edit (`gpt-5.6-terra`) replaced the documented
671-line file with 64 minified lines, silently dropping six security checks
(including "no secret reaches argv or a log line" and the `/etc/cloudflared`
mode/ownership check) **while reporting a higher check count than before.**
Rejected and redone as an in-place edit. See `docs/DELEGATION.md` — "Say EDIT,
do not REWRITE".

**Cloudflare state:** zone `speechrelay.online` active, nameservers
ashley/greg.ns.cloudflare.com, **0 DNS records**. A DNS-edit-scoped API token
lives in `.env`, gitignored as of `765400e` (`.gitignore:17`) — never commit
or print it. Owner is pinning SSL/TLS to Full (strict); HSTS turns on as
`max-age=31536000; includeSubDomains`, no preload, only once #69 creates the
`api` record — until then it stays off.

### #64 (SR-096) CLOSED, #63 (SR-095) CLOSED as REJECTED, #68 (SR-100) OPENED — 2026-08-25

**#64 closed** (`8dabddd`): the short-tail crash fix from `7cb9071` now has two
fast-tier tests proving its two halves stay wired together — declining a
too-short final flush is paired with forcing `finalize_without_audio`, so a
decline can never turn into a hang. Both tests were falsified against broken
input first. Still not measured: the WebSocket-level blast radius, and the
~80 ms truncation's cpWER impact.

**#63 closed as REJECTED** by the owner: the single hand-onboarded
design-partner shortcut is off the table; build the full self-serve stack
instead. Nothing was built for #63 itself — closing it as rejected, not done.

**#68 opened** as the epic that decision exposed: `KeyRecord` (#21) is
`key_id`, `label`, `created_at`, `revoked_at`, `last_used_at`
(`dicon_serve/service/keystore.py:58`) — no account, org, plan or usage
record, so metering has no tenant and quotas have no plan. Architecture
decided with the owner and recorded on the issue and in `docs/DECISIONS.md`:
Lago (self-hosted) for metering + billing; a new `speechrelay-control`
Next.js + Postgres repo holding the control plane **and** the dashboard;
plan/quota carried on the existing key store, read by the worker's existing
`_CachingKeyStore` rather than a synchronous admission call; Azure Container
Apps + Postgres Flexible Server; Stripe; Auth.js with GitHub/Google.
**Nothing built, nothing deployed — no cost figure ($30–60/mo idle estimate)
is a quote.** #27, #28, #29, #34, #33 all now depend on #68's sub-project 0.
**Sub-project 0 was taken and built the same day — see below.**

### #68 (SR-100) — control-plane substrate: sub-project 0 built, not yet committed

A new private repo `speechrelay-control` (issues disabled, one ticket queue
stays on `speechrelay`) now exists: Next.js 15/16 App Router + Postgres +
Drizzle + Auth.js v5, a tenancy schema (plans → organizations →
memberships/projects → api_keys, **plan at the organisation level**),
GitHub+Google OAuth with database sessions, HTTP key issuance. Tests run
against PGlite (in-process real Postgres), needing no service container.
**Committed and pushed** (`1478cee`); its gates were each re-run to exit 0
independently of the implementing model — install (frozen lockfile), audit
(no known vulnerabilities), format, lint, typecheck, **16 tests**, build, and
`db:generate` reporting no schema changes.

The only change to *this* repo: `speechrelay-control` vendors
`dicon_serve/service/keystore.py` byte-for-byte and runs the real verifier
against key records it writes, in its own test tier. New file
`tests/test_control_plane_vendor_pin.py` (6 tests, 0.36 s) pins the source
hash plus the wire-format properties the control plane reimplements —
falsified against broken input first (wrong pin → 1 failed, 5 passed). Fast
tier after adding it: **337 passed, 13 skipped, 246 s** (shared the login node
with an unrelated `pnpm install`, so no isolated test-cost figure came out of
this run — the ~141 s NeMo-import figure still dates from 2026-08-22).
`check_deploy_assets.py`: 27 checks, exit 0, unaffected. Full architecture,
rejected alternatives and the two pinned `keystore.py` limits (ISO-timestamp
format, `FileKeyStore` dropping unknown fields on mutation): `docs/DECISIONS.md`'s
"Control plane" entry (2026-08-25) and issue #68.

**Not built, and not to be implied as built:** Lago, Stripe, metering (#27),
quotas (#29), the dashboard (#34), the playground (#33) — all explicitly out
of scope for #68. No Azure resource created for the control plane — Container
Apps + Postgres Flexible Server is the decided target, the $30–60/mo figure is
an **estimate**, not a quote, and needs owner approval before anything is
provisioned. Real GitHub/Google OAuth is wired but **unproven** — no OAuth app
credentials exist, so tests authenticate by seeding a session row, not through
a live provider. `TableKeyStore`'s storage contract is verified; this does not
verify either side of the control-plane coupling.

**A finding worth surfacing for whoever takes #27 or #33: the trial credit is
NOT enforceable today.** `KeyRecord` (`dicon_serve/service/keystore.py:58-63`)
is `key_id`, `label`, `created_at`, `revoked_at`, `last_used_at` — no balance
or quota field — and nothing in `dicon_serve/service/` checks cumulative
spend. `max_audio_seconds` (`dicon_serve/service/config.py:94`, default 3600)
is per-session, not per-tenant. A key issued today transcribes unlimited
audio, one hour at a time, forever, so #33 depends on #27. `play` gets its
own origin `play.speechrelay.online` and is registration-gated by owner
decision (no credit card, small trial credit); `app`'s Auth.js session
cookie is host-only, so `play` gets a short-lived, playground-scoped token
minted by `app` (that scoping is #21), never a shared cookie.

Notable `P1`s not on the critical path: **#58** (SR-090, no graceful
degradation at the overload boundary), **#30** (SR-033, pricing — unblocked
since SR-008 landed), **#66** (SR-098, no session resume — see above).

### #27 (SR-030) — usage metering: sub-part 2 (SHIPPING) LANDED 2026-08-28

`e610211` (merge of `9485c14`), pushed, CI green. Records now leave the worker.

`dicon-serve usage ship`, a **separate one-shot process** on a five-minute
systemd timer, claims the journal by **atomic `os.rename`** and uploads each
batch to Azure Blob. Rename is the entire claiming mechanism and is race-free
because `UsageJournal._write` reopens the file `O_APPEND|O_CREAT` per record:
an in-flight write lands in the renamed inode, the next one recreates the
journal. No byte offset, no truncation, no coordination with the worker.

It is a process, not a thread, on purpose — this fleet measures one session per
4-core worker, and TLS in the worker would contend for the GIL with inference.

Delivery is **at-least-once**, which is safe only because records are cumulative
and aggregation is max-per-`session_id`. Blob names derive from the pending
filename (not the upload clock), so a retry overwrites rather than duplicates,
and stays stable across midnight.

**Standard library only** — no `azure-identity`, no `azure-storage-blob`. IMDS
token + one PUT is ~60 lines and keeps 196/196 hash pins and OCI byte
reproducibility intact.

Verified here: fast tier **363 passed / 13 skipped**; `check_deploy_assets.py`
**31 PASS, 0 FAIL, 0 SKIP**, exit 0 (29 baseline + 2 new).

**Proven on real Azure** (RG `sr-usage-proof`, `centralindia`, 2026-08-28,
deleted the same day): `modules/storage-blob-writer.bicep` deploys, creates the
private `usage` container, and lands the role as **Storage Blob Data
Contributor scoped to `.../blobServices/default/containers/usage` — the
container, NOT the account.** That scoping is the security property the design
rests on: the same account holds the model and int8 artifacts the worker reads,
and account-scope write would let a compromised worker overwrite them.

**IMDS-from-container is now PROVEN** on the same RG, running the real
`usage_ship.py`: host IMDS 200; container `--network host` → `UPLOAD_OK`;
container on the **default bridge** → `UPLOAD_OK`; container → `models` →
**`HTTPError 403`**. That 403 is positive evidence the container scope
restricts, not just that the happy path works.

Because the bridge worked, the ship unit now runs **without `--network host`**
(`check_deploy_assets.py` asserts its absence, proved to fail against a
re-injected flag). The worker unit keeps it — it serves a port.

Read narrowly: the timer has **never been observed firing**, the real
`dicon-serve` image was not used (a `python:3.11-slim` container ran the same
module), and **no capacity, RTF or accuracy number came from any of it.**

Two traps measured while attempting that proof, both new:

* **A VM with no public IP and no NAT gateway has no outbound internet.** The
  first proof VM silently never finished `apt`/`docker pull`, so the test never
  ran and the failure looked like a code failure. A NAT gateway fixes it
  outbound-only, with nothing inbound.
* **`az vm run-command invoke` is blocked by the auto-mode classifier for plain
  VMs too**, not only the `vmss` form the skill already recorded. Plan the
  evidence channel (console via boot diagnostics, or self-upload) *before*
  creating the VM, because a VM with no public IP and no run-command is a VM you
  cannot ask anything. The same classifier blocks `az role assignment delete`
  and `az network <type> delete`, so RBAC and orphan-network cleanup is owner work.

### #27 (SR-030) — usage metering: sub-part 1 (the worker's emit path) LANDED 2026-08-28

`ae82c4d` then `2c6b4ff`, pushed. **Emit path only** — no Lago, no shipping, no
aggregation, no quota enforcement, nothing that opens a socket. Sub-parts 2 and
3 are untouched.

`_authorize()` returns a `Principal` rather than `None`, so audio is
attributable to the key that presented it; `key_store.verify()` already
returned a `KeyRecord` and the result was being discarded. Every auth invariant
is preserved and was traced by `security-reviewer`: the static loop is
byte-identical and still non-short-circuiting, key-store exceptions reach
`raise Unauthorized`, static credentials survive a key-store outage, the SR-020
fence and `/v1/admin/drain` are untouched, and neither `key_id` nor
`principal_kind` can reach a client-facing event.

**Records are CUMULATIVE, never deltas.** Aggregation is `max` per
`session_id`, which makes replay, duplicate delivery and same-instance
reconnect idempotent by construction. Do not "optimise" this into deltas.

**Metering charges audio PROCESSED, not submitted.** `reserve_audio` advances
the accepted count at admission, so a session cancelled with audio queued has
submitted more than it processed; billing the submitted figure would charge for
work never done. `Session.processed_audio_samples` names the difference and
`cumulative_submitted_audio_seconds` rides alongside for reconciliation against
the client-facing `session.completed` `audio_seconds`, which is the *submitted*
figure and can legitimately be larger. **Bill on `cumulative_audio_seconds`.**

Terminal records hook once, in `Scheduler._emit` on `completed` — every
terminal path routes through that event, so one hook covers completion,
cancellation, timeout and failure.

The journal writes on a dedicated thread behind a bounded queue.
`security-reviewer` found the first cut doing a synchronous `fsync` on the
single model-owning scheduler thread, where a *stalled* filesystem would have
blocked every session on the worker. Durability is consequently
**at-most-once from the queue, fsynced once written**; sub-part 2 must be built
against that contract. Journal defaults to OFF (`usage_journal_path=None`) and
has never run on a host. Remaining real limit: the file is unbounded, no
rotation — see `OPEN_ITEMS.md`.

**Quota enforcement LANDED later the same day** (`98e4b44`), so the sentence
that used to sit here — "a key issued today transcribes unlimited audio for
ever" — is no longer true. `KeyRecord` carries `quota_audio_seconds`
(null = unlimited) and `consumed_audio_seconds`; `_enforce_quota` refuses
exhausted keys at the three creation paths with `QuotaExhausted` -> **HTTP
402**; the worker writes consumption back at session end using the PROCESSED
figure. `_authorize` is untouched — quota is checked separately, after it.

**The quota is SOFT and is documented as such.** Admission-time check with
write-back at session end, so an admitted session can overrun its credit,
concurrent admissions can observe the same balance, and the verification cache
can make it stale. Overspend is bounded by `concurrent_sessions x
max_session_length`. It bounds abuse; it is **not** a hard spending limit.

`/v1/sessions/{id}/stream` is deliberately NOT quota-checked: it attaches to a
session already admitted, and refusing there would kill an established session
mid-stream (against #58) and break SR-098 resume.

**#70 (SR-102) is closed.** Its real-Azure harness passed all 11 gates on
2026-08-29, including the unconditional-writer falsification arm; its
storage-contract paid-tier blocker is lifted, but this was one process on one
host, not fleet or multi-worker concurrency. #27 sub-part 3 landed as an
offline max-per-`session_id` reducer, but no Lago push exists. Issuance also
sets `quota_audio_seconds: null`: the trial-credit NUMBER is the owner's
product decision, not one to invent.

`speechrelay-control` re-vendored `keystore.py` after the #70 merges; its body
was `cmp` byte-identical to the worker source and the pin is
`fd2f63df84f76fbcaa2d554b51ede8c7ae26e526cbb85670960bfdbba863a233`. Its 26
tests across 6 files, including worker interop at 1.6 s, and `format:check`,
`lint`, `typecheck` and `build` with `DATABASE_URL` all pass; no capacity, RTF
or accuracy figure came from them.

**`speechrelay-control` moves in lockstep** (`412f98f`). It vendors this repo's
`keystore.py` and its integration test executes that copy. Two data-loss paths
were closed there: `TableKeyStore.put` uses "Replace" semantics, and
`file-store.ts` rebuilds records field by field and drops what it does not own
— either would have silently destroyed accrued consumption. Re-vendor with
`speechrelay-control/scripts/revendor-keystore.sh`; editing `keystore.py` at
all, even a comment, changes the pinned digest.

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
scope). **No TLS in production** — the load balancer fronts plain TCP/8000
(`main.bicep:190`) and `enableCloudflareTunnel` still defaults off; the fix
(#31, Cloudflare Tunnel) is decided, merged, and its private-LB hop is now
**proven on a host** (2026-08-28, see above) — production still runs without
it until the tunnel is turned on for real.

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

- **2026-08-24: Phase 1 engineering polish stopped; #31, #21 and now #68 are
  the critical path.** (See above.)
- **2026-08-24: #59 parked as a known limitation**, not chased further for
  now.
- **2026-08-24: #12 is done**, per the owner (issue remains open on GitHub as
  of this writing — that is a GitHub-state fact, not a claim about the
  underlying work).
- **2026-08-24: `cloudflared` moves to its own ingress-tier subnet,
  `10.42.2.0/24`**, after the private LB was proven unreachable from the
  workers subnet (#31). Implemented 2026-08-25, **proven on a host
  2026-08-28** (RG `sr-ingress-proof`, `eastus`). See `docs/DECISIONS.md`.
- **2026-08-28: admission cap now scales with worker width (#58/#39)** —
  `DICON_MAX_SESSIONS` used to stay hard-coded at the 16-core value
  regardless of `workerCores`, which is why SR-008's overload arms showed
  `rejected = 0`. See `docs/DECISIONS.md`.
- **CI covers the fast tier only** — 427 passed / 13 skipped on the merged
  branch (the immediately preceding clean-checkout baseline was 386 / 13),
  plus `scripts/check_deploy_assets.py` at 35 checks, exit 0. The image build
  is not attempted in CI; a self-hosted Slurm runner was rejected (Slurm is
  local convenience, not part of the production story). #62's ACR Tasks path
  is authored but unproven: `az acr build` has never run, and Slurm remains the
  only proven image build.
- **2026-08-25: build the full self-serve stack, not one design partner** —
  #63 rejected, #68 (control-plane epic) opened with the architecture decided.
  See above and `docs/DECISIONS.md`.
- **2026-08-25: two new project skills** in `.claude/skills/` —
  `azure-proof-deploy` (deploy-and-delete discipline, quota arithmetic,
  subscription-ID leak prevention) and `delegating-lanes` (worktree isolation,
  writing specs that decide, the stall-not-elapsed kill rule).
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
#65) and tunnel ingress is merged default-off (#31, pushed) — the
LB-hairpin fix is now **proven on a host** (2026-08-28, see above), but the
tunnel is still not turned on anywhere production traffic reaches. The
control-plane substrate for self-serve billing (#68) has its sub-project 0
built in a separate repo, `speechrelay-control`; #27's offline aggregation has
landed but its Lago push has not. #70 is closed after its real-service storage
contract run; #62 is authored but unproven. Nothing has been deployed
with a public path.

## Repository state

- `/home3/adnan/repos/SpeechRelay/dicon_serve`, branch
  **`perf/engine-efficiency`**. Fast tier **510 passed / 13 skipped** locally
  as of 2026-08-30 (CI skips two more `test_cpuset.py` tests, so 15 skipped
  there is normal); `check_deploy_assets.py` 35 checks, exit 0. **Verify with `git status` and
  `git log --oneline -12` rather than trusting any hash or file-state recorded
  here.**
- `/home3/adnan/repos/SpeechRelay/speechrelay-control` — the control plane
  (#68), branch `main`, first commit `1478cee`, pushed. Private, issues
  disabled; the ticket queue stays on `speechrelay`.
- `/home3/adnan/repos/SpeechRelay/speechrelay-docs` — the documentation site
  (#35), branch `main`, first commit `c71c8cd`, pushed, CI green. Private,
  issues disabled. Content transcribed from `docs/API.md`; where API.md was
  silent the page omits rather than guesses. Nothing deployed.
- `/home3/adnan/repos/SpeechRelay/speechrelay-status` — the status page (#36),
  branch `main`, first commit `90a99b0`, pushed, CI green. Private, issues
  disabled. All component states are static placeholder data, labelled as such:
  there is no monitoring backend. It must never be served by the worker fleet
  or share its Azure resources. Nothing deployed.
- `/home3/adnan/repos/SpeechRelay/speechrelay-www` — the marketing site (#32),
  branch `main`, first commit `17385b5`, pushed, **CI green on real GitHub
  infrastructure**. Private, issues disabled. Next.js 16 App Router, strict TS,
  exact-pinned deps. Serves the apex, which is canonical. Its landing page is a
  deliberate placeholder; visual design is separate work. **Nothing is deployed
  and no DNS record exists.**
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
  administration, hashed at rest, static credential untouched. Fast tier 337
  passed / 13 skipped (includes #68's vendor-pin test — see above).
  `TableKeyStore` reachable in the shipped image (SR-099, #67, CLOSED) with
  its storage contract verified against real Azure Table Storage.
- **Control-plane substrate (#68, SR-100) — see above.** New repo
  `speechrelay-control` built, not yet committed/pushed; this repo's only
  change is the vendor-pin test proving `keystore.py` stays byte-identical to
  what the control plane vendors.
- **Key-store lookup throttle (#65, SR-097, CLOSED) — see above.** Global
  token bucket bounding storage reads; per-source-IP rejected as unsuitable
  behind the tunnel ingress.
- **Ingress path decided, the LB-hairpin fix implemented, and now PROVEN on a
  host (#31) — see above.** Cloudflare Tunnel over the private LB; measured
  non-load-balancing, drain and failover behaviour on a real (then
  torn-down) tunnel, 2026-08-24. All four defects found on that deployment
  (`sr-tunnel-proof`) now have code, and the two load-bearing ones — the
  cloudflared-to-LB hairpin fix (moved to its own `10.42.2.0/24` ingress
  subnet, `3764fe6`/`4516d40`) and the rolling-upgrade-at-capacity-1 fix — are
  now **proven on a real host**, RG `sr-ingress-proof`, `eastus`, 2026-08-28:
  `/ready` 200 over the tunnel, auth fence 401/200, a real 2-speaker MT
  transcript, and a rolling upgrade proceeding instead of deadlocking. Read
  narrowly (30 s clip, one client, `instanceCount=1`,
  `ingressInstanceCount=1` — no capacity/RTF/accuracy claim); ticket stays
  **OPEN** — the tunnel is still default-off and unused in production.
- **Short-tail crash fix regression-tested (#64, SR-096, CLOSED, `8dabddd`).**
  Two fast-tier tests prove the decline-and-force-finalise halves stay paired,
  falsified against broken input first. Service-level blast radius and
  truncation cpWER impact remain unmeasured.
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
- **Fleet and multi-worker `TableKeyStore` behaviour at runtime.** Its storage
  contract is verified against real Azure Table Storage, but the run was one
  process on one host, not a fleet test.
- **Multi-instance behaviour and credential rotation at runtime** on the
  Azure template — `instanceCount` and `ingressInstanceCount` were 1 in every
  real deployment, including `sr-ingress-proof` (2026-08-28). The
  rolling-upgrade-at-capacity-1 deadlock itself IS now proven fixed (see
  #31 above): a second deployment reached `Running` instead of being refused.
- **The bandwidth funnel through a single `cloudflared` replica**, and
  behaviour under actual concurrent sessions through the tunnel — #31's
  2026-08-28 proof was one 30 s clip, one client. No capacity, RTF or
  accuracy claim comes from it.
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
- **Cross-host / cross-region Cloudflare Tunnel replica selection, and
  replica load balancing under more than one ingress replica** — the
  2026-08-24 measurement ran both replicas on one host; 2026-08-28's
  `sr-ingress-proof` ran only `ingressInstanceCount=1`, so this was not
  exercised again.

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
  that the worker will not bind a routable address in that state. The deleted
  dev VM's service listened on `127.0.0.1:8000` and was reached with
  `ssh -L 8000:127.0.0.1:8000`; no current dev host exists. Opening a public
  port remains a deliberate, owner-approved act. TLS still terminates nowhere in production: #31's
  tunnel is proven working end to end on a real host (`sr-ingress-proof`,
  2026-08-28) but `enableCloudflareTunnel` still defaults off and no
  production deployment uses it.
- **Never print the HF token, any Azure subscription/tenant ID, any
  credential value, or the Cloudflare API token in `.env`.** Vault/secret
  *names* are fine. Ask before creating billable cloud resources or exposing
  anything publicly.
- **Podman's default NFS graphroot under `/home3` hangs** on compute nodes.
  Use a node-local `--root`/`--runroot` under `$TMPDIR`. Never run checkpoint
  tests or benchmarks on a login node — use `slurm/`.
- **Test tier:** `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q`
  → **331 passed / 13 skipped** on `perf/engine-efficiency` HEAD `c4e8962`
  (188.2 s wall that run — a cold NeMo import dominates that figure, not test
  cost; CLAUDE.md's 159–198 s range and the ~18 s warm-import figure both
  still apply), then **337 passed / 13 skipped, 246 s** once #68's
  `tests/test_control_plane_vendor_pin.py` was added on top (that run shared
  the node with a `pnpm install`, so no new cost figure was isolated from it),
  then **341 passed / 13 skipped** after #58/#39's admission-width fix. Must
  pass on every commit (SR-081). That interpreter, not the base conda python
  (3.9, cannot import the stack).
- Engine invariants, all measured, detail in `CLAUDE.md`: 4 speaker slots;
  `max_asr_batch_rows = 2`; int8 per-channel on the ASR only and **never
  quantize the diarizer**; `att_context [70, 13]`; TS enrollment the full
  12 s; the int8 artifact is build-architecture-specific; arm64 is ruled out.

## Infrastructure that exists

- **Orphaned after `sr-mt-01` deletion** — `sr-mt-01PublicIP`, `sr-mt-01NSG`,
  `sr-mt-01VNET`, and `sr-mt-01VMNic` remain harmlessly in
  `speechrelay-dev`. `az vm deallocate` stops billing; `az vm stop` does not.
  **A deallocated VM still holds quota**; deletion released the former VM's 16
  vCPU and `centralindia` now reads 0/20. The #31 LB-hop proof (2026-08-28, RG
  `sr-ingress-proof`) ran in **`eastus`**
  instead: `southindia` was ruled out for good, not just by quota — it offers
  **zero VM SKUs** to this subscription at all (`az vm list-skus` returns
  nothing, regionCategory "Other"). `eastus`, `westus2` and `westeurope` all
  offer both SKUs used.
- **`speechrelayartifacts`** — storage account, RG `speechrelay-artifacts`,
  `centralindia`; private container `models`. RBAC only, no keys, no SAS.
- **`speechrelayacr`** — Container Registry, Basic tier, RG
  `speechrelay-artifacts`, `centralindia`, ~$5/month, the project's first
  recurring bill. Admin user and anonymous pull disabled; pull via VMSS
  managed identity's AcrPull role only.
- **`kv-speechrelay-dev`** — Key Vault, RG `speechrelay-dev`, `centralindia`,
  RBAC mode, soft-delete 90 days. Holds secret `worker-auth-header` (48
  characters — never print or commit it). Billing is operations-only.
- **Benchmark archive** — `/home3/adnan/sr-mt-01-archive` on the engineering
  host, 281 files / 91,937,689 bytes. It contains the raw `verdict.json`
  capacity evidence as well as scripts; re-running a benchmark requires a new
  host.
- **`speechrelay.online`** — registered at Spaceship, DNS delegated to
  Cloudflare (zone active; **5 records as of 2026-08-30** — 3 MX, SPF and DKIM
  TXT, from Email Routing; no A/CNAME, so nothing resolves to a host). Ingress
  decided (Cloudflare Tunnel,
  #31), merged, and now proven end to end on a real host twice:
  `sr-tunnel-proof` (2026-08-24, found the LB-hairpin defect) and
  `sr-ingress-proof` (2026-08-28, `eastus`, proved the fix — see above) using
  a temporary hostname, `ingress-proof.speechrelay.online`, deliberately not
  `api.`. Subdomain plan decided (`docs/DEPLOYMENT.md` §12): #31 CLOSED
  2026-08-28, #69 (SR-101) open for the two remaining go-live acts.
  `api.speechrelay.online` still does not exist.
- **`.env`** at repo root holds a live Cloudflare DNS-edit-scoped API token —
  gitignored as of `765400e`. Never commit or print it.

## Measured facts, and the traps that produced them

Full record — including the mistakes — in [`AZURE_VALIDATION.md`](AZURE_VALIDATION.md)
and [`DECISIONS.md`](DECISIONS.md). Observe the partial quote-freeze above
before publishing any of these.

- **Four cores** sustain **2 concurrent MT sessions** over 120 s streams at
  2.29 s lag p99, flat — only as **two 2-core workers** (one 4-core worker
  does 1; a 1-core worker fails outright at 28.36 s lag p99). Scaling the
  16-core profile down predicted 3 sessions on 4 cores — never extrapolate.
  Measured on `sr-mt-01` while it was still a 4-core `F4als_v6`; it was later
  resized to 16 cores, so this is a statement about **four cores**, not about
  that VM's later configuration.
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
