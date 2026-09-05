# SpeechRelay — current-state handoff

Current state for a session starting with no prior context. **Not a diary** — chronology is in [`JOURNAL.md`](JOURNAL.md), settled reasoning in [`DECISIONS.md`](DECISIONS.md), and full accuracy accounts are in [`ACCURACY.md`](ACCURACY.md). The ticket queue is **GitHub Issues** (<https://github.com/adnan-azmat/speechrelay/issues>).

## Verified baseline

Branch `perf/engine-efficiency`, HEAD `75b569a`, is pushed. Fast tier: **639 passed, 13 skipped** with `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q`; `scripts/check_deploy_assets.py` has **58 checks, exit 0**. In-image fast tier: **621 passed, 24 skipped** (13 baseline skips, 2 CI, and 9 repo-file-dependent), reconciling to the 632-test tree and stale by the seven tests added since. No git worktrees remain.

Both scale sets — `dicon-workers` and `dicon-ingress` — were confirmed at capacity **0** on 2026-09-05 at 04:33:34Z. Consequently, `api.speechrelay.online/ready` returns **530**; that is expected while down, not a fault. The four Vercel sites return 200. No throwaway resource groups remain; `centralindia` is **0/20** Total Regional vCPUs and **0/20** Standard Falsv6 Family vCPUs.

## Capacity limit (#58)

The concurrent-session ceiling through the production path is **FOUR**, measured 2026-09-05: four sessions were FLAT at 300 s (slope **−2.598e-04**; per-session p50 **1.908/1.939/1.924/1.912 s**) and confirmed FLAT at 600 s (slope **−2.084e-04**); five were marginal (slope **+1.401e-03**) with the `least_conn` **3+2** split visible and the 3-session worker about 38% slower; six were below realtime (slope **+1.103e-02**), bucket p50 rose **1.87 s → ~4.6 s**, and p90 was still rising at **7.22 s** when audio ended. The repeat also showed six **refuses users**: 2 of 6 were refused on a `least_conn` 5+1 split while a worker had free slots (**#82**). `GO_LIVE.md` §0 now says four, not its previously published six; numbers and full scope limits are in `AZURE_VALIDATION.md` §§24-25.

The harness lies by default: `scripts/soak_concurrent.py` printed `PASS`/`FLAT` for all three arms, including six, because its heuristic `--max-slope` default is 0.02; read the bucket series, not the PASS line. On the repeat it said `FAIL` for the right reason — two sessions were refused, not because of the latency curve. The per-worker cap is moving 3 → 2, so enforced capacity becomes four on the next scale-up; it remains a proxy for the missing host-level budget across co-tenant workers — #58's defect.

## Health probes and repairs (#12 closed)

Azure `ApplicationHealthLinux` v2 reads the response-body key `ApplicationHealthState`, not the status code. `/ready` supplies it: `Healthy` in its 200 response and `Unhealthy` in its 503 response, derived from `ready` so they cannot disagree. `/health` is unchanged and `protocol_version` remains `1.0`. Ingress probes TCP port 2000, cloudflared's metrics listener; that proves the daemon is listening, not that the tunnel is connected to Cloudflare's edge.

An image whose `/ready` carries `ApplicationHealthState` was built, deployed, and verified on 2026-09-04. Worker automatic repairs are now on and were observed through a full 15-minute grace period without an instance replacement. Ingress automatic repairs remain on.

## Ingress, session closure, and throttle limits

With `workersPerVm=2`, workers listen on 8000 and 8001. nginx on the ingress VM at `127.0.0.1:8080` fan-outs cloudflared traffic through a generated `least_conn` upstream using `__WORKERS_PER_VM__`; `Cf-Connecting-IP` is forwarded, no `X-Forwarded-*` or `X-Real-IP` is set, and `proxy_read_timeout` is 3600s. nginx carried real traffic on 2026-09-04: both workers concurrently had `dicon_active_sessions=1` at all three samples. It remains the ingress tier's sole unpinned binary, a deliberate distro-archive exception to hash-pinning.

#79 is **CLOSED**. Deployment `sr-79-75-verify` (2026-09-05) confirmed with `docker inspect` that both worker containers ran `speechrelayacr.azurecr.io/dicon-serve@sha256:991d18ccad881a39b68e28109c2d0c0b4f4ff72e29df4afdebff88211a932079` (ACR Tasks `cu8`); `/ready` was healthy and unauthenticated `/v1/metadata` returned 401. Through Cloudflare edge → cloudflared → nginx → worker, `scripts/soak_concurrent.py` completed one 90 s session with `close=1000 samples=110 p50=1.651 p90=2.057 gaps={} errors=0 completed=True`, `sender_drift_s=0.00140`, flatness FLAT, slope −0.00077, exit 0. This is the first observed 1000, but only a one-client-host, one-edge, `instanceCount=1` close-code proof — no capacity, RTF, or accuracy claim. SIGKILL, host loss, and network partition still end at 1006.

#75 is **CLOSED**. Two deliberately wrong credentials from distinct public sources were charged their own real addresses in worker logs read with `az vmss run-command invoke`: `155.69.170.60` and `20.192.10.200`, rather than the `10.42.2.0/24` ingress peer; a no-credential request was also bucketed. Live exhaustion remains unmeasured: the 120-token burst and 1/s refill are unit-tested only. #80 is newly open (P2): nginx `least_conn` sent those requests to different processes, and `_FailedAuthThrottle` is per-process in-memory, so `workersPerVm=2` splits one client across two independent 120-token buckets; the 2x figure is arithmetic, not observed exhaustion.

Issue #77 is closed: azcopy zero-transfer success no longer ends the RBAC retry early; all three artifacts are asserted and the three causes log distinct lines.

#66 is **CLOSED** (2026-09-05, owner decision) as a documented limit: intentional paths close 1000 on completion and 1001 on drain; abrupt loss cannot deliver a close frame from a process that no longer exists. Cross-instance resume is out of scope; same-instance resume ships behind `DICON_SESSION_RESUME`, default OFF. The residual engineering question is #81 (P3), and `GO_LIVE.md`'s blocker list has no open item.

## Accuracy (#59)

The TS harness (`scripts/evaluate_ts_accuracy.py` and `slurm/ts_accuracy.sbatch`) emits the report consumed unchanged by `scripts/pair_accuracy_runs.py`; full history is in `ACCURACY.md` §9c. The Intel full-corpus baseline's **9.875% wrong-speaker lock rate** on 2400 target-present sessions is tracked as #78. Failures concentrate by relative talk time: conditional wrong-lock rates by target activity-share quartile are **3.11% / 18.42% / 18.48% / 4.58%**, about 6x when speakers hold similar conversation shares; gender pairing is null (two-sided Fisher **p = 0.339**). This is descriptive only — no cause — from `scripts/analyze_ts_lock_failures.py` and `ACCURACY.md` §9e, and was not recomputed on AMD.

The AMD TS arm ran on `sr-ts-amd-01` (`Standard_F16als_v6`, AMD EPYC 9V74, `centralindia`) and was deleted the same day. Verdict: **`failed_noninferiority`**, Δ **+0.274 pp**, 95% CI **[−0.080, +0.637] pp** against the **+0.10 pp** margin. Every locking metric was bit-identical across silicons: 1902 correct locks, 261 false rejections, 237 wrong-speaker locks, and 2 absent false accepts. Only int8 ASR moves, as §9b found for DER; #78 is therefore a model property, not a host property.

No MT or TS accuracy claim may be published for AMD hosts; every target host is AMD. See `ACCURACY.md` §9b and §9d.

## Published worker image

ACR Tasks run **`cu8`** (2026-09-05; 4 m 51 s) passed all gates: amd64, **196/196** constraint pins matched, and the in-image fast tier green. Published digest: `speechrelayacr.azurecr.io/dicon-serve@sha256:991d18ccad881a39b68e28109c2d0c0b4f4ff72e29df4afdebff88211a932079`; it supersedes `sha256:978e3eb4cf66…` from `cu7`, which the fleet last ran.

**`cu8` was deployed and verified** by `sr-79-75-verify` on 2026-09-05: both
worker containers were confirmed by `docker inspect` to run the published digest.
The fleet scaled back to 0 at 03:38:28Z after ~10 minutes, about **$0.11**.

## Control plane and public wording

`PLAYGROUND_UNLIMITED_ACCOUNTS` is a comma-separated `provider:providerAccountId` allowlist; unset means nobody is exempt. It bypasses the lifetime gate and per-day grant limit, issuing `quota_audio_seconds = null` (UNLIMITED), keyed on OAuth provider account id — never email. Grants remain recorded and the ledger reconciles: this removes the limit, not bookkeeping.

`playground_grants.quota_audio_seconds` is nullable under migration `0006_absurd_whizzer.sql`; it was applied to live Neon on 2026-09-01, changing `is_nullable` from NO to YES while preserving all 11 existing rows. In Vercel's `speechrelay-app`, the unlimited allowlist is configured and `PLAYGROUND_GRANTS_PER_DAY` is **5**; the app was redeployed. Do not document the account id.

Issue #73 remains open: both in-memory rate limiters are explicitly documented as best-effort and per-instance on Vercel. This was comments only; the needed Postgres-backed counter was not implemented.

The published privacy policy, ToS, and DPA qualify unavailable storage with `STORAGE_NOT_YET_AVAILABLE` and describe it in the future tense. The published durations remain **24 h** playground and **7 d** API; effective date is 2026-09-01. No lawyer has reviewed these documents.
