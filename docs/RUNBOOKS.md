# Incident runbooks

What to do when the worker fleet is overloaded, a worker crash-loops, a model
artifact fails its hash check, or the Azure region is out (#45). Written
2026-09-30 from what the code, `deploy/azure/cloud-init.yaml` and
`docs/OPERATING_WINDOW.md` actually do. Each step says whether it was
**exercised** (with the date and evidence) or is **read from the code** and has
never been run. Opening and closing a window, logs and rolling back each layer
are in `OPERATING_WINDOW.md`; restoring the database, the key store and the
usage journals is `RESTORE.md`.

Every step below keeps the standing rules: capacity back to 0 with hours
reported, `ingressInstanceCount` stays 0 in any deployment, no new cloud
resource, region or spending without an owner decision in `DECISIONS.md`, and
no command output that prints subscription, tenant or client IDs into a log.

## Where to look first

| signal | where |
| --- | --- |
| `api` down or recovered | the #41 monitor's mail (checks `/ready` and control's `/api/health` every 5 minutes) |
| is the path up | `python scripts/readiness_probe.py --window open` (or `--window closed`) |
| which workers run, on which image | `fleet.sh images` in the workspace `live-checks` skill, or step 5 of "Open a window" |
| a worker's own output | `journalctl -u dicon-serve@<n>` on the VM (run-command). The container runs in the unit's foreground with `--rm`, so after a crash `docker logs` has nothing; the journal keeps every attempt until the VM is deleted |
| session outcomes | `scripts/capture_worker_logs.sh` (`session.completed` carries `reason`, `slow_consumer`, `partials_coalesced`) |
| control's view | `/api/health` (database level) and the playground's fleet state, which is `down` when the worker health URL gives no 2xx within 2 s (`speechrelay-control/src/lib/fleet/status.ts`; a network fault looks the same) |

## Overload

**What it is.** Every admission limit refuses with the retryable `overload`
error before any audio, and the WebSocket closes 1013 (read from the code:
`service/errors.py`, `service/scheduler.py`). A HEAT4 worker admits one session
(`server.py` refuses any other layout), a VM runs two, and a quota-bearing key
holds one live session per host (#246). The ingress's marked upgrade lets a full
worker answer 503 so nginx tries the other worker; only the last, unmarked try
gives the client `overload` (#82, exercised 2026-09-28, AZURE_VALIDATION §38).
The `centralindia` quota of 20 vCPUs fits one 16-core worker VM beside ingress,
so the fleet holds **two sessions** at most.

**What users see.** The playground says the session was not started and
capacity is limited, promises no wait, and stops offering "Try again" after
three refused presses; a refused attempt does not use up a free session
(#154, verified live 2026-09-25, including a grant refused at capacity).

**Steps.**

1. Confirm it is capacity, not a fault: `/ready` is 200 and both workers are up
   (`fleet.sh images`). If a worker is missing, follow "Worker crash-loop"
   instead: one dead worker halves capacity and looks like overload.
2. Nothing to repair. A slot frees within about a second of a session ending
   (0.7 s measured 2026-09-24).
3. More capacity is a second worker VM, which the regional quota does not
   allow. Raising the quota or adding a region is spending and needs the
   owner. **Publish no capacity figure** (DECISIONS 2026-09-25).
4. If sessions are admitted but fall behind (words arrive later and later),
   that is not overload but a slow worker: read `slow_consumer` and
   `session.completed` in the captured logs and check the image is the
   template default. Two sessions on one 16-core worker fell behind (#259),
   which is why the worker refuses that layout.

## Worker crash-loop

**What it is.** `dicon-serve@<n>.service` has `Restart=always` and
`RestartSec=5`, so a worker that exits is started again forever. Each start
re-runs `start-dicon`: credential fetch, registry login and the full model
copy (60 attempts, 10 s apart), `sha256sum -c SHA256SUMS`, then the
container, which loads the models and warms up before `/ready` turns 200
(95 s to about 3 min on a fresh VM, which also pulls the image).
**Exercised 2026-09-30 (#277)**, three times on `cux` with `docker kill
dicon-serve-1` and no session open (workspace
`docs/planning/2026-09-30/drill-277/`): systemd restarted the unit 5 s after
the kill, `azcopy` re-copied all 14 files (2.2 GB) in about 2 s, the hash
check and image check were done 14 s after the kill, and worker 1's `/ready`
was 200 again after 39.6, 44.8 and 39.6 s. Worker 0's own `/ready` stayed 200
throughout, although the copy rewrote the model files under its read-only
mount (it holds them in memory), and two concurrent sessions afterwards, one
per worker, completed normally with identical output. Worker automatic repairs are off
(`enableWorkerAutomaticRepairs=false`), so nothing replaces a looping VM.

**What users see.** While one worker loops, the other still serves: half the
capacity, and new sessions may be refused `overload`. Once the private load
balancer's probe marks the dead worker's port down (about 15 s after it
dies), its connections go unanswered; the ingress gives up on one after its
2 s `proxy_connect_timeout` and tries the other worker (#278). Exercised
2026-09-30 on `cuy` (AZURE_VALIDATION §45): during a restart every public
`/ready` answered 200 within 2.49 s and every `/v1/stream` session start was
accepted within 3.57 s, the slow ones being the 2 s timeout plus a normal
answer, from about 12 s after the kill until about 16 s after the worker
was ready again. Before the timeout (#277, `cux`) one request waited 36.25 s.
With both looping,
`/ready` answers 503 (ingress up, no worker ready), control reports the fleet
`down`, and the #41 monitor mails "api down".

**Steps.**

1. Save the evidence before touching anything: run-command
   `journalctl -u dicon-serve@0 -u dicon-serve@1 -u dicon-provision --since -30min --no-pager | tail -c 3000`
   (run-command returns only about the last 4 KB; fetch in pieces as
   `capture_worker_logs.sh` does for longer output).
2. Classify by the last lines of one attempt:
   - `dicon.provisioning_failed` or `credential not ready` / `registry login`
     / `model artifact copy failed`: the managed identity, Key Vault, ACR or
     model storage is unreachable or unauthorised. Check whether the region is
     healthy ("Region outage") and whether a recent change touched roles.
   - `sha256sum: WARNING` or `artifact SHA-256 mismatch` or `HEAT4 checkpoint
     SHA256 mismatch`: "Artifact hash mismatch" below.
   - A Python traceback from the container, or a refusal of the layout
     (`HEAT4 serves one session per worker…`): the image or its parameters are
     wrong. Roll the worker image back (`OPERATING_WINDOW.md`, "Rollback, per
     layer"), since every deployment redeploys the whole template.
   - Nothing obvious: replace the instance (scale workers 0, then 1), which
     rebuilds it from the scale-set model. One retry, not a loop.
3. If the cause is not fixed within the window, close the window
   (`OPERATING_WINDOW.md`), ingress first. A looping worker costs the same as
   a working one.

Exercised 2026-09-30 as a single crash, not a loop: the restart path above
ran three times; a start that keeps failing (the classification in step 2)
has not been induced.

## Artifact hash mismatch

**What it is.** Two checks, both fail closed (read from the code):

- On the host, every worker start runs `sha256sum -c SHA256SUMS` over
  `/srv/dicon/models` after the copy; under `set -euo pipefail` a mismatch
  exits `start-dicon`, and systemd restarts it (a crash-loop whose journal
  shows `FAILED` against a file name). **Exercised 2026-09-30 (#277):** one
  byte of `se_dicon_int8/manifest.json` flipped on the VM made the check print
  `se_dicon_int8/manifest.json: FAILED` and `WARNING: 1 computed checksum did
  NOT match` and exit 1. Restarting the worker did **not** hit it: the
  restart's copy overwrote the file first (hash restored, new mtime), the
  check passed and the worker was ready 44.8 s after the kill. So a copy
  damaged on the VM heals on the next worker start without a trace in the
  journal, and a mismatch the host check does report means the copy itself
  delivered wrong bytes: the source, or storage in transit.
- In the container, the server loads artifacts with
  `require_artifact_hashes=True`: `prequant.py` refuses a manifest without
  hashes and raises `artifact size mismatch` or `artifact SHA-256 mismatch:
  <file>`; `heat_artifact.py` raises `HEAT4 checkpoint SHA256 mismatch`.

The model bundle comes from `speechrelayartifacts/models/<modelVersion>`
(`modelVersion` parameter); bundles are write-once by convention, a new
version prefix for every change (STANDING).

**Steps.**

1. Read which file failed (crash-loop step 1). Never edit `SHA256SUMS` or a
   manifest to make it pass, and never turn `require_artifact_hashes` off:
   the hashes are what makes the served model the approved one (#251).
2. Decide whether the VM's copy or the source is bad. Each restart copies the
   bundle again before checking it (exercised 2026-09-30), so a mismatch the
   host check reports at all points at the source. List the blob in the bundle (`az storage blob show … --auth-mode
   key --query properties.{size:contentLength,modified:lastModified}`; the
   session's identity has no data role on these containers, and the CLI fetches
   the key through the Owner role without printing it)
   and compare its size and date with the manifest and with the last
   deployment's `modelVersion`.
3. Source bad or changed: the fix is the bundle, not the VM. Redeploy with the
   last good `modelVersion` (same procedure as an image rollback: last
   deployment's parameters, change only that one, `what-if`, deploy at
   capacity 0). A corrected bundle is published under a **new** version
   prefix; that upload is a change to shared storage and follows the
   bundle-publishing note in STANDING.
4. The VM's copy bad (the source matches): restart the worker
   (`systemctl restart dicon-serve@<n>`); its copy overwrites the file.
   Replace the instance only if that fails.
5. A mismatch reported by `check_deploy_assets.py` or the image build is a
   different thing (a digest the template pins that is not in the approved
   list): fix the pin in code, never on a host.

The host check and the healing copy were exercised on the fleet on
2026-09-30 (#277); a bad source was not. The in-process refusal is covered by the fast
tier (`tests/test_heat_integration.py`:
`test_manifest_hash_and_policy_are_required`,
`test_prequantized_artifact_must_carry_the_heat4_policy`).

## Region outage

**What depends on `centralindia`.** Everything Azure: both scale sets, the
private load balancer and NAT gateway, Key Vault `kv-speechrelay-dev`, the
registry `speechrelayacr`, and the storage account `speechrelayartifacts`,
which holds the model bundles, stored sessions (`content`), usage journals and
the key-store table. The storage account is **Standard_LRS**: locally
redundant, no copy in another region (read 2026-09-30 with `az storage account
list`). Outside Azure: the sites and control run on Vercel (functions in
`sin1`), the database is Neon in `aws-ap-southeast-1`, the tunnel and the #41
monitor are on Cloudflare.

**What users see (read from the code, not exercised).** The sites stay up. The
playground cannot start a session: the fleet is unreachable, and issuing a
playground key writes the Azure key-store table, so issuance fails too.
History still lists what the database already holds, with its sync reported
`failed` ("could not be checked"; `speechrelay-control/src/lib/session-sync.ts`
catches the Blob error), while opening a stored transcript and playing its
audio read Blob and fail. Nothing recorded before the outage is lost unless the
region's storage is lost, and LRS gives no second copy.

**Steps.**

1. Confirm it is the region: Azure status for Central India, and `az vmss
   list -g speechrelay-dev` failing or the resources reporting a regional
   error. A single failed VM is "Worker crash-loop", not this.
2. Close the window if one is open (`OPERATING_WINDOW.md`), so nothing starts
   when the region returns mid-session; if the scale call itself fails, retry
   once the region answers and report the hours from the portal's activity
   log.
3. Tell users nothing new: the playground already says capacity is limited
   and may refuse a session, and the status site is a labelled placeholder.
   Any wording change is a site push and follows the usual review.
4. Wait for the region. **There is no failover**: no second region, no
   geo-redundant storage, no replica of the registry or vault. Standing one
   up is new cloud resources and spending, the owner's decision (and the
   hosting plan, `docs/planning/2026-09-27/n3-249/HOSTING_OPTIONS.md` in the
   workspace, is planning only).
5. When the region is back: open a window, run the probe, one playground
   session through history (`live-checks` skill), then close.

**Known gap for launch (#93):** stored sessions and the key store have no
second copy. Geo-redundant storage (GRS) or a second region is a cost
decision for the owner at launch, like the 6-hour database history
(DECISIONS 2026-09-30).
