# Operating window and rollback runbook

How the owner (or a session acting under the standing fleet rule) opens and
closes a window in which the playground can transcribe, what to check, what it
costs, what to do when something known goes wrong, and how to roll each layer
back (#92, #93). Written 2026-09-24 from the commands used in that day's
passes; each step says whether it was exercised.
Overload, a worker crash-loop, an artifact hash mismatch and a region outage
have their own runbooks in `RUNBOOKS.md` (#45).

The fleet is **two VM scale sets in `speechrelay-dev`, `centralindia`**:
`dicon-workers` (one `Standard_F16als_v6` running two 8-core HEAT4 workers,
one session each, since #259; AZURE_VALIDATION §37) and `dicon-ingress` (one `Standard_B2ts_v2`
running `cloudflared` for `api.speechrelay.online`). Both sit at capacity 0
outside a window. Nothing starts them automatically: no scheduler, no
autoscaler, and no Azure credential in the control plane or on Vercel.
Raising the ingress tier is what makes the worker path public.
The subscription's regional quota in `centralindia` is 20 vCPUs (read
2026-09-27, #256), so a second 16-core worker does not fit beside the ingress
VM until that quota is raised.

## Cost

About **$0.68 per hour** with both tiers up ($0.626/h for the worker SKU plus
the ingress VM). Measured windows: 16 min 5 s, about $0.18 (2026-09-24,
§31 of `AZURE_VALIDATION.md`); 45 min 7 s, about $0.51 (§30). Always on, that
is about **$500 a month** (730 h), before storage and egress. The rule is the
owner's (DECISIONS "Azure: no per-session cap for development"): whoever
starts the fleet returns it to 0 and reports the hours.

## Open a window

1. **Baseline, fleet down.** `python scripts/readiness_probe.py --window closed`
   exits 0: four sites 200, control health `level`, control reports the fleet
   `down`, and `api` `/ready` answers 530 (the tunnel has no connector).
2. **Start both tiers.**

   ```bash
   az vmss scale -g speechrelay-dev -n dicon-workers --new-capacity 1 --no-wait
   az vmss scale -g speechrelay-dev -n dicon-ingress --new-capacity 1 --no-wait
   ```

   Start a safety timer that scales both back to 0 after the planned length,
   and stop it when you close the window yourself (every 2026-09 pass did).
3. **Wait for readiness.** Poll `https://api.speechrelay.online/ready` until
   200. Measured: 95 s (2026-09-05) and about 2 min 35 s (2026-09-24) after the
   scale request. The worker loads the model and runs warm-up forwards before
   it reports ready.
4. **Verify the public path and control's view.**
   `python scripts/readiness_probe.py --window open` exits 0 (control reports
   `up`, `/ready` 200). Passed live against an open window on 2026-09-24,
   17:24Z, and against the closed fleet before and after.
5. **Verify both workers**, not just the load balancer's one healthy backend.
   Read-only:

   ```bash
   ID=$(az vmss list-instances -g speechrelay-dev -n dicon-workers --query "[0].instanceId" -o tsv)
   az vmss run-command invoke -g speechrelay-dev -n dicon-workers --instance-id "$ID" \
     --command-id RunShellScript \
     --scripts "docker ps --format '{{.Names}} {{.Status}}'; docker inspect --format '{{.Name}} {{.Image}}' \$(docker ps -q)"
   ```

   Expect `dicon-serve-0` and `dicon-serve-1`, both up, both on the digest
   `deploy/azure/main.bicep` pins. Exercised 2026-09-24.
6. **Optional:** one playground session through `play.speechrelay.online`.
   It uses one of the account's daily sessions unless the account is exempt.

## During a window

Run the probe once a minute with a state file, and alert after three
consecutive failures (`--state`, exit 2). The interval and threshold are
policy, not a measured SLO. Delivery of that alert is not set up yet; see
"Alerts" below.

| what you see | what it means | what to do |
|---|---|---|
| `/ready` 530 during a window | the tunnel has no connector: the ingress instance is down or `cloudflared` failed | check `dicon-ingress` has one running instance; scale it 0 → 1 to replace it |
| `/ready` 503, or control says `down` while ingress is up | no worker is ready: starting, draining or crashed | wait out a start; otherwise read the logs (below) and replace the worker instance (0 → 1) |
| sessions refused `overload`, page says "All sessions are busy" | the host holds four sessions | expected; nothing to do. A fifth is refused before any audio and a slot frees within a second of a session ending (measured 0.7 s, 2026-09-24) |
| control health `behind` (HTTP 503) | production Neon is behind the deployed code's migrations (#198) | apply the pending migration, which needs the owner's authorization |
| a worker instance is lost mid-session | its sessions end; live state is never migrated | nothing to recover: the page says "Connection lost. Your session cannot be resumed; please start another." and a new session goes to a working host. A scale-in is not a loss: it drains first (see "Close a window") |

Worker automatic repairs are off (`enableWorkerAutomaticRepairs=false`), so a
dead worker VM is not replaced by itself.

**Logs.** Container logs live only on the instance and are destroyed at
scale-in. Save them first:
`scripts/capture_worker_logs.sh speechrelay-dev <out-dir> [since]`.

## Close a window

1. Save the worker logs (above).
2. Scale **ingress first** (it ends public access), then the workers:

   ```bash
   az vmss scale -g speechrelay-dev -n dicon-ingress --new-capacity 0
   az vmss scale -g speechrelay-dev -n dicon-workers --new-capacity 0
   ```

   Scale-in shuts the guest down, and the `drain-dicon` stop hook runs first
   (measured 2026-09-25, #92: worker tier scaled in with one session open and
   ingress still up). The client got `drain.notice` 13 s after the scale-in
   request, then, 45 s later (`DICON_DRAIN_TIMEOUT_SECONDS`),
   `session.completed` with reason `cancelled`, an `error` `not_ready`
   ("inference worker is stopping") and close 1013. The scale-in command
   returned 82 s after it was issued. So a running session is still ended,
   but it is told first and keeps what it transcribed. With ingress scaled
   first, as above, the public path may go before the drain reaches the
   client (not measured), so close when the logs show no session open, or
   scale the workers first when a session must end cleanly.

   **Recordings are shipped on the way down (#275, since image `cux`).**
   After both workers stop, `dicon-spool-flush.service` runs the content
   ship and then the usage ship once more, so a session that ended moments
   before the close, or was drained by it, still reaches history. A close
   need not wait for the 5-minute ship timer. Measured 2026-09-30
   (AZURE_VALIDATION §43): with worker 0 draining a live session, the
   shutdown began 5 s after the scale-in request, the drain ended 48 s later,
   and both sessions' blobs were in storage within about a second of it. The stop path
   is bounded by the units' own timeouts: the drain and `docker stop`
   (`TimeoutStopSec=100`) plus the flush (`TimeoutStopSec=120`), under four
   minutes; the VM kept running a deliberately stuck stop unit for 600 s
   before it went, so Azure's grace is at least ten minutes.
3. Confirm: both scale sets report 0 instances
   (`az vmss list-instances … --query "length(@)"`), `/ready` answers 530, and
   `readiness_probe.py --window closed` exits 0.
4. Stop the safety timer and report the hours.

**Scale to zero, not deallocation.** Scale-in deletes the instances; the next
window builds fresh ones from the scale-set model, so a window always runs the
image and cloud-init the last deployment pinned. Nothing is kept stopped, and
restarting a retained (deallocated) instance has never been tested, so do not
promise it. `az vm deallocate` in older notes refers to the retired single VM.

## Rollback, per layer

| layer | how | tested |
|---|---|---|
| the fleet | scale both tiers to 0 (above). This is also the immediate way to stop all transcription and recording. | every window |
| worker image | redeploy with the previous digest: take the last deployment's parameters (`az deployment group show … --query properties.parameters`, `sshPublicKey` from the scale-set model), change only `containerImage`, run `az deployment group what-if`, deploy at capacity 0, then open a window. Earlier digests are listed in `scripts/check_deploy_assets.py`; the one before the 2026-10-07 image (`6cf66b9c…`, N3 `6:2`, ASR `[70,6]`, #337) is `cuy` (`sha256:86aaf37c…`, N3 `8:2`, ASR `[70,9]`, words held a fixed 2 s); the one before `cuy` is `cux` (`sha256:f7cb9c40…`, where a word's piece arriving after HEAT4's idle close is published as a word of its own, about four an hour, #279); it has `ship --wait`, so it rolls back on this template, which keeps the ingress's 2 s connect timeout (#278). The one before `cux` is `cuv` (`sha256:5eab01cd…`, where a speaker's last word waits for their next word, #274). **`cuv` and older images have no `ship --wait`, so under this template their shutdown flush fails and a scale-in again loses unshipped recordings (#275): roll back with the template as last deployed for that image (core `1788a25` for `cuv`), or wait for sessions to reach history before closing.** The one before `cuv` is `cus` (`sha256:33d1eb60…`, whose stored turns have no spoken span, so the session page seeks to the published position, #271), the one before `cus` is `cur` (`sha256:66c0212e…`, which stores finals only, so a saved session shows one block per speaker, #268), the one before `cur` is `cuq` (`sha256:a9d231dd…`, whose ship units import the model stack and slow worker 0 every 5 minutes, #265), the one before `cuq` is `cup` (`sha256:b9c9c9b6…`, without #82's upgrade refusal; the ingress's retry then never fires, which is harmless), the one before `cup` is `cun` (`sha256:25cec937…`, which HEAT4 serves only as one 16-core worker: redeploy it with `workersPerVm=1`, `workerCores=16`), the one before `cun` is `cum` (`sha256:bf54b3ee…`, without #259's decoder exit and early collection), the one before `cum` is `cuk` (`sha256:1f9987f8…`, HEAT4 without the #258 CPU optimisations, N3 FIFO 264), and the one before `cuk` is `cuj` (`sha256:3cb29e55…`). Rolling back from HEAT4 to `cuj` also needs `asrEngine=dicon`, `workersPerVm=2`, `workerCores=8`, `maxSpeakersPerSession=2`, and control and play set to two speakers first. | the same procedure rolled forward on 2026-09-24 (`sr239-image-cuh`), 2026-09-25 (`sr246-image-3cb`), 2026-09-27 (`sr251-heat4-cuk`) and 2026-09-28 (`sr258-stack-cum`, `sr259-cun`, `sr259-2x8-cup` with `workersPerVm=2`, `workerCores=8`, `sr82-cuq`, and `sr265-cur`) and 2026-09-29 (`sr268-cus`) and 2026-09-30 (`sr271-cut`, `sr271-cuu`, `sr271-cuv`, `sr275-cux`, `sr278-cuy`) and 2026-10-07 (`sr337-hold`; `sr337-lowlat` was rolled back by `sr337-rollback-cuy`) |
| a site (`www`, `docs`, `play`, `app`) | preferred: `git revert` the bad commit and push, which runs CI and redeploys. Immediate: `vercel rollback <previous production deployment URL>` in that project; Vercel then stops moving production on new pushes until `vercel promote <good deployment>`. | `vercel promote` of docs' current deployment reached the project and was refused with 409 "already the current production deployment" (2026-09-24); an actual rollback was not run, because it changes production |
| control's database | migrations only go forward. Roll control's code back only to a build whose migrations are all applied; a rollback that needs an older schema needs its own plan and the owner's authorization. | not tested |
| recording | no single switch. Closing the window stops new recordings at once. `CONTENT_STORAGE_LIVE` changes only what the dashboard claims, not what is recorded. | — |

## Alerts

Designed, not delivered, and nothing here spends money. The probe gives the
signal (exit 2 after three failed minutes). A delivery channel is the owner's
choice; until one is chosen, the person running a window watches the probe
output. Candidate channels, cheapest first: a cron entry on the owner's own
machine that sends mail on exit 2; a free external uptime monitor pointed at
`/api/health` and, during windows, `api` `/ready`. A paid channel needs the
owner's approval.
