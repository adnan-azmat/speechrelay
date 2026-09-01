# SpeechRelay — current-state handoff

Current state for a session starting with no prior context. **Not a diary** — chronology is in [`JOURNAL.md`](JOURNAL.md), settled reasoning in [`DECISIONS.md`](DECISIONS.md). The ticket queue is **GitHub Issues** (<https://github.com/adnan-azmat/speechrelay/issues>).

## Verified baseline

The orchestrator measured the merged tree: fast tier **620 passed, 13 skipped** with `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q`; `scripts/check_deploy_assets.py` has **58 checks, exit 0**; `speechrelay-control` has **107 passed** and `speechrelay-www` **34 passed**. Both external suites skip nothing: the earlier `99/14` and `30/5` notation used the second number for **test files**, not skipped tests.

Both scale sets — `dicon-workers` and `dicon-ingress` — are scaled to **0**. This stops the approximately **$0.65/hr** burn. Consequently, `api.speechrelay.online/ready` returns **530** because the Cloudflare origin is unreachable; that is expected, not a fault. The four Vercel sites return 200.

## Health probes and repairs (#12)

Azure `ApplicationHealthLinux` v2 with HTTP probes reads the response body key `ApplicationHealthState`, not the status code. The former worker `{"ready":true}` and cloudflared `{"status":200}` responses lacked it, causing automatic repairs to delete and recreate instances about every 15 minutes; the ingress set churned from 1 to 6 instances before repairs were disabled.

`/ready` now has a pydantic computed `ApplicationHealthState`: `Healthy` in its 200 response and `Unhealthy` in its 503 response, derived from `ready` so they cannot disagree. `/health` is unchanged and `protocol_version` remains `1.0`. Ingress now probes TCP port 2000, cloudflared's metrics listener. That proves the daemon is listening; it deliberately does **not** prove the tunnel is connected to Cloudflare's edge.

`enableWorkerAutomaticRepairs` defaults **FALSE** and `enableIngressAutomaticRepairs` defaults **TRUE**. Worker repairs stay off until an image whose `/ready` returns `ApplicationHealthState` is published and verified on a booted instance. **No such image has been built or deployed.**

## Ingress and throttle limits

With `workersPerVm=2`, workers listen on 8000 and 8001, but the old tunnel targeted only port 8000, so `dicon-serve-1` served zero sessions. nginx now sits on the ingress VM at `127.0.0.1:8080`; cloudflared targets it; and its generated `least_conn` upstream uses `__WORKERS_PER_VM__`. `Cf-Connecting-IP` is explicitly forwarded; no `X-Forwarded-*` and no `X-Real-IP` is set. `proxy_read_timeout` is 3600s. nginx is the ingress tier's sole unpinned binary (a deliberate distro-archive exception to hash-pinning). **Nothing has run on a host and this nginx path has never carried real traffic.**

Issue #75 remains open, corrected: `DICON_THROTTLE_TRUSTED_PEERS` and `DICON_THROTTLE_CLIENT_HEADER` are wired in `cloud-init.yaml`, substituted by `main.bicep`, and gated. The deployed VMSS model remains unverifiable because `az vmss show` returns `customData` as `null`; a rolling upgrade does not rerun cloud-init. Confirmation requires `az vmss run-command invoke` on a live instance.

Issue #77 is closed: azcopy zero-transfer success no longer ends the RBAC retry early; all three artifacts are asserted and the three causes log distinct lines.

## Accuracy (#59)

The TS harness (`scripts/evaluate_ts_accuracy.py` and `slurm/ts_accuracy.sbatch`) emits the report consumed unchanged by `scripts/pair_accuracy_runs.py`. It initially failed despite four passing tests: job **6175** required nonexistent `manifest["files"]`. It now records the real state-file SHA-256 and bytes, `torch_version`, `quantized_engine`, and `precision` before `Pipeline()`.

Job **6176** completed three cuts with `status: passed` and `gate_eligible: false`; it is plumbing only and supplies **no accuracy number**. Job **6177**, the full 3000-cut Intel baseline, **FAILED** after 3 minutes and 37 trials: `choose_enrollment()` returns a single LibriSpeech utterance, routinely shorter than the required 12 s, so the harness raised and aborted the run. The 12 s assertion is correct and stays — a shorter enrollment silently misses the 192-frame Sortformer prefill gate. A fix that concatenates further independent utterances from the same speaker, never padding with silence, is in flight and has not been run. There is no TS Intel result and no TS AMD arm. The owner approved an approximately **$10** ceiling for the AMD arm; do not provision it before a baseline exists.

MT on AMD is measured and **FAILED** non-inferiority: Δ **+0.173 pp** cpWER, 95% CI **[-0.019, +0.378]** against **+0.10 pp**, in `ACCURACY.md` §9b. #59 is TS-only in scope.

## Control plane and public wording

`PLAYGROUND_UNLIMITED_ACCOUNTS` is a comma-separated `provider:providerAccountId` allowlist; unset means nobody is exempt. It bypasses the lifetime gate and per-day grant limit, issuing `quota_audio_seconds = null` (UNLIMITED), keyed on OAuth provider account id — never email. Grants remain recorded and the ledger reconciles: this removes the limit, not bookkeeping.

`playground_grants.quota_audio_seconds` is nullable under migration `0006_absurd_whizzer.sql`; it was applied to live Neon on 2026-09-01, changing `is_nullable` from NO to YES while preserving all 11 existing rows. In Vercel's `speechrelay-app`, the unlimited allowlist is configured and `PLAYGROUND_GRANTS_PER_DAY` is **5**; the app was redeployed. Do not document the account id.

Issue #73 remains open: both in-memory rate limiters are explicitly documented as best-effort and per-instance on Vercel. This was comments only; the needed Postgres-backed counter was not implemented.

The published privacy policy, ToS, and DPA now qualify unavailable storage with `STORAGE_NOT_YET_AVAILABLE` and describe it in the future tense. The published durations remain **24 h** playground and **7 d** API; effective date is 2026-09-01. No lawyer has reviewed these documents.
