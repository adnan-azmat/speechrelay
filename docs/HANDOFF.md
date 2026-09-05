# SpeechRelay — current-state handoff

Current state for a session starting with no prior context. **Not a diary** — chronology is in [`JOURNAL.md`](JOURNAL.md), settled reasoning in [`DECISIONS.md`](DECISIONS.md), full validation is in [`AZURE_VALIDATION.md`](AZURE_VALIDATION.md), and accuracy accounts are in [`ACCURACY.md`](ACCURACY.md). The ticket queue is [GitHub Issues](https://github.com/adnan-azmat/speechrelay/issues).

## Verified baseline

Target branch `perf/engine-efficiency`, HEAD `0a0b2cb`; it is **unpushed unless the orchestrator has since pushed it**. Fast tier: **651 passed, 13 skipped** with `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q`; `scripts/check_deploy_assets.py` has **59 checks, exit 0**. No git worktrees remain.

This session landed `de59bd2` (#58 host budget), `96832c8` (`MEASURED_MAX_SESSIONS[(8, 2)]` 2 -> 3), `50245ec` (staggered-admission soak harness), and `0a0b2cb` (the related operational docs); this handoff is the fifth commit for the orchestrator to make.

Image `speechrelayacr.azurecr.io/dicon-serve@sha256:9a7467745f5b55a1865fa8709ca91a48b9eda70126f8a140f57196836c1961b9` is published (ACR Task `cu9`, built from `50245ec`; amd64, constraint pins 196/196, in-image fast tier **640 passed, 24 skipped**). The VMSS model points at it through deployment `sr-58-hostbudget`.

Both scale sets, `dicon-workers` and `dicon-ingress`, are at capacity **0**. `centralindia` reads **0/20 vCPU** and `api.speechrelay.online/ready` returns **530**; that is correct while the fleet is down. The four Vercel sites return 200. No throwaway resource groups remain.

## Capacity limit (#58)

#58 is **CLOSED**: one shared flock-backed slot budget per host now enforces the measured production ceiling of **four** across the two co-tenant worker processes. `MEASURED_MAX_SESSIONS[(8, 2)] = 3` is a **per-worker** measured value, not a host-ceiling proxy. The actual host budget is derived from `DICON_WORKERS_PER_VM=2`, `DICON_THREADS=8`, and `DICON_MAX_SPEAKERS_PER_SESSION=2` against `MEASURED_HOST_MAX_SESSIONS[(2, 8, 2)] = 4`; cloud-init sets no literal budget.

The 2026-09-05 arm (§26 of [`AZURE_VALIDATION.md`](AZURE_VALIDATION.md)) deployed one `Standard_F16als_v6` in `centralindia`, two 8-thread workers, and one `Standard_B2ts_v2` ingress through Cloudflare edge -> cloudflared -> nginx `least_conn` -> workers. Six staggered requests produced a **2+2** served split: four completed with close 1000; two closed **1013** (`code: overload`, `retryable: true`). The served four were FLAT: combined slope **-6.0526e-04 s per audio second**, aggregate 1158 samples p50 **1.9220 s**, p90 **2.3238 s**, p99 **2.5457 s**, max **4.0290 s**.

This was specifically the shared-host limit: each worker had `max_sessions=3`, two active/held slots, and one `host_slot_rejections_total`; both refused connections were therefore host-budget refusals. `/run/dicon/slots` held four files and reconciliation returned both workers to `host_slots_held 0.0`. The detailed arm, input, counters, and limits are in §26; do not restate it as an accuracy, RTF, cost, repeatability, or nginx-split-distribution claim. The harness printed **FAIL** because any non-1000 close is a failure; that verdict is expected here. Clients receive only the generic admission refusal — worker counters identify the limit.

Offline confirmation: the shared loopback rig admitted 3+1 and refused two by host budget; after SIGKILL of a worker holding three slots, the other could claim again **0.31 s** later because kernel flocks released. The admission simulation admits four for 3+3, 4+2, and 2+2; only **6+0** admits three by per-worker cap. Thus #82 is re-scoped to that residual, never-observed-live 6+0 nginx split; the orchestrator recommended P3, with label left to the owner. §24/§25 are prior arms, not new evidence.

The §26 fleet interval was **08:40:36Z–09:00:51Z** (20 min 15 s, about **$0.23**); it ended with both scale sets at zero and the endpoint back to 530. #52 still stands: this is one run, one client host, one Cloudflare edge, `instanceCount=1`, with no repeat.

## Health probes and repairs (#12 closed)

Azure `ApplicationHealthLinux` v2 reads response-body `ApplicationHealthState`, not the status code. `/ready` supplies `Healthy` on 200 and `Unhealthy` on 503 from the same `ready` state; `/health` and protocol version `1.0` are unchanged. Ingress probes TCP 2000, proving cloudflared is listening, not that its Cloudflare tunnel is connected. Worker and ingress automatic repairs are enabled; the worker’s full 15-minute grace period was observed without replacement.

## Ingress, session closure, and throttle limits

With `workersPerVm=2`, workers listen on 8000 and 8001. nginx at `127.0.0.1:8080` uses generated `least_conn`; `Cf-Connecting-IP` is forwarded, no `X-Forwarded-*`/`X-Real-IP` is set, and `proxy_read_timeout` is 3600 s. nginx is the deliberate distro-archive exception to hash-pinning.

#79 is **CLOSED**: `cu8` was live-verified for clean 1000 completion and unauthenticated metadata 401. #75 is **CLOSED**: live worker logs showed distinct real public source addresses, not the ingress peer. Live throttle exhaustion remains unmeasured; #80 remains P2 because the in-memory failed-auth bucket is per worker process (the 2x figure is arithmetic, not observed exhaustion). #77 is closed: azcopy now asserts all three artifacts and logs its three failure causes distinctly.

#66 is a documented, accepted limit: intentional completion closes 1000 and drain 1001; abrupt SIGKILL, host loss, or partition remains 1006. Cross-instance resume is out of scope; same-instance resume is designed behind `DICON_SESSION_RESUME`, default OFF. **#83 is new:** cloud-init sets `DICON_CONTENT_SPOOL`, but `build_app_from_env` does not wire it, so production `store_content` is silently a no-op; the same environment-wiring gap applies to `DICON_SESSION_RESUME` and is noted on #81.

## Accuracy (#59)

The TS harness/report pipeline and full history are in `ACCURACY.md` §9c. The Intel full-corpus baseline’s wrong-speaker lock rate is **9.875%** over 2400 target-present sessions (#78); it is descriptive, not causal. The AMD arm verdict is `failed_noninferiority`: Δ **+0.274 pp**, 95% CI **[-0.080, +0.637] pp** against a +0.10 pp margin. No MT or TS accuracy claim may be published for AMD hosts; all target hosts are AMD. See `ACCURACY.md` §9b, §9d, and §9e.

## Published worker image

`cu9` is the current published and VMSS-model image; its digest and gates are in the baseline above. `cu8`/`sha256:991d18cc…` is superseded and remains relevant only to the #79/#75 live verification. Do not confuse the 640/24 **in-image** `cu9` tier with the 651/13 repository fast tier.

## Control plane and public wording

`PLAYGROUND_UNLIMITED_ACCOUNTS` is a comma-separated `provider:providerAccountId` allowlist; unset means nobody is exempt. It bypasses lifetime/per-day grant limits but not ledger recording, and is keyed on provider account id, never email. `playground_grants.quota_audio_seconds` is nullable under migration `0006_absurd_whizzer.sql`; live Neon preserved its 11 rows. Vercel has the allowlist and `PLAYGROUND_GRANTS_PER_DAY=5`; do not document the account id.

#73 remains open: Vercel’s in-memory rate limiters are best-effort and per-instance; no Postgres-backed counter exists. Privacy policy, ToS, and DPA describe unavailable storage in future tense via `STORAGE_NOT_YET_AVAILABLE`; published durations are **24 h** playground and **7 d** API, effective 2026-09-01. No lawyer has reviewed them.
