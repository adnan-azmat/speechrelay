# Go live

The ordered runbook for putting the **playground** in front of real users. Day
one is the playground, registration-gated, free, two speakers. Not the
dashboard, not the paid API — the API is a waitlist (#71).

This file is a checklist with owner steps and agent steps kept apart, because
several steps need an account only the owner has. Written 2026-08-30.

**Nothing below has been deployed.** Where a step has been proven on real Azure
the proof is named; where it has not, this file says so.

---

## 0. The shape, decided

| | |
|---|---|
| Four Next.js sites | **Vercel** — `app`, `play`, `www`, `docs` |
| Database | **managed Postgres** (Neon or Supabase) |
| Transcription workers | **Azure only** — one `Standard_F16als_v6`, `centralindia` |
| Fleet mode | **on demand.** The owner starts and deallocates the VM by hand. No scheduler, no autoscaler, and deliberately no Azure credential in the control plane |
| Capacity when up | **six** concurrent 2-speaker sessions (`AZURE_VALIDATION.md` §23) |
| Budget | ~$500/month **ceiling**. At 2 h/day the VM is ~$50/month; always-on would be ~$457 |

`az vm deallocate` stops billing. **`az vm stop` does not.**

---

## 1. Blockers, in the order they must clear

| # | blocker | who | state |
|---|---|---|---|
| 1 | ~~The deployed worker has no key store, so no playground token can authenticate~~ | agent | **DONE** (`88810c1`) — `DICON_KEYSTORE=table`, the table-scoped role, and a checker gate coupling the two |
| 2 | ~~The shipped image has never served a session~~ | done | **PARTLY DONE** (`1fab3d2`) — Slurm job `5820`, 36/36 gates true, image id ties the bytes to `eb5a67e7…`. `slurm/smoke_container.sbatch` now has a fourth arm, `keystore`, which sets `DICON_KEYSTORE=table` against a deliberately unresolvable endpoint and adds three gates: an unknown token gets a real 401, the second static credential still returns 200, and `keystore.verify_failed` appears in the server log. Slurm job `5921`, 2026-08-31, `node01`, **48/48 gates true**, zero failures: `/ready` reached in 19 s with the table backend configured, an unknown well-formed token got 401, the second static credential got 200, and `keystore.verify_failed` appeared in the log. Archive sha256 `ecb762567c4d389c1c6df7256f8206ddd6640704bdc89d6c1a06a4cf9f179275`, evidence in `container_smoke/gh12-keystore-20260831/`. It proves the image can construct the table backend and fails closed when the table is unreachable; it proves nothing about a real table read, a managed-identity token, or a playground token authenticating against a deployed table (#72), and its 32.79 s clip supports no capacity, RTF or accuracy claim. #12 stays open for CI, registry push and digest-pinned deploy |
| 3 | ~~`KEYSTORE_TABLE_ENDPOINT` is documented as a URL and crashes~~ | agent | **DONE** (`6c3da7c`) — validated at the seam, the SDK gives the verdict, docs corrected |
| 4 | Vercel account, four projects, domains | **owner** | not started |
| 5 | Managed Postgres, and `pnpm db:migrate` run against it | **owner** provisions, agent migrates | not started |
| 6 | OAuth apps (GitHub, Google) with production callback URLs | **owner** | not started |
| 7 | The `apikeys` Azure Table, and the credential each side uses to reach it | **owner** approves, agent deploys | not started |
| 8 | DNS: `app`, `play`, `www`, `docs` records | **owner** (Cloudflare) | zone exists, **no A/CNAME at all**, so nothing resolves |
| 9 | **Ingress: nothing gives the playground a `wss://` endpoint.** The worker has no TLS and no inbound public path; the Cloudflare tunnel is off by default (`main.bicep:87`) and needs `api.speechrelay.online`, gated by #69 | **owner** decides, agent deploys | not started — **#69 is open and labelled `blocked`**; see 2.5 |

`api` stays uncreated (#69). The API is not opening.

**Quota (#10) is deliberately NOT being raised.** `centralindia` now has all
20 vCPU free after `sr-mt-01` and its OS disk were deleted. The go-live shape
requests 16 + 2 = 18 vCPU. The consequence: **no second host is possible**, so
there is no zonal pair, no staging host, and no blue/green. `main.bicep`
defaults to `instanceCount=1` for exactly this reason.

**Blocker 9 is new as of 2026-08-31 and was not in this file's original list.**
Clearing blockers 4-8 deploys four Next.js sites and a database; it does not
give the playground a worker to talk to. `NEXT_PUBLIC_WORKER_WS_URL` has no
legal value until ingress exists, because a page served over HTTPS cannot open
a `ws://` socket and the worker terminates no TLS of its own. Until then the
playground renders its honest `"not configured"` state and transcribes nothing.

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
`workerCores=8`, `workersPerVm=2`, `maxSpeakersPerSession=2` — six sessions per
VM. The first-run RBAC deadlock is fixed (`cff138f`) and was re-proved on
`sr-deploy-proof2`.

**These defaults have never been deployed.** The pair actually proven end to end
is `Standard_F4als_v6 x1` with `workerCores=4`.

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

Ingress is not deployed: `enableCloudflareTunnel` defaults to false. It has been
proven only in deploy-and-delete proofs, never in production; SR-040
(`sr-ingress-proof`, 2026-08-28) served one 30-second MT WebSocket transcript
through the private load balancer from a separate ingress tier, for one client
at `instanceCount=1`, and supports no capacity, RTF or accuracy claim.

**OWNER steps:**

1. ~~Copy the `~/sr073` benchmarking rig off `sr-mt-01`; where it is copied is an
   open owner question.~~ **DONE (2026-08-31)** — its home directory was copied
   to `/home3/adnan/sr-mt-01-archive` on the engineering host: 281 files,
   91,937,689 bytes, `rsync` exit 0. It excludes the reproducible bulk (model
   checkpoint, Python venv, LibriSpeech corpus, and caches) and everything
   credential-bearing. The archive contains the primary capacity evidence:
   `sr071/out/{2x8_n2,4x4_n4,8x2_n8}` and
   `sr073/out/sr090-2spk-amd/{2x8_n6,8x2_n8}`, each with `verdict.json`.
   `sr073/out/sr090-2spk-amd/2x8_n6/verdict.json` reproduces the section-23
   numbers exactly: 6 accepted sessions, lag p99 2.5828 s, drift 0.0618 s,
   verdict `flat`, host CPU 94.68%, and $0.104 per session-hour.
2. ~~Delete, do not deallocate, `sr-mt-01` to free its 16 vCPU before creating a
   VMSS.~~ **DONE (2026-08-31)** — `sr-mt-01` and its OS disk were deleted
   (`az vm delete` and `az disk delete`, both exit 0). One worker uses 16 and
   one ingress `Standard_B2ts_v2` uses 2, so the go-live shape is 16 + 2 =
   18/20 vCPU in `centralindia`; a deallocated VM still holds quota. `az vm
   list-usage` confirmed `centralindia` Total Regional vCPU usage went from
   16/20 to 0/20.
   Four harmless orphaned resources remain in `speechrelay-dev`:
   `sr-mt-01PublicIP`, `sr-mt-01NSG`, `sr-mt-01VNET`, and `sr-mt-01VMNic`.
   Key Vault `kv-speechrelay-dev` was deliberately kept.
3. On the owner's own machine, against the Cloudflare account holding the zone,
   run `cloudflared tunnel create <name>`. It prints a UUID and writes the
   credentials JSON to `~/.cloudflared/<UUID>.json`.
4. Put that JSON in Key Vault under the name `cloudflare-tunnel-credentials`:
   `az keyvault secret set --vault-name <vault> --name cloudflare-tunnel-credentials --file ~/.cloudflared/<UUID>.json`.
   The name must match the `tunnelSecretName` parameter.
5. Create the proxied `api` CNAME to `<UUID>.cfargotunnel.com` deliberately
   last. It is gated on #69 and is not created until the verification ladder
   passes on a disposable hostname.

Deploy the ingress tier; one ingress replica is the default:

```bash
az deployment group create \
  --resource-group <resource-group> \
  --template-file deploy/azure/main.bicep \
  --parameters enableCloudflareTunnel=true tunnelId=<UUID> tunnelHostname=<hostname>
```

The guard at `main.bicep:199` rejects an enabled tunnel with an empty ID or
hostname before anything is created; it does not prove the resulting fleet is
healthy.

Verification ladder:

1. ARM reports `Succeeded`. This proves the template was accepted. It does not
   prove instance health: `sr-deploy-proof2` returned `Succeeded` in 62 seconds
   on 2026-08-22 before instance health was waited on.
2. On an INGRESS instance, run `systemctl is-active cloudflared-tunnel` and
   `curl -sf http://<lb-private-ip>:8000/ready`. This proves the tunnel host
   reaches the worker through the internal load balancer. **Do not run this
   from a worker instance: an internal Standard LB does not hairpin.** It does
   not prove public TLS, routing or authentication.
3. From the public internet, `curl -sS https://<hostname>/ready` returns 200.
   This proves TLS terminates at Cloudflare and the tunnel routes. It does not
   prove the auth fence.
4. `curl -o /dev/null -w '%{http_code}' https://<hostname>/v1/metadata` returns
   **401**, and the same request with a valid `Authorization: Bearer` header
   returns 200. This proves the auth fence survives the tunnel. It does not
   make `/health` or `/ready` private; those staying open is by design.
5. Open a real `wss://` session to `wss://<hostname>/v1/stream` with subprotocols
   `["dicon.v1", "bearer.<playground token>"]`, send `session.create` with
   `mode: "mt_asr"` and `expected_num_speakers: 2`, and expect
   `session.accepted` followed by transcript events. **This is the only rung
   that proves the playground can transcribe, and nothing before it does.** It
   does not prove capacity, RTF or accuracy.
6. Only after that rung passes, set
   `NEXT_PUBLIC_WORKER_WS_URL=wss://api.speechrelay.online/v1/stream` in
   Vercel's `play` project and redeploy. This makes the production hostname
   available to the playground; it does not add a capacity or accuracy result.

What this ladder does not cover: one short session with one client at
`instanceCount=1` supports no capacity, RTF or accuracy claim. It does not
exercise metering, which is wired in `cloud-init.yaml` but has never run on a
production host.

---

## 3. Vercel side

Four projects, one per repo, each building the repo root. No hosting config
exists in any repo yet; this is greenfield.

| project | repo | hostname |
|---|---|---|
| `speechrelay-control` | `speechrelay-control` | `app.speechrelay.online` |
| `speechrelay-play` | `speechrelay-play` | `play.speechrelay.online` |
| `speechrelay-www` | `speechrelay-www` | apex + `www` |
| `speechrelay-docs` | `speechrelay-docs` | `docs.speechrelay.online` |

`speechrelay-status` is not part of day one.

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
were not removed. The migration has never run against a real PostgreSQL
instance — only replayed into PGlite by the test helper — and no real OAuth
flow has been exercised.

`WORKER_HEALTH_URL` unset is safe: the status route then answers `"unknown"` and
never probes, and the playground treats `unknown` exactly like `up`.

### 3.2 `play` — the playground

| variable | value |
|---|---|
| `NEXT_PUBLIC_APP_ORIGIN` | `https://app.speechrelay.online` |
| `NEXT_PUBLIC_WORKER_WS_URL` | the worker WebSocket URL — **no legal value exists until blocker 9 clears.** Once 2.5 passes, use `wss://api.speechrelay.online/v1/stream`. Leave it UNSET to get the honest "not configured" state; a `ws://` value is blocked by the browser as mixed content |
| `NEXT_PUBLIC_API_WAITLIST_URL` | the `www` waitlist page |

These are `NEXT_PUBLIC_`, so they are **compiled into the page and are public**.
Nothing secret may ever go here. The Auth.js session cookie stays **host-only**
on `app`: a `.speechrelay.online`-scoped cookie would be sent to every
subdomain, `docs` and `status` included, and is forbidden.

### 3.3 `www` and `docs`

No environment variables.

### 3.4 Migrations

`pnpm db:migrate` against the production `DATABASE_URL`, once, before the first
sign-in. Four migrations exist, the newest creating `playground_attempts`.

---

## 4. DNS

Cloudflare holds the zone with **6 records, all Email Routing**. MX, SPF and
DMARC all exist; SPF is `~all` and DMARC is `p=none`, which is the real gap —
not the "publishes none" claim in older notes, which is wrong.

**No A or CNAME record exists**, so nothing resolves today. Add only the
hostnames that are going live. **No wildcard, ever.** HSTS stays off until real
names resolve — `includeSubDomains` over a map of zero live names binds a
year-long policy to nothing (#69).

---

## 5. What is true, and what is not

* **Six concurrent 2-speaker sessions per VM** is measured (§23: 2.58 s lag p99,
  0.06 s drift, FLAT, 94.7% host CPU, $0.104/session-hour). The seventh gets a
  retryable `overload` 503 and running sessions are undisturbed — proved in §22.
  94.7% CPU is almost no headroom, and it is **one run**, 2-speaker traffic only.
* **A 4-speaker session costs about 3x a 2-speaker one.** The playground sends a
  literal `2`; `auto` means 4 everywhere.
* **Metering is wired in `cloud-init.yaml`** (`DICON_USAGE_JOURNAL`, plus a
  five-minute ship timer) but **has never run on a production host**. Bill on
  `cumulative_audio_seconds` — audio processed, never submitted — and remember
  usage records are cumulative, never deltas.
* **Accuracy on AMD is still ungated** (#59, P0). No MT or TS accuracy number
  from the deployment silicon exists.
* **The legal documents have had no review by a lawyer.**
* **We never train on customer data**, and no unmeasured number is published —
  every front-end repo enforces that with an executable test.
* **No public path to the worker exists today.** The worker terminates no TLS,
  its NSG admits only the ingress subnet, and its public IP is outbound-only.
  The Cloudflare tunnel is the sole design for ingress and defaults to off. It
  has been proven only in deploy-and-delete proofs (`tunnel-proof` 2026-08-24,
  `ingress-proof` 2026-08-28), never in production.
  Section 2.5 is the procedure that would change this.
* **The playground's free tier is one hour per account, once** (owner
  decision, 2026-08-31), gated by OAuth-only sign-in. The ledger is **built**
  and keys on the OAuth provider's stable account id, never the email
  address; it carries no foreign key to `users`, so deleting and recreating
  the user row does not reset the budget. **It has never run against a real
  PostgreSQL instance** — only replayed into PGlite by the test helper — and
  no real OAuth flow has been exercised.
