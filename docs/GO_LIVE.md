# Go live

The ordered runbook for putting the **playground** in front of real users. Day
one is the playground, registration-gated, free, two speakers. Not the
dashboard, not the paid API — the API is a waitlist (#71).

This file is a checklist with owner steps and agent steps kept apart, because
several steps need an account only the owner has. Updated 2026-09-04.

Where a step has been proven in production the proof is named; where it has
not, this file says so.

---

## 0. The shape, decided

| | |
|---|---|
| Four Next.js sites | **Vercel** — `app`, `play`, `www`, `docs` |
| Database | **managed Postgres** (Neon or Supabase); restore and its 6-hour limit: `docs/RESTORE.md` |
| Transcription workers | **Azure only** — one `Standard_F16als_v6`, `centralindia` |
| Fleet mode | **on demand.** The owner scales the two scale sets up and back to 0 by hand (`docs/OPERATING_WINDOW.md`; incidents: `docs/RUNBOOKS.md`). No scheduler, no autoscaler, and deliberately no Azure credential in the control plane |
| Capacity when up | **four** concurrent 2-speaker sessions (`AZURE_VALIDATION.md` §§24–26, 2026-09-05), enforced by a per-host budget shared by the two co-tenant workers and proven on the fleet on 2026-09-05; five is marginal and six is below realtime and can refuse sessions (#82) through this path |
| Budget | ~$500/month **ceiling**. At 2 h/day the VM is ~$50/month; always-on would be ~$457 |

Scaling a scale set to 0 stops its billing; `docs/OPERATING_WINDOW.md` has
the window and rollback steps. (For a standalone VM, `az vm deallocate` stops
billing and `az vm stop` does not.)

---

## 1. Blockers, in the order they must clear

| # | blocker | who | state |
|---|---|---|---|
| 1 | ~~The deployed worker has no key store, so no playground token can authenticate~~ | agent | **DONE** (`88810c1`) — `DICON_KEYSTORE=table`, the table-scoped role, and a checker gate coupling the two |
| 2 | ~~The shipped image has never served a session~~ | done | **PARTLY DONE** (`1fab3d2`) — Slurm job `5820`, 36/36 gates true, image id ties the bytes to `eb5a67e7…`. `slurm/smoke_container.sbatch` now has a fourth arm, `keystore`, which sets `DICON_KEYSTORE=table` against a deliberately unresolvable endpoint and adds three gates: an unknown token gets a real 401, the second static credential still returns 200, and `keystore.verify_failed` appears in the server log. Slurm job `5921`, 2026-08-31, `node01`, **48/48 gates true**, zero failures: `/ready` reached in 19 s with the table backend configured, an unknown well-formed token got 401, the second static credential got 200, and `keystore.verify_failed` appeared in the log. Archive sha256 `ecb762567c4d389c1c6df7256f8206ddd6640704bdc89d6c1a06a4cf9f179275`, evidence in `container_smoke/gh12-keystore-20260831/`. It proves the image can construct the table backend and fails closed when the table is unreachable; it proves nothing about a real table read, a managed-identity token, or a playground token authenticating against a deployed table (#72), and its 32.79 s clip supports no capacity, RTF or accuracy claim. #12 stays open for CI, registry push and digest-pinned deploy |
| 3 | ~~`KEYSTORE_TABLE_ENDPOINT` is documented as a URL and crashes~~ | agent | **DONE** (`6c3da7c`) — validated at the seam, the SDK gives the verdict, docs corrected |
| 4 | ~~Vercel account, four projects, domains~~ | **owner** | **DONE** — Vercel team `speech-relay`, Hobby, functions in `sin1`; four git-linked projects: `speechrelay-app` (`app.speechrelay.online`), `speechrelay-www`, `speechrelay-docs`, `speechrelay-play`. All four returned HTTP 200 on 2026-09-01. Auto-deploy on push works and was exercised repeatedly. |
| 5 | ~~Managed Postgres, and `pnpm db:migrate` run against it~~ | **owner** provisions, agent migrates | **DONE** — Neon project `speechrelay`, region `aws-ap-southeast-1` (Singapore — Neon has no Mumbai region, so Vercel functions were moved to `sin1` to colocate). Six migrations applied; `0006_absurd_whizzer.sql`, the sixth, was applied to the live database on 2026-09-01. |
| 6 | ~~OAuth apps (GitHub, Google) with production callback URLs~~ | **owner** | **DONE** — Google and GitHub OAuth apps exist with production callbacks. The owner signed in with Google and reached the playground. |
| 7 | ~~The `apikeys` Azure Table, and the credential each side uses to reach it~~ | **owner** approves, agent deploys | **DONE** — the `apikeys` Azure Table exists and the key store works end to end: a playground token was minted, carried in the WebSocket subprotocol as `bearer.<token>`, and authenticated against the deployed worker. |
| 8 | ~~DNS: `app`, `play`, `www`, `docs` records~~ | **owner** (Cloudflare) | **DONE** — `app`, `play`, `www`, `docs` and the apex all resolve and serve. `api.speechrelay.online` also resolves through the Cloudflare tunnel. |
| 9 | ~~Ingress: nothing gives the playground a `wss://` endpoint~~ | **owner** decides, agent deploys | **DONE** — the Cloudflare tunnel gives the playground `wss://api.speechrelay.online`. The playground transcribed real two-speaker audio end to end, correctly, at ~1.6 s content latency. With the fleet scaled to 0, the host returns 530 (Cloudflare origin unreachable), as expected. |

### What still blocks launch

Items 1-5 were closed on 2026-09-04 and are struck through below. **No item in
this list blocks launch any more.** Nothing here declares the
playground launched or launch-ready; it records only what was proven on a host.

1. ~~Nothing has ever been tested with two real concurrent users.~~ **DONE 2026-09-04** — two real concurrent MT sessions held realtime for 300 s through `wss://api.speechrelay.online`; the lag was flat. This is two sessions, not six, and #79 is closed 2026-09-05: through the full tunnel path, a completed session closed 1000, verified on the deployed image `sha256:991d18cc…` (ACR run `cu8`).
2. ~~Half the worker capacity was unreachable until 2026-09-01 and the fix is undeployed.~~ **DONE 2026-09-04** — the deployed nginx fan-out carries traffic to both workers: during the two-session soak, `dicon_active_sessions` was 1 on each worker at all three samples. Real capacity is now known for the two-session case, not the six-session figure.
3. ~~There is no self-healing (#12).~~ **DONE 2026-09-04** — the published image's `/ready` returned `ApplicationHealthState` on a booted instance, Azure reported `HealthState/healthy`, and worker automatic repairs are enabled.
4. ~~The deploy templates changed and have not been deployed.~~ **DONE 2026-09-04** — the ingress TCP health probe, auto-repair gating, #77 provisioning retry fix, and nginx fan-out were all exercised on a real host.
5. ~~HSTS is not enabled (#69). Neither Cloudflare token can write zone settings. SSL/TLS is `full`; the plan says `full (strict)`.~~ **DONE 2026-09-04** — HSTS was already live on the Vercel hosts, so the Cloudflare change affected `api.speechrelay.online` only; it now serves `strict-transport-security: max-age=31536000; includeSubDomains`, and SSL/TLS is `full (strict)`.
6. ~~**#66** — WebSocket sessions die 1006 on instance replacement and there is no session resume.~~ **DONE 2026-09-05** — intentional paths close 1000 on completion and 1001 on drain, proven live 2026-09-05 (#79); abrupt loss cannot deliver a close frame from a process that no longer exists, which is a property of TCP; cross-instance resume is out of scope and same-instance resume ships behind `DICON_SESSION_RESUME`, default OFF; the accepted cost is that a playground user retries. Carried forward as **#81**.

**Quota (#10) is deliberately NOT being raised.** `centralindia` now has all
20 vCPU free after `sr-mt-01` and its OS disk were deleted. The go-live shape
requests 16 + 2 = 18 vCPU. The consequence: **no second host is possible**, so
there is no zonal pair, no staging host, and no blue/green. `main.bicep`
defaults to `instanceCount=1` for exactly this reason.

Ingress exists and `NEXT_PUBLIC_WORKER_WS_URL` is set to its `wss://` endpoint.

### 2026-09-01 remaining-session status

1. *Deploy the changed templates and prove them on a host* — **DONE 2026-09-04.**
   The ingress TCP health probe, auto-repair gating, #77 provisioning retry fix,
   and nginx fan-out were all exercised on a real host. Real capacity is no
   longer unknown for the two-session case.
2. *Publish an image carrying `ApplicationHealthState` and re-enable auto-repair*
   — **DONE 2026-09-04.** Image `sha256:978e3eb4cf66…` was published and
   deployed; `/ready` returned the key on a booted instance, Azure reported
   `HealthState/healthy`, and `enableWorkerAutomaticRepairs` was flipped to true.
3. *Two real concurrent users + a >=120 s soak* — **DONE 2026-09-04**, at 300 s
   rather than 120 s, flat. The residual is #79's close code, and this was two
   sessions, not six.

This records what was proven; it does not declare the playground launched or
launch-ready.

---

## 2. Azure side

### 2.1 The key store table

The control plane **writes** hashed key records; the worker **reads** them. A
playground token is authenticable only because both address the same table.

* Table: `apikeys`, on the existing `speechrelayartifacts` storage account.
* **Worker → table**: managed identity. `main.bicep` grants *Storage Table Data
  Contributor* **on the table**, never on the account — that account also holds
  the immutable model artifact the worker must never overwrite.
* **Control plane → table**: a connection string in Vercel's environment.
  Prefer a **SAS** connection string (`TableEndpoint=…;SharedAccessSignature=…`)
  over an account-key one: an account key is account-wide write access sitting
  in a third party's environment.
* A plain `https://…table.core.windows.net` URL **does not work** on the control
  side and fails with a `TypeError`, not a configuration error (#72).

### 2.2 The worker credential

Unchanged and already proven end to end on real Azure (`sr-deploy-proof`,
2026-08-22): a Key Vault secret fetched at boot into `/etc/dicon/credential`,
read by uid 1000 through supplementary group 2000, one accepted credential per
line so rotation costs no 401s. `DICON_HOST=0.0.0.0` is allowed only because
that credential arrives in the same change.

### 2.3 Deploying the fleet

`main.bicep`'s defaults are now the go-live shape: `Standard_F16als_v6 x1`,
`workerCores=8`, `workersPerVm=2`, `maxSpeakersPerSession=2` — four sessions per
VM. The first-run RBAC deadlock is fixed (`cff138f`) and was re-proved on
`sr-deploy-proof2`.

**SUPERSEDED 2026-09-05:** the sentence below is preserved as history — these
defaults have since been deployed end to end (`AZURE_VALIDATION.md` §§24–26:
one `Standard_F16als_v6`, two 8-thread workers, production ingress, host
budget enforcing four). The pair actually proven end to end at the time of
writing was `Standard_F4als_v6 x1` with `workerCores=4`.

`sr-mt-01` and its OS disk were deleted, freeing its 16 vCPU; the `~/sr073`
benchmarking rig is archived on the engineering host. A VMSS can now be created
within the go-live 18/20-vCPU shape, but these defaults remain undeployed.

### 2.4 Day-one operating procedure

```bash
az vm start      -g speechrelay-dev -n <vm>     # ~45 s to ARM, ~47 s to SSH
# worker reaches /ready ~14-42 s after it starts (cold checkpoint read)
az vm deallocate -g speechrelay-dev -n <vm>     # ~32 s; THIS is what stops billing
```

**Deallocated → `/ready` measured 76-87 s across three samples** on `sr-mt-01`,
2026-08-30 (#69). Read it narrowly: native process not the container, checkpoint
on the OS disk, one worker not two, started by hand after SSH rather than by
systemd during boot. **"A minute or two" is supportable; nothing tighter is.**

While the fleet is down the playground says so honestly and **counts every
arrival** — that count is the demand signal the whole playground-first decision
rests on.

### 2.5 Ingress: giving the playground a wss:// endpoint

The Cloudflare tunnel is deployed at `api.speechrelay.online` and gives the
playground `wss://api.speechrelay.online`. A playground token has authenticated
over the WebSocket subprotocol against the deployed worker, and the playground
has transcribed real two-speaker audio end to end, correctly, at ~1.6 s content
latency. With the fleet scaled to 0, the host returns 530 (Cloudflare origin
unreachable), as expected.

**SUPERSEDED 2026-09-04/05:** the paragraph below is preserved as history —
the fan-out, probes, repair gating and provisioning fix have all since run on
a real host (see `OPEN_ITEMS.md` 2026-09-04 amendments and
`AZURE_VALIDATION.md` §§24–26). The running fleet still has the old
configuration. An nginx fan-out now targets
both worker ports, 8000 and 8001, but it has never carried real traffic and is
undeployed. The health probes, `automaticRepairsPolicy` gating, the #77
provisioning fix and that fan-out are committed and gated offline, but none has
run on a host. A rolling upgrade does NOT re-run cloud-init: `customData`
executes on first boot only, so `az vmss reimage` is required for these changes
to take effect.

---

## 3. Vercel side

Four git-linked projects, one per repo, each building the repo root, are live
on Vercel team `speech-relay` (Hobby), with functions in `sin1`. Auto-deploy on
push works and was exercised repeatedly.

| project | repo | hostname |
|---|---|---|
| `speechrelay-app` | `speechrelay-control` | `app.speechrelay.online` |
| `speechrelay-play` | `speechrelay-play` | `play.speechrelay.online` |
| `speechrelay-www` | `speechrelay-www` | apex + `www` |
| `speechrelay-docs` | `speechrelay-docs` | `docs.speechrelay.online` |

All four returned HTTP 200 when checked on 2026-09-01. `speechrelay-status` is
not part of day one.

### 3.1 `app` — the control plane

| variable | value |
|---|---|
| `DATABASE_URL` | the managed Postgres connection string |
| `AUTH_SECRET` | generated, never reused from any example |
| `AUTH_URL` | `https://app.speechrelay.online` |
| `AUTH_GITHUB_ID` / `AUTH_GITHUB_SECRET` | GitHub OAuth app |
| `AUTH_GOOGLE_ID` / `AUTH_GOOGLE_SECRET` | Google OAuth client |
| `KEYSTORE_BACKEND` | `table` |
| `KEYSTORE_TABLE_ENDPOINT` | **a connection string**, see 2.1 |
| `KEYSTORE_TABLE_NAME` | `apikeys` |
| `PLAYGROUND_ORIGIN` | `https://play.speechrelay.online` |
| `PLAYGROUND_TOKEN_TTL_SECONDS` | optional, default `600` |
| `PLAYGROUND_AUDIO_SECONDS` | optional, default `300` — five minutes of audio per session |
| `PLAYGROUND_GRANTS_PER_DAY` | optional, default `5` |
| `PLAYGROUND_LIFETIME_AUDIO_SECONDS` | optional, default `3600` — one hour of processed audio per account, for the account's lifetime |
| `WORKER_HEALTH_URL` | the worker's unauthenticated `/ready` URL |
| `NODE_ENV` | `production` |

Leave every `STRIPE_*` variable **unset**. Billing is built and switched off
behind a 503 `billing_disabled` gate pending real keys (#28); setting them is
what turns the paid four-speaker tier on, and there are no paid users yet.

**Free tier, decided by the owner 2026-08-31: one hour of audio per account,
once — a lifetime budget, not a daily one.** The gate is OAuth-only sign-in
(Google and GitHub); there is deliberately no email-password or magic-link
signup, because an OAuth account cannot be minted from an email alias the way
`you+1@gmail.com` can. No phone or card verification: cost exposure is bounded
by how long the owner leaves the VM running ($0.6260/hr), not by how many
accounts exist, so abuse crowds out real users rather than producing a surprise
bill.

The ledger is built (`speechrelay-control`, commit on `main` 2026-08-31): two
tables, `playground_ledger` keyed on `(provider, provider_account_id)` and
`playground_grants`, neither carrying a foreign key to `users`, so deleting
and recreating the user row does not reset the budget. It bills
`cumulative_audio_seconds` — audio PROCESSED — and aggregates by MAXIMUM per
key, because key-store records are cumulative, never deltas. The per-day grant
cap and the per-session audio cap remain as second, independent guards; they
were not removed. Six migrations have run against the live Neon database; the
sixth, `0006_absurd_whizzer.sql`, was applied on 2026-09-01. The owner has
signed in with Google and reached the playground.

`WORKER_HEALTH_URL` unset is safe: the status route then answers `"unknown"` and
never probes, and the playground treats `unknown` exactly like `up`.

### 3.2 `play` — the playground

| variable | value |
|---|---|
| `NEXT_PUBLIC_APP_ORIGIN` | `https://app.speechrelay.online` |
| `NEXT_PUBLIC_WORKER_WS_URL` | `wss://api.speechrelay.online/v1/stream` |
| `NEXT_PUBLIC_API_WAITLIST_URL` | the `www` waitlist page |

These are `NEXT_PUBLIC_`, so they are **compiled into the page and are public**.
Nothing secret may ever go here. The Auth.js session cookie stays **host-only**
on `app`: a `.speechrelay.online`-scoped cookie would be sent to every
subdomain, `docs` and `status` included, and is forbidden.

### 3.3 `www` and `docs`

No environment variables.

### 3.4 Migrations

`pnpm db:migrate` has run against the production Neon `DATABASE_URL`. Six
migrations exist; `0006_absurd_whizzer.sql`, the sixth, was applied to the live
database on 2026-09-01.

---

## 4. DNS

`app`, `play`, `www`, `docs` and the apex all resolve and serve.
`api.speechrelay.online` resolves through the Cloudflare tunnel. **SUPERSEDED
2026-09-04:** the sentence below is preserved as history — HSTS was already
live on the Vercel hosts and now serves on `api.speechrelay.online` too
(`strict-transport-security: max-age=31536000; includeSubDomains`), and SSL/TLS
is `full (strict)`. HSTS is still
not enabled (#69): neither Cloudflare token can write zone settings. SSL/TLS is
`full`; the plan says `full (strict)`.

---

## 5. What is true, and what is not

* **SUPERSEDED 2026-09-05:** the six-session figure below is preserved as
  history with its benchmark references intact — the current operating ceiling
  is **four** (`AZURE_VALIDATION.md` §§24–26; enforced by the #58 host budget).
  Six concurrent 2-speaker sessions per VM is measured (§23: 2.58 s lag p99,
  0.06 s drift, FLAT, 94.7% host CPU, $0.104/session-hour). The seventh gets a
  retryable `overload` 503 and running sessions are undisturbed — proved in §22.
  94.7% CPU is almost no headroom, and it is **one run**, 2-speaker traffic only.
  Nothing has ever been tested with two real concurrent users: every latency
  number on record is one client. The stated capacity has never been observed
  with real users, and is currently unknown because the running fleet has the
  old configuration that leaves half the workers unreachable.
* **A 4-speaker session costs about 3x a 2-speaker one.** The playground sends a
  literal `2`; `auto` means 4 everywhere.
* **Metering is wired in `cloud-init.yaml`** (`DICON_USAGE_JOURNAL`, plus a
  five-minute ship timer) but **has never run on a production host**. Bill on
  `cumulative_audio_seconds` — audio processed, never submitted — and remember
  usage records are cumulative, never deltas.
* **MT accuracy on AMD is measured and FAILED non-inferiority** — Δ +0.173 pp
  cpWER, 95% CI [-0.019, +0.378] against a +0.10 pp rule (`ACCURACY.md` §9b).
  The playground serves MT on AMD hosts. Day one publishes no accuracy number,
  which is what makes this tolerable, but **no accuracy claim may be made about
  the playground's output.**
* **TS is not exposed to users.** The playground hard-codes `mode: "mt_asr"`
  (`speechrelay-play/src/lib/session.ts:58`), so #78's 9.875% wrong-speaker
  lock rate — measured on Intel, `ACCURACY.md` §9c — **does not affect the
  day-one playground.** It blocks exposing target-speaker mode to anyone, and
  must be settled before TS is offered.
* **The legal pages are published and were corrected on 2026-09-01 to stop
  describing storage that does not exist. They have still had no review by a
  lawyer.**
* **We never train on customer data**, and no unmeasured number is published —
  every front-end repo enforces that with an executable test.
* **The Cloudflare tunnel gives the playground a `wss://` endpoint at
  `api.speechrelay.online`.** The playground has transcribed real two-speaker
  audio end to end, correctly, at ~1.6 s content latency. With the fleet scaled
  to 0, that host returns 530 (Cloudflare origin unreachable), as expected.
* **The playground's free tier is one hour per account, once** (owner
  decision, 2026-08-31), gated by OAuth-only sign-in. The ledger is **built**
  and keys on the OAuth provider's stable account id, never the email
  address; it carries no foreign key to `users`, so deleting and recreating
  the user row does not reset the budget. Six migrations have run against the
  live Neon database, and the owner has signed in with Google and reached the
  playground.
