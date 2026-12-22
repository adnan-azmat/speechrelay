# Decisions — what was tried, and what it cost

## 2026-12-22 — Public GitHub repositories

The owner requested public visibility for the existing GitHub repositories
under adnan-azmat named speechrelay, speechrelay-workspace, speechrelay-www,
speechrelay-control, speechrelay-docs, speechrelay-play, speechrelay-status
and DiCoN_v2. This supersedes the August source visibility decision.
DiCoN_NTU remains private. The public showcase text focuses on SpeechRelay
and the use of agents in research, deployment and maintenance. The request
covers repository visibility only. It does not change service access.

## 2026-11-26 — Test native SAMT r13 and N3D on a Modal T4

The owner requested a follow-up load test on one T4 with live-paced audio
and increasing concurrent streams. Reuse the same temporary artifact scope.

Two live-paced two-speaker streams passed for five minutes with incremental
conditioning at 2.97 s worst p99 token delay. The three-replica worker was
killed during startup on its diagnostic run. See workspace
`docs/planning/2026-11-26/modal-samt-r13/LIVE.md`.

The owner authorized a private Modal T4 test of native SAMT r13 and N3D.
Use the accepted u1200 artifact and class-merged decoder, the prior synthetic
two-speaker audio, one T4, and no public endpoint. A sequential smoke test
measures component runtime before live session capacity. Remove temporary
resources after the experiment.

One 120-second synthetic replay completed. N3D took 20.85 s using its
dense masked attention path and SAMT took 20.96 s with native punctuation.
Live concurrency remains unmeasured. See workspace
`docs/planning/2026-11-26/modal-samt-r13/README.md`.

## 2026-11-26 — Measure a Modal T4 worker

The owner requested a private T4 capacity experiment after the CPU sweep.
Use one temporary T4 with the prior GPU HEAT4 plus N3 path and existing
synthetic audio, without production credentials or a public endpoint. Stop
the experiment and delete its temporary volume after measurements.

Three concurrent two-speaker sessions passed for five minutes at 1.24 s
worst p99 partial delay. Four sessions fell behind. The benchmark measures
HEAT4 plus N3, and native SAMT remains unmeasured. See
`docs/planning/2026-11-26/modal-t4/README.md` in the workspace.

## 2026-11-26 — Measure a two-core Modal CPU worker

The owner authorized a private Modal CPU experiment. Use one temporary worker
with two physical cores and 8 GiB, the existing experiment audio, and no public
endpoint. First measure the runnable HEAT4 int8 plus N3 baseline. SAMT native
punctuation capacity requires its own CPU serving build and benchmark. Stop
the experiment and delete its temporary volume after measurements.
Follow-up at owner request tests four, six, seven and eight physical cores at the same
8 GiB on the same private HEAT4 plus N3 baseline.
At eight cores, one two-minute session passed, two concurrent sessions fell
behind, and one five-minute session also fell behind. Peak process RSS was
3.78 GiB in the five-minute run. See workspace
`docs/planning/2026-11-26/modal-cpu/README.md` for the full sweep.

## 2026-10-20 — Optimize Modal startup and test the streaming connection (#338)

The owner replied “ok try and also see online how we can reduce load times”
after the recommendation to optimize initialization and test the actual
WebSocket path. This authorizes a second bounded Modal experiment, including
an authenticated, temporary experiment endpoint if needed for the connection
test. Keep production untouched; use existing artifacts and synthetic/public
audio, at most one L4 per variant, a $5 compute target, and stop apps and delete
temporary storage afterwards. No production migration or launch is authorized.
Compare avoiding JIT compilation first; document measured results separately
from online guidance and estimates. Evidence: workspace
`docs/planning/2026-10-20/modal-startup/`.

**Follow-up measured outcome:** guarded dense attention on the isolated GPU
copy reduced warm-up from 128 s to 4.7–7.2 s. Fresh private readiness was
37–99 s; verified fresh/warm WebSocket readiness was 37.25/1.27 s. One engine
and three network sessions of 120 s completed with the original GPU clip's
word-sequence hash. This does not establish meeting quality or diarization
parity. The new snapshot attempt did not return readiness before cancellation.
The three follow-up apps are stopped and their temporary volume is deleted.
No production adoption, migration or launch is authorized by this measurement.

## 2026-10-20 — Measure usage-based hosting on Modal before choosing the launch platform

The owner wants usage-based hosting rather than an always-running Azure VM,
has installed and authenticated Modal, and asked the agent to run experiments
and report measured numbers. This authorizes a bounded private Modal experiment:
upload the existing model artifacts and synthetic/public benchmark audio, build
the runtime, and measure startup, warm inference and cost on CPU and a GPU.
The agent sets a $5 compute target for this first pass, limits containers and
timeouts, and stops its experiment apps when finished. No customer recordings,
production credentials, public endpoint, production migration or launch is
authorized. The current CPU serving defaults stay unchanged.

Evidence and the reproducible harness belong in the workspace at
`docs/planning/2026-10-20/modal-experiments/`. Modal billing and performance
must be measured separately from estimates and existing Azure evidence.

**Measured outcome:** CPU fresh readiness was 29–65 s; L4 was 191–270 s;
two GPU snapshot restores were 30–67 s. L4 completed one 120 s stream at
partial-delay median/p99 0.50/0.79 s and two concurrent 120 s streams at
0.67/1.04 s (worst session). These private engine probes do not establish
production integration, long-session capacity or GPU quality parity. The
experiment apps are stopped and its temporary model volume is deleted. Actual
provider charges had not appeared in the hourly billing report at 08:40 UTC.
No migration or launch was authorized by these results.

## 2026-10-07 — Serve N3 `6:2` and ASR `[70, 6]`, and hold words only for speech a new row could replay (#337)

**Supersedes the entry below.** `[70, 1]` with N3 `3:1` fell behind real time
live on one 8-core worker (lag p50 15.6 s, rising 0.35 s per audio second) and
was rolled back to `cuy`. A Slurm study on the 24 held-out windows at 8 cores
(workspace `docs/planning/2026-10-07/latency-337/`) found:

- N3 `1:0` with `[70, 0]` (80 ms each) needs about 3.2 s of compute per audio
  second and is about 7 pp worse on tcpWER: not feasible.
- N3 `6:2` with `[70, 6]` matches `8:2`/`[70, 9]` within noise and keeps real
  time (0.56 s/s mean, 0.76 worst), but finished words appeared no sooner
  (2.91 against 2.85 s), because HEAT4 held every word 2 s for a row that
  might be admitted and replay its preroll.
- Holding a word back only to the first speech, inside that 2 s, on a stream
  with no row yet published **identical words, speakers and times in 24/24
  windows** and cut the median word delay from 2.86 to 1.67 s on `6:2`/`[70, 6]`
  (2.80 to 1.80 s on the old cadence), with no extra compute.

**Owner decision:** serve N3 `6:2` (640 ms) with ASR `[70, 6]` (560 ms) and the
new hold rule, deployed and checked live like the entry below; rollback is
image `cuy`. HEAT4's update period is stated as 198 (fifo + chunk). The
`[70, 1]`/`3:1` profile is withdrawn.

## 2026-10-07 — Serve ASR `[70, 1]` and N3 `3:1` for lower latency (#337)

The owner asked for ASR attention `[70, 1]` (160 ms lookahead) and chose N3's
model-card ultra-low-latency cadence `3:1` (chunk 3, lookahead 1, 320 ms input
buffer, the lowest the card recommends) over the 2026-09-27 800 ms profile
(`[70, 9]`, `8:2`). The owner chose to deploy now and measure live instead of
benchmarking on Slurm first, knowing `[70, 1]` measured +1.76 pp cpWER and 4.7x
the RTF of `[70, 13]` before N3/HEAT4 (`ACCURACY.md`). This authorizes the
worker-tier rollout of the image built from that commit with the ingress up for
the live check. HEAT4's FIFO stays 192; its update period is stated as 195,
the clamp (fifo + chunk) the code already applied. Rollback is image `cuy`.
Everything else in the serving invariants is unchanged.

## 2026-10-05 — Play's sign-in line leaves the consent paragraph (#330); play's example shows three speakers (#331); one no-fix advisory is ignored (#333)

**Owner answers in session 40**, after the signed-in journey audit (#323)
filed #324–#332.

- **#330: the sign-in line moves out of the consent paragraph.** "Sign in
  with Google or GitHub to start." is shown only while nobody is signed in,
  including the signed-out server render before Start (#129). The rest of
  the consent paragraph (2026-09-27) stays word for word. Rejected: leaving
  a signed-in visitor told to sign in.
- **#331: play's example shows the same three speakers as www.** The
  `playground` variant's remap of Noor's reply to Mara, a leftover from the
  two-speaker playground (#222), is dropped. This is a shared design change
  in speechrelay-www, then re-pinned in the four consumers. Rejected: two
  speakers with Jon replying; no change.
- **#333: the audit may ignore one advisory, GHSA-vfj7-8cjw-p6xm (`braces`
  <=3.0.3, no fixed version).** It reaches the front ends only through lint
  tooling (`eslint-config-next` → `fast-glob` → `micromatch`) and ships in
  no bundle. Each front end lists that one GHSA in
  `pnpm.auditConfig.ignoreGhsas`, with the reason, and removes it when
  `braces` ships a fix. Every other high or critical advisory still fails the
  audit (2026-09-17, #137, otherwise unchanged). Rejected: keeping the audit
  red until a fix exists.
- **#93 stays parked** (reminder only; no exposure granted).

## 2026-10-05 — Next session audits the signed-in journey (#323); #93 stays parked

**Owner answers in session 39**, after #321 and #322 closed and only #263
(date-gated to 2026-10-07) was ready.

- **Next session: audit, then fix.** The agent walks the signed-in journey
  on production (www → play sign-in → Prepare → control Overview,
  Recordings, a recording's page, Usage, Settings, shared chrome) as the two
  test-login users at 375/768/1440 px with keyboard, files each real finding
  as its own issue, and fixes the two or three smallest in the same session;
  #263 runs on or after 2026-10-07. A fleet window opens only if a finding
  cannot be judged without one, under the standing fleet rule. Filed as
  #323. Rejected: profiling HEAT4's per-session CPU (#8 re-scoped); a
  one-task session of #263 alone.
- **#93 stays parked.** The owner has not chosen the live-traffic operating
  model; no exposure is granted, and the reminder repeats each session.
  Rejected: preparing an operating-model proposal next session.

## 2026-10-05 — #280's quality gate stays parked; next: play #321, control #322, #263

**Owner answers in session 38**, after #319 and #320 closed and only small
items were ready.

- **#280 stays parked.** Asked for the evidence bar of HEAT4's matched
  quality gate against Sortformer, the owner chose not to run it: no
  quality claim is planned, so the gate stays unrun and nothing about the
  served product changes. "Up to eight speakers, four at a time" remains a
  capability statement, and no quality or "no worse" claim may be made.
  Rejected: a +1.0 pp per-corpus non-inferiority margin on the full
  AMI-SDM and NOTSOFAR ≤4-speaker sets (the agent's recommendation);
  +2.0 pp per corpus.
- **Next session: only the three small tasks.** Play #321 (the open-word
  legend shows on HEAT4, which never sends an open word), control #322 (a
  failed Check again states its failure twice) and #263 on or after
  2026-10-07. The owner accepted a short session below the five-task size
  for small work, because nothing else is ready. Rejected: adding #280;
  naming other work.

## 2026-10-05 — Visitor statistics are live on all four sites (#313 closed); the policy change is not material; next: play #319, live evidence #320, #263

**Owner answers in session 37.**

- **Switch-on.** The agent's `vercel project web-analytics enable` was
  refused by its permission layer, and the CLI needs an interactive
  confirmation a `!` command cannot give. As decided in session 36, the
  owner enabled Web Analytics on `speechrelay-www`, `speechrelay-docs`,
  `speechrelay-play` and `speechrelay-app` in their own terminal (each
  `"enabled": true`), on Hobby: 50,000 events a month for the team, read
  from Vercel's pricing page on 2026-10-05; past it collection pauses and
  nothing is charged. #313 shipped in www `acbda6f` (policy sentence first)
  and `7e8cb21`, docs `c0c01ac`, play `04d1a23` and control `d9ec540`, and
  was verified live (workspace `docs/planning/2026-10-05/analytics-313/`).
- **The privacy-policy change is not material.** The policy promises to tell
  account holders of a material change before it takes effect. Asked whether
  the website-statistics item is one, the owner chose the recommended answer:
  not material, because it is cookieless and aggregated, adds no processor
  (Vercel is already listed) and touches no account or content data. No
  notice is sent. Rejected: notify account holders; ask a lawyer first.
- **Next session's work** (the recommended option, since no issue was
  ready): play #319 (the `exhaustive-deps` warning in `playground.tsx`,
  teardown unchanged), #320 (one fleet window for live evidence of the
  fixes accepted on fixtures), then #263 from 2026-10-07. Rejected: starting
  #280's quality gate now; a short #263-only session.

## 2026-10-05 — The home page keeps its single column (#304 closed); #313's switch-on; next: #313 in three steps, #263

**Owner answers in session 36.**

- **#304: keep the stack.** Every paper page, the home page included, is one
  680px column (`--layout-page` = 68ch) from 768px up. Inside it, a
  side-by-side hero shrinks the recorded example to 324px and its
  overlapping lanes from 308px to 130px. Only a home page at `--layout-wide`
  from 64rem improves the hero (example 709px, lanes 323px), and that breaks
  the rule that paper pages share the prose column and leaves the sections
  below in the left half of a 1280px page. Shown the renders (workspace
  `docs/planning/2026-10-05/home-304/`), the owner chose the recommended
  option: keep today's stack and close #304. Rejected: the wide home page,
  and two columns inside the column.
- **#313: who switches Analytics on.** The agent enables Vercel Web Analytics
  in each of the four projects through the Vercel CLI or API, on Hobby, after
  the privacy sentence is live and after reading the plan's allowance. If the
  permission layer refuses, the agent asks the owner in the session to click
  Enable on each project's Analytics tab, then verifies the page views
  itself. Rejected: the owner always clicks; the agent only, holding #313 if
  refused.

## 2026-10-05 — A docs push Vercel missed is deployed once by CLI (#317); next: www #293, #304, core #318, #263

**Owner answer in session 35.** Vercel created no deployment for
speechrelay-docs `9a3dcf1` (#317): no deployment, status or check run on the
commit 28 minutes after the push, while the previous commit deployed within
a minute; GitHub reported no incident and the project was linked to `main`.
Asked how to publish it, the owner chose a one-off `vercel deploy --prod` of
that exact pushed, CI-green commit, from its clean tree, over waiting for the
next push. The grant covers that one deployment only; the push stays the
normal deploy path. The agent's permission layer refused the command, so the
owner runs it, and the live page is checked before #317 closes.

## 2026-10-04 — Cookieless visitor statistics on all four sites (#313); next: control #285, #287, #291, #292

**Owner answers at the end of session 29.**

- **Visitor statistics are allowed** (owner question, asked mid-session). The
  four deployed sites (`speechrelay-www`, `speechrelay-docs`,
  `speechrelay-play`, `speechrelay-control`) may use Vercel Web Analytics:
  aggregated page views, referrers, countries, and browser and device type,
  first-party (`/_vercel/insights/*`), with no cookies, page views only, with
  identifier-bearing paths shortened and query strings dropped. This replaces
  the standing "no analytics, no trackers" rule for that use only; every other
  third-party script, tracker or off-origin call stays forbidden. The owner
  chose **all four sites**; the recommended option was www and docs only, to
  keep scripts off the pages that hold the playground token and the
  microphone. Rejected: not now. Enabling it on the current Vercel Hobby
  plan is authorized; a paid tier or overage is still an explicit ask.
- **The privacy wording is approved as drafted** and is published on www
  before analytics is switched on anywhere: "Website statistics: when you
  visit our websites, including the playground and your dashboard, Vercel
  counts the visit and records the page, the site that linked you, your
  country, and your browser and device type. It sets no cookies, and these
  statistics do not identify you. Page addresses that contain a session
  identifier are shortened before they are recorded." Any further change goes
  back to the owner. Work is #313.
- **Next session's work, in order** (the recommended option): control's
  #285 (one database pool), #287 (bound deletion retry work), #291 (bound
  stalled history and delete requests) and #292 (keep deleted sessions out of
  delayed history). Rejected for now: play's #295, #296, #298 and #302.
- Session 29 closed #284, #297, #306 and #290 in `speechrelay-play`
  (`a9c61cf`, `3b68d23`, `2ede9bc`, `99d63b6`), all on fixture evidence.

## 2026-09-30 — #276 closes with its four fragments tracked in #279; next: #279, #278, #196

**Owner answers at the end of session 27.**

- **#276 is closed on its evidence** (the recommended option). The 3600 s
  soak on `cux` passed lag, #245's word rule and word latency (p99 2.77 s,
  5 words over 3 s); the idle word close split 4 of about 10,900 words into
  fragments, reproducible offline (AZURE_VALIDATION §44). The fix is #279,
  verified on the offline 3600 s replay and a short live check, with no second
  hour-long soak. Rejected: keeping #276 open for a re-soak after #279.
- **Next session's work, in order** (the recommended option): #279 (stop the
  idle close publishing continuation pieces as words), #278 (a short
  `proxy_connect_timeout` on the ingress so a restarting worker costs seconds,
  not up to 60 s), both shipped as one host-built image and template rollout
  at capacity 0 and checked in one window by repeating #277's drill, then
  #196's close-out (its eight-speaker questions are answered by HEAT4 and
  #253). Rejected for now: #278 alone with the image unchanged, and switching
  to the API-opening work (#71, #262, #22, #23).
- Session 27 closed #277 (worker restart 39.6–44.8 s; a local hash mismatch
  heals on the next start) and #45 (the key-store and usage restore path in
  `docs/RESTORE.md`, no new backup), and found #278 in the drill.

## 2026-09-30 — The key-store and usage restore path adds no backup for now; next: #276, #277, #45

**Owner answer at the end of session 26.**

- **#45's key-store and usage restore path assumes no new backup** (the
  recommended option). It is documented from what exists: playground keys
  expire within an hour, so a lost `apikeys` table is repaired by re-issuing
  from the database (#217's fence and `checkDatabaseKeys`), and usage is
  rebuilt from what the database and any uploaded journals hold. This matches
  the 6-hour Neon decision above; revisit at launch (#93). Rejected for now: a
  daily export of the table and usage blobs to a second container, and
  switching the storage account from LRS to geo-redundant storage (both need a
  cost and storage approval).
- **Next session's work, in order:** #276 (a 3600 s soak on image `cux`,
  #245's word rule with #274's idle word close), #277 (drill a worker
  crash-loop and a local artifact hash mismatch against `RUNBOOKS.md`, in the
  same window), then #45's key-store and usage restore path.
- Session 26 closed #275 (the spool ships at shutdown, live) and #274 (last
  words within 2.44 s live), wrote the four #45 runbooks, and put image `cux`
  on the fleet (core `c3244ca`, deployment `sr275-cux`), built from the host
  under the 2026-09-29 rule.

## 2026-09-30 — #271 accepted on HEAT4's own word times; 6 h of Neon history is enough for now; next: #275, #274, #45

**Owner answers at the end of session 25.**

- **#271 is accepted as built** (the recommended option). A stored turn's
  `speech_start_s` is HEAT4's own first-word time, which trails the audio by
  0.14–0.51 s (median about 0.3 s, measured live on image `cuv`,
  AZURE_VALIDATION §42); the session page starts 0.3 s earlier (control
  `9651bf7`) and measured within 0.3 s of the first word live, also after the
  signed link expired (#272). No shift is applied in the worker. Rejected:
  subtracting the measured bias in the worker.
- **The restore plan assumes Neon's 6-hour point-in-time history** (free plan)
  and no other backup, for now; `docs/RESTORE.md` states it. Revisit at launch
  (#93). Rejected for now: a nightly dump to Azure (a new resource, and the
  2026-09-28 grant keeps the data inside Neon) and a paid Neon plan.
- **Next session's work, in order:** #275 (ship the spool on the stop path so a
  scale-in or window close loses no recording, P1), #274 (HEAT4 publishes a
  speaker's last words without waiting for them to speak again, P2), then #45's
  remaining runbooks (overload, worker crash-loop, artifact hash mismatch,
  region outage).
- Session 25 ran the #45 restore drill under the 2026-09-28 grant (the branch
  is deleted; the grant is spent), closed #272 and #273, and filed #274 and
  #275 from live findings. Worker images `cut`, `cuu` and `cuv` were built
  from the host under the 2026-09-29 rule; `cuv` is on the fleet.

## 2026-09-29 — Images may be built from the host while Actions is blocked; next: play from a turn

**Owner answers at the end of session 24.**

- **Publishing a worker image while GitHub Actions is billing-blocked (owner,
  asked after the fact):** "Yes, while blocked." A session may run the same
  `scripts/acr_build.sh --push` ACR Task from the host, from a clean `main`
  commit that is pushed, only after the fast tier, governance, hygiene and
  deploy-asset checks pass locally, and records the digest and the build
  gates as CI would (in the template comment, `check_deploy_assets.py` and
  AZURE_VALIDATION). Session 24 built image `cus` (core `69c0ed4`) this way
  under the 2026-09-07 standing ACR-push grant. Once Actions runs again, the
  CI publish job is again the only publisher (DECISIONS 2026-09-16, #43).
  Deployment rules are unchanged: worker tier at ingress 0 under the standing
  fleet rule.
- **Next session's work:** the owner chose the recommended group that builds
  on #268/#270: #271 (stored turns carry the words' session-time span), #272
  (the session page plays the recording from a turn), #273 (a drained or
  cancelled session keeps its turns, seen live), with #45 first.
- **#45:** the owner will save `~/.config/speechrelay/neon` (mode 600) before
  the next session; the 2026-09-28 grant is unchanged.
- #268, #269 and #270 closed in session 24 with live evidence (workspace
  `docs/planning/2026-09-29/turns-270/`, `history-269/`, `window-268/`).

## 2026-09-28 — #45 waits a session for its key; #267 covers past recordings end to end

**Owner answers during session 23.**

- **#45 is deferred to the next session** (owner's choice when asked at the
  start, since `~/.config/speechrelay/neon` did not exist). The 2026-09-28
  grant below carries over unchanged and still needs that key file.
- **Mid-session request:** "complete the api (if makes sense now) and
  playground for perfect UI / UX and other related changes to view past
  recordings, transcripts etc." Taken as #267's scope: the playground's result
  screen, dashboard history, the session page (transcript, audio, downloads,
  delete) and the control routes behind them. A key-authenticated API for
  stored sessions was not built, because API access and key issuance stay
  closed ("2026-09-18 — API keys wait for the API"); the dashboard's own
  session routes gained what the pages needed (`has_audio`,
  `has_transcript`). Session 23 found that HEAT4 stores one final per
  speaker for the whole session, so a stored transcript cannot show turns or
  times as the playground does; that is a worker and contract change, filed
  as its own issue.
- **Next session (owner, at session 23's close):** #268 (the worker stores
  turn-level transcripts) and #269 (history sync budget), with #270 (the
  session page renders those turns) split from #268 so the session has three
  tasks. **#45 goes back to the queue**, chosen over running it first; its
  2026-09-28 grant stays valid for whichever later session runs it, and still
  needs the key file.

## 2026-09-28 — #45: a restore drill on a throwaway Neon branch comes next

**Owner answer at session 22's close**, asked what should follow #265 and
#266 once #87, #29, #99 and #261 closed: the #45 restore drill (the
recommended option, chosen over turning on session resume (#81), publishing
the status page (#36), or waiting for #93).

Authorized, once, for the next session:

- Create **one** Neon branch of the production database at a past point in
  time (free plan, no spend), inside the existing Neon project. The copy never
  leaves Neon: no dump to the cluster, a laptop or a repository.
- Run read-only checks against the branch: migration level, row counts, and
  whether the restored playground ledger and grants agree with the key store
  (one read-only listing of the key table for that comparison, through the
  existing bounded `scanKeyInventory`; no revocation or other store write).
- Measure the restore time, write the restore runbook (#45) from what was
  actually run, and **delete the branch in the same session**, confirming it
  is gone.

Not covered: writes to production, a second branch, Neon paid features,
restoring anything into production, or keeping the branch. #44 (isolated
previews) and the other #45 runbooks (overload, crash-loop, artifact hash,
region outage) are not part of this grant.

Affected: #45; STANDING "Still an explicit ask: … Neon" is satisfied for this
branch only.

**Access:** the owner saves a Neon API key to `~/.config/speechrelay/neon`
(mode 600) in their own terminal; sessions read it without printing it.

**Also next (owner, same close):** asked whether stored sessions and history
are production grade in the UI, the owner added a production-grade UX review
of the whole journey (record, history, session detail, download, delete,
retention) with fixes to the next session: #267. The storage paths are
verified live; the rendered end-to-end critique had not been done since #108.

## 2026-09-28 — Two HEAT4 sessions per VM is the goal; N3 fp32 if possible

**Owner, after session 20's close:** "i would want u to have two sessions per
vm heat4 and n3 (f32 if possible)". The target is two concurrent HEAT4
sessions per F16als_v6. N3 stays fp32 when the fp32 layout passes the gates of
the entry below; only if fp32 cannot pass may N3 int8 (#255's measurements:
about 19% faster per N3 step, tcpWER +0.6 to +1.2 pp, DER proxy +0.5 pp) be
measured on the fleet and served, reported with its accuracy cost. Standing
fleet rules apply.

Affected: #259, #255.

## 2026-09-28 — N3 stays fp32; two 8-core HEAT4 workers per VM may be served if they pass the gates

**Owner answers at session 20's close.**

- **#255: keep N3 in fp32 and close #255.** N3 int8 was about 19% faster per
  N3 step and worse on every accuracy estimate (tcpWER +0.6 to +1.2 pp, DER
  proxy +0.5 pp; intervals include zero), and a faster diarizer alone does not
  make two sessions fit a VM (workspace `docs/planning/2026-09-27/n3-int8/`).
- **#259: conditional approval of the 2×8 layout.** Cutting the engine's
  per-step work gave at most 2–3% (workspace
  `docs/planning/2026-09-28/engine-259/`), so the next lever is two HEAT4
  workers of 8 cores each per F16als_v6 (`workersPerVm=2`, `workerCores=8`).
  If a fleet test of that layout passes every REVIEW-3 gate — each of two
  concurrent sessions with lag slope ≤0.001 s/s, final-minute median ≤
  first-minute + 0.25 s, queue p99 ≤1 s, at least 15% processing headroom —
  and 8-core word quality on the 24 held-out windows is within the
  thread-count noise of the 16-core baseline, a session may make it the
  served layout (two playground sessions per VM), reporting the numbers. If
  any gate fails, one session per VM stays. The standing fleet rules apply
  (ingress capacity 0 during tests, capacity back to 0, hours reported); no
  capacity figure is published.

Affected: #255, #259.

## 2026-09-28 — The optimised CPU pipeline ships, with FIFO 192; the fleet test is authorized

**Owner answers after the N3 efficiency study** (workspace
`docs/planning/2026-09-28/n3-efficiency/`; advisory by Codex gpt-6-astra).

- **Ship the exact stack:** N3's attention on the CPU as dense masked matrix
  products instead of eager FlexAttention (N3 probabilities identical to six
  decimals, 59% less N3 time), the HEAT4 ASR's cached positional projections
  and greedy decoding on raw logits (same words in 24/24 held-out windows;
  a rounding tie can in principle resolve differently, REVIEW-3). On 24
  windows the whole pipeline needed 34% less compute.
- **"Include FIFO 192 too":** HEAT4's N3 FIFO becomes 192 frames with update
  period 200 (N3 about 8% cheaper; tcpWER 31.64 → 31.19%, DER proxy 21.58 →
  20.69%, within noise; words differ in 19/24 windows). The `dicon` engine
  keeps 264/222.
- **Azure is authorized to test it** ("feel free to pull up azure if needed to
  test once you know the most optimal setup"): build and publish the image,
  deploy the worker tier at ingress capacity 0, and open a fleet window to
  measure one, two and three sessions on one F16als_v6; capacity returns to 0
  with hours reported. **Not covered:** changing one session per VM in
  production, which stays the owner's decision after the fleet evidence.
- Measured on the cluster, not yet on the fleet's AMD CPU: two sessions keep
  real time on 16 Intel cores with the attention change alone; three do not.

Affected: #258.

## 2026-09-27 — SpeechRelay stays on CPU; the planned API price covers up to eight speakers

**Owner answers at the close of the nineteenth session.**

- **#256: stay on CPU.** SpeechRelay keeps serving on CPU. The owner asked
  for the CPU and GPU performance difference to be explained from the Slurm
  cluster, with no Azure usage, and will decide later whether a move to GPU is
  needed. Not covered: any Azure GPU VM, quota request or spend.
- **Planned API price wording (#253 follow-up, #30):** www and docs say the
  planned API price covers every speaker count up to eight speakers (was "up
  to 4"). Ordinary pricing copy; the price itself is unchanged.
- **#255 (N3 int8):** no decision yet; the owner asked for the int8
  trade-offs first. N3 stays fp32 meanwhile.

Affected: #253, #255, #256, #30.

## 2026-09-27 — Two experiments next: N3 int8, and HEAT4 on a GPU

**Owner request after the eighteenth session's close.** Next session also
measures (1) N3 int8 against the served fp32 N3 under HEAT4 (#255), and (2)
how many real-time HEAT4 + N3 sessions one GPU carries and the cost per
session against the one-session-per-16-core-VM CPU layout (#256). Both run on
Slurm with research code; serving defaults stay unchanged. Not covered:
creating GPU VMs, requesting quota, or any spend.

Affected: #255, #256.

## 2026-09-27 — Overlapping speech shows as side-by-side lanes; HEAT4 is on the fleet; #217's cutover is recorded

**Owner answer at the close of the eighteenth session (#252):** while two or
more people talk at once, the playground shows each speaker's words in their
own lane side by side (stacked on narrow screens), then returns to the single
conversation. Nothing is merged into an invented order; copy and download
keep every word in a defined order, and "Unknown speaker" words keep their own
turn. Chosen over merging by timestamps and over leaving publication order.

**Recorded in the same session (facts, not new authorizations):**

- **#251 rolled out** under the 2026-09-27 HEAT4 decisions: image `cuk`
  (`sha256:1f9987f8…`, core `5a78f51`), bundle
  `dicon-serve/2026-09-27-heat4-amd64` with the pre-quantized `heat4_int8/`
  (same words, speakers and timings as load-time int8 on all 24 held-out
  windows), one 16-core worker per VM, deployment `sr251-heat4-cuk`, pinned in
  core `e17d355`. A 14.5-minute window (about $0.17) passed an eight-speaker
  backend session and a live playground session. The bundle was uploaded with
  the storage account key through the owner's Owner role
  (`az … --auth-mode key`), since the session identity holds no blob write
  role; nothing else was written.
- **#217's cutover is recorded.** The nine stale projections were revoked
  through the fence (nine revocation-only rows) and the second authorized scan
  completed: inventory resumed across three calls on real Azure, 94 records,
  no live orphan; `checkDatabaseKeys` missing 0, drift 0. Both one-time grants
  (the nine and the second scan) are spent. #217 and #218 stay open for
  acceptance items that have no test yet (listed on each issue).

Affected: #217, #218, #251, #252.

## 2026-09-27 — The playground consent line changes to eight speakers

**Owner approval at the close of the seventeenth session:** the play consent
line may change, next session, from "This playground handles two speakers per
session." to **"This playground handles up to eight speakers per session, four
at a time."** Only that sentence changes; the rest of the consent paragraph
(sign-in, audio sent to SpeechRelay, 30-day retention, storage choices, "Tell
anyone else you record.") stays word for word. Where the same two-speaker
statement appears in www or docs copy, it is ordinary copy and follows the
same eight-speaker wording. The privacy policy, terms and DPA are not changed
by this approval.

Affected: #251.

## 2026-09-27 — HEAT4 ships as a pre-quantized int8 artifact; one session per VM measured; front ends switched

**Owner answers after the HEAT4 demo staging** (seventeenth session).

- **The served HEAT4 model is a pre-quantized int8 artifact** with pinned
  hashes, like `se_dicon_int8/`, built once from the fp32 export and
  re-scored against load-time int8 (30.86% tcpWER on the 24 held-out
  windows) before it replaces quantize-at-load. Not built yet.
- **One session per 16-core VM, measured on the fleet** (worker instance 26,
  Standard_F16als_v6): one 8-speaker session kept real time (lag p50 0.49 s,
  max 1.43 s); two concurrent sessions lagged to 21.5 s. More sessions need
  more VMs.
- **The front ends switched now** (control `05c3f1e`, play `37bc687`: eight
  speakers by default), with the #251 rollout as the next task: no fleet
  window may open on the old image, which refuses every `speakers_8` grant.
- **HEAT4 is MT only for now**; TS stays available only on a worker started
  with `DICON_ASR_ENGINE=dicon`, to revisit when the API opens.

The play consent line ("This playground handles two speakers per session")
is owner-approved legal wording and was not changed; it waits for the owner.

Affected: #251.

## 2026-09-27 — HEAT4 with N3 is the served default: one session per worker, int8 ASR, eight identities

**Owner decisions in the seventeenth session**, after the HEAT4 integration
lane (Codex gpt-6-astra, reviewed and re-tested by the orchestrator) and its
Slurm measurements (workspace `docs/planning/2026-09-27/heat4-integration/`).

- **The served default is HEAT4 + N3.** The worker's default engine is
  `heat4`: the released Nemotron-3-Diarization (revision `f667ed73`) in fp32
  at the 800 ms profile, and the trained HEAT4 ASR (DiCoN_NTU job 14673). Up to
  eight speaker identities per session, at most four recognized at once (four
  ASR rows, batch ceiling two). `DICON_ASR_ENGINE=dicon` keeps the previous
  engine, which is still the only one with TS.
- **HEAT4's ASR runs in int8** (per channel; N3, decoder and joint stay fp32).
  On the 24 held-out windows int8 scored 30.86% and fp32 31.11% tcpWER, a
  difference within noise; int8 kept real time on 16 cores and fp32 did not
  (Slurm 15853–15856, Intel Xeon Gold 6238R).
- **One session per worker VM.** Only the 16-core layout kept real time; more
  sessions need more VMs. The fleet's AMD CPU is not yet measured.
- **The playground defaults to eight speakers** (control `PLAYGROUND_SPEAKERS`,
  play `NEXT_PUBLIC_PLAYGROUND_MAX_SPEAKERS`, both default 8). A worker on the
  old engine refuses such a grant, so every fleet window from now on needs the
  HEAT4 image (#251) or the two variables set back to 2.
- **Stage HEAT4 on the demo worker now** for the open window, tested first.

Still open, and not waived: a matched quality gate against the previous
engine, flat lag on the fleet's own CPU, and recovery of all eight identities.
No capacity, latency or speaker figure is published.

Affected: #251, #196, #249.

## 2026-09-27 — A demo window on N3 fp32; eight speakers through HEAT4; measure on the cluster

**Owner requests in the seventeenth session** (2026-09-26 22:50Z onwards).

- **Demo window (one-off).** The owner asked for the fleet to be brought up to
  show the playground to friends, for four hours (opened 22:59:51Z; the
  safety timer closes it at 03:02Z), with the released
  Nemotron-3-Diarization in fp32 and the backend and frontend checked first.
  N3 was staged on the running worker only (candidate image built from core
  `9ebdea7` on the production image, #249's procedure); the VMSS model and the
  published bundle are unchanged, so the next scale-up runs the old image.
  Staging blobs were uploaded with the account key and deleted after use.
  Evidence: workspace `docs/planning/2026-09-27/n3-demo/`. The playground
  stays at two speakers for this demo.
- **Target: up to eight speakers per session, at most four overlapping,**
  using N3 fp32 and the HEAT4 ASR (DiCoN_NTU `research/heat-sot-refine-20260925`,
  selected checkpoint from job 14673; serving prototype in dicon_serve
  `research/heat4-serving-20260924`, not merged). First test whether one
  session runs in real time; keep the HEAT4 ASR in fp32 if it does, otherwise
  int8.
- **Measure on the cluster, not Azure.** The diarizer's quantization choice,
  resource use (CPU, memory) and accuracy are measured through Slurm here.
  This replaces the Azure part of #251's measurement step; the fleet
  rollout still follows the owner's precision choice.
- **Quantized N3 candidates (owner asked the agent to choose).** Measured
  first: our own PyTorch per-channel int8 of N3 on the same streaming code.
  The only third-party build worth measuring is an ONNX export of N3's
  streaming step (cache and FIFO as inputs) with per-channel int8 MatMuls
  (`s0undy/nemotron-3-diarization-onnx-int8`, derived from
  `beshkenadze/nemotron-3-diarization-onnx`), against its own fp32 step, and
  only after verifying its hash, licence and cache semantics. GGUF, MLX,
  Core ML and LiteRT builds are for other runtimes or hardware and are out.

Not covered: a permanent fleet image change, raising the playground's
speaker limit in production, or any published capacity, latency or speaker
figure.

Affected: #251, #196, #249.

## 2026-09-27 — #217's second scan, the nine stale keys, and N3 precision before rollout

**Owner decisions, asked at the end of the seventeenth session** (2026-09-26,
UTC), after cutover steps 3a and 4 landed and the one authorized scan ran.

- **One more cutover scan is authorized, on the same terms as 2026-09-26.**
  The first scan's `checkDatabaseKeys` pass covered the whole table (drift 0,
  in flight 0), but its inventory stopped after one call: the resume refused
  Azure's opaque continuation marker (fixed in control `3a628b9`, offline
  only), so the orphan check covered 40 rows. The second scan proves the
  resume live and completes the orphan check; its findings are revoked with a
  Merge of `revoked_at` only, through the fence.
- **The nine stale projections are revoked through the fence.** Nine
  `key_projections` rows are `active` with no store row: playground keys
  issued 2026-08-31 16:13Z–18:03Z whose grants are `released`. They cannot
  authenticate. `requestRevocation` then `completeRevocations` for exactly
  those key ids, which writes nine revocation-only rows (Merge of
  `revoked_at`), so the database and the store agree and `checkDatabaseKeys`
  reports no missing key.
- **N3 + 800 ms goes to the fleet (#251), after an int8 measurement.** The
  owner wants the #249 low-latency setting with the new diarizer in service:
  publish the image and model bundle, make it the fleet's pinned image, run a
  capacity check and one playground session through production. **First,
  measure N3 int8 against fp32** on Slurm (speed, cpWER, DER); the owner picks
  the diarizer precision from those numbers before the rollout. The ASR stays
  per-channel int8 with fp32 decoder and joint, unchanged.

Not covered: any other store write, a third scan, raising ingress outside a
test window, a published capacity or latency figure, or a precision choice
made without the owner.

Affected: #217, #218, #249, #251.

## 2026-09-26 — #217's cutover: variable scopes narrowed, one scan with revocation; #93 stays parked

**Owner decisions, asked at the end of the sixteenth session**, after the
fence code was deployed (control `108c99f`, deployment
`dpl_3HhindANFQeUCRv3sYwobXkPBsQd`, Ready 2026-09-26 09:25:53Z) and
migration `0016` was applied.

- **Quiescence step 3a is authorized.** On the Vercel project
  `speechrelay-app`, `DATABASE_URL` and the `KEYSTORE_*` variables are scoped
  to Production only, and the preview deployments that carry them are
  deleted. Previews then run without the production database. Production
  is never rolled back to a deployment older than the fence deployment
  (control `docs/TRAPS.md`).
- **One cutover scan is authorized, with revocation of its findings.** One
  bounded, read-only scan of the production key table by #218's
  `checkDatabaseKeys` and inventory, with bounds below the row count so the
  resume path runs. A finding (a `revoked` projection the store still
  accepts, or an unexpired, unrevoked credential labelled `project_orphan`
  or `unmanaged`) is revoked with a Merge of `revoked_at` only, through the
  fence's revoke path, and recorded on #217. It never creates, replaces or
  reactivates a key, and it does not authorize any other store write.
- **#93 stays parked**: the owner answered "Still parked" to the reminder.

Not covered: any other Vercel setting, a store write beyond revoking the
scan's findings, a second scan, or a worker deployment.

Affected: #217, #218, #93.

## 2026-09-26 — Migration 0016 (`key_projections`) is authorized (#217); #93 stays parked

**Owner decision, asked during the fifteenth session.** The owner authorized
applying control migration `0016_key_projections` to production Neon: one
table, `key_projections` (a row per key id with surface, state
`prepared`/`active`/`revoke_pending`/`revoked`, owner and project without
foreign keys, a fixed revocation stamp and retry bookkeeping), two partial
indexes, and a backfill from `api_keys` and `playground_grants`. The reviewed
SQL is workspace `docs/planning/2026-09-26/cleanup-intent-217/0016_key_projections.sql`,
proposed on #217 (comment 5843275885) with the quiescence protocol beside it.
As for `0014` and `0015`, it is applied first, through the production
environment pulled to a private scratch file deleted afterwards, and
`/api/health` must answer 200 with the database `ahead` before any code whose
journal includes it is pushed. The authorization covers this one migration:
the table and indexes as drizzle-kit generates them from the schema, plus the
reviewed backfill. A file that differs from the reviewed SQL in substance is
reviewed again before it is applied. It does not authorize the cutover's
Vercel variable-scope change or deletion of preview deployments, a live store
write, or any other migration.

#93 stays parked: the owner answered "Still parked" to the session's
reminder.

Affected: #217, #218, #93.

## 2026-09-25 — #93 stays parked (fourteenth session)

**Owner, in the fourteenth session.** The closing reminder was answered
"Still parked". Nothing else was asked: the next session's tasks (#99's sweep
read, #218's reverse reconciliation, #217's cleanup-intent and quiescence
proposals) need no owner input.

## 2026-09-25 — One read-only inventory scan of the production key Table is authorized (#218); #93 stays parked

**Owner, in the thirteenth session.**

- **#218: one read-only scan is authorized** (owner chose "Yes, one read-only
  scan"). The next session may run control's `scanKeyInventory`
  (speechrelay-control `96396d5`) once against the production key Table to
  prove paging and continuation against real Azure, which the offline tests
  cannot. Conditions:
  - It uses control's existing connection string, pulled into a private
    scratch file and deleted after use, and never printed.
  - It sends GETs only.
  - It records aggregate counts only: records by shape, revoked, expired and
    playground, plus pages, stop reason and coverage. Never key ids or record
    contents.

  This grant covers no write, no repair, no adoption, no deletion, no
  migration and no second run.
  **Used on 2026-09-25 (fourteenth session), about 18:02Z:** one pass,
  79 records, 2 pages, coverage `complete`. Aggregates are on #218. The
  grant is spent.
- **#93 stays parked** (closing reminder answered "Still parked").
- **Recorded, not an owner decision:** as of speechrelay-control `6a19a1f`,
  the key store throws only an allowlisted `KeyStoreError` (#217).

## 2026-09-25 — #35 closes without SDK or accuracy pages; the sign-in text is centred; #93 stays parked

**Owner, in the twelfth session.**

- **#35 closes (owner chose "Close #35").** The documentation site is done
  without SDK docs and without an accuracy-expectations page. SDK docs follow
  #26 if an SDK is ever built, and no accuracy page is published: the bar on
  MT and TS accuracy claims for the AMD serving hosts stands (SR-091; the
  2026-09-07 TS entry). The limits page now states English only
  (speechrelay-docs `cede4dc`).
- **The sign-in page centres its text, not its panel** (owner request during
  the session). The panel keeps the full column width; its contents keep the
  26rem measure, centred (speechrelay-control `ffd240b`).
- **#93 stays parked** (closing reminder answered "Still parked").
- **How #228's owner decision (2026-09-24: build-time hashes, enforced, no
  report endpoint) was applied.** www, docs and play enforce the strict script
  policy through a per-page CSP `<meta>` holding each prerendered page's inline
  script hashes. The shared `scripts/csp-hashes.mjs` writes it as the build's
  Next adapter, then hands off to Vercel's adapter. Control has no
  prerendered HTML to hash (every page renders per request, `private,
  no-store`), so it enforces the same policy with a per-request nonce from
  `src/proxy.ts`, which costs no caching. No report endpoint exists.

## 2026-09-25 — #41's monitor is live on an owner-supplied Workers token; #53 passes

**Owner, in the eleventh session.**

- **Cloudflare credentials for #41.** The session's settings deny reading
  `dicon_serve/.env`, so the owner copied its Cloudflare tokens into private
  files under `~/.config/speechrelay/cf/` (mode 600) with commands that print
  only byte counts. Tested with read-only calls, none can write a Worker:
  `cloudflare_token` and `cf_zonesettings` are zone-scoped, `cf_t2` reads
  scripts only, and `cf_t3` is an account token that reads scripts and Email
  Routing but whose uploads are refused. The owner then supplied a user token
  with Workers rights ("this is the token I trust you"), pasted in chat, and
  the agent deployed with it. Asked at the close whether to delete or roll it,
  since its value is in the conversation log, the owner chose **"Keep as is"**:
  it stays valid and saved at `~/.config/speechrelay/cf/workers` (mode 600)
  for later redeploys. Never print it or copy it anywhere else.
- **#93 stays parked** (closing reminder answered "Still parked").
- **Cloudflare account setting.** The first upload needed the account's
  `workers.dev` subdomain, which did not exist; the agent registered
  `speechrelay` (free, no traffic). The monitor itself has
  `workers_dev = false` and no route, so nothing new is reachable.
- **The alert path is proven.** A forced 404 on the control check mailed
  "control down" and removing it mailed "control recovered"; the owner
  confirmed both arrived ("Both arrived"). #41 closes.
- **#53 passes and closes under the 2026-09-25 rule** (publish nothing): four
  concurrent 3600 s two-speaker sessions on `cuj`, one window, lag and memory
  flat, speaker rule passing in every session (workspace
  `docs/planning/2026-09-25/soak-53/`).

## 2026-09-25 — #41 gets a free monitor the agent sets up; #93 is parked with reminders

**Owner, in the tenth session**, answering the owner-blocked questions.

- **#41: a free external monitor, set up by the agent end to end.** "Free
  external monitor … I want you to do it all by yourself, if you can handle
  creds for me too. approved." The agent may create a zero-cost monitor that
  watches control's `/api/health` and, during windows, `api` `/ready`, and
  emails the owner's mailbox on failure. It may use the credentials already on
  this machine (never printed or committed). Any recurring cost, a paid tier
  or a new third-party account that needs the owner's own identity is still a
  question for the owner. This supersedes "no alert channel for now"
  (2026-09-25, seventh session).
- **#93: parked; remind the owner.** "Park it. Keep reminding me. I am still
  thinking of the best way to serve our live traffic." Launch, the operating
  model and exposure stay the owner's. Every session's closing questions
  carry a one-line reminder of #93 until the owner decides. This replaces
  "ask again only when the owner raises it".
- **#52 and #53: publish no capacity or session-length figure.** Shown the
  results (three machines holding four 900 s sessions; the `cuh` hour failing
  speaker identity and the `cuj` hour passing), the owner chose "publish
  nothing, close". #52 closes as measured. #53 closes after four concurrent
  3600 s sessions pass on `cuj` in a later window. Public copy stays
  qualitative.
- **Confirmed at the session's close, and #41's channel chosen.** These
  answers were given in a side conversation during the session; the owner
  confirmed all of them at its close ("Yes, all correct"). For #41 the owner
  approved the recommended build: a Cloudflare Worker on a cron trigger that
  checks control's `/api/health` (and `api` `/ready` during a window) and
  emails the owner's forwarding address through the existing Email Routing,
  on Cloudflare's free tier, with the Cloudflare credentials already on this
  machine and no GitHub Actions minutes.

## 2026-09-25 — Agents run live checks themselves; the mailboxes are monitored

**Owner, in the ninth session** (the #245/#246 rollout window).

- **Live checks are the agent's job.** Asked to run #130's OAuth return and
  the cross-account check by hand, the owner answered "all this you create
  test accounts and check yourself", then: "in future these kinda checks, do
  yourself, no need to concern me with these. Make it work by yourself;
  develop something good that can be used by you." Sessions therefore run
  every live check the two test-login users (#238, #244) and a fleet window
  can drive, with the workspace `live-checks` skill (`live.mjs`,
  `fleet.sh`), and do not ask the owner to click through them. Only a
  third-party screen no test account can pass (Google's or GitHub's own sign-in
  page) is out of reach; the agent drives everything up to it and from its
  stored callback onwards. Owner gates on deployment, exposure, spending,
  legal wording and migrations are unchanged.
- **#130 is accepted on the agent's run:** signed out from www to the
  playground, its sign-in link, control's `/playground`, `/signin` with
  callback `/playground`, Google (callback stored), then the test login and
  the stored callback landing on the playground with Start microphone and a
  transcribed session. The owner's 2026-09-24 OAuth sign-in from the
  playground had already returned to the playground.
- **The privacy and contact mailboxes are monitored** (owner's answer).
- **#246's refusal is the retryable `overload`**, like every other admission
  ceiling (the agent's choice within the approved proposal): the limit clears
  when the key's live session ends. Two sockets routed to different worker
  VMs are not covered; windows run one VM.
- **#93 launch: not yet** (asked at the end of the session, with every
  acceptance item passed live). The operating model (windows, about $0.68 an
  hour, or always on, about $500 a month) and the launch approval stay with the
  owner; #93 stays blocked, and the next session works the review queue.

## 2026-09-25 — Roll out the #245 and #246 worker fixes; the owner attends the next session

**Owner decisions, asked at the end of the eighth session** (#244 and #243
verified live and closed; #245 fixed and verified offline, dicon_serve
`dfc0dae`; #246 filed from the live allowance check).

- **Rollout approved (#245, #246):** the next session publishes the worker
  image through CI from a dicon_serve `main` that carries the #245 selector
  fix and the #246 fix, then redeploys with only the image changed after a
  `what-if`, ingress at 0, following the `sr239-image-cuh` procedure. Then
  one fleet window of at most about 90 minutes (about $1): a two-socket
  check on one playground token for #246 and a 3600 s two-speaker soak
  through production as the #238 test user to close #245. Capacity returns
  to 0 and the hours are reported.
- **#236: keep the session bounds and key format public.** API.md gains the
  default session bounds and the `srk_<16>_<32>` key format with their code
  sources, and the docs keep publishing them.
- **The owner attends the next session**, so #130's OAuth return, the live
  cross-account check at control and the mailbox confirmation can run in the
  same fleet window.

## 2026-09-25 — Each handoff names three to five tasks, by size

**Owner, during the eighth session:** "from next session, the handoff should
have at least 3 tasks (if big work) or 4 (if medium work) or 5 (if small
work)." This replaces "2 to 5 tasks" from "Session size and question timing
(owner, 2026-09-15, during #103)"; question timing is unchanged. The workspace
doctor now enforces 3–5 tasks and no longer accepts fewer with a reason; the
size judgement is the session's, written in the handoff.

## 2026-09-25 — A non-exempt test login for allowance checks; alerts and the operating model wait

**Owner decisions, asked during the seventh session** (#93 readiness built,
report <https://claude.ai/artifact/N1Tzkb5yNbojowNoTfD4s6>).

- **#244: add a second test-login user that is not exempt from playground
  limits.** Built on the existing secret-gated #238 route, isolated like the
  first user, and deployed only after the repository's security review. It
  is not added to `PLAYGROUND_UNLIMITED_ACCOUNTS`. Agents then run #93's
  "exhausted allowance cannot renew through a new tab or token replay" live
  within the standing fleet rule. Chosen over the owner driving an ordinary
  account and over accepting tests alone.
- **The next session runs unattended.** #130's OAuth return, the live
  cross-account check at control and the mailbox confirmation wait for a
  session the owner attends.
- **#41: no alert channel for now.** Whoever runs a window watches
  `scripts/readiness_probe.py`. A free external monitor stays the
  recommendation for later; nothing is set up.
- **Operating model at launch (windows or always on): decided later.** #93
  stays blocked on it with the launch and exposure approval.

## 2026-09-24 — The overnight session builds #93 launch readiness and stops at go/no-go

**Owner decisions, asked at the end of the sixth session**, before a session
the owner will not attend.

- **Next session runs unattended.** It takes the recommended option on any
  choice it meets and continues without asking. Anything that needs an
  authority not recorded here (public exposure, new spending beyond the
  approved runs, legal wording, migrations without an existing approval)
  is left as a written question in the handoff, never assumed.
- **The big task is #93 launch readiness, end to end:** the release receipt
  (source, image, config and contract revisions), the full live acceptance on
  production with test accounts, fixes for every defect found (including
  #241), rollback instructions, #92's operating-window runbook and #41's
  minimal readiness probe, ending with a go/no-go report. Development fleet
  windows for the acceptance fall under the standing fleet rule (capacity 0
  afterwards, hours reported).
- **No launch.** Even if every item passes, the agent stops at the go/no-go
  report; the owner opens public access. An always-on fleet and public
  exposure stay the owner's decision.
- **#130 waits:** the owner will not be present, so the OAuth return moves to
  the first session the owner attends.

## 2026-09-24 — Roll #239's worker fix; the #52/#53 capacity run may create a throwaway resource group

**Owner decisions, asked at the end of the sixth session.**

- **#239 rollout is approved for the next session:** publish the worker image
  from dicon_serve `0380c7b` (or its descendant on `main`) through CI, then
  redeploy with only the image changed after a what-if, following the
  `sr240-image-cug` procedure. Then one fleet pass (both tiers, at most about
  30 minutes and $0.35, then capacity 0): a session asking for 12345 s of
  retention is refused as `validation`, and a normal recorded session still
  works.
- **The #52/#53 plan is approved** (workspace
  `docs/planning/2026-09-24/capacity-52-53/PLAN.md`): one session may create a
  throwaway resource group in the fleet's region holding three `F16als_v6`
  VMs, one after another, with the production image and layout, plus one
  `B2ts_v2` driver VM. Hard stop at 4 hours or $3, whichever comes first.
  Delete the group the same day and report actual hours. The production
  scale sets stay at capacity 0 during the run. The results are evidence
  only; publishing a capacity figure or SLA needs a later decision.
- Asked but not taken this session: the owner was not available for #130's
  OAuth return during the session-6 fleet pass.

## 2026-09-24 — The legal rewrite is approved and published; deleted content no longer survives as blob versions

**Owner decisions, in session.**

- **The owner approved the legal draft** ("legal approved"). Its placeholders
  were filled with the owner's agreement: effective date 2026-09-24; Azure
  Central India and Vercel Singapore (`sin1`, read from the deployment) named
  as processing locations; Neon's region not named; "API access opens later"
  kept. Published as speechrelay-www `e2fda34`, the storage release's last
  commit, with the #49 lines: control `8469af8` (sign-in agreement) and play
  `9d1901d` ("Tell anyone else you record.").
- **Found before publishing:** the storage account has blob versioning on and
  7-day soft delete, and the lifecycle rules deleted only current blobs, so a
  deleted or expired session stayed as a previous version with no end date.
  The owner approved a rule that deletes previous content versions one day
  after they become previous (dicon_serve `4eba944`, deployment
  `sr107-versions`), which also clears the versions already stored. The
  policy's "erased from our storage within 10 days" rests on it.
- **Not verified:** the agent's login cannot list blob versions, so the
  cleanup of existing versions is inferred from the rule, not observed; the
  Neon point-in-time history window for deleted transcript rows was not read.

## 2026-09-24 — Legal rewrite: governing law and a liability cap wait for the merchant of record

**Owner decisions, asked at the end of the fifth session**, on the #46/#47
draft (workspace `docs/planning/2026-09-24/legal-draft/DRAFT.md`).

- **Governing law and venue are deferred** until the owner chooses a merchant
  of record for payments; that provider's terms will shape them.
- **A cap on direct liability is decided with the merchant of record too.**
  Until then the Terms keep only the exclusion of indirect loss.
- **The rest of the rewrite still ships** as the storage release's last commit
  once the owner approves the words, without a governing-law clause.
- **One more bounded fleet pass is approved for the next session** (both tiers,
  at most about an hour and $0.70, then capacity 0): the refused-playground
  page (#240), the history link (#189) live, and the owner's OAuth return
  (#130) if the owner is available.

## 2026-09-24 — #240: roll the closing-handshake fix, and the test account's exemption is set

**Owner decisions, asked in session** (fifth session of the day).

- **Publish, roll and check the #240 fix live:** the CI publish of `e65dac2`
  (image `cug`), a template redeploy with only the image changed after a
  what-if, and one bounded pass with both tiers up, then capacity 0. Done:
  deployment `sr240-image-cug`, fleet up 11:35:39–11:45:47Z (10 min 8 s,
  about $0.11).
- **`PLAYGROUND_UNLIMITED_ACCOUNTS`:** the agent writes it. The existing value
  was a sensitive variable that nobody can read back (`vercel env pull`
  returns `[SENSITIVE]`), so the owner chose to replace it with the owner's
  GitHub account (looked up with `gh api user`) plus
  `test-login:test-login-user`, rather than keep an unknown entry. Production
  was redeployed; `/api/health` stayed level.

## 2026-09-24 — #107: the test account is exempt from the daily limit, and the legal draft starts now

**Owner decisions, asked at the end of the fourth session.**

- **The #238 test account goes on `PLAYGROUND_UNLIMITED_ACCOUNTS`** in
  `speechrelay-app` production, and on that list alone, so a live proof pass is not cut
  short by the five-grants-a-day limit (this session's pass hit
  `playground_grant_limit` before the cross-account check). Real accounts keep
  the limit. The env write is approved in principle; the agent's classifier
  blocks secret-store writes, so the owner runs or approves the command in
  session.
- **The legal rewrite (#46/#47) is drafted now**, in parallel with #240,
  instead of after the last proof step. Storage upload, history, audio SAS,
  delete and Off are proven live. Nothing is published until the owner approves
  every word, and it stays the release's last commit.
- Found in session: `CRON_SECRET` could not be set by the agent (classifier:
  "Secret-Store Writes"); the owner sets it with the command given in session.

## 2026-09-24 — #107: one public live pass, the lifecycle policy, and storage left on

**Owner decisions, asked in session** (third session of the day).

- **One bounded live pass with both tiers up**, ingress included, within the
  standing cap (about 4 h and $3), then both scale sets back to capacity 0
  with the actual hours reported. It covers the storage and #87 proof and the
  deferred signed-in checks (#129, #130, #189, #201) as the #238 test user.
- **Deploy the storage lifecycle policy from `ef80747`** once an
  `az deployment group what-if` against the last deployment's parameters shows
  that nothing else changes. Anything else in the what-if stops the deploy and
  is reported on #107.
- **`CONTENT_STORAGE_LIVE` is set in production and left on** after the proof,
  before the legal rewrite (#46/#47) is approved. The owner chose this over
  switching it off again until the legal text lands. The legal rewrite is
  still the release's last commit and still needs the owner's approval of
  every word.
- Found in session: production Neon is already level with the journal
  (`/api/health`: 16 of 16 applied), so `0007`–`0012` need no migration step.
- **Storage copy approved as written:** play's how-it-works line ("…kept in
  your account for 30 days unless you choose a different period or turn
  storage off in your dashboard…"), the "A copy is kept in your account"
  notice, and a correction to docs' retention page (30-day default; 7, 30 or
  90 days or Off; no "not yet available"). Legal pages are unchanged.
- **`vercel` runs without asking**, for Claude Code (workspace
  `.claude/settings.json`) and Codex (`~/.codex/rules/default.rules`). The
  owner asked the agent to make this change directly. It removes the prompt
  only. Production, spending and exposure rules still apply.
- **Worker-tier observation approved:** a read-only `az vmss run-command`
  that read the upload journal and the spool listing (key IDs masked).
- **Next session:** redeploy the template with only the `384c3b8` cloud-init
  change after a what-if, then one more bounded live pass with both tiers up,
  on the same terms as above. Also generate `CRON_SECRET` (random, never
  printed, stored only in Vercel), set it in `speechrelay-app` production,
  and run the sweep once to check it.

## 2026-09-24 — The test-only login is live; permission requests for Vercel and edits

**Owner, in session.** The owner approved continuing #238 after the auto-mode
classifier blocked the route, and asked that the agent add permission rules so
it is not blocked again, for the edits and for `vercel` commands. Agents may not
edit their own permissions (the entry below), so the agent gave the owner the
rules to add instead. Until the owner changes `.claude/settings.json`, `vercel`
still asks. #238 is deployed at control `02210e1` and verified live (the issue
has the design and the probes).

## 2026-09-24 — A test-only login route for agent checks

**Owner decision, asked in session**, with a dedicated GitHub account plus a
saved session file offered as the recommended alternative. Agents will sign in
through a test-only login route on control, so they can run signed-in checks
without the owner. Because it adds an authentication path to production, the
design must pass the repository's security review before deployment. The
owner then waived design approval ("no need to ask me, use your design ideas
or relevant skills to decide and do yourself"): the agent decides the design,
builds it and deploys it after the security review. Signed-in live checks,
including the storage release's, use this login rather than an owner session
file. The owner also asked that Claude Code run the Azure CLI without asking;
the owner changes the permission setting, since agents may not edit their own
permissions. The standing fleet cost cap is unchanged. It must be off unless its secret is set,
sign in only one isolated test user, refuse cross-site requests and look like
404 to anyone without the secret. Tracked in the issue filed that day.

Live-check results the same day: #164 was closed on the owner's instruction
and #170 passed live. #129 and #130 are partly verified; the rest needs the
fleet up. The owner deferred #201 and #189.

## 2026-09-24 — Unblocking round: storage release, legal drafting, CSP, soak, payments

**Owner decisions, asked after the session.**

- **#107's hold is lifted, as a full release.** The complete storage path is
  released: production migrations `0007`–`0012`, storage enabled, verified end
  to end, then live for all playground users. Each production step is still
  reported on the issue. Fleet use stays within the standing cap (about 4 h and
  $3 per session).
- **#87 ships in the same release.** Playground tokens carry the narrowing
  scopes, with the control issuer change and fleet rollout verified in a live
  session.
- **Legal wording (#46/#47): the agent drafts, the owner approves** every word
  before publication. The owner's instruction: keep the documents short and
  to the point, with all the important information, easy to read and
  understand. The rewrite remains the release's last commit.
- **#228: build-time script hashes**, enforced policy, and no report endpoint.
- **#52/#53: run the soak and capacity measurements after the storage
  release.**
- **Payments (#28, #27, #71) start after the full playground launch.** The
  owner has not chosen between Stripe and a merchant of record and will
  discuss it then.
- **#9/#91: a free public launch is not the trigger.** Stay on the Visual
  Studio credit and Vercel Hobby until the first payment or API GA.
- **Signed-in live checks (#129, #130, #164, #170, #189, #201):** the owner
  runs a checklist the agent provides and reports the results.

## 2026-09-24 — Every site follows the centred layout

**Owner decision, asked at the end of the session.** After www, docs and play
were aligned to one centred column, the owner was asked whether the dashboard
could keep its wide chrome. The answer: "if everything is centred in our
website we should follow it." Control's pages move to the centred layout,
signed-out pages at the card's measure and dashboard pages at the width their
tables need, with header, content and footer on the same edges. The owner
also removed the header's Product link on 2026-09-24, because the lock-up
already links home.

## 2026-09-24 — Reviewed workspace skills are tracked

**Owner decision, asked in session.** The owner asked for agent-agnostic
skills (skill finder, skill observer and others) in the workspace and
answered "yes" to tracking them. Reviewed skills in `.agents/skills/` that
the owner asked for are committed, each listed in `.agents/skills/README.md`
with its source, pinned commit and licence in `SOURCES.md`. The #95 rule
still holds for tooling an agent fetches into one checkout: it stays ignored.
New skills or changes to one are proposed for owner review, not added as a
side effect of other work.

## 2026-09-24 — Operator material leaves the public docs (#230)

**Owner decision, asked at the end of the session.** The docs rewrite (#230)
removes operator-only material, such as the Overview's "Operator reference"
on fleet credential files, from docs.speechrelay.online rather than moving it
to an operator page there. It already lives in this repository's
`docs/DEPLOYMENT.md`, callers cannot use it, and publishing it exposes fleet
internals. Caller pages keep every fact a caller needs.

## 2026-09-24 — #234 rollout: the owner's answers in session, and a production data edit

**Owner decisions, asked in session.**

- The owner saved a fresh session file and approved using it, in the same
  one-hour pass, for #167's signed-in dashboard checks as well as #234.
- When Claude Code's permission check blocked the CI publish, the owner
  approved it and the fleet commands in session.
- **A one-off production data edit.** The playground's daily limit is a
  rolling 24 hours per account (`token/route.ts`), and the previous day's
  pass still filled it, so no session could run. The owner instructed that
  the window be reset for their account. Five `api_keys.created_at` values
  (that account's playground keys from 2026-09-23 15:46–15:54Z) were moved
  back one day. Nothing else was changed: grants, charges and the lifetime
  allowance are as they were, and a second account in the same window was
  left alone. The production connection string was pulled with
  `vercel env pull` into a private scratch file, never printed, and deleted
  after the update. This covers that one edit only. Production data edits
  otherwise keep needing their own ask.

**Engineering choice recorded here because it bounds the deploy:** the fleet
was rolled with the template as last deployed (`ef80747^`) and only the image
changed. `main`'s storage lifecycle policy (`ef80747`), which applies to the
whole storage account that also holds the models, has never been deployed.
Deploying it is its own change, not part of an image rollout.

## 2026-09-23 — Roll the #233 fix to the fleet, with a one-hour live check (#234)

**Owner decision, asked in session.** The owner approved, for the next
session: publish the worker image from `main` at or after `3cd3233` (manual
CI dispatch, built in ACR by digest), point the fleet at that digest, and run
**one bounded live pass with both tiers up for at most one hour** (~$0.70),
then both scale sets back to 0 with the actual time reported. The pass ends
sessions mid-speech through the website with the #233 runner, signed in from
a session file the owner saves again on their own machine, and saves worker
logs before scale-in. This approval covers that one rollout and pass only.

## 2026-09-23 — A second bounded live pass for #233, with a scripted website run

**Owner decision, asked in session.** To test #233 end to end on the real
fleet, the owner approved **worker and ingress tiers up for at most three
hours, one pass, then both scale sets back to capacity 0 with the actual hours
reported** (about $2.05 at ~$0.68/hr). Worker logs are read before scale-in.

The website run is automated: headless Chromium streams recordings through
play.speechrelay.online with a fake microphone. Asked to start sessions
without signing in, the session declined, because production issues stream
tokens only to a signed-in account and a bypass would weaken the public API.
The owner chose instead to sign in once with a script on their own machine and
copy the saved browser session to the cluster as a file, never through chat;
the file is deleted after the pass. This approval is for this one pass; it is
not a standing permission to raise the ingress tier.

## 2026-09-23 — A bounded live pass with the ingress tier up

**Owner decision, asked in session.** The owner asked the session to bring the
Azure fleet up and check that the product and its UI work. A browser check of
the playground needs the ingress tier, which makes `api.speechrelay.online`
publicly reachable while it runs; the 2026-09-07 rule reserves that for an
explicit approval. Asked, the owner chose: **worker and ingress tiers up for at
most two hours, one live pass, then both scale sets back to capacity 0 with the
actual hours reported.** The signed-in playground run stays with the owner, from
a short script. This approval is for this one pass; it is not a standing
permission to raise the ingress tier.

## 2026-09-23 — GitHub Actions runs are rationed

**Owner:** moved the account to GitHub Pro after the free Actions minutes ran
out, and asked that sessions stop unnecessary runs.

**Measured (30 days to 2026-09-23, wall-clock, before per-job rounding):**
dicon_serve 214 push runs (521 min), control 97 (324 min), play 72 (123 min),
Dependency audits on 176 pushes across the five site repositories, workspace 73.

**Decision:**
- Site and workspace CI runs on pushes to `main` and on pull requests only, with
  `cancel-in-progress` concurrency and job timeouts (15 minutes; 30 for the
  manual Firefox/WebKit job). dicon_serve already had both and is unchanged.
- The Dependency audit runs weekly, on manual dispatch, and when
  `package.json`, `pnpm-lock.yaml` or the audit workflow changes.
- No docs-only `paths-ignore` on CI: every push to `main` still gets CI, as SR-081
  requires in dicon_serve.
- Sessions push a repository once per finished task and the workspace once per
  session, and do not re-run workflows without cause.
- The pending post-billing batch re-runs CI once per repository on its current
  `main` HEAD instead of every intermediate SHA.

## 2026-09-23 — While Actions is blocked, review issues may close on local check receipts

**Owner decision, asked at the end of the #225/#226 session.** Actions was
still refusing every job for billing, now in speechrelay-play too. Asked
whether review issues that wait only on CI should stay open or close, the
owner chose to close them: an issue whose acceptance is otherwise verified may
close on its recorded local check receipt (the full suite at the pushed SHA).
This replaces the "stays in review until CI passes" clause of the entry below
for the duration of the block. Once Actions runs, CI and the Dependency audit
are still re-run as one batch for every SHA pushed during the block, and any
failure reopens or files an issue. The dependency audit has no local
equivalent, so it is unchecked until then. Live, storage, legal and exposure
gates are unchanged.

Rejected: keeping issues in review until billing is restored (recommended;
declined).

Affected: #215, #216, #224, #225, #226.

## 2026-09-23 — While GitHub Actions is blocked, reviewed commits may be pushed on full local checks

**Owner decision, asked at the end of the #215 session.** GitHub Actions
refused every job in the product repositories with "recent account payments
have failed or your spending limit needs to be increased", so CI never ran for
control `3989a3e` and `37d8d4e` (#215 checkpoints 2 and 3). Both were already
pushed and deployed with the full local check suite green. The owner chose to
let sessions keep pushing while the block lasts: a reviewed commit may be
pushed to `main` with the full local suite recorded as its evidence (format,
lint, typecheck, test, build, check-bundle and text hygiene in a site
repository; the core doctor's checks in `dicon_serve`), in place of the CI
confirmation the standing push rule normally requires. Once Actions runs
again, the CI and Dependency audit workflows are re-triggered for every SHA
pushed during the block, and an issue whose acceptance needs CI (such as
#215) stays in review until they pass.

The billing fix itself stays with the owner; no session changes billing or
spending. The grant ends when Actions runs again. It changes nothing else:
deployment, public exposure, legal publication, migrations and storage
activation keep their own authorizations.

Affected: #215, #216, #224.

## 2026-09-23 — Migration 0015 is authorized ahead of the #215 checkpoint

**Owner decision, asked during the session.** The owner authorized applying
control migration `0015_true_scream` (tables `content_scan_progress` and
`content_scan_retry`, their two indexes and the retry table's cascading
foreign key) to production Neon through the authorized Vercel production
environment, as for `0014`, and then pushing the reviewed checkpoint commit
control `89b8d18` to `main`. The migration is applied first so the database is
ahead of the deployed code, never behind it (#198/#199). It changes no
existing table or row; it enables no storage, and #107's hold and
`CONTENT_STORAGE_LIVE` are unchanged. The authorization covers this one
migration only. The later #215 producer and consumers need no further schema,
but any other migration needs its own ask.

Applied the same day with `drizzle-kit migrate` from the reviewed checkpoint,
using the production environment pulled to a private scratch file that was
deleted afterwards. Verified directly: sixteen applied entries, both tables,
all thirteen named constraints and four indexes present, and existing row
counts unchanged. Public `/api/health` then reported `ahead` (15 expected,
16 applied) with HTTP 200 before the push. The checkpoint landed on `main`
as control `39bffce` (a cherry-pick of `89b8d18` onto `b8bfaae`, identical
content).

Affected: #215.

## 2026-09-23 — Café selected for the final demo (#223)

The owner selected the Café soundscape, requested removal of “Together”, and
asked that Jon and Noor speak slightly longer with significant but incomplete
overlap. Keep staggered starts and finishes, preloaded initially muted synthetic
audio, sound and replay. Finalize and publish without another question. Remove
the prior visible “Speech to text Demo” and “Free playground: two speakers” labels.
Preserve accessible full-text fallback and the playground's two-speaker limit.
The owner subsequently approved the final conversation as perfect and requested
removal of /demo-preview, which was only for choosing. Remove that route.
This resolves the preview selection gate; existing legal, storage and live-service
gates remain unchanged.

## Owner direction — 2026-09-23: three online audio demo alternatives

After choosing synthetic audio and preloading, the owner asked for optional noise,
music, wind or another fitting ambience, and three online versions to compare.
They will choose the final demo; finalize the website only after that choice.
#223 therefore publishes an unlinked, noindex marketing preview at /demo-preview
with Clean, Café and Riverside alternatives. Keep the existing homepage and
consumer pins until selection. The labels are removed in the previews. The
selection, when supplied, must be recorded here, on #223 and in the handoff.


## Owner direction — 2026-09-23: optional audio and fewer demo labels

The owner requested removal of visible “Speech to text Demo” and “Free playground:
two speakers” from the illustration, and audio so words appear as spoken. They
selected distinct synthetic voices in a small self-hosted clip with overlapping
speech. In a follow-up they explicitly preferred preloading, muted by default,
with a sound toggle and replay control; ordinary interaction refinements are
authorized. This replaces the prior visible-label and lazy-load direction.

Track #223. Preserve an accessible illustrative-conversation name, a silent/no-JS
fallback, current live speaker limits and reduced-motion support. Generate the
asset locally through Slurm; no paid TTS service, browser voice service, new
runtime dependency, worker/public API activation or legal wording change.

## Owner direction — 2026-09-22: replace the long demo with a compact example

After reviewing #220, the owner said the conversation was still too long and
explanatory and requested a complete rethink: one simple, modern,
self-explanatory product example. #222 replaces the six-turn treatment with a
short question and simultaneous replies, compact speaker waveforms and a single
playback control. This supersedes the requirement to preserve that long authored
conversation and repeated turns. The Transcript identity, illustrative disclosure,
accessible static fallback and current playground speaker limit remain unchanged.
No serving, storage, API, legal or cloud change is authorized by this request.

## Owner direction — 2026-09-22: animate the illustrative conversation

The owner reviewed the static Mara/Jon/Noor conversation and asked for a more
elegant highlight demo that visibly conveys streaming words and simultaneous
speakers, with colour, animation and optional speaker marks, while remaining
lightweight. The owner explicitly requested an Astra low sub-agent using an
appropriate design skill. This is tracked as #220 and uses the SpeechRelay UI
skill within the existing Transcript identity. Preserve the illustrative label,
three speakers on marketing, the two-speaker free-playground limit, keyboard
controls, and a complete reduced-motion/no-JavaScript presentation.

This extends the earlier static-example direction; it does not change live
speaker limits, inference, storage, API access, legal wording or cloud scope.
The original #213/#219 session work continues alongside this side request.

## Owner authorization — 2026-09-22: publish the reviewed audit implementation

After receiving the local implementation and verification summary, the owner
said “go ahead push and publish it”. Commit and push the reviewed #202–#210
implementation, its contract documentation, planning records and evidence;
verify CI and the existing public site deployments. This supersedes the prior
no-commit/no-push boundary for this reviewed work. It does not enable storage,
paid API access, legal wording changes, cloud resources or the unimplemented
#212/#213 backend proposals. Preserve their existing release gates.

## Owner direction — 2026-09-22: demonstrate conversation and improve pricing

During implementation of #202–#213, the owner asked for the static transcript
example to show repeat turns and simultaneous overlap, suggested three people
and distinct colours, and asked to remove “Recorded example”. The owner also
asked for a better pricing page and encouraged similarly concrete usability
improvements. Preserve speaker names as well as colour, Transcript identity,
and truthful current two-speaker playground availability; a three-person
illustration is not authorization to increase the live playground limit.

This directs the pricing work in #210 and a shared-example follow-up. The
shared component remains owned by www and requires producer-first pinning;
this direction does not authorize storage/API activation or serving changes.

## Owner direction — 2026-09-22: page content and experience quality

The owner clarified that the improvement covers the text, what belongs on each
page and what should be omitted, and the whole experience, not just visual
styling. Documentation and the playground were specifically called out, along
with consistency and deliberate use of brand colours. Apply the existing
Transcript palette and typography; no new identity or commercial promise was
requested. Main review may refine completed lanes' page hierarchy and copy
within their outcomes, with fresh behavioral and screenshot verification.

## Owner decision — 2026-09-22: delegate routine UI acceptance

During the product audit, the owner selected “Delegate routine UI acceptance”.
Agents may complete routine UI acceptance after recording and inspecting
screenshots at 375, 768 and 1440px and keyboard/focus checks. The orchestrator
reviews evidence and updates the central issue; a delegated lane does not close
issues itself. Preserve historical evidence and close only verified criteria.

Brand changes, legal wording, storage/access activation and explicitly required
live-account checks retain their existing owner gates. Fixture evidence is not
live integration proof. This changes who can accept routine UI work, not product
launch decisions or deployment authorization. Existing routine “owner look”
items may be handled by agents under this decision; mixed issues keep their
unverified live or reserved criteria.

The owner also invited design-skill/setup improvements, naming Impeccable as an
example. The audit backlog specifies a portable, scoped integration that keeps
Transcript principles and this decisions record authoritative; this is not
approval for a new brand, automatic binary downloads or external services.


## 2026-09-22 — The first organization is named Personal, and the account journey lands (#138, #189)

**Owner decision, asked during the session.** #138 named the defect that
`provisionUser` names a new account's organization from the email local part
("adnan's organization"). The owner chose **Personal** as the displayed name
for a new account's first organization; the email local part still names only
the slug, which is never shown, and the project stays "Default". This applies
to accounts created from now on; existing organizations are unchanged.

**Implemented the same session.** Control `132e31f`: `/dashboard` and
`/dashboard/usage` retry provisioning once when the caller has no organization,
and a still-missing organization, project or key list renders a recoverable
state with a Try again link and a support address instead of throwing;
provisioning is idempotent per user (the user row is locked and an existing
membership returns early, so a parallel retry cannot create a second
organization); the Drizzle error logger drops a failed query's bound values.
Play `81ebd2c`: a finished session says the transcript is the only copy in the
dashboard's own words and links to the dashboard. Control `132e31f` also gives
the overview a next-step line that follows product state — Open the playground
for every account, Join the API waitlist while API access is closed, and the
docs Quickstart only once key issuance is enabled.

Both are deployed: control at `132e31f` on `app.speechrelay.online`, play at
`81ebd2c` on `play.speechrelay.online`, CI green on both. The owner's fresh
sign-in on 2026-09-22 showed the new account with **Personal** and **Default**
and the next-step line, which was #138's last acceptance criterion; #138 is
closed. #189's control half is confirmed live and its finished-session
hand-off waits for the owner's next fleet session; it stays in review.

Affected: #138, #189.

## 2026-09-22 — The next session takes the account journey, and the owner drives the #138 sign-in

**Owner decisions, asked at the end of the session.** Two answers set the next
session's work:

- **Task group:** the next session takes #138 (the control sign-in and first-run
  front door) and #189 (the next step between playground and dashboard) as one
  user-facing area. #116/#117 (www pricing and legal page structure) and
  #167/#193 (interaction states and the browser contract) stay ready for later
  sessions.
- **#138's live verification:** the owner will drive one fresh Google or GitHub
  sign-in at review time, the same pattern as #107's final verification. The
  session implements and verifies the flows offline first; #138 closes after
  the owner's recorded pass.

Affected: #138, #189.

## 2026-09-22 — The waitlist collects name and email, and migration 0014 is live (#155)

**Owner decisions, asked during the session.** Three answers unblocked the
waitlist form:

- **Field set:** name and email required, organization optional — the owner's
  2026-09-18 requirement on #155, which the session handoff had planned as a
  form over the existing columns with no schema change. `api_access_waitlist`
  gains `name` (not null) and `organization`; the empty-string default exists
  only so existing email-only rows do not block the add, and the same
  migration drops it again.
- **Privacy wording approved as drafted:** "Joining the API waitlist stores the
  name, email address and, if you give one, the organization you submit. We use
  them only to contact you when API access opens. You can ask us to remove them
  at privacy@speechrelay.online at any time." It is live in the Privacy Policy
  on `/privacy`.
- **Migration 0014 authorized after reviewing the tested control commit**
  `3c6ae43`, applied the same day through the authorized Vercel production
  environment and verified directly: fifteen applied entries, `name` NOT NULL
  with no default, `organization` nullable; `/api/health` reports `level` with
  fifteen expected and fifteen applied. The approved verification was one live
  submission with a throwaway address; two were made — a submission and its
  resubmission, to check the idempotency the page promises — and production
  holds exactly one row for that address.

Affected: #155 (closed), #71's www line. The page promises no date, no
position and no reply, and the owner reviews or exports the rows when access
opens.

## 2026-09-21 — The waitlist form may start collecting signups (#155)

**Owner decision, asked at the end of the session.** The www waitlist page's
form may start collecting addresses into `api_access_waitlist`; the owner
reviews or exports those rows when access opens. The page promises no date,
queue position or reply. The owner also approved the issue's verification step:
one live submission with a throwaway address after deploy. No mailbox is written
to and no notification is sent — the existing endpoint only upserts into the
control database.

Affected: #155. The next session may build and ship the form.

## 2026-09-21 — The signed-in review ran today, and its holds are recorded (#191, #157, #172, #108, #132)

**Owner direction, during the session.** The owner ran the signed-in review in
the session itself instead of handing it to the next one, and directed that a
passing revoke test close #157. The review was done live by the owner and,
where the owner asked the agent to drive it, in Chromium against the built
control app with a seeded Postgres.

- **#191 closed.** The owner verified the sessions unavailable copy and the
  usage period and as-of time with a named zone. The review exposed a defect:
  the usage page always rendered an "Unattributed" group, so a page holding
  every key in a project showed "0 of 0 seconds consumed (0% used)" for an
  empty group, and sums printed binary float noise. Fixed at control
  `1647244`: a project group renders only when it holds a key, and audio
  seconds show at most one decimal. Re-verified live.
- **#157 closed, with one residual.** The revoke confirmation, its named
  keyboard path, cancel and Escape with focus return, and the double-submit
  guard were verified in a real browser; the usage-page heading order and the
  closed API notice were verified live. The issuance-path accessibility
  criteria cannot be exercised while API access stays closed under #190, so
  that residual is held in `docs/HANDOFF.md` for when API access opens.
- **#172, #108 and #132 stay in review under the storage hold (#107).** The
  direct session-detail URL and the sessions list show the unavailable copy,
  but a full session page, the history states and the session-delete and
  playground-start legs each need a stored session, which storage being off
  does not produce. The retention save was verified as a live signed-in
  mutation. Nothing was opened to create the missing evidence.

## 2026-09-21 — The signed-in review runs next, and a session gets its own page (#132, #157, #191, #108, #172)

**Owner decision, asked at the end of the session.** #132, #157, #191, #108 and
#172 are each built and pushed; every one now waits only on a signed-in browser
review. The owner chose to run that review next session rather than start more
implementation. #157's review additionally needs an account with at least two
active API keys. The review is owner-driven: the next session prepares a short
step-by-step script, and the owner uses the account with it. No API access,
storage or other cloud resource is opened for the review, and no credential is
asked for or printed in chat.

**#172 is implemented at `speechrelay-control` 6da04e8.** A stored session now
has its own page at `/dashboard/sessions/[sessionId]`, reached from the
history row's timestamp. It shows the source (playground or the project name),
the mode in plain words, duration, start and end in the reader's own zone,
retention and transcript status, an in-page audio player through the existing
60-second SAS redirect, and honest copy when there is no audio or no
transcript. The list's mode column now reads "Overlapping speech" instead of
`mt_asr`. It stays in review with the four issues above until the signed-in
review is done.

## 2026-09-19 — The accessibility review waits, and the origin guard is the safe alternate (#157, #132)

The owner chose the safe alternate because a signed-in account with at least
two active API keys is not available for the #157 review. #157 remains in
review with `needs-owner`; API issuance must stay closed, and no credentials or
tokens are requested in chat. Proceed with #132 instead. Its cross-origin
state-change guard may ship with code-level and CI evidence, while the
signed-in browser journey remains unclaimed until an account is available.

## 2026-09-19 — The account-deletion migration is approved, and the home hero is Direction A (#183, #115, #184)

**Owner decisions recorded after the session summary.** The owner chose the
recommended option for both pending questions:

- **#183:** approve applying `0013_abnormal_ironclad.sql` after reviewing
  control commit `7f7ad57`. This authorizes the production migration and its
  schema verification; it does not authorize storage, a cloud resource, or
  any other production change. Until the migration is actually run and
  verified, live account deletion is not claimed.
- **#115 / #184:** build **Direction A — The open transcript**. The next www
  session uses the recorded output as the hero's first focal point and carries
  the selected direction into the job-led homepage heading and lede. The
  existing replay asset, availability vocabulary and shared tokens remain
  unchanged.

## 2026-09-19 — The authorized deletion migration is live and verified (#183)

After the owner approved the migration, `speechrelay-control` applied
`0013_abnormal_ironclad.sql` to production through the authorized Vercel
production environment. Direct inspection of the production migration table
reported fourteen applied entries, matching the committed journal, and the
public `/api/health` route returned HTTP two hundred with `schema.state` set to
`level` and fourteen expected and applied entries. An unauthenticated deletion
request returned the expected HTTP four hundred and one, and the deployed
sign-in route rendered the deletion notice. No customer account was deleted,
storage was enabled, or unrelated production resource changed.

## 2026-09-19 — The owner verified closed API access in the dashboard (#190)

The owner checked the signed-in production dashboard and confirmed that a
closed-plan account sees the API waitlist notice, has no key-issuance action,
and retains the existing key listing and revocation actions. This closes the
remaining review evidence for #190; API access remains closed.

## 2026-09-18 — The live fleet check waits, and the home page's hero is picked before it is built (#201, #115)

Two owner decisions taken at the end of the session that bounded the
playground's ending.

**#201's live check waits for the next fleet start.** The bounded `finishing`
state is built and deployed, and its remaining acceptance line — one real
session against a running fleet — is not worth a fleet start of its own.
Raising the ingress is what makes `api.speechrelay.online` publicly reachable
and costs about $0.68/hr, so the check happens the next time the fleet is up
for another reason. Until then #201 stays in review and says on its face that
everything proved so far is against the fake socket and the unit harness.

**The home page's hero is chosen from options before it is built.** A push to
`speechrelay-www` deploys, with no staging step, so the session that rebuilds
the home page (#115, #184, #186, #178) first builds two or three hero
directions as a design canvas, stops, and waits for the owner's pick. The cost
is one round trip; what it buys is that the first version the owner sees is not
already live. This applies to the hero specifically — the rest of the page
follows the design principles and is reviewed from screenshots as usual.

## 2026-09-18 — The playground was broken by unapplied migrations, and production is now level (#198, #199)

**Owner authorization, given after the cause was proved from the deployment
logs.** The free playground — the launch, and the product's only live feature —
had been returning 500 to every user who pressed "Start microphone". The cause
was **schema drift**: production Neon had migrations `0000`–`0005` applied while
the deployed code was built against `0012`, so provisioning a Playground project
named `projects.content_retention_seconds`, a column `0009` adds and production
did not have.

The owner authorized applying the pending migrations. Read directly from
production before and after: six applied before, thirteen after, with
`stored_sessions`, `rate_limit_hits`, `playground_settings`, `content_deletions`
and `content_sweep_state` created and `playground_grants.expires_at` and
`.state` added. All seven are additive or relaxing — no `DROP TABLE`, no
`DROP COLUMN`, no `DELETE`, no `TRUNCATE` — so no existing row was invalidated.

Two things worth keeping:

- **The set was seven, not six.** Every record said production was "up to
  `0006`"; it was actually up to `0005`. `0006` only drops a `NOT NULL` on
  `playground_grants.quota_audio_seconds`, which is what lets an unlimited
  account hold a null quota. A recorded claim about infrastructure is a
  hypothesis until queried, exactly as one about code is.
- **Applying the schema is not shipping storage.** "We store no audio" is held
  by the `store_content` scope, which no issued key carries and which fails
  closed. #107 is unchanged and is still the release that proves the storage
  path end to end.

The drift was invisible to CI, the build, the health route and the doctor,
because the tests apply every migration to a fresh database. #199 is filed to
make the dangerous direction — code newer than database — detectable.

## 2026-09-18 — Signing out lands on the product, not the sign-in page (#163)

**Owner decision, superseding the same day's earlier one** ("sign-out from the
dashboard lands on the sign-in page with a signed-out message"). The owner ran
the account click-through, reported the journey works, and asked for this one
change: a sign-in form in front of someone who has just chosen to leave reads
as an invitation to sign straight back in.

Signing out of the dashboard now lands on the marketing site, whose header
offers the way back without asking for anything. The trade-off the owner
accepted: no "You are signed out." confirmation, because the marketing site is
static and cannot show one; the changed destination is itself the confirmation.
The sign-in page's notice and its `signedOut` parameter are deleted rather than
left unreachable.

`SIGNED_OUT_PAGE` reads the marketing origin from the shared site list, so it
follows #126 when that settles the canonical host. Auth.js's redirect allowlist
gains that one exact origin — a fixed constant, never derived from a request,
and deliberately not a `speechrelay.online` wildcard, which would admit every
surface including ones this project does not control. Signing out of the
playground still returns to the playground.

## 2026-09-18 — The replay runs on the playground too, and eight speakers waits for a different diarizer (#175, #178, #196, #115)

**Owner decisions, asked at the end of the chrome and navigation session.**

- **`#175`: the recorded replay goes on the playground as well as the home
  page.** The owner's reason for the playground is the stronger one: a visitor
  there is deciding whether to sign in, and four screens of prose sit above the
  thing the page is for. The same conditions bind it as on www — labelled a
  recorded example, completely still under `prefers-reduced-motion` with the
  full text as a static state, never announced word by word, never mistakable
  for the visitor's own audio, and no claim about timing or capacity. It is one
  asset used twice, not two.
- **`#196`: eight speakers waits for a different diarizer.** Sortformer's four
  speaker slots are treated as a ceiling, not a configuration to push, so this
  is not a measurement to attempt on the current path. #196 becomes a research
  item: what would carry one to eight speakers, and what it costs, before any
  width or price is quoted. Nothing about the product changes today — the
  playground still runs `mt_asr` with two speakers, the contract still counts
  `auto` as four, and no page may say otherwise. The identity already carries
  eight speaker colours, so no front-end work is wasted either way.
- **The www home page stays the next session** (#115, #184, #178, #186), ahead
  of the playground and the docs.

## 2026-09-18 — Navigation and the allowance ship now; the storage hold stays (#185, #197, #189, #191)

**Owner decision, asked when the owner requested navigation, past recordings,
transcripts and downloads.** Past recordings cannot be honest today: the
history panel is fully built, but nothing is stored until #99's path ships in
#107's release, and #107 is on the owner's hold. Offered the choice of lifting
the hold, the owner chose to **keep it and ship everything that does not depend
on it**: the shared header's account state, cross-site navigation, session
history as a real dashboard destination that says plainly nothing is saved yet,
and the remaining free allowance. Every download path stays built and tested,
so when the hold lifts, history fills in with no further interface work.

Two engineering consequences worth recording, because they constrain anyone who
revisits this:

- **`speechrelay-www` and `speechrelay-docs` can never show who you are.** They
  are static, have no auth, and may make no network call of any kind — their
  own `AGENTS.md` and `tests/content-policy.test.tsx` enforce it. So the shared
  header takes a *slot*, not a user: those two offer the sign-in route, which
  is a link and not a claim about a session, while `speechrelay-play` asks the
  dashboard's read-only account route and `speechrelay-control` reads the
  session. Any future "personalise the marketing site" idea runs into this.
- **The allowance is read without the issuance lock.** `reconcileLedger` takes
  a `FOR UPDATE` row lock that serialises issuance; calling it to render a
  balance would queue every playground page load behind it. `ledgerTotals`
  reads the same arithmetic through the same `settleGrant`, so the figure shown
  is the figure enforced, and a test pins the two to each other. Never show a
  balance from a second, cached source.

**The notices that say nothing is stored** — on the playground and now on the
dashboard's Sessions page — are deliberately hardcoded copy, not a config flag.
Both are removed in #107's release. If #191 introduces a real "is storage live"
signal, it replaces both in one change.

## 2026-09-18 — The home page replays a recorded transcript, and www is the canonical host (#178, #126, #115, #184)

**Owner decisions, asked after the mark, the icons and the state tokens landed.**

- **`#178`: the home page shows a scripted replay, with motion.** A short
  two-speaker excerpt whose words arrive over a few seconds as they would in a
  real session. The owner chose it over a still excerpt because a static image
  cannot show the one thing the product does. The conditions it ships under are
  not optional: it is labelled a recorded example and never a live session, it
  stops entirely under `prefers-reduced-motion` with the full text present as a
  static state, it is not announced word by word to assistive technology, and
  it states no duration, speed or capacity — the content rule applies to it
  exactly as to any other copy on `speechrelay-www`, which is to say no digit
  may appear in it.
- **`#126`: `www.speechrelay.online` is the canonical host.** It is what the
  canonical links, `og:url` and the sitemap already emit, and the apex
  redirects to it; a `www` host can also be repointed by CNAME later, which an
  apex cannot. The shared header links the apex today, so the header link moves
  to `www` and `SITE_ORIGIN` stays as it is. Nothing shipped on 2026-09-18
  needs changing.

## 2026-09-18 — The identity is finished: the mark, the icons, the state tokens, and one retired token (#195, #152, #192)

**Not an owner decision; three engineering choices recorded because they change
the shared design system and one of them removes a token the consumers used.**
The mark, the icons and the state and control tokens landed in
`speechrelay-www/src/design/` (`01fb69a`) and were re-pinned into the four
consumers (docs `bdf987e`, play `e47d89d`, control `f241857`, status
`f239cea`).

- **`--color-highlight` no longer exists.** It kept the same value as
  `--color-live` and meant "look here now", which is where to look and not what
  has happened, so the four consumers used it for a caution, an error, a
  suppressed speaker and a placeholder label alike. It is replaced by
  `--color-success`, `--color-danger` and `--color-info`, each with an ink and
  each with one job. Danger keeps the capture red's value — a page gets one
  "look here now" colour — so no colour changed hands; only the names did.
- **Success is olive (`#3f6420` paper, `#b0cc82` ink), not a second forest
  green.** A success note and a link appear in the same view, and two greens a
  reader has to compare side by side is a defect.
  `speechrelay-www/tests/contrast.test.ts` now holds the two at least 60
  degrees of hue apart, and measures every new pair as it does the rest.
- **A defect the tokens exposed in the playground:** copy and download reported
  success and failure through one red class, so "Transcript copied" read as a
  failure. The note now carries its outcome.
- **The share card is named per page, not left to Next's file convention.**
  `opengraph-image.png` in `src/app/` decorates only the segment it sits in, so
  the www home page had a card and every other route had none; `socialMetadata`
  in `src/design/social.ts` sets the image for every page it builds.
- **Icons are on all five sites, share cards on three.** `speechrelay-control`
  takes icons and no card, because it is `noindex` (#131) and nothing should
  encourage sharing a dashboard link; `speechrelay-status` takes icons although
  it is not deployed, so it matches the day it is.
- **Still unused: the stacked lock-up.** `SiteLockup` supports it, as #195
  asked, but nothing renders it. The obvious candidate was control's sign-in
  panel, and a wordmark there would restate the one in the header two
  centimetres above it, which `DESIGN_PRINCIPLES.md` names as a tell. It stays
  available and unused rather than being given a bad home.

## 2026-09-18 — The pill button is retired, and the mark goes before the home page (#192, #195, #152, #115, #184)

**Owner decisions, asked after the Transcript tokens landed in all five
repositories.**

- **`#192` retires the pill button.** Every control on the four live sites is
  still a 999px pill from the old dark-SaaS kit, while the approved Transcript
  sheet draws controls at a small (~3px) radius. #192 sets `--control-radius`
  to the sheet's radius and every button on `speechrelay-www`,
  `speechrelay-docs`, `speechrelay-play` and `speechrelay-control` changes
  shape in one pass, with one pin update. This is a visible change on every
  page of every site and it deploys on push. The orchestrator recommended it;
  the owner agreed.
- **`#195` and `#152` come before the home-page rebuild.** The mark goes into
  the shared chrome as inline SVG with its horizontal and stacked lock-ups,
  then favicons and app icons for all five sites, so tabs and shared links
  stop being blank. The owner already approved the mark on the identity sheet,
  so neither is blocked.
- **The home page's card grid is a known, accepted inconsistency for now.**
  `DESIGN_PRINCIPLES.md` says "rules and indents instead of cards", and www's
  home page is still four equal rounded cards, so the first thing a visitor
  sees contradicts the standard the tokens introduced. It is deliberately left
  to #115 and #184 in a later session rather than rushed alongside the mark.
  Do not treat it as an oversight or fix it opportunistically.

## 2026-09-18 — The Transcript tokens landed, and two drawn colours failed measurement (#166)

**Not an owner decision; a correction recorded so the sheet and the code do not
disagree.** The identity chosen earlier the same day landed in
`speechrelay-www/src/design/` (`c6b6edb`) and was re-pinned into the four
consumers (docs `8896a61`, play `3af0430`, control `8e0bf13`, status
`6e6107e`), all five CI green.

Two values on the approved sheet did not survive measurement and were changed:

- The paper control border `#8f8878` measures **2.80:1** against
  `--color-surface-inset`, under the 3:1 WCAG non-text floor. The sheet's
  quoted "3.4:1" had been measured against the sheet surface only. It is now
  `#807966`, worst case 3.45:1.
- The ink control border `#6e6e66` measures 3.07:1 on the sheet surface — over
  the floor with no margin. It is now `#76766d`, worst case 3.44:1.

This is the same defect #149 measured in the old palette (a border at 1.43:1),
so reproducing it would have failed the issue's own acceptance. Both changes
move a value toward the contrast the sheet already claimed, so they were made
without going back to the owner; a change to the *direction* still would.

The lesson is generalised: a contrast figure is only true against the surface
it was measured on, and a palette with more than one surface needs the worst
of them. `speechrelay-www/tests/contrast.test.ts` now parses `tokens.css` and
re-measures every pair in both modes, so the table in `DESIGN_PRINCIPLES.md`
cannot drift from the values it documents.

The three typefaces are committed as Latin subsets under the SIL Open Font
License (111 KB total) and served same-origin; a production build was checked
to confirm the pages make no off-origin request.

## 2026-09-18 — The identity is "Transcript", and the design plans for one to eight speakers (#166, #195, #168)

**Owner decisions, asked after three identity directions were drafted and shown
side by side** (canvas <https://claude.ai/artifact/J6q24Y6zYFw9FT22tmzGbT>;
palette, typeface, mark, wordmark lock-ups, favicon test and measured contrast
for each). The three were A "Instrument" (graphite, IBM Plex, cyan/amber/focus
split), B "Two voices" (plum-charcoal, Space Grotesk, a violet-and-coral pair
that doubles as the speaker system) and C "Transcript".

- **The identity is direction C, "Transcript".** Paper and ink: a warm paper
  page with true ink text, Source Serif 4 for the words the product produces,
  IBM Plex Sans for the interface and IBM Plex Mono for machine strings, one
  forest green that means "act", one red that means "capturing", and rules and
  indents instead of cards. The mark is four transcript turns, alternately
  indented. It ships in two modes: **paper** for `speechrelay-www` and
  `speechrelay-docs`, **ink** for `speechrelay-play` and `speechrelay-control`.
  This supersedes the dark-navy palette in `speechrelay-www/src/design/
  tokens.css` and its four vendored copies. The orchestrator recommended B; the
  owner chose C.
- **The design plans for one to eight speakers per audio, not two.** The owner
  said a future release carries one to eight speakers in a single audio, so
  nothing in the identity may encode two. Consequences, applied before anything
  lands: the speaker set is **eight** colours in each mode, every one measured
  at AA (paper 5.6:1 to 8.1:1, ink 7.3:1 to 8.6:1 on the page); the mark's four
  strokes are turns, not speakers; beyond eight the set repeats and the
  speaker's name carries the identification alone. Eight hues cannot be told
  apart at a glance, so every turn keeps its name in the margin and its coloured
  rule — colour narrows the search, the name settles it.
  This is a **design** constraint recorded now. It changes no product claim: the
  playground still runs `mt_asr` with two speakers, the contract still counts
  `auto` as four Sortformer slots, and no page may say otherwise until a release
  makes it true.
- **The typeface** is settled with the direction, under the 2026-09-18
  open-licence rule: Source Serif 4, IBM Plex Sans and IBM Plex Mono, all SIL
  Open Font License, committed to `speechrelay-www` and served same-origin. The
  canvas pulls them from Google Fonts for the specimen only; the product never
  does.

Rejected: A (the safest, but the owner's complaint was that the sites look too
plain and A reads as the same product set properly); B (the orchestrator's
recommendation — most distinctive at no extra build cost, but consumer-brand in
feel, and its two-colour device would have had to be rebuilt the moment eight
speakers arrived); a four-colour speaker set (it would have encoded a limit the
product is about to outgrow).

Known cost, accepted: two full modes means every page is reviewed twice, at
375, 768 and 1440px.

## 2026-09-18 — API keys wait for the API, docs search waits for more pages, and identity comes next (#190, #194, #166, #195, #168)

**Owner decisions, asked at the end of the account-journey session, after a
second design and UX audit (four Codex `gpt-5.6-luna` lanes with web search).**

- **#190: while the API is not open, the dashboard does not offer API key
  issuance.** The keys panel is replaced by "API access isn't open yet" and a
  waitlist link, and the key route refuses issuance for an organization without
  API access, server-side. Nothing on screen offers what the product cannot do.
- **#194: the docs site gets no search yet.** Ten pages are served by grouped
  navigation and section links (#121, #122, #181); revisit at about 25 pages.
  This keeps `speechrelay-docs/AGENTS.md`'s "search is not built" rule.
- **The next session is the visual identity**: #168's principles, then three
  directions for #166 (typeface and palette) and #195 (logo mark and wordmark),
  shown to the owner as screenshots or a design canvas for a pick. The owner
  said the sites, fonts, sign-in page and dashboard look too simple; the audit
  found the cause is an unchosen identity, not the page structure.
- **Every UI or UX task uses the design skills that fit it** (owner, in
  session): `frontend-design`, `design` for options the owner picks between,
  `dataviz` for charts, and `svg-design` from `tryopendata/skills` for logos and
  icons. Each issue names its skills; a visual change is not done until it has
  been seen in screenshots at 375, 768 and 1440px. Recorded in the workspace
  `AGENTS.md`.

Rejected: keeping a working "Issue key" form while the API is closed (a
credential no one can use); building docs search now (code for a problem ten
pages do not have); doing #183's account deletion before the identity (the
owner's complaint is what the product looks like, and #183 is unblocked either
way).

## 2026-09-18 — A self-hosted open-licence typeface is allowed; the account journey goes first (#166, #113, #163, #123, #171)

**Owner decisions, asked at the end of the playground transcript session, after
the owner said the sites, the fonts, the sign-in page and the dashboard look too
simple and that sign-out and past recordings are hard to find.**

- **Fonts.** The sites may use a self-hosted typeface under an open licence
  (for example the SIL Open Font License), with the font files committed to the
  repository and served from each site's own origin. This supersedes "No web
  font is loaded" under "The design system is vendored in all five front ends
  (#100)". Still forbidden: Google Fonts, `next/font/google`, any font CDN or
  any other third-party request. The typeface itself is proposed in #166's
  identity directions and approved by the owner with them.
- **Order.** The next session takes the sign-in to dashboard to sign-out
  journey in `speechrelay-control`: #163 (sign-in page), #123 (dashboard shell),
  #171 (account menu and sign-out). The visual identity drafts for #166 follow.

Rejected: keeping the system font stack only (the owner finds the result too
plain); drafting the identity first (the account journey is unblocked and is
where the owner got lost).

A design audit the owner requested (Codex `gpt-5.6-luna`, reviewed by the
orchestrator) filed #171–#182 the same day.

**Dashboard account decisions (#171, #183), asked the same day:**

- Signing out of the dashboard lands on the app's own branded sign-in page
  (#163) with a signed-out message, not on the marketing homepage.
- The account menu shows the display name and sign-in provider only, matching
  the playground (#170); the email is not shown.
- Full self-serve account deletion is built now, in settings, filed as #183. It
  follows "Account deletion keeps the anti-abuse ledger" and its binding
  ordering rule; it does not wait for #99's release, though real blob deletion
  is proven only in #107.

Rejected: landing on the marketing homepage (a longer way back in); showing the
email (differs from the playground and puts it on screen); explaining deletion
and routing requests to email until storage ships (the owner wants it
self-serve now).

## 2026-09-17 — The at-capacity copy sets no timeframe, and nothing promises a wait (#139)

**Owner decision, asked at the end of the playground front-door session.**

- The playground's at-capacity state drops "Please try again in a few minutes".
  It says plainly that all sessions are busy, that this session was not started
  and that capacity is limited, with no timeframe, for example: "All sessions
  are busy right now, so this session was not started. Capacity is limited;
  please try again later." This supersedes the "honest alternative" wording
  recorded under "At capacity, free users are asked to wait; paid users get
  priority", together with the play content-policy test that pins it as
  owner-approved.
- The www homepage note stops saying a session "may wait". Nothing queues, so
  it says a session may be refused.
- The fleet-down copy is unchanged, and the at-capacity and fleet-down states
  stay distinguishable.

Rejected: keeping "a few minutes" (the fleet is started by hand and can stay
full for a day, so the promise can be false); deferring #139 (it only removes
promises the product cannot keep).

## 2026-09-17 — A refused playground session is free; the owner checks signed-in flows live (#154, #129, #130)

**Owner decisions, asked at the end of the page-metadata session.**

- **#154: a playground attempt the fleet refuses before any audio is
  transcribed does not use up one of the account's free sessions.** A grant
  whose `playground_grants` row settles at zero audio within its token lifetime
  does not count toward the daily limit, and the release happens in the
  existing ledger reconciliation (`reconcileLedger`), not in a second code path.
  A session that transcribes audio still costs exactly one grant, and a user at
  the limit still cannot get another token by reloading or opening a tab (#87's
  property). The issue's other requirements stand regardless: no token is
  requested when the fleet probe already says down, and repeated presses are
  bounded.
- **#129 and #130 (and #170, which shares their signed-in check): the owner does
  the signed-in live check.** The orchestrator verifies signed-out states live
  and signed-in states with the e2e fixtures, then hands the owner a short
  signed-in click-through script at the end of that session; the issues close
  on the owner's result, not on fixtures alone.

Rejected: charging refused attempts and disclosing it (the fleet is usually
stopped, so visitors would lose sessions without hearing a word); leaving the
signed-in checks for #107's release verification (it would hold three
front-door fixes in review behind a release the owner is holding).

## 2026-09-17 — The agent enables Dependabot; the playground's landing page is indexable (#137, #145)

**Owner decisions, asked at the end of the dependency-advisory session.**

- **#137: the orchestrator may enable Dependabot alerts and Dependabot security
  updates** in the five front-end repositories through the GitHub API. This
  supersedes "the owner enables Dependabot security updates" in the entry below.
  The grant covers those two free, reversible repository settings only, not
  other repository or organization settings. Done the same day: both settings
  return enabled in all five repositories.
- **#145: `play.speechrelay.online` allows crawling of its landing page `/` and
  disallows every other path**, with no sitemap on play. People searching for the
  playground can find it; API and auth paths stay out of search results.

Rejected: the owner toggling Dependabot by hand (it kept #137 blocked for no
benefit); leaving Dependabot off (the weekly audit alone opens no fix);
disallowing all of play (it hides the one page meant to be found).

## 2026-09-17 — Dependency fixes push to `main`; the advisory audit runs weekly (#124, #137)

**Owner decisions, asked at the end of the workspace-migration session.**

- **#124 and #136 land by pushing reviewed commits to `main`**, after each
  repository's checks pass, not through one pull request per repository as the
  issue text said. The standing push permission (2026-09-15) applies unchanged;
  a push to a front end deploys it, which is the point for a live advisory.
- **#137's advisory audit runs on push, on pull request, and weekly**, not
  daily. `pnpm audit --audit-level=high` still fails on high or critical. The
  weekly schedule keeps metered GitHub Actions minutes low on the five private
  repositories while catching a new advisory against untouched code within a
  week.
- **The owner enables Dependabot security updates** in the five front-end
  repositories; that setting is the owner's. The workflow half of #137 can land
  without it.

Rejected: a daily schedule (more Actions minutes for a one-day gain); push and
pull request only (an advisory on untouched code would wait for the next push).

## 2026-09-17 — The session workflow moves to its own workspace repository

**Owner decision, taken in session.** The session workflow governs six
repositories, so it no longer lives in this one. `/home3/adnan/repos/SpeechRelay`
is now the private repository `adnan-azmat/speechrelay-workspace`, with the six
checkouts ignored inside it.

- One paste prompt, in the workspace `README.md`, starts every session.
- Sessions run one at a time. Each session does the 2–5 tasks the handoff names,
  chooses the next session's related tasks, asks the owner only what would block
  them, and rewrites `docs/HANDOFF.md` in the workspace.
- `docs/SESSION_PROMPT.md`, `docs/DELEGATION.md`, `tests/test_session_prompt.py`,
  the `docs-handoff` agent and the `delegating-lanes` skill moved there. The old
  prompt is archived verbatim at `docs/archive/SESSION_PROMPT-2026-09-17.md` in
  the workspace. Its still-true rules are in the workspace's `docs/STANDING.md`
  and `docs/LESSONS.md`, and this repository's traps are in `AGENTS.md`.
- This file stays here and remains the one decisions record for every
  repository, because backend code, the Dockerfile, Slurm jobs and CI cite it.
- The issue queue stays at `adnan-azmat/speechrelay`, so no issue number changes.
- Pushing reviewed commits to `main` extends to the workspace repository.
- Rejected: pre-planned batches of issues (the session before decides the next
  session's work); moving the issue queue (renumbering breaks every reference);
  splitting this file (agents would have to guess which record to write).

Design: `docs/specs/2026-09-17-workspace-repo-design.md` in the workspace.

## 2026-09-07 — GitHub branch protection is not enabled

Recorded retroactively on 2026-09-17 from the session prompt, where it was
listed among decisions already made. Enabling branch protection on these private
repositories returns 403: it needs a paid GitHub plan. The owner accepted this;
CI runs on every push instead. Do not spend money to fix it.

## 2026-09-07 — The playground does not reconnect by itself (#88)

Recorded retroactively on 2026-09-17 from the session prompt. After an abnormal
close, "Try again" calls `reset()` back to idle, and a new capture needs a fresh
"Start microphone" gesture: two clicks, not one. The playground must not start
reconnecting on its own.

## 2026-09-07 — TS accuracy on AMD also failed, and #59 closed on completeness

Recorded retroactively on 2026-09-17 from the session prompt; the MT half has
its own entry (2026-08-24). MT and TS accuracy on AMD were both measured and
both arms failed non-inferiority (MT +0.173 pp, TS +0.274 pp against a +0.10 pp
rule; `docs/ACCURACY.md` §9d). #59 is closed because the measurement and the
record are complete, not because the answer was good. `docs/DEPLOYMENT.md` §9
says MT and TS output on AMD may not be advertised, quoted or sold as
accuracy-validated, and every serving host is AMD. The 9.875% wrong-speaker TS
lock rate is a property of the model, not the host: every locking metric is
bit-identical across Intel and AMD.

## 2026-09-17 — #107 is held at the owner's request; there is no ready queue work

Owner decision at the end of the #43-activation session. #43's publish-by-digest
path is now proven (run `35129930875`, source `c2dc37e`), the live queue again
has **no `status:ready` issue**, and every other open item is in review or
owner-gated. Asked what the next session should take, the owner chose to **hold
#107** — the release path (legal-draft edit, Neon migrations `0007`–`0012` on
production, #87 rollout, signed-in browser verification) — until the owner says
to start it.

The orchestrator does not begin the release, migrate production or expose
anything. The next session re-verifies the queue and CI, keeps the handoff true
and waits.

## 2026-09-17 — #43: the owner authorizes the orchestrator to run the activation script

Owner decision, asked when the queue still had no `status:ready` issue and the
host was found to have an **active Azure CLI login** that can list Entra apps
and see `speechrelayacr` — so the earlier premise that the sandbox blocks
identity creation no longer held. No app named
`speechrelay-github-oidc-publish` existed and the three repository variables
were unset.

The owner chose that the **orchestrator runs `scripts/create_publish_identity.sh`**
and then dispatches the already-drafted manual publish job
(`dicon_serve` `740dd0a`, `workflow_dispatch` with `publish=true`) once, recording
the first digest receipt. This supersedes only the execution clause of the
2026-09-17 entry below ("the owner runs it"); the earlier design decision — a
reviewed script rather than a portal-only runbook — stands.

The script creates a least-privilege Entra app with **no stored secret**, one
GitHub OIDC federated credential for this repository's `main`, and **AcrPush**
on `speechrelayacr`, then sets `AZURE_ACR_CLIENT_ID`, `AZURE_TENANT_ID` and
`AZURE_SUBSCRIPTION_ID` as repository variables without printing any id. It
deploys nothing. The publish job publishes an image digest; a human still
deploys it, and no model or precision change skips the paired accuracy gate.

## 2026-09-17 — #43: the orchestrator prepares the activation script; the owner runs it

Owner decision, asked at the start of the session because #43 (the chosen next
path) is blocked on an Azure identity the orchestrator cannot create from its
sandbox and that did not exist yet: the three repository variables were unset,
so the drafted publish job could not run.

The owner chose that the orchestrator prepare a reviewed activation script
rather than only recording portal steps. `scripts/create_publish_identity.sh`
creates the Entra app (no client secret), the
`repo:adnan-azmat/speechrelay:ref:refs/heads/main` federated credential and
AcrPush on `speechrelayacr`, then sets `AZURE_ACR_CLIENT_ID`, `AZURE_TENANT_ID`
and `AZURE_SUBSCRIPTION_ID` as repository variables. It is idempotent and
refuses a federated credential whose subject has drifted. **The owner runs it
once**, logged in to Azure and to GitHub; the sandbox blocks identity creation,
so the orchestrator cannot run it.

Nothing was deployed and no cloud resource changed. #43 stays `status:blocked` +
`needs-owner` until the owner runs the script; the next orchestrator action is
then to dispatch the drafted publish job (`dicon_serve` `740dd0a`) once and
record the first digest receipt.

## 2026-09-16 — #43 is the next session's path, not #107

Owner decision at the end of the docs-audit session, when the queue had no
`status:ready` issue left and the only remaining work was owner-gated.

**The owner chose to create the #43 publishing identity. The next session
therefore prepares and runs #43 activation:** once the identity and repository
variables exist, the orchestrator runs the already-drafted manual publish job
(`dicon_serve` `740dd0a`) once and records a real digest receipt. The
alternative — starting #107's release path (legal edit, production Neon
migrations `0007`–`0012`, signed-in browser verification) — is deferred; it
stays owner-gated and needs explicit authorization for production changes.

**Still required before the pipeline can run** (the same list as the #43 entry
above): the app registration, the repository federated credential with subject
`repo:adnan-azmat/speechrelay:ref:refs/heads/main`, **AcrPush** on
`speechrelayacr`, and the repository variables `AZURE_ACR_CLIENT_ID`,
`AZURE_TENANT_ID` and `AZURE_SUBSCRIPTION_ID`. #43 stays `status:blocked` +
`needs-owner` until the identity exists. No credential value is asked for or
printed.

## 2026-09-16 — #73: an address-less caller stays fail-closed

Owner decision, asked during the rate-limiter review that closed #73.

`speechrelay-control`'s shared limiter (option 2: a salted, per-bucket hash in a
dedicated one-hour table) refuses a request that carries neither
`x-forwarded-for` nor `x-real-ip`, and logs `rate_limit.client_address_missing`
once. The alternative — collapsing address-less callers into one shared bucket
with a much larger limit — was rejected.

**Why fail-closed:** the limiter now guards `/api/playground/attempts`, an
unauthenticated write with no other gate, and Vercel always sets a forwarding
header. Its absence means a host or configuration failure, so refusing is the
safe default. `playground_attempts` itself stays anonymous; the salted hash lives
only in the rate-limit table.

## 2026-09-16 — #43: CI publishes the worker image to ACR via a federated identity

Owner decision, asked because GitHub Actions has no Azure credential today.

CI will build the worker image and publish it **by digest** to
`speechrelayacr.azurecr.io`, authenticating with an Azure app that holds
**AcrPush** on the registry and a **GitHub OIDC federated credential**. No
stored secret is placed in GitHub. Deployment stays manual (the 2026-09-06
decision): CI publishes, a human deploys the digest and checks compatibility
(#87/#107).

**Owner action required before the pipeline can run:** create or authorise the
app registration, the federated credential for this repository, and the AcrPush
role assignment. The workflow YAML can be prepared offline meanwhile; it cannot
be proven until the identity exists.

**Trigger (owner, 2026-09-16):** publishing stays **manual**. The publish job
runs only on `workflow_dispatch` with `publish=true`, never on push. That avoids
ACR Task minutes on every push and keeps a missing or broken identity from
turning `main`'s CI red. Expected workflow subject for the federated
credential: `repo:adnan-azmat/speechrelay:ref:refs/heads/main`.

## 2026-09-16 — #32/#35: the standing push covers non-legal copy only

Owner decision, asked while #35's documentation copy was being published.

Pushing `main` in `speechrelay-docs` and `speechrelay-www` is a live publication
(Vercel auto-deploys). The standing push-to-main permission covers ordinary
documentation and marketing copy. The legal documents (`/privacy`, `/terms`,
`/dpa`) remain owner-gated: their wording is published only after the owner
edits and approves it. Nothing here changes the boundary for cloud deployment,
public exposure or spending.

## 2026-09-16 — #112: the causal voice check fails; the build is stopped

Outcome of the owner's decision to test the early-decision cosine before
building.

`docs/ACCURACY.md` §9k: at the lock the cosine is flat (correct and absent
overlap, and about half the trials have no embeddable slot audio yet); lock +3 s
and +5 s separate on NOTSOFAR but keep **0/3** correct on AMI at the same
threshold. The §9j reduction depends on accumulated meeting audio and does not
carry to a causal gate.

**Outcome (owner, 2026-09-16): stop the build, and close #112 as
measured/no-build.** No serving default moved; TS stays unexposed. The
wrong-lock and absent-accept rates remain as measured in §9g (17.5% / 28.6% and
87.5% / 90.0%). A future attempt (accumulate audio longer before locking, a
different embedding, or slot assignment) is a new issue with fresh acceptance
criteria.

## 2026-09-16 — #112: test the early-decision voice check offline before building

Owner decision, after the full-corpus measurement (§9j).

The full measurement showed the whole-meeting TitaNet enrollment-to-primed-slot
cosine removes about 60% of wrong locks and 75–100% of absent accepts for about
5–8% of correct locks on both corpora. The open question is whether the check
still separates when it must decide **early**, at the lock (~1–2 s), with far
less audio — the measured score used the whole meeting.

**Decision (owner, 2026-09-16): test the early-decision (lock-time) cosine
offline on a small subset before any build.** The harness records it; if it
separates, build the causal gate; if not, stop. No serving change; TS stays
unexposed.

## 2026-09-16 — #112: the voice check survives the probe, reject-on-ambiguity is refuted

Owner decision, asked after the pooled probe.

The probe (`docs/ACCURACY.md` §9i; Slurm `11469`/`11470`, clean `b195274`, 28
present / 16 absent trials) measured both candidate mechanisms. The TitaNet
enrollment-to-primed-slot cosine separates correct locks (mean 0.529 NOTSOFAR,
0.403 AMI) from wrong locks and absent accepts (~0.22 / ~0.13). The Sortformer
cache profile is flat across all three classes (~0.70), and the
best-minus-second ambiguity margin is *inverted* (bad locks 0.22–0.25, correct
0.12), so a margin threshold removes correct locks first.

**Decision (owner, 2026-09-16): run the full AMI-SDM and NOTSOFAR corpora with
`--verify` before any build, highly parallelized, avoiding nodes 02/04/05/06/08.**
The probe is too small to set a production threshold. Reject-on-ambiguity is
refuted and is not rebuilt. No serving change; TS stays unexposed, and a gated
build still needs the owner's explicit go-ahead.

## 2026-09-16 — #112: measure both fix mechanisms on a small pooled meeting subset before building

Owner decision, asked at the close of the #112 diagnosis session.

The #112 diagnosis (`docs/ACCURACY.md` §9h) measured that about 40% of meeting
wrong locks are shared-slot ambiguity and ~60% lock another identity's slot,
while absent false accepts light a clean present speaker (primed-slot purity
0.78 AMI / 0.89 NOTSOFAR). A fix therefore needs two mechanisms: speaker
verification on the primed slot for the other-speaker locks and the absent
accepts, and reject-on-ambiguity for the shared-slot locks.

**Prior evidence is negative, so neither mechanism is adopted blind.** On
Libri2Mix, embedding matchers were already rejected: TitaNet mixture masks
23–50% identification, weighted WeSpeaker 59.4%, Sortformer-cache cosine 62.5%,
and ReDimNet2 B0/B1 23.3% at zero observed false accepts, with contaminated
causal slot audio as the stated bottleneck (`docs/ACCURACY.md` §9,
`docs/RESEARCH.md`). No meeting-domain verification measurement exists.

**Decision (owner, 2026-09-16): measure both mechanisms — speaker verification
on the primed slot and reject-on-ambiguity — on a very small probe set pooled
from different meeting datasets, review the metrics, and only then decide
whether either is worth building.** The probe is deliberately small rather than
a full per-corpus run: the point is to see whether the scores separate and
whether they transfer across corpora before spending on implementation. No
serving change; TS stays unexposed, and any threshold is calibrated on one
corpus and reported on another.

## 2026-09-16 — the TS admission gate is not the meeting-domain lever; `0.8 / 13` dropped

Owner decision, asked during the #78 session.

The 2026-09-15 decision recorded `0.8 / 13` as a **conditional target**, to be
adopted only if the real/meeting-domain admission curve supported it. The
2026-09-16 measurement (`docs/ACCURACY.md` §9g; one non-leaky harness on AMI-SDM
and NOTSOFAR ≤4-speaker) does not support it. On AMI-SDM the gate is inert:
`0.3 / 8` through `0.7 / 25` leave the correct/wrong counts unchanged (52 / 11)
and rejections at zero. On NOTSOFAR `0.8 / 13` removes 11 of 75 wrong locks for
one correct lock and twelve extra rejections. Absent false accepts stay at 62.5%
(AMI) / 62.9% (NOTSOFAR) even at `0.7 / 25`, because the failure is **slot
assignment** — the primed slot is genuinely active on the wrong speaker — not
low evidence.

**Decision:** drop the `0.8 / 13` target. The shared gate stays `0.5` / `13`
(`target_min_evidence_seconds = 1.0`); no production default changed, and TS
remains unexposed (the playground hard-codes `mt_asr`). The real fix path —
better slot assignment or a speaker-verification stage — is filed as its own
issue, and #78 is closed with the measurement and this decision recorded.

## 2026-09-15 — reusable kickoff and owner decisions at session closeout

The owner confirmed the existing launch scope: free sign-in playground with
audio/transcript history and reviewed legal pages; paid API opens later.

The owner wants to paste the same kickoff in each new coding-agent chat.
Each session reads and maintains docs/SESSION_PROMPT.md and the central GitHub
queue, completes a bounded task, and prepares the next session's starting point.
Before the final handoff it checks the next task for blockers and asks any
necessary owner questions with a recommended option and reason. Once answered,
the session records the decision here and in the affected issue and updates the
handoff. No unanswered recommendation is treated as an accepted decision.

Routine engineering choices stay with the agent. No questions are required
when the next task is already ready. Pending answers must not prevent saving
an honest interim handoff and identifying independent work. Local commits of
completed scoped work and the handoff are part of this workflow; public
exposure, deployment, legal publication, spending and pushes keep their existing
approval boundaries. This does not schedule or automatically start agents.

The stable kickoff and full procedure live in docs/SESSION_PROMPT.md; do not
create another backlog or require the owner to transfer changing summaries.

The owner additionally requires agent independence: any coding agent may run
this session and a different agent the next. The durable state is plain
Markdown, GitHub issues, git and verification records. No specific model,
provider-specific memory, plugin, or subagent mechanism is required. Delegation
is optional; a single agent may implement and then review/verify in a separate
pass, without representing self-review as independent review. Tool-specific
routing remains optional guidance in docs/DELEGATION.md.

### Pushing reviewed commits (owner, 2026-09-15, asked during #102)

The owner chose to make pushing a standing permission. After the orchestrator
has reviewed and verified completed scoped work and committed it with explicit
paths, it may push those commits to `main` in the six SpeechRelay repositories
and must then confirm the remote result and CI. The owner was told a push to a
front end can trigger a Vercel production deploy of that reviewed code, and
accepted that.

This does not cover: publishing legal or policy wording (`speechrelay-www`
auto-deploys, so a legal-page change still needs the owner's approval of the
exact wording), issuing `store_content`, raising the ingress tier or other
public exposure, creating or changing cloud resources, or spending. Pushing
unrelated or unreviewed work is not covered.

### Session size and question timing (owner, 2026-09-15, during #103)

Each handoff names **2 to 5 tasks** for the next session, fewer when they are
complex and more when they are small. Once the session's work is done, and
before the final handoff, the agent asks the questions, clarifications and
decisions that would block those tasks, each with a recommended option. The
existing rules still apply: an unanswered question stays pending, and routine
engineering choices are not questions.

### Retention is enforced by one daily Vercel Cron (owner, 2026-09-15, for #106)

The owner approved the proposal on #106: one cron entry in the existing
`speechrelay-app` Vercel project (Hobby, once a day, no plan change and no new
cloud resource) calls a control-plane route that refuses requests without
`Authorization: Bearer $CRON_SECRET`. Each run retries pending
`content_deletions` for all owners and records deletion intents and tombstones
for content past its current effective expiry, including unsynced blobs and
content under an Off setting, then deletes through the #104 intent path. It is
at-least-once and idempotent; physical deletion lands within about 24–48 hours
of expiry, with the Azure lifecycle rules as the tier backstop. The owner sets
`CRON_SECRET` in Vercel; the value is never shared in chat or issues. Pushing
the reviewed cron entry to `main` is covered by the push permission above. This
supersedes, for retention enforcement only, the older "sync on view, no cron"
note, which was about ingestion.

### Retention sweep bounds and timing (#106, 2026-09-15)

Engineering decision within the owner-approved cron. `runRetentionSweep`
(speechrelay-control `9af8aa0`) hides and records intents for every expired
`stored_sessions` row and for unsynced blob directories in tiers longer than an
owner's current retention, then deletes through the #104 intent path. Each run
is bounded to 200 expired rows, 200 owners, 100 intents and a 50-second budget;
a single-row cursor (`content_sweep_state`) rotates owners so the cap cannot
starve them, and a scan error resumes at the failed owner. Off is expired even
when `started_at` is ahead of the clock. Content is hidden immediately and
physically deleted on the next daily run (about 24 hours); an intent completes
only after the 24-hour late-upload settle window, so completion is about 24–48
hours. The Azure lifecycle rules remain the tier backstop, not exact-time
evidence. Migration `0012` adds the cursor; the live store path is unproven
until #107.

### #108 browser review happens during #107 (owner, 2026-09-15)

The browser review of the history and retention UI (narrow viewport, keyboard
focus, long transcripts) is done during #107's signed-in release verification,
not with new local tooling. #108 stays in review until then.

### Audio download is a 60-second user delegation SAS redirect (#105, 2026-09-15)

Engineering decision within #105's constraints (speechrelay-control
`0f1d628`). After authorization, visibility, tombstone and `content_deletions`
checks, and after rebuilding the expected blob path from the row's owner, the
control plane signs a user delegation SAS (its service principal has
`Storage Blob Delegator`) for that single blob: read only, HTTPS only, 60-second
expiry, attachment disposition. The route answers 303 with `no-store` and
`no-referrer`; audio is never proxied and the URL is never logged. **An issued
URL stays valid until it expires, unless the blob is deleted first.** The live
Azure signing path is unproven until #107.

### Account-content erasure covers playground history only (owner, 2026-09-15, for #104)

When a user erases their account content, every playground grant key prefix
for their OAuth account is erased, including sessions never viewed. API project
content stays with the organization, even when the user is its only member, and
is removed by project deletion or retention.

### Tests and code style (owner, 2026-09-15, during #103)

Add tests where they are necessary: for real behaviour and real failure modes,
not for every line. Tests should be neither verbose nor too narrow; do not add a
test that only restates what another test or a framework guarantee already
covers. Code and tests are concise, correct, clean and easy to read, following
good practice, with no bloat.

### Storage ownership follows a surface scope, not project_id (#103, 2026-09-15)

Engineering decision within #103's constraints. Playground keys keep their
organization's Playground `project_id` for usage attribution, so project_id
cannot decide storage ownership. The control plane issues
`surface_playground` in playground key scopes. The worker reads it from the
verified key record, writes `surface` into the manifest (schema 2), and ships
playground content under the key id. The control sync requires the manifest
surface to match the prefix it listed and stores playground rows without a
project. A manifest with no surface is never materialised. This supersedes, for
playground content, the older note below that blobs partition by `project_id`
first.

### Physical content deletion is a durable, retried intent (#104, 2026-09-15)

Engineering decision within #104's constraints; it supersedes the older note
below that deletion only clears the blob path. `speechrelay-control` writes a
`content_deletions` row (owner = playground key id or project id, plus a session
id, or `''` for a whole key prefix) in the same transaction that tombstones the
`stored_sessions` rows, before any Azure call. Each pass deletes every blob
under that owner/session in all three tiers, manifest first. A row completes
only when a pass at or after `settle_after` (later of request time and the
latest grant expiry, plus 24 hours for late worker uploads) finds nothing left.
Migration `0011` backfills intents for sessions soft-deleted earlier.

Account-content erasure keeps `playground_grants`: they are the per-grant
allowance accounting behind the durable free-allowance ledger and the ownership
record that late-upload cleanup needs. Sync never lists an erased key again and
re-checks the erasure under the grant row lock before inserting. Passes run on
the delete/erasure request and on each history sync for that user; cleanup that
does not depend on visits is #106. The live Azure client path
(`listBlobsFlat`, `deleteIfExists`) is untested against real storage until the
release proof.

### The TS evidence gate is one definition: rolling 13-in-26 (#111, 2026-09-15)

The canonical production target-speaker admission gate is a hard `0.5`
threshold and `ceil(min_seconds * 12.5)` active frames in a rolling
double-length window, defined once in `dicon_serve/service/target_evidence.py`.
At the default `target_min_evidence_seconds = 1.0` that is **13 active frames
in a rolling 26-frame window (1.04 s)**, which is what `docs/API.md` and
`docs/ACCURACY.md` §9 already described. The live engine had truncated `12.5`
to 12 frames and the accuracy harness counted cumulatively with no window; both
now call the shared module, as does `scripts/sweep_ts_operating_point.py` and
the §9 prefill screen.

Recomputed on the 3000 recorded traces from job `11247`, the canonical gate
admits 1900 correct / 224 wrong / 276 rejected / 2 absent false accepts, versus
the harness's cumulative-13 (1902 / 237 / 261 / 2) and the engine's old
12-in-24 (1902 / 236 / 262 / 2). The canonical gate's wrong-speaker lock rate
is **9.33%**, not the published 9.875%; the 9.875% in §§9c–9e is the recorded
cumulative-gate run. cpWER under the canonical gate is not re-measured and
needs a new gate-eligible run. No production gate value moved:
`target_min_evidence_seconds` stays `1.0`; choosing another operating point
remains the owner's decision.

### The real-domain TS admission measurement uses both corpora (#78, owner, 2026-09-15)

The owner chose one harness that measures the target-speaker admission curve on
**both** AMI-SDM and NOTSOFAR ≤4-speaker and reports the curve per corpus,
rather than nominating one corpus as the real-domain reference. Enrollment must
be non-leaky (a different recording by the same target speaker) and
target-absent trials use a speaker absent from the meeting. This is the
measurement #78 needs before any adoption of `0.8 / 13`; the Libri2Mix-max curve
does not transfer.

### Re-measure the canonical-gate Libri2Mix cpWER (owner, 2026-09-15, for #111/#78)

#111 changed the accuracy harness's gate from cumulative-13 to the canonical
rolling 13-in-26, so the published Libri2Mix cpWER was measured under the old
gate. The owner chose to re-run the gate-eligible Slurm job on the canonical
harness now, rather than defer to the #78 meeting run, so the production-gate
cpWER and admission counts are recorded for the historical corpus too. This is
a standing-permission Slurm submission; it neither deploys nor spends cloud
money.

Read this before changing a default. Several settings that look free are not,
and several obvious ideas were measured and rejected. Each entry says what was
tried, what it measured, and the verdict.

Owner-level product and programme decisions — storage target, market, what has
been deferred and what may not be quoted — are at the **end of this file**,
under *Owner decisions*. They are durable and they bind the same way.

---

## Adopted

### Consumption accounting raises on ETag exhaustion (SR-102, #70, 2026-08-29)

`TableKeyStore._add_consumption` retries ETag-conditional updates at most five
times, then raises; a backend supplying no ETag also raises rather than taking
an unconditional-write fallback. Reinserting that fallback lost **68 of 78
seconds** under 12-way concurrency. The 2026-08-29 real-Azure run confirmed
the race on Azure itself: its deliberately unconditional writer lost **14.0 s
of 19.5 s**, while four store instances making 12 concurrent calls preserved
the exact 19.5 s with ETags. REPLACE was also **observed** to preserve accrued
state, rather than merely assumed to. This was one process on one host, not a
fleet or load test. `Scheduler._write_usage` already catches and logs
`usage_write_failed`, so raising cannot fail a session; silently dropping
billed audio was the worse failure mode.

### Issued-key store defaults
Issued tokens use a 160-bit random secret, verified with SHA-256 plus a per-key salt. A slow KDF was rejected: these are high-entropy generated secrets, and its CPU cost would compete with inference. Verification caches for 5 s to bound revocation delay, while `last_used_at` is coalesced for 60 s to keep storage writes off the request path.

### Batch ready speaker rows into one encoder pass
`batched=True`. A streaming step is dominated by fixed per-step cost, so the
first speaker costs ~152 ms and each additional one 10–20 ms. Sequential
per-speaker streamers pay the fixed cost N times.
The original fp32 within-session test was **1.45x faster, bit-exact (WER 0.0000,
identical word timings), and lower memory**. The cross-session scheduler keeps
caches, hypotheses, timestamps and enrollment state per row and packs them only
for the encoder call.

One qualification was found during service validation on 2026-08-05. The fp32
staggered-session control remained transcript-identical, but the prequantized
dynamic-int8 path did not: PyTorch selects dynamic activation quantization
parameters over the current batched tensor, so another row can alter rounding.
This is cohort-dependent numerics, not cache leakage. Full 2,620-cut paired
gates then tested forward ceilings 2, 4, 8, and 16 with aligned and staggered
arrival. Only ceiling 2 passed the predeclared +0.10 pp non-inferiority rule
(worst 95% upper bound +0.059 pp); ceilings 4/8/16 failed with worst upper
bounds +0.245/+0.110/+0.225 pp. Decision: keep cross-session batching, but cap
each dynamic-int8 forward at two rows independently of the 16-row admission
budget. Do not widen it from a throughput benchmark alone.

### int8 dynamic quantization, per channel, on the ASR only
`quantize_asr=True`. 1.37x faster; **+0.04 pp cpWER** end to end over 25,736
reference words. Per-*tensor* int8 is slightly faster still and costs +0.37 pp —
the wrong trade, which is why `per_channel=True` is not configurable.
The RNNT decoder and joint stay fp32: they are tiny and sit inside the greedy
decode loop, so quantizing them saves nothing and puts error where it compounds.

### Diarizer cadence 12:4 instead of NVIDIA's 6:7
A diarizer step costs ~135 ms regardless of how much audio it covers, so the
shipped 6-frame chunk pays 2.1 steps per audio second.
**RTF 0.278 → 0.167 for +0.24 s latency — and better DER** (AMI 24.83% vs the
alternatives' 27.12% and 34.96%). Fastest *and* most accurate of the three
cadences tested.

### `malloc_trim(0)` after load
Restoring a `.nemo` deserializes the full fp32 state dict alongside the model;
glibc keeps the freed pages in its arenas forever. One call reclaims
**2.74 GB**. The largest memory win in the project, and it is three lines.

### FDDT fusion
The four FDDT branches are diagonal, so the mask distributes and the block folds
to one per-frame affine. **4.16x on the block**, ~1–4% end to end, max relative
max relative error 2.29e-07, transcripts byte-identical. The test checks a
numeric tolerance; it does not compute ULP distance.

### Pre-quantized load-fast artifact
Cold start **32.3 s → 18.7 s**, peak RSS **7.05 GB → 3.80 GB**. Loading
constructs the architecture on `meta` and materializes straight from the mmapped
checkpoint, so the trained fp32 Linear weights never exist in the serving
process.

### Gate short diarizer slots (`min_active_s = 1.0`)
In the baseline run, one spurious slot burned **0.136 RTF to emit zero words**.

### Enrollment precision: full per-channel int8 ASR

A paired 150-mixture Libri2Mix shard with oracle VAD and independent enrollment
utterances measured 12.692% cpWER for full int8 versus 12.385% for fp32
(+0.307 pp; paired-bootstrap 95% CI [−1.177, +1.779]). Int8 was 1.43x faster
and used 517 MB of model tensors versus 3,051 MB. Keeping enrollment FFNs fp32
measured 12.566%, used 920 MB, and was only 1.31x faster than fp32. The hybrid's
small apparent gain is inside the uncertainty and does not justify another
precision policy. Decision: fp32 Sortformer, full per-channel int8 ASR. The
packed enrollment attention Q/K/V and decoder/joint remain fp32 automatically.

### Cache the enrollment attention keys and values

The enrollment memory is constant for a session, but `nn.MultiheadAttention`
re-projects K and V from it on every call and cannot be handed precomputed
ones. `in_proj_weight` is also a bare `Parameter` rather than an `nn.Linear`,
so `quantize_dynamic` never saw it and that work ran fp32 inside an int8
encoder. Per step, eight blocks over a 12 s (~150 frame) memory at `d_model`
1024 is about **2.5 GMAC of fp32 recomputing a constant** — roughly 60% of all
enrollment cost and ~21% of the whole ASR step.

That static arithmetic predicts an enrolled row at 1.47x a mask-only row.
Two independent measurements say 1.50x: 39.4% vs 26.3% of 16 cores per session
(job `617833`), and 16 vs 24 rows at the 0.75 worst-step margin. Agreement
between an a-priori operation count and two measurements is why this was worth
changing rather than guessing at.

`project_memory` now projects once at enrollment and packs K and V as one
`(batch, frames, 2·d_model)` tensor per layer, so batch packing and time
padding are unchanged. It is a single `F.linear` over `in_proj_weight[d:]` —
exactly what `_in_projection_packed` computes — and
`test_enrollment_kv_cache_matches_multihead_attention` pins the whole attention
against `nn.MultiheadAttention` itself at `rtol=0, atol=0`. **Bit-identical**:
this is a speed change with no accuracy question to answer.

Cost: session enrollment state doubles, ~9.8 MB instead of ~4.9 MB.

**Measured (job `617862`), and the prediction was 3.4x too big.** This entry
originally predicted −23% session CPU. The paired run measured **−6.8%** at one
TS session, with ASR worst step −27.4% and ASR compute RTF −8.1%.

The operation count was sound; the thing it was compared against was not. The
1.50x figure is an **encoder batch-row** ratio and was used as if it were a
**session** ratio. Sortformer costs about as much as the ASR in this workload,
so an 8% cut to ASR compute cannot be 23% of a session. Full numbers, and the
noise floor that a single paired run leaves, are in
[`PERFORMANCE.md §8a`](PERFORMANCE.md#8a-the-enrollment-keyvalue-cache--and-a-prediction-that-was-3x-too-big).

Adopted anyway: it is bit-identical, directionally positive at every load, cuts
the worst ASR step by more than a quarter — which is what a streaming worker is
sized on — and costs ~5 MB of session state. It did **not** move the one-TS-
session admission limit.

Quantizing the attention projections was considered and rejected: once K/V are
cached, the remaining fp32 work is ~0.27 GMAC/step, so int8 would buy about 1%
and cost an accuracy gate.

### Target-speaker inference accuracy profile

The DiCoNe improvement campaign tested Sortformer posterior calibration and
RNNT blank calibration using paired held-out inference:

| condition | baseline | profile | result |
|---|---:|---:|---:|
| enrolled Libri2Mix, soft masks | 17.081 | 15.887 cpWER | −1.19 pp |
| enrolled Libri2Mix, blank bias 0.5 | 17.081 | 15.121 cpWER | −1.96 pp |
| enrolled Libri2Mix, both | 17.081 | **13.768 cpWER** | **−3.31 pp** |

The combined Libri2Mix gain has a 95% CI [−4.12, −2.53]. Soft passes clipped
posteriors to FDDT while slot selection remains a hard 0.5 threshold.

The target profile was then confirmed on the actual serving configuration:
fp32 `12:4` Sortformer + per-channel int8 ASR/enrollment, 150 paired Libri2Mix
mixtures. Hard/bias-0 scored 17.953%; soft/bias-0.5 scored 14.681%: **−3.272 pp**,
95% CI [−5.291, −1.410], with unchanged decode time. Decision: recommend
`soft + blank_bias=0.5` whenever target-speaker enrollment is supplied. Keep
hard/bias-0 as the broad-traffic baseline.

### Target slot: prefill Sortformer's arrival-order cache

The enrollment is processed before live audio to reserve its arrival-order slot;
only that slot may pass a 13-active-frame rolling 26-frame evidence gate and create an enrolled ASR
row. Job `617791` measured 32 present / eight absent non-leaky Libri2Mix
sessions: 29
correct locks, three explicit no-matches, zero wrong locks, and zero absent
accepts. Production target cpWER was 16.85% versus a 10.33% oracle-slot upper
bound. This conservative failure mode is adopted over returning another speaker.

Rejected matching alternatives were masked-audio TitaNet (23--50%
identification), weighted WeSpeaker (best 59.4% with 15.6%
misidentification), and native post-hoc cache cosine matching (62.5%
identification at zero observed FAR). They tried to recover identity from
already-overlapped mixture audio and added no production value.

### Meeting inference profile: hard masks plus blank bias 0.5

A paired `12:4` fp32-diarizer + int8-ASR sweep compared raw soft masks, blank
bias, their combination, and the historical gamma `0.7` setting on two AMI and
four NOTSOFAR sessions. Hard + bias `0.5` was best: tcpWER 28.817% → 28.341%
(−0.476 pp, 95% CI [−1.203, +0.195]) and cpWER 27.104% → 26.748% (−0.355 pp).
It improved both metrics on both corpora and had unchanged decode time. Raw
soft alone was a smaller −0.152 pp tcpWER; soft+bias was −0.209 pp.

Decision: use hard + bias `0.5` as the accuracy-oriented meeting profile. The
six-session interval crosses zero, so this is the best measured operating point
supported by consistent direction and prior blank-bias evidence, not a claim of
a confirmed meeting gain. The exact broad-traffic/reproduction default remains
hard + bias 0.

---

### Engine efficiency: reuse preprocessing, transfer ownership, contain flushes

Thirteen commits (`1f61188`..`0f5ee8d`). Mel preprocessing is now reused across
one `process()` catch-up instead of recomputed every round and once per speaker
row; the model owner transfers its freshly allocated tensors to the schedulers
instead of having them cloned; redundant finite scans are gone from the trusted
path; `inference_mode` covers the owner entry points; and enrollment stops
encoding after the last captured layer (it needs 0–7 of 24).

**CPU fell in 8 of 8 paired arm-measurements across two runs — roughly 1–6%.**
The magnitude varies about 4x between runs, so it is directional, not a point
estimate. Enrollment setup fell **0.9217 s → 0.7851 s (−14.8%)** in a paired TS
run. RSS could not be resolved: `rss_bytes_after` is a process high-water
reading, and baseline against itself moved −3.4% between runs.

Every commit is bit-exact. Four deterministic engine replays against the real
checkpoint were byte-identical to baseline (63 events, one digest), and the slow
tier passed on both worktrees (107 → 123). Tests 95 → 124.

Two correctness bugs matter more than the CPU. A final flush that exited with
work outstanding left `_finish_if_ready` returning early forever, so the session
never emitted `completed`. Fixing that by raising turned out to be too blunt:
`scheduler.py` treats any `process()` exception as owner-fatal and fails the
whole cohort. **Safety-limit exhaustion is reachable with valid input** — the
10,000 rounds are shared across resident work while ASR advances at most
`max_asr_batch_rows` per round — so `7b229b7` fails only the stuck session.

### The bottleneck is small-GEMM occupancy, not dispatch

An op-level profile of one streaming step (10,078 op calls, 113 distinct ops):
**62%** of self CPU is `addmm`/`mkldnn_convolution`/`bmm`/`mm` at 32–66% parallel
efficiency, `copy_` is 8.6%, and the pure-dispatch bucket
(`as_strided`/`empty`/`reshape`/`expand`, 207k calls) is **3%** and does not
scale at all. Whole step: **3.94x for 16x the cores.**

This is why quantization never helped in any runtime, why narrow workers win,
and why micro-op reduction has a 3% ceiling. The 32,900 `copy_` calls are
kernel plumbing — `addmm` 46.5%, `_to_copy` 24.3%, `clone` 19.9% — and only
**2.35%** is cache/FIFO movement, so there is no custom ring buffer to write.

### Pin whole cores in the process, before `import torch` (SR-014)

Three measured facts settled the shape of the worker-pinning fix. None of them
changed a default; they are recorded because each one is a trap that costs a
day to re-derive.

**1. Under `OMP_PROC_BIND=close`, `import torch` collapses the process affinity
mask to a single CPU, and the mask cannot be recovered afterwards.** Measured
directly on the cluster login node, 2026-08-21:

| environment | before `import torch` | after |
|---|---|---|
| `OMP_PROC_BIND=close OMP_PLACES=cores taskset -c 0-3` | `[0,1,2,3]` | **`[0]`** |
| `OMP_PROC_BIND` unset, `taskset -c 0-3` | `[0,1,2,3]` | `[0,1,2,3]` |

`docker/Dockerfile` bakes `OMP_PROC_BIND=close`, and
`dicon_serve/service/server.py` imports `dicon_serve.pipeline` — and therefore
torch — at module scope. So any pinning logic placed inside `server.main()`
would read an allowance of `{0}`, select one core, and configure a **1-core
worker**, which was measured at **28.36 s lag p99 with dropped connections**
(`AZURE_VALIDATION.md` §15). That is why the fix is a separate, torch-free
entry-point module (`dicon_serve/service/entrypoint.py`) that the
`dicon-serve-api` console script targets, and not a few lines inside
`server.main()`. It does not `exec`, so PID 1, `STOPSIGNAL SIGTERM`, uvicorn's
signal handlers and the 45 s drain are all unchanged.

This was **already known inside the scripts and never written down**:
`scripts/diagnose_asr_batch.py:422` carries a comment describing exactly this
behaviour and unions `/proc/self/task/*` affinities to work around it, and
`TROUBLESHOOTING.md` warned reporters about it. The design nearly walked
straight into the trap anyway, which is the argument for the entry.

Corollary, for anyone writing a checker: **do not gate on the union of
`/proc/<pid>/task/*` affinities.** An idle process has one thread, so the union
reads one CPU and the check false-fails. Gate on what the worker *reports*
(`/v1/metadata` → `model.config.threads`) plus the entrypoint's own decision
line.

**2. `lscpu` inside a container reports HOST topology and ignores the cgroup
cpuset.** Measured, Slurm job 2725: in a 2-CPU cgroup, `lscpu -p` still listed
**56 rows**, and `cloud-init.yaml`'s selector returned CPUs `0-15` — fourteen of
which the process may not touch. So the host-side `awk` selector could not
simply be lifted into the container. The allowance must come from
`os.sched_getaffinity`, which is cgroup- and `taskset`-aware; only the
*topology* comes from sysfs, keyed on `(physical_package_id, core_id)` — the
pair, because `core_id` is unique only within a package and would fold two real
cores into one on a dual-socket host.

The corollary runs the other way too: **`--cpuset-cpus` stays in the run
command**, and not as defence-in-depth. The entrypoint can narrow *within* its
allowance but cannot partition a host. With no cpuset, `sched_getaffinity`
inside every container returns every host CPU, and two co-located workers would
both select cores `0..W-1` and collide.

**3. `DICON_THREADS` stays the single width knob; no `DICON_CPU_CORES` was
added.** Every measured profile in this repository has threads == pinned whole
cores (2, 4, 8, 16), and `CONFIGURATION.md` §5 and `DEPLOYMENT.md` already
*require* them to agree. A second knob's only reachable effect would be to let
them disagree, which is the oversubscription failure mode. Deriving the pin
width from `DICON_THREADS` turns a documented rule into an enforced one, and
fixed a live latent bug on the way: `server.py` defaulted `threads` to **16**
regardless of what the process was actually allowed to run on.

Everything fails closed and names the numbers: fewer whole cores than
requested, fewer than 2 whole cores, or unreadable topology all abort.
`DICON_CPU_PIN=off` is the documented, non-silent bypass that reproduces the
old unpinned behaviour exactly.

**What is not established.** The SMT-collapsing branch of the selector is
exercised by `tests/test_cpuset.py` alone — every cluster `defq` node is SMT-off
and the AMD `Fasv6`/`Fasv7` SKUs ship SMT-disabled. `docker --cpuset-cpus` on
cgroup v2 remains unproven; rootless podman on this RHEL 8 cgroup-v1 cluster
cannot enforce it, so the smoke run exercises the identical code path with the
mask imposed by the Slurm step's own cgroup cpuset instead. And **the
performance question is not answered here**: a 32.79 s smoke clip cannot confirm
the latency profile is intact (invariant 4 — short and isolated measurements
lie). That belongs to SR-008's >= 120 s arms, run with this entrypoint in place.

### Ship the published AMD artifact — gated against Intel, not assumed equivalent
**The question (SR-070, issue #50): is the published AMD artifact
(`32e7ef59…`) non-inferior to the Intel one (`60b2ea76…`), on the CPU that
actually serves?** It was asked because `AZURE_VALIDATION.md` §5 saw the two
vendors produce different transcripts on one clip. **Verdict: yes, for the
single-speaker ASR path. Adopted; the artifact ships.**

The premise had to be repaired first. §5's original "AMD is materially worse"
compared the AMD run against the README block, which is a **runtime
`--nemo-path … --quantize`** run at commit `fc78e1a` — a different code path at
an older commit, not an artifact run. That comparison was **withdrawn**
(2026-08-21); it was a false alarm, and withdrawing it measured nothing. The
gate below is the measurement.

Both arms ran the identical protocol on the full 2,620-cut LibriSpeechMix
test-clean 1-mix corpus (cutset SHA-256 `a7f8fc81…`, 5.403 audio-hours, 53,116
reference words), `batch_rows 2`, 16 threads, shuffle seed `20260805`, blank
bias `0.5`, attention `[70,13]`, greedy RNNT, 10,000 bootstrap samples, margin
+0.10 pp.

* **A (baseline)** — Intel, Slurm job `2794`, `node02` Xeon Gold 6238R,
  `avx512_bf16 false`, baseline cpWER **2.6621%** (1,414 / 53,116).
* **B (candidate)** — AMD, `sr-amd-01` (`F16als_v6`, `centralindia`, EPYC 9V74
  Genoa, 16 physical cores SMT off), `avx512_bf16 true`, torch `2.6.0+cpu`,
  2.074 h wall, peak RSS 3.34 GB, **the published bytes**, `sha256sum -c
  SHA256SUMS` exit 0 on all 7 files before the run. Baseline cpWER **2.6828%**
  (1,425 / 53,116).

Paired across runs by `scripts/pair_accuracy_runs.py` (positive = AMD worse):

| arm | delta | 95% CI | gate |
|---|---:|---:|---|
| independent (rows = 1) | **+0.0207 pp** | [−0.0449, **+0.0823**] | pass |
| aligned (production, rows = 2) | +0.0094 pp | [−0.0516, +0.0727] | pass |
| stagger-4 | +0.0113 pp | [−0.0466, +0.0707] | pass |
| stagger-8 | +0.0113 pp | [−0.0470, +0.0702] | pass |

The composed serving configuration — Intel rows = 1 against AMD rows = 2 aligned,
both changes at once — was computed during review with the same tool and also
passes: **+0.0075 pp, CI [−0.0566, +0.0726]**.

**The divergence is real and symmetric.** In the headline arm, 160 of 2,620
texts differ (6.1%), 120 sessions are discordant in error count, AMD is 84 words
worse and 73 words better, net +11, and the **worst single session (−9 errors)
goes AMD's way**. On Intel alone, the batching divergence this project already
accepted is *larger*: 196 texts / 2,228 word events. So cross-vendor divergence
is the same order as an effect already shipped — which is the answer §5 was
missing.

**Three caveats travel with this verdict; quote none of the numbers without
them.**

1. **The gate bypasses the diarizer.** `scripts/diagnose_asr_batch.py:74-75`
   hard-codes an all-target STNO mask and `:168` rejects multi-speaker cuts.
   This is **single-speaker cpWER through the int8 ASR encoder + RNNT**. It says
   nothing about MT accuracy, TS accuracy, overlapped speech or Sortformer slot
   assignment on AMD — which is exactly where the §5 divergence sat. **SR-070
   closing does not mean MT/TS accuracy on AMD is validated.** That needs a
   multi-speaker reference corpus and a harness that runs the diarizer.
2. **It passes with 0.018 pp of margin — never write "comfortably".** The
   headline upper bound is +0.0823 against +0.10, 82% of the budget. Ceiling 2
   *passed* at +0.059 and ceiling 8 was *rejected* at +0.110 (see the batching
   entry above); this sits between them, on a variable — silicon — that was never
   in the margin's original scope.
3. **The honest N is 120, not 2,620**, and threads were **16 while production
   serves 2** (eight 2-core workers, SR-008). Whether cpWER moves with thread
   count is unmeasured.

Cost: RG `sr-amd-gate-rg` lived 2.484 h, ≈**$1.55** at the measured $0.6260/hr,
inside the approved $5; VM, resource group and the identity's role assignment
were deleted and independently verified gone. Evidence:
`.../asr_batch_accuracy/result-sr070-amd.json` and
`.../pair-2794-vs-sr070-amd.json`; tool and tests at commit `ee18251`; full
record `ACCURACY.md` §8.

**The standing rule is unchanged for the next change.** Dynamic-int8 activation
scales are cohort- and host-dependent, so a new CPU vendor, SKU or thread count
still needs this gate before it carries traffic. What changed is that *this*
artifact on *this* silicon has now been through it.

### Authentication is enforced in-process, not in a gateway (SR-020)

**The question (SR-020, issue #20): where does an unauthenticated request get
rejected?** The ticket title said "API gateway with authentication". **Verdict:
in the worker, and the ticket closed on that basis (2026-08-21, commit
`6970560`).**

The reasoning, in order:

1. **There is no proxy anywhere in this deployment.** uvicorn faces the NIC
   directly, so the worker *is* the edge; enforcing there satisfies "rejected at
   the edge" literally rather than by analogy.
2. **A gateway needs SR-087 answered first.** It would have to front N=2 workers
   on one 4-core VM, and `main.bicep` cannot yet express a two-worker layout —
   one port, one health signal per VM (SR-087, `P2`). A `P0` lock must not block
   on a `P2` topology question.
3. **It would cost a core.** 2 cores is the *measured* worker floor (SR-008); a
   gateway process on a 4-core host takes its budget out of the two workers that
   fit, so capacity pays for the same check twice.
4. **A managed front door is billable and blocked on SR-040.** No TLS exists yet
   (`main.bicep:136` is plain TCP/8000), and provisioning one is a cost decision
   the owner has not been asked for.

**This is not thrown away if a gateway later arrives.** In-worker auth becomes
defence in depth behind it: a gateway protects the fleet perimeter, the worker
still refuses anything that reaches it by another path — a same-host process, a
misconfigured NSG, a peer VM. The one interaction to get right at that point is
forwarded-header trust, which is why uvicorn's default of trusting `127.0.0.1`
for `X-Forwarded-*` is **off** unless an operator names peers explicitly.

**Scope, stated so nobody over-reads the closure: this is the fence, not the
lock.** `_authorize()` is still **one shared static secret** with no issuance,
rotation or revocation (SR-021, #21), there is **no supported way to deliver a
credential to a deployed host at all** (SR-092, #60 — a `P0` and a hard
precondition for opening TCP/8000), and there is no TLS (SR-040, #31). SR-020
closed as scoped rather than staying open pending credential delivery; that gap
is tracked as **#60** instead. **No port was opened and no NSG was touched.**

### Default bind is `127.0.0.1`, and a routable bind without a credential refuses to start

**Settled default, SR-020.** `DICON_HOST` defaulted to `0.0.0.0`
(`server.py:66`) while `_authorize()` was a complete no-op with
`DICON_AUTH_HEADER` unset. That combination fails **open**: every improvised
`docker run`, every new host, every forgotten flag published an unauthenticated
transcription service the moment a port reached it. The only thing standing
between the repo and that outcome was an NSG.

The default is now `127.0.0.1`, and `resolve_bind_host()` **raises before
`build_app_from_env()`** on any non-loopback address while no credential is
configured — so no model loads and no socket opens. Opening a port is now a
deliberate two-part act: `DICON_HOST=0.0.0.0` **and** `DICON_AUTH_HEADER`, in
the same change, or the worker will not start.

Three details that are part of the decision, not incidental:

- **The escape hatch `DICON_AUTH_DISABLED` is not named in the refusal text.**
  An error message that teaches its own bypass is the shortest path from
  "connection refused" to an open service. It logs an `error`-level event naming
  the condition on every start when used.
- **`auth_configured`** is exposed in `/v1/metadata` and as a metrics gauge, so
  "this worker is serving unauthenticated" is externally observable rather than
  something you infer from a config file.
- **`/docs`, `/redoc`, `/openapi.json` and `/docs/oauth2-redirect` now 404.**
  They had been serving the entire route surface — `/v1/admin/drain` included —
  to anonymous callers.

**Cost of the change: four in-tree recipes assumed the old default** and were
fixed in the same commit (`docker/Dockerfile` and `docker/README.md`'s
`-p 8000:8000`, `compose.yaml`, and `cloud-init.yaml`'s LB probe and `ExecStop`
drain). Expect any *new* recipe that publishes a port to need `DICON_HOST` set
explicitly — that is the intended friction, not a defect.

**Do not restore `0.0.0.0` as a default.** If a deployment needs a routable
bind, set it in that deployment together with a credential.

### Fix the RBAC ordering deadlock with a user-assigned identity deployed before the VMSS (SR-093, #61)

**The question: how does a role assignment exist before the resource it is
assigned to, when the assignment's own GUID and `principalId` are seeded from
that resource?** The deadlock, found 2026-08-22 by `sr-deploy-proof` (see the
2026-08-22 entry below): the three role assignments (blob reader, ACR pull,
Key Vault secrets user) took the VMSS's system-assigned `principalId` as
input, so ARM had to deploy them *after* the VMSS — but the VMSS health probe
cannot pass until `start-dicon` reads the Key Vault credential those roles
unlock. A clean-RG deploy could not succeed unaided.

**Verdict: a user-assigned managed identity, created before the VMSS, seeds
the role assignments; the VMSS takes that identity instead of a
system-assigned one; and an explicit `dependsOn` on the VMSS makes ARM
schedule roles-first.** Fixed 2026-08-22/23, commit `cff138f` (committed on
`perf/engine-efficiency`, **not pushed**). Proven on a second real
deployment, RG `sr-deploy-proof2` (2026-08-22, `centralindia`,
`Standard_F4als_v6 x1`, deployed and deleted the same day): `az deployment
group create` into a clean RG succeeded end to end, exit 0, with no manual
role assignment — `provisioningState: Succeeded` in `PT1M1.936451S`, roles
observably deployed (17:54:26–30) before the VMSS (17:54:46). Full account:
`docs/archive/JOURNAL.md`, 2026-08-22/23.

**The lesson, and it generalises past this ticket: Bicep adds an implicit
`dependsOn` for ANY reference to a resource symbol, including `.id` used
only to seed a `guid()` call.** The three role-assignment modules seeded
their assignment name with `vmssId: vmss.id`. Changing only `principalId`
to the new identity, while leaving that seed reference in place, would have
left every module still implicitly ordered after the VMSS — the deadlock
fully intact while every line an author would think to check looked fixed.
The fix had to rename the param (`vmssId` → `seedId`) and remove every
reference to the `vmss` symbol from all three modules, not just repoint
`principalId`. A stray `vmss.id` anywhere in those files silently
reinstates this deadlock. **A second, independent half of the fix: a
user-assigned identity alone only makes roles-first deployment *possible* —
ARM is still free to interleave however dependency inference allows. The
explicit `dependsOn: [blobReaderAssignment, registryPullAssignment,
secretsUserAssignment]` on the VMSS is what makes ARM actually *schedule*
it that way.** Neither half fixes this without the other.

**Rejected: weakening the health gate or upgrade policy.** Cheapest possible
diff — stop the VMSS `ApplicationHealthLinux` probe (or its upgrade policy)
from aborting the deployment on an unhealthy instance. Rejected because it
destroys the deployment's own signal that the service actually came up: a
green `az deployment group create` would then be compatible with a dead
fleet, and if RBAC propagation ever exceeded `start-dicon`'s 60x10s retry
budget, the operator would see success with nothing running behind it.

**Rejected: a two-stage deployment** (roles in one `az deployment group
create`, the VMSS in a second). Ordering would be trivially correct, but
issue #61's own Done-when criterion requires a **single**
`az deployment group create` to succeed — two stages cannot satisfy that
criterion regardless of whether it would work.

**What this does not touch:** #12's remaining scope (byte reproducibility,
hash pinning), credential rotation at runtime (still unexercised),
multi-instance/rolling-upgrade behaviour (`instanceCount` was 1 in the
proof), and capacity/RTF/accuracy (nothing was benchmarked in either
deployment). See `docs/OPEN_ITEMS.md`.

### Hash-checking mode is auto-enabled globally by the hashed constraints file — `--require-hashes` flags are assertions, not the switch (SR-004, #12, 2026-08-23, corrected after job `2997`)

**This entry originally claimed the opposite of what is true, and shipped that
way into job `2997`, which failed on it. Recorded here, corrected, on purpose
— so nobody re-derives the wrong model from the git history.**

**What was believed going in:** that `docker/Dockerfile` could scope
hash-checking to individual `RUN pip install` lines by passing
`--require-hashes` only on the ones whose full requirement set it controls
(pip's own bootstrap, the torch/torchaudio layer, the NeMo layer), leaving
every other `pip install` — the final local-source install, the development
stage's `pytest` — untouched and unaffected, on the theory that a CLI flag
does not propagate the way an env var does.

**What is actually true, confirmed by pip's own error text and by job
`2997`'s real failure:** pip's hash-checking mode auto-enables the moment
*any* requirement or constraint pip can see carries a hash — global, for the
whole invocation, regardless of whether `--require-hashes` was passed at all.
`PIP_CONSTRAINT`/`PIP_BUILD_CONSTRAINT` are `ENV`, set once, for the whole
image build, and the instant `constraints-linux-py310.txt` gained its 187
hashes, hash-checking mode was ON for every `pip install` in every stage that
inherits those variables — which is all of them, since `development` and
`production` both `FROM runtime`. The `--require-hashes` flags on the
bootstrap/torch/NeMo lines are consequently **not what turns hashing on**;
they never were. They are left in place as an assertion — "and I expect this
to already be true here" — so a future change that strips the file's hashes
fails loudly on those lines instead of silently reverting to `==`-only
pinning.

**The casualty:** the production stage's `RUN pip install --no-cache-dir
--no-deps .` (installing the local `dicon_serve` source tree) failed job
`2997` with `ERROR: Can't verify hashes for these file:// requirements
because they point to directories` — a local directory has no fixed
distribution file for a hash to describe, so hash-checking mode can never be
satisfied there, no matter what flag is or isn't passed. The development
stage's `RUN pip install "pytest==9.1.1"` has the identical problem for a
different reason: `pytest` and its transitive deps (`iniconfig`, `pluggy`,
`exceptiongroup`, `tomli`, …) are simply not in `constraints-linux-py310.txt`
at all, so hash-checking mode (once auto-enabled by the file's *other* 187
hashes, irrelevant to pytest or not) has nothing to check them against. Both
were reproduced with `pip install --dry-run` on the login node before being
touched, and both are fixed the same way: `PIP_CONSTRAINT=
PIP_BUILD_CONSTRAINT= pip install ...` — clearing both variables for just
that one `RUN`, which is safe precisely because neither command talks to an
index for anything the constraints file would have covered (the local
install is `--no-deps`; pytest simply isn't governed by that file and was
never meant to be).

**What did NOT break, contrary to this ticket's original risk analysis:** the
PEP 517 isolated build environments for sdists this image installs (NeMo,
`antlr4-python3-runtime`, `sox`, `kaldi-python-io`, `docopt`, `wget`) built
their wheels successfully in job `2997` even though `wheel` has no hash
anywhere in the tree. The brief's predicted failure mode — a global hash
requirement propagating into those environments and hard-failing on
`setuptools`/`wheel` — did not materialize in practice. This is recorded as
an observation, not a proof that isolated build environments are exempt from
the auto-enable rule in general; a future sdist with different build
requirements could behave differently.

**What is left unhashed, and is not a defect to "finish":** the PEP 517
build environments themselves (their `setuptools`/`wheel` are governed by
`PIP_BUILD_CONSTRAINT`'s version pin only — no hash, and now confirmed not to
need one for this image's specific sdists), the final `pip install --no-deps
.` of the local source tree (no fixed file for a local directory to hash
against, and now also cleared of the version-pin coverage
`PIP_BUILD_CONSTRAINT` gave it before hashing existed, since both variables
are cleared for this one command), and the development stage's
`pytest==9.1.1` (not part of `constraints-linux-py310.txt`, dev/CI-only, out
of scope for this pass). Full accounting in `docs/OPEN_ITEMS.md`.

## Rejected

### ❌ Replacing Sortformer with the streaming target-STNO checkpoint

On 10 deterministic Libri2Mix mixtures / 20 independently enrolled targets,
the published WavLM streaming STNO checkpoint raised cpWER from **18.785% to
31.492%** against the same int8 SE-DiCoN-en decoder: +12.707 pp, paired 95% CI
[+0.600, +25.537]. Passing its posterior states softly was worse at 33.978%
(+15.193 pp). This was not caused by a channel-order mistake: both projects use
`[silence, target, non_target, overlap]`.

Its target-activity F1 was actually slightly higher (0.877 vs 0.870), which is
why diarization proxy metrics are not an adoption gate. End-to-end target WER
rejects the substitution. It was also not a CPU simplification: mask generation
used a WavLM model on GPU and averaged RTF 0.121 per target, versus RTF 0.100 for
one CPU Sortformer pass reusable by all targets. Keep Sortformer. Revisit only
after retraining/calibrating STNO against SE-DiCoN's conditioning distribution
and validating on a larger paired set.

The comparison gives Sortformer a correct reference-to-slot mapping using
oracle activity; it is therefore a mask-quality comparison, not the production
matching result. The target-conditioned STNO arm obtains identity directly from
enrollment.

### ❌ Meeting gamma `0.7` at the shipped cadence

The historical `6:7` campaign found −0.875 pp tcpWER on 112 held-out NOTSOFAR
sessions and −0.494 pp on 16 AMI meetings from flattening Sortformer posteriors.
The current `12:4` + int8 CPU evaluation did not reproduce those gains. Across
two AMI and four NOTSOFAR sessions, tcpWER changed 28.817% → 29.084% (+0.267 pp,
95% CI [−0.937, +1.218]) and cpWER changed 27.104% → 27.421% (+0.317 pp).
AMI alone regressed +0.548 pp tcpWER; NOTSOFAR moved only −0.103 pp. Decision:
do not recommend gamma `0.7`; retain the knob solely for reproducibility.

### ❌ Quantizing the diarizer
**No speedup at all** (0.243 → 0.247 RTF) and **+0.58 pp cpWER / +1.39 pp DER**.
The diarizer is bound by per-step overhead, not weight bandwidth, so there is
nothing for quantization to buy. fp8 fake-quant is worse still: +2.41 pp cpWER,
+8.64 pp DER.

Independently confirmed by the wider ecosystem: two papers (arXiv 2606.14030,
2408.02341) measure 0% or negative speedup from int8 on streaming diarization,
and a published ONNX int8 Sortformer measured +8% speed for **+3.8 pp DER**,
with int4 *slower* than fp32. **Nobody ships a quantized Sortformer** — the fp32
choice here is universal practice, not a local quirk.

### ❌ `fifo_len = 40`
Cut diarizer RTF 20% at **99.45% frame agreement** on a 33 s clip, with no
latency cost at all (the FIFO is past context). It was adopted on that evidence
and then reverted:

```
AMI, 12:4, fifo=188   DER 24.83%   (miss 20.39  fa 1.70  conf  2.74)
AMI, 12:4, fifo= 40   DER 35.95%   (miss 21.04  fa 1.84  conf 13.07)
```

**+11.1 pp DER, essentially all speaker confusion (4.8x).** The FIFO is the
diarizer's short-term speaker memory; starving it makes the model lose track of
*who* spoke while still detecting *that* someone spoke. **Frame agreement is
blind to identity swaps and was the wrong gate.**

### ❌ Shorter ASR lookahead
`att_context [70, 6]` costs +0.58 pp cpWER, `[70, 1]` costs +1.76 pp — and both
are *slower*, because shorter chunks mean more steps per second at roughly fixed
cost per step (`[70,1]` raises RTF 4.7x). Worse on both axes. DiCoN genuinely
needs its lookahead, plausibly because FDDT conditions on a mask derived from
future frames.

### ❌ Shorter diarizer right context
`rc 4 → 1` costs **+10.1 pp DER** for an RTF change of 0.169 → 0.167. Right
context is genuine future evidence the diarizer uses to decide identity.
The RTF reasoning was right and the conclusion was still wrong: **cheap in
compute is not cheap in accuracy.**

### ❌ bf16 and fp16 on pre-Sapphire-Rapids CPUs
bf16 is 4.0x slower than fp32; fp16 is 1502x slower and cannot run in real time
at all. The cause is *which kernel torch dispatches*, not conversion overhead —
manually upconverting and calling the fp32 kernel costs only 1.1x. fp16
degrades with matrix size (709x → 2728x), the signature of an unblocked scalar
fallback. Confirmed externally: fp16 has no CPU compute path in ONNX Runtime,
OpenVINO, CTranslate2, ggml or vLLM either.

On a machine with AVX512-BF16 or AMX, bf16 becomes viable. It is still not
implemented here, because int8 is already accuracy-neutral and AMX accelerates
int8 too. `bf16_is_native()` exists so nobody enables it blindly.

### ❌ fp8
**No CPU silicon exists.** `AMX-FP8` is `diamondrapids`-only in GCC and LLVM —
Intel Diamond Rapids, 2027. The fp8 accuracy number in `ACCURACY.md` is
fake-quant (fp32 compute) and is an answer about *future* hardware.

### ❌ ONNX Runtime as the serving backend
A full ORT port was built — N speakers in one encoder call, per-stream RNNT
state, batched enrollment, ONNX Sortformer with its state machine outside the
graph — and then **rejected on accuracy**:

| protocol | PyTorch int8 | ORT | Δ |
|---|---|---|---|
| oracle STNO cpWER | 16.38% | 30.43% | **+14.05 pp** |
| joint cpWER | 23.03% | 43.29% | **+20.26 pp** |
| AMI DER | 24.83% | 38.51% | **+13.68 pp** |

An earlier "identical 20 token IDs on one 10 s wav" check had passed. It was
true and meaningless — the third short-clip proxy in this project to hide a
long-session failure.

The port was not wasted: it found three real bugs, including an
`encoder_length()` that modelled the subsampler as ceil/ceil/floor when it is
three floor-mode stride-2 convs (188 vs 189 STNO frames at 15 s), and that
importing `transformers` before ORT made a 3-stream encoder step go 0.2 s →
3.7 s. Both lessons are baked into this repo
(`tests/test_serving_real.py::test_stno_length_matches_the_real_encoder`).

Worth knowing if you revisit it: `sherpa-onnx` (13.9k stars) supports this exact
ASR backbone as a first-class target with published int8 models and a documented
RTF of 0.16 at one thread — but greedy search only, no hotwords, and no FDDT
conditioning, which is the whole point of this system.

### ❌ CRIU process checkpointing for fast start
Installed but unusable under Slurm — no `CAP_SYS_ADMIN` /
`CAP_CHECKPOINT_RESTORE`; the dump failed in 14 ms. **`fork()` from a warm
parent works instead**: each extra child is ready in 17.8–19.3 ms with exactly
matching transcripts. It gives density, not scale-from-zero — the parent still
pays the full load.

### ❌ Lazy Linear packing on artifact load
Deferring each Linear's backend pack to first use shortens *readiness* and
first-transcription time but makes the first real ASR pass slower. It adds
~45 lines of intricate monkeypatching around `_packed_params._weight_bias` for
a trade nobody wants in a pre-warmed worker, so it is not carried here.

### ❌ Diarizer flicker smoothing (`min_on_s`, `fill_gap_s`)
Swept on 48 NOTSOFAR meetings: every setting non-significant and mostly
wrong-signed (+0.27, +0.25, +0.29, −0.33 tcpWER). `min_on` deletes exactly the
short turns that carry words on meetings — backchannels and interjections are
what a 0.32 s filter destroys.

The knobs are still exposed and they now *work*: in the upstream repo both
helpers were **unconditional no-ops**, because `np.diff` on a boolean array is
XOR, so both edge tests matched every transition and the run length was always
zero. A second off-by-one sat underneath. Both are fixed here and pinned by
`tests/test_units.py`. Defaults stay 0.

### ❌ Low-rank FDDT
Adding a low-rank residual to FDDT's diagonal affine measured **+12.18 cpWER
against a matched control**. The parameters had previously been landing in the
wrong optimizer group at a lower learning rate; fixing that routing so the
configured LR applied is what revealed the idea to be actively harmful. The bug
had been protecting the model. `require_supported()` refuses to load such a
config.

---

### ❌ A GGUF/ggml port of the diarizer

`handy-computer/transcribe.cpp` publishes F32/F16/Q8_0 GGUF Sortformer weights.
Built and measured at our shipped 12:4 geometry on one exclusive node: the C++
port needs **~2x the CPU** for the same RTF (NeMo at 8 cores equals ggml at 16),
and on meeting-length audio it plateaus **31–38% slower** (0.207/0.219 vs our
0.159). **Q8_0 is slower than its own F32 at every thread count**, on
AVX512-VNNI hardware — the same occupancy-bound result as our own int8 work,
reproduced in a completely different runtime.

The port itself is faithful: F32/F16 reproduce our posteriors to 100% frame
agreement, Q8_0 to 98.8%, none with a slot permutation. Its published "51–171x
realtime" figures are the 30.4 s-lookahead offline preset, not a real-time one.

Separately, the API could not host us anyway: the model sits on the RUN slot with
no push-audio entry point, exposes thresholded segments rather than per-frame
posteriors, and offers no speaker-cache access. Full write-up in the evaluation
tree (`transcribe_cpp_eval/RESULTS.md`).

### ❌ `torch.compile` on the streaming step

PyTorch 2.6.0 inductor **cannot compile it at all**: `AssertionError: buf44` in
CPP codegen (`V.graph.removed_buffers`), raised from NeMo
`sortformer_diar_models.py:771` in `sortformer_modules.concat_and_pad` inside
`forward_streaming_step`. A fallback run with `TORCHDYNAMO_SUPPRESS_ERRORS=1`
produced nothing useful.

Even if it compiled, the ceiling is ~10–15%: inductor fuses the elementwise tail
(~12% of self time) but cannot make a small GEMM parallelise better, and 62% of
the time is GEMM. `scripts/diagnose_sortformer_compile.py` exists to re-test this
if the toolchain moves.

### ❌ Per-token activation quantization via torchao (for now)

The ASR batch ceiling of 2 exists because dynamic quantization picks activation
scales over the whole batched tensor. Per-token scales remove that coupling —
**and measurably do**: a fixed row was exactly invariant to co-tenants where the
shipped path shifts.

But torchao per-token is **2–4x slower than the shipped per-channel path at every
batch size** (0.250x at batch 1, 0.489x at 16), and slower than plain fp32 at
batches 1/2/4. Only 9 of 25 narrow compile probes succeeded. Its optimised CPU
path is documented in conjunction with `torch.compile`, which does not work here.

**The prize is real and quantified, so revisit if a fast kernel appears:** the
shipped path does 31.9 ms at batch 1 and 91.6 ms at batch 16 — **16x the rows for
2.87x the time**, implying roughly **1.8x ASR throughput** if the ceiling could
rise. Benchmark: `scripts/benchmark_per_token_quant.py` on branch
`spike/per-token-quant`.

### ❌ Ideas that did not survive contact with the profile

Proposed during an occupancy review and falsified with measurement, recorded so
they are not re-proposed:

* **Fixed-size masked AOSC/FIFO** — already true; NeMo allocates `(B, 188, 512)`
  when `async_streaming=True`, which `diarizer_batch.py` forces. Making the
  regions *permanently* full-size would break NeMo's single-prefix length mask
  and need new attention masks: a model rewrite, not a layout change.
* **Per-head or per-segment GEMM loops** — none exist. Attention is one 4-D
  `matmul`; enrollment cross-attention is one SDPA call.
* **oneDNN brgemm routing** — tracing shows `addmm`→MKL `SGEMM`, `bmm`→MKL
  `SGEMM_BATCH`, convs→oneDNN direct AVX-512.
* **oneDNN primitive cache sizing** — 302 misses against 13,286 hits, far under
  the 1024 default, and the dominant GEMMs use MKL anyway.
* **A fused cache ring buffer** — cache movement is 2.35% of `copy_`.

**One live finding:** the OpenMP runtime is GNU `libgomp`, not Intel `libiomp`,
so **`KMP_BLOCKTIME=1` in `scripts/env.sh` is silently ignored.** `GOMP_SPINCOUNT`
is the equivalent knob; its value is a co-tenancy tradeoff and was not changed.

## Not applicable to serving, recorded so nobody re-derives them

* **RNNT beam search is non-functional on this checkpoint** — 7.93 → 77.85
  cpWER. `_configure_streaming` rejects anything but greedy.
* **Checkpoint averaging** was measured worse (13.26 vs 13.13 cpWER).
* **`PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`** — the error message
  torch itself suggests — swept NaNs across every trainable parameter in the
  training project. Irrelevant here (CPU), but do not carry it over.
* **Diarizer and ASR latency add; they do not overlap.** The ASR is not waiting
  for audio, it is waiting for the *mask*. FDDT injects the mask at all 24
  encoder layers, so the mask is an input the encoder needs before computing
  anything for a frame:

  ```
  newest mask frame = T - 1.28 ;  newest ASR frame = T - 1.28 - 1.12
  ```

  Getting `max()` instead of `sum()` would mean letting the mask lag — condition
  frame *t* on the mask as of *t−k*. That is an architectural change with
  unknown accuracy cost, not a config flag.

---

## Owner decisions — product and programme

Not measurements. These are choices the owner made, recorded so a later session
does not reopen them or, worse, act against them. Each entry carries its date;
where none is given the decision was taken 2026-08-19.

### CI covers the fast tier only, on GitHub Actions — not the image build (2026-08-22)

**Decided, not built. No workflow file exists.** CI runs the **304-test fast
tier** plus **`scripts/check_deploy_assets.py`** on every push, on
GitHub-hosted runners. That is the whole scope for #12 (SR-004).

**Rejected: building the container image on GitHub-hosted runners.** The image
is ~2.2 GB and took 221 s on `node01` (job `2733`) with heavy build
dependencies; a GH-hosted runner's disk and time budget makes that a fight, and
it would duplicate a path that already works. **Rejected: a self-hosted GitHub
Actions runner on the Slurm cluster.** That means a persistent GitHub-controlled
agent on shared academic infrastructure, which is likely against its acceptable
use.

**Owner clarification, and it reaches past this ticket:** *"slurm is only for
this gpu cluster here. we will not be needing [it] in azure or anywhere else."*
So **Slurm is local build and benchmark convenience — it is not part of the
production story.** Every container image built so far was a hand-submitted
`sbatch` using podman, which means **the production build path is currently
unowned**: nothing in Azure or in CI can produce an image.

**Intended direction: ACR Tasks** — it builds in Azure and is included in the
ACR Basic tier, so it needs no new billable resource beyond the registry
decided below. **This is a direction, not a commitment, and it is explicitly
NOT in #12's scope.** Ticketed 2026-08-22 as **SR-094, #62** (`P1`).

### MT accuracy on AMD FAILED its non-inferiority gate — no MT claim may be made for AMD hosts (SR-091, #59, 2026-08-24)

**The finding.** The first-ever MT accuracy measurement through the real
diarizer, on the full 2620-cut LibriSpeechMix `test-clean-2mix` set, returned
`failed_noninferiority`: **Δ +0.173 pp cpWER**, 95% CI **[−0.019, +0.378] pp**
against the project's **+0.10 pp** rule. Intel 9.1865% vs AMD 9.3597%; 861 of
2620 sessions produced different text. Full account and caveats in
`docs/ACCURACY.md` §9b.

**The decision this forces:** **#59 stays open and stays `P0`, and no MT
accuracy claim may be published for AMD hosts** — which is every target host.
Pricing, marketing copy and any customer-facing quality number must wait. This
is not a polish item; it is the product's differentiating claim failing its own
rule on the silicon it ships on.

**Attribution: RESOLVED, and it IS the host (2026-08-24).** The environment
skew was ruled out empirically. The Intel arm was re-run (job 3167) with every
non-silicon variable matched: torch `2.6.0+cpu`, lhotse 1.33.0, meeteval 0.4.3,
and a **rebuilt Intel artifact quantized under `2.6.0+cpu`** (job 3166 — forced,
because `prequant.py:322` refuses an artifact whose torch build differs from the
runtime's; FBGEMM packing is torch-version-specific, not just
architecture-specific, and the original Intel artifact had been built under
`+cu124`). The two Intel runs are **bit-identical**: different node, different
torch build, different artifact, and **0 of 2620 sessions differ** in text,
`cp_errors` or DER. The matched verdict is unchanged to every digit. Torch
build, lhotse, artifact rebuild and node are all excluded; the regression
belongs to the AMD host.

**The one thing that IS settled.** DER is **bit-identical across all 2620
sessions** — zero differ, components included. The fp32 streaming diarizer is
deterministic across these two x86 implementations; **the entire divergence
lives in the int8 ASR**. That narrows any future investigation to quantized
kernels and rules the diarizer out.

**Why this was invisible until now, and the rule it vindicates.**
`scripts/diagnose_asr_batch.py` pins a constant all-target STNO mask and
rejects multi-speaker cuts, so the diarizer -> STNO -> per-channel path had no
accuracy coverage at all. SR-070 passing on single-speaker cpWER was never
evidence about MT, exactly as #59 said. The same first run also surfaced a
session-killing crash on short final audio tails (#64) that 2.9% of an ordinary
corpus triggers. **Proxy coverage hid both a quality regression and a crash.**

### Byte reproducibility ACHIEVED, and `image_digest` is the wrong field to judge it by (SR-004, #12, 2026-08-23)

**The result.** Three independent cold builds at `HEAD 93f1177`, all
`source_timestamp 1787470695`, `subid_mode single`, `complete: true` with all
six gates true, produced byte-identical OCI archives — `3025` and `3026` on
node08 and `3028` on node02, all
`614b973dbdf1f168d1a8e5936be12d2ffc5de0ddfd31e9f245d1ad103d8072f1`,
710,799,360 bytes, `oci_manifest_digest sha256:2545f8f6…`. Confirmed with
`cmp` over the full archives, not by comparing recorded hashes. Each job
builds into its own `mktemp`'d store, deleted on exit, so no cache was shared.
Reproducibility across those two NODES is a bonus beyond the recorded
criterion, not a substitute for the cross-builder-type work deferred to #62.

**`image_digest` cannot be the test, and the recorded criterion needs
re-wording.** The criterion in the 2026-08-22 entry below says two builds must
produce "an identical `image_digest`/`oci_archive_sha256`". Those turned out to
be two different objects. `image_digest` is `podman image inspect .Digest` on
the LOCALLY STORED image; the build is `--format docker`, so that is a Docker
v2s2 manifest whose config carries build-container-specific fields, which
`podman save --format oci-archive` drops on export. Jobs `3021`/`3022` had
`image_digest` differing (`a2fc51ea…` vs `1a65258d…`) while their exported OCI
manifest and config blobs were byte-identical. The locally stored digest is
never published — ACR's digest comes from the pushed manifest.

`result.json` now records `oci_manifest_digest` alongside it. **Judge
reproducibility on `oci_archive_sha256` and `oci_manifest_digest`; never on
`image_digest`, which is expected to differ.** Closing #12's reproducibility
item therefore needs the owner either to re-word the criterion accordingly, or
to decide deliberately to build `--format oci` so the stored digest matches —
that changes the manifest type pushed to ACR and must not happen as a side
effect of a reproducibility fix.

**Two judgement calls made in getting here, both reversible, both with a
stated cost.**

1. **`--omit-history`.** The intermediate images `--layers` creates take
   `created` from the wall clock (only the final commit gets `--timestamp`), so
   their ids differ between builds and leak into the final config through each
   history entry's `comment: FROM <id>`. That was the sole differing field in
   the entire config. Omitting history fixes it, at the cost that `podman
   history` on the shipped image no longer lists per-instruction build steps.
   Nothing in this repo reads image history (checked across `scripts/`,
   `tests/`, `deploy/`), and `check_deploy_assets.py:112` exists to keep secrets
   out of image history, so this helps there. Fallback if the trade is judged
   wrong: keep history and verify at the `diff_id` level — the layers are
   provably identical without it.
2. **ASLR off for the build.** `setarch $(uname -m) -R` wraps both `podman
   build` invocations. This is a build-PROCESS personality, inherited by
   children, never recorded in the image, so it does not weaken ASLR for the
   shipped service — the crucial difference from `PYTHONHASHSEED`, which stays
   an `ARG` and must never become a persistent `ENV` (re-verified absent from
   the shipped `Config.Env` on job `3025`).

**The lesson, again.** Seven root causes, each invisible until the one before
it was fixed, and every one found by diffing a real build rather than by
reasoning. The single most expensive wrong turn was a recorded HYPOTHESIS
treated as nearly-settled: the surviving `.pyc` was attributed to "a subprocess
that did not inherit the env", and it was not that at all — `PYTHONHASHSEED=0`
was passed and in effect the whole time. The real cause was that hash
randomisation does not cover POINTER hashes and CPython 3.10's `hash(None)` is
an address. Two of the diagnostic measurements were themselves wrong in ways
that produced confident false answers — comparing frozensets AFTER
`marshal.loads` (loading rebuilds the set under the reading process's own seed,
so it can never see the file's stored order, and it reported "same order" for
the culprit), and keying code objects into a `dict` by name (39 objects
silently collapsed to 29). Full account in `docs/OPEN_ITEMS.md`.

### #12 byte reproducibility: close "within a fixed builder type" only, defer cross-builder-type identity to SR-094/#62 (2026-08-22)

**Scope, decided by the owner.** #12's byte-reproducibility item closes when
two builds from the identical tree, same node, same subid mode, produce an
identical `image_digest`/`oci_archive_sha256`. It does **not** require a
rootless-single-mapping build to match a subuid-capable ("mapped") build byte
for byte — that cross-builder-type identity is deferred to SR-094/#62 along
with the rest of "who builds the image in Azure."

**Why, not just what.** Every build path #12 can actually exercise lacks real
subordinate ID ranges: Slurm compute nodes have no `/etc/subuid`/`/etc/subgid`
(only the login node does, and builds must not run there), forcing rootless
*single-mapping* podman there, and the 2026-08-22 CI decision above means CI
does not build images at all. So there is no in-scope build path that could
even attempt a mapped build to compare against — asking #12 to prove
cross-builder-type identity would be asking it to prove something with no
tool in scope capable of producing the other half of the comparison. The two
recorded ownership divergences under single mapping (`/home/serve` emitted
`0/0` instead of `1000:1000`; `etc/shadow`/`etc/gshadow` regressed from `0/42`
to `0/0` — both in `docs/OPEN_ITEMS.md`) are a property of single-mapping
builds specifically, not of anything `docker/Dockerfile` or
`slurm/build_container.sbatch` gets to choose, and are explicitly **not to be
fixed under #12**. Note for anyone tempted to treat this as already closed by
omission: the currently-published production image (job `2892`, digest in ACR
and in `main.bicep`) recorded `subid_mode: "single"`, so it already carries
both divergences today.

**What IS in scope, and was done the same day this was decided:**
`slurm/build_container.sbatch`'s two `podman build` invocations pass
`--timestamp "$(git log -1 --format=%ct)"` (buildah/podman fix the image
manifest's created time AND every layer file's mtime to the given value, per
`man buildah-build`), and the resulting epoch is recorded in `result.json` as
`source_timestamp` next to `subid_mode` so two same-type builds are directly
comparable. This does not by itself prove reproducibility — a second Slurm
build from the identical tree, same node, same subid mode, has to actually be
run and its `result.json` compared against the first — but it removes the one
known source of non-determinism (wall-clock build time in layer metadata)
that a same-type build previously had no way to suppress. Do not read a
successful build off one job's `result.json` alone as proof; the comparison
needs two.

**Do not re-litigate or silently widen this.** A later session that wants
cross-builder-type byte identity should open it under SR-094/#62 (which
already owns "who builds the image in Azure" and would need to specify a
subuid-capable builder anyway), not reopen #12.

### Registry: Azure Container Registry, Basic tier (2026-08-22)

**Approved by the owner, ~$5/month. Created 2026-08-22** — the first billable
recurring resource in this project. `speechrelayacr.azurecr.io`, Basic tier,
`centralindia`, resource group `speechrelay-artifacts` (the same RG as the
model artifact storage account). Admin user and anonymous pull are both
**disabled** — RBAC only. Repository `dicon-serve` holds build 2892, pushed by
digest and tagged `1.1.0` and `build-2892`; the registry digest to pin is
`sha256:95cc213c9a429ca596da77182516aae733c37adce1ebe9566d2c89f3586f57a4` (this
differs from the LOCAL in-store manifest digest recorded for the same build in
`docs/OPEN_ITEMS.md`, `sha256:be5086fc…` — the manifest is re-serialized on
push, and the **registry** digest is the one that resolves for a real pull).
`deploy/azure/main.bicep`'s `containerRegistryName` and `containerImage`
parameters now default to this registry and this digest. See
`docs/DEPLOYMENT.md` for the exact push commands and the full operational
record.

It matches what the template already assumed: `deploy/azure/main.bicep:74`
references it as an `existing` resource, and `:261` grants the VMSS managed
identity **AcrPull** scoped to it (an earlier revision of this entry said
`:262`; the correct line is `261`). It also keeps the managed-identity story
whole — **no registry credentials on the host**, the same property SR-092
just established for the auth credential. Authentication for the push used
`az acr login --expose-token` piped to `podman login --password-stdin`, so no
token was printed or persisted anywhere, and the admin user stayed disabled.

**Rejected: GHCR.** It is free, and `gh` already carries `write:packages`, so it
is credential-ready today. But `main.bicep` would need rework, and the VMSS
would have to hold a **stored pull secret** instead of using its managed
identity — a regression in exactly the secrets handling SR-092 was written to
clean up. The ~$5/month buys that back.

**The digest-pinned pull has now been exercised.** RG `sr-deploy-proof`
(2026-08-22, see the entry below) pulled `dicon-serve@sha256:95cc213c9a429ca5…`
from this registry by digest, the first pull ever, and `cloud-init.yaml` ran
end to end for the first time on that same host — see `docs/OPEN_ITEMS.md`.
**Still open on #12**: byte reproducibility and hash pinning. (The RBAC
ordering deadlock found during that same deployment is fixed — see the
dedicated entry above — but its fix does not close #12 either; #12 does not
close on the creation, the push, and two proof deployments alone.)

### Phase 1 includes one real deployment, then a delete (2026-08-22)

Deploy the **actual template** to one small VM and confirm, end to end: that
`cloud-init.yaml` runs to completion, that the credential arrives from Key
Vault, that **uid 1000 can read it**, and that `/ready` comes up. Then delete
the VM. Estimated **$1–3**.

**Executed 2026-08-22, RG `sr-deploy-proof` (`centralindia`), deleted the same
day — PARTIALLY satisfied.** `Standard_F4als_v6 x 1`, `workerCores=4`; cost
≈$0.20; role assignments (on scopes outside the RG) were deleted first to avoid
orphaning them, then the RG. `sr-mt-01` was untouched. **The template never
once succeeded as a single `az deployment group create`** — a new defect (RBAC
ordering deadlock, below) blocked it, and the roles had to be created by hand
before the same instance recovered unaided.

**Proven for the first time: `cloud-init.yaml` ran end to end (43.91 s, 0
module failures); the Key Vault credential arrived at `/etc/dicon/credential`
(0640 root:dicon, GID 2000); the image was pulled by digest from ACR (first
pull ever); the model artifact downloaded and SHA256SUMS-verified; `/ready`
returned 200; auth was enforced (401 unauthenticated, 200 authenticated); and —
the headline result — `uid 1000 read the credential through supplementary
GROUP bits`: `uid=1000(serve) gid=1000(serve) groups=1000(serve),2000` against
a `0640 root:dicon` file, so the read could only have succeeded via group
2000. That is the one property this cluster's rootless single UID mapping is
structurally incapable of proving (every host file appears owned by the
container's own uid there, so a Slurm arm can only ever read through owner
bits) — closed now by a real Azure host running rootful Docker, where uid 1000
is a genuine host uid with no mapping involved. Full account:
`docs/archive/JOURNAL.md`, 2026-08-22.

**A new defect emerged that the estimate above did not anticipate — an RBAC
ordering deadlock.** The three role assignments depend on
`vmss.identity.principalId`, so ARM deploys them *after* the VMSS; but the
VMSS health probe needs `/ready`, which needs the credential, which needs the
role assignment. VMSS fails health → the deployment aborts → the role
assignments never deploy. **The template could not succeed on a first run as
written.** Ticketed **SR-093, #61** (`P0`). **Fixed 2026-08-22/23** — see the
dedicated entry above ("Fix the RBAC ordering deadlock…") for the fix, the
rejected alternatives, and the second deployment (`sr-deploy-proof2`) that
proved it. Fix is commit `cff138f`, committed on `perf/engine-efficiency`,
**not pushed**.

**Still not proven**: the rolling-upgrade path (never observed succeeding as
one `az deployment group create`); capacity, RTF or accuracy (nothing
benchmarked, one instance, no load); TLS (still none); multi-instance
behaviour (`instanceCount` was 1).

**This is the strongest evidence yet for the decision below it in this
file.** Every offline check this project has — `scripts/check_deploy_assets.py`
(all nine PASS), `az bicep build`, `az bicep lint` — passed on every attempt,
including the two that failed to deploy. Two of the four defects found today
(the health-extension version, the RBAC ordering deadlock) were invisible to
all three.

**Rejected: offline proofs alone.** `scripts/check_deploy_assets.py` lints the
template and parses the cloud-config, which is worth having, but it cannot
observe RBAC propagation, an IMDS token audience, a rename under a directory
mount, or a container starting as uid 1000. **Confirmed correct by this
deployment**: the RG-split defect (found 2026-08-22, fixed in `d206420`), the
health-extension version defect, and the RBAC ordering deadlock were all
invisible to every offline check that exists in this repo, and two of the
three actually broke a real deployment. **Rejected: reusing `sr-mt-01`.** It is
hand-configured, so a success there would not show that the template deploys
from scratch — which is what this proof was for.

### SR-084 (#4): attribute NOTSOFAR-1 on the HF model card — do it (2026-08-22)

The owner directed that the NOTSOFAR-1 attribution be added to the
`Adnan256/SE-DiCoN-en` model card. This is an **action, not an investigation**,
so it does **not** reopen the closed licensing question (2026-08-20 owner
direction: corpus and model licence questions are not to be investigated
further). It is the **last CC BY 4.0 attribution owed**; `NOTICE` §4 already
carries it and the model card does not.

**DONE 2026-08-22.** A `Licence and attribution` section was pushed to the HF
model card and verified by re-download. It names NOTSOFAR-1 (Microsoft
Corporation) under CC BY 4.0 with the same wording as `NOTICE` §4, and credits
the upstream NVIDIA NeMo checkpoints and DiCoW / SE-DiCoW (BUT-FIT). The card
had already named NOTSOFAR-1 in its training-data table but carried **no licence
section at all**. Issue #4 closed. This was the last outstanding attribution
obligation.

**The model card declares `license: cc-by-nc-4.0` (NonCommercial), and that is
deliberate — do NOT re-flag it as a contradiction.** It was raised with the owner
on 2026-08-22 as an apparent commercial-launch blocker. His answer: the weights
are his own work and SpeechRelay is his company, so he is the rights holder. The
NC identifier restricts **others**; his own commercial use requires no grant from
anyone, and the upstream terms that permit it (NVIDIA Open Model License) are
already settled in [`LICENSING.md`](LICENSING.md). Left unchanged deliberately.

### Credential delivery (SR-092, #60): a Key Vault secret, a file, one per fleet (2026-08-22)

Six choices, settled together. None was measured — this is a design record, not
a benchmark — but each has a failure mode behind it, and the alternatives fail
in ways that only show up in production.

**A file, not an environment variable.** `-e DICON_AUTH_HEADER=...` is readable
through `docker inspect` and `/proc/<pid>/environ` by any local user, and a
credential parameter in `main.bicep` would be written into ARM `customData`,
which Azure retains in deployment history long after a rotation. The container
therefore reads `DICON_AUTH_HEADER_FILE=/etc/dicon/credential`. This is why a
code change was unavoidable: `server.py` had exactly one credential sink, and it
was an env var.

**The vault is referenced as `existing`, never created by the template.**
Key Vault soft-delete reserves a deleted vault's *name* for 90 days, so a
template that owns the vault cannot redeploy after any deletion — the failure
arrives at the worst moment, during a recovery. `kv-speechrelay-dev`
(`speechrelay-dev`, centralindia, RBAC mode, standard, soft-delete 90 d, purge
protection off) was created by hand, once, and holds `worker-auth-header`.

**`keyVaultName` and `authSecretName` are plain parameters, not `@secure()`.**
Neither is a secret: no credential value ever enters the template, only the
secret's URL. Marking a non-secret `@secure()` blanks it out of deployment
history, costing exactly the two facts an operator needs to diagnose a failing
fetch on an instance that is about to be reimaged.

**Mount the DIRECTORY, not the file.** A single-file bind mount is inode-bound.
The fetch writes a temp file and renames it — the only way to publish a
credential without a reader ever seeing a half-written value — and a rename
gives the file a new inode, so a container with `-v .../credential:...:ro` would
read the old, unlinked file forever. `-v /etc/dicon:/etc/dicon:ro`.

**`--group-add 2000`, never `chown 1000`.** The image runs as uid 1000
(`docker/Dockerfile:181`) and the Azure admin account is very likely uid 1000
as well, so chowning the credential to 1000 would hand it to anyone with SSH.
A fixed GID keeps `--group-add` stable across reimages. **Now PROVEN, on a real
host.** Job `2876` (2026-08-22) first ran this image as uid 1000 on the Slurm
cluster: a plain `--user 1000` fails under rootless single mapping, but
`--runtime crun --uidmap 1000:0:1 --gidmap 2000:0:1 --user 1000:2000` spends the
single mapped id on container 1000/2000 and works. What that could not reach
was this decision: with one mapped id every host file appears owned by the
container's own uid, so a read there succeeds through OWNER bits and POSIX
never consults the group — this cluster cannot supply a second mapped id.
**RG `sr-deploy-proof` (2026-08-22) closed exactly that gap**, on a real Azure
host running rootful Docker, where uid 1000 is a genuine host uid with no
mapping involved: `uid=1000(serve) gid=1000(serve) groups=1000(serve),2000`
against `/etc/dicon/credential` (`0640 root:dicon`), and the read succeeded —
the process is not the file's owner, so it can only have gone through
supplementary group 2000. Full account: `docs/archive/JOURNAL.md`, 2026-08-22.

**The file holds MANY credentials, one per line, and all are accepted.** With a
single static value behind an L4 load balancer, a rotation is guaranteed to
produce client-visible 401s for its whole window: the two halves of the fleet
disagree about what is valid and the LB picks. Multi-value makes rotation
add-line → roll → move clients → remove-line → roll, with zero 401s. `_authorize`
compares every entry without short-circuiting, so response time does not reveal
which entry matched. Blank lines are ignored; there are no comments, so no line
can be silently discarded by a stray leading character; exactly one trailing
newline is stripped per line and nothing else, so `echo value > file` works
while a stray leading space still fails loudly.

**SR-092 delivers ONE credential per fleet, not per worker**, and does not start
SR-021. No issuance, no per-project scoping, no hashed storage, no last-used, no
revocation-within-seconds. A later ticket (SR-087 included) should not reopen
this record to argue for per-worker credentials: nothing in the design needs
them, and the LB would make them useless anyway.

Delivering the credential is also what allowed `DICON_HOST=0.0.0.0` into the run
command, ending the LB/health-extension split brain — SR-020's rule is satisfied
because both arrived in the same change. **No NSG rule was opened.**

### Artifact storage: Azure Blob Storage, `centralindia`

Same region as the dev VM `sr-mt-01`, so intra-region egress to the VM is free;
the artifact is ~1.1 GB per state file and every additional host pulls it. The
decision stands and **it has been executed** — SR-005 is DONE. What exists as of
2026-08-19: storage account `speechrelayartifacts` (resource group
`speechrelay-artifacts`, `centralindia`), private container `models`, prefix
`dicon-serve/2026-08-19-amd64`, 8 blobs / 1,588,535,117 B. Access is **RBAC
only — no account keys, no SAS**: `sr-mt-01` holds a system-assigned managed
identity with Blob Data Reader scoped to the container, and a fresh-directory
download on that VM using only that identity verified all 7 `SHA256SUMS`
entries, exit 0. Operational detail, including what "immutable" does and does
not mean here, is `DEPLOYMENT.md` §9.

### SR-008 capacity re-measurement: COMPLETE (2026-08-21) — and what the freeze lifts for

**The measurement landed.** `sr-bench-16` (`Standard_F16als_v6`, centralindia,
AMD EPYC 9V74, 16 physical cores, SMT off, $0.6260/hr), venv not container,
published AMD artifact verified (`sha256sum -c SHA256SUMS` exit 0), 120 s
sessions verified per arm, `max_asr_batch_rows=2` throughout, TS enrolled on the
full 12 s. Full record: `AZURE_VALIDATION.md` §16; raw JSON in
`sr008-20260821/`.

**What it found.**

* **8 MT sessions per 16-core host**, as **eight 2-core workers**, 2.34 s lag
  p99 at 81% CPU. Two independent runs agree to 0.03 s.
* **8 TS sessions** at the same layout, 2.43 s p99, on a *cleanly flat* curve.
  **TS is not 3x MT** — same capacity, same price, at the winning layout.
* **The answer to the ticket's question is NO.** Density does **not** improve
  with worker width. The rule is **one session per two physical cores**, and it
  holds identically at 4 cores (2 sessions, §15) and 16 (8 sessions). **Scaling
  is linear; a bigger host buys no unit-cost discount.**
* **$0.078 per MT session-hour**, against the 4-core host's measured $0.079.
  Unit cost is **flat with host size**. Density is not a lever, and §13's hope
  of better economics at scale was an artefact of 12-second arms.
* **§13's headline "12 MT per host" is wrong by 3x** — that layout (`4x4`)
  diverges at 8 and collapses at 12; its real ceiling is 4. §13's TS `4x4` = 4
  figure and its wide-prefill result both reproduce.
* **A 2-core worker sustains exactly 1 session and collapses at 2**, dropping
  every connection it holds (WebSocket 1011). Co-tenant workers are unaffected,
  so isolation works — but **the service has no graceful degradation at the
  overload boundary.** Not tracked anywhere yet.
* **"Cores bind, RAM never does" survives**, and nearly failed to a measurement
  error: summed RSS at `8x2` reads 25.9 GB of 31 GB, but **true Pss is
  16.22 GB** — summed RSS double-counts the shared mmapped artifact. Budget
  ~2.0–2.2 GB true physical per 2-core worker.

**THE QUOTE-FREEZE LIFTS — but only for what was actually measured.**

**Cleared to quote**, with the SKU and session length stated alongside:

* MT: **8 sessions / 16-core `F16als_v6`**, **$0.078 per MT session-hour** at
  the measured $0.6260/hr pay-go rate — **stating the caveat** that this arm is
  *marginal*, rising ~12.5 s of lag per hour of session, and is honest for 120 s
  sessions only.
* MT, clearly flat: **4 sessions at `4x4`, $0.157**.
* TS: **8 sessions / host, $0.078**, on a flat curve. TS single-worker: 3
  sessions at `1x16`.
* The **linear-scaling rule** (one session per two physical cores) across the
  4-core and 16-core hosts.
* The 4-core host's **$0.079 / 2 MT sessions** (§15), now corroborated.

**Still frozen — do NOT quote:**

* **Everything in §7 and §13.** 12-second arms. Superseded, kept only as record.
* **Any hour-long-session capacity or price.** 120 s is the longest measured.
  The MT figure is explicitly not established beyond it.
* **Any 4-speaker MT figure.** All audio was two-speaker; sessions consumed
  ~2 ASR rows. 4-speaker will cost more and is unmeasured.
* **Any MT, TS, overlapped-speech or 4-speaker accuracy claim on the AMD
  bytes** — and any accuracy claim derived from *this* campaign, which measured
  throughput and latency only and scored nothing.
  > **Partially lifted 2026-08-21 (SR-070).** An accuracy claim on the AMD
  > artifact `32e7ef59…` is now permitted **for the single-speaker ASR path
  > only**, at the gated numbers — non-inferior to the Intel build on the full
  > 2,620-cut corpus, worst arm **+0.0207 pp, 95% CI upper +0.0823 pp**, margin
  > +0.10 pp — and **only with the diarizer-bypass caveat attached**, because
  > the gate hard-codes an all-target STNO and rejects multi-speaker cuts. Say
  > "passes with 0.018 pp of margin", never "comfortably". See the adopted entry
  > above and `ACCURACY.md` §8. Every other item in this list stays frozen.
* **Reserved-instance pricing.** Only the $0.6260/hr pay-go rate was confirmed
  today. §13's 1-yr $0.388 / 3-yr $0.250 rates were not re-checked, and its
  per-session figures built on them are void because the session count changed.
* **Any other SKU, region, host size or CPU vendor**, and any **fleet or
  autoscaled** figure. One host, one region, one run per arm except the two
  repeated operating points.

**Why the freeze can lift at all:** the thing it existed to prevent was quoting
numbers derived from 12-second arms that hide accumulated lag. The arms above
were verified at 120.0 s each, lag was judged by its *slope across the stream*
rather than a percentile, and the two headline operating points were run twice.

### SR-008 capacity re-measurement: UN-DEFERRED and scoped (2026-08-20) — and still no number may be quoted

**The 2026-08-19 deferral is reversed.** Its reasoning is preserved here because
the *way* it was wrong is the point: it read *"there is no traffic, the product
stays on the single 4-core dev VM, and neither a vCPU quota raise nor
autoscaling is being pursued, so long-session re-measurement buys nothing right
now."* That is an **operations** argument, and operations was never what this
ticket was for. SR-008 is a **pricing** question. Pricing sits upstream of
EPIC C (metering, billing) and EPIC D (web presence, which has to show a price),
and neither can be built on figures nobody is permitted to quote. **The deferral
is superseded because its rationale was misframed, not because circumstances
changed** — no new traffic, host or quota arrived.

**New scope, deliberately narrower than the original ticket.** One **16-core**
host (`F16als_v6`, `centralindia`); **MT and TS** arms; sessions of **at least
120 s**; worker widths swept **down to 2 cores**; lag confirmed **FLAT, not
merely small**. The question it exists to answer: **does density improve with
worker width** — does a 16-core host do materially more than 4x what the 4-core
host does? The number to beat is the one long-session measurement that exists:
2 MT sessions on `sr-mt-01` as 2x2-core workers, 2.29 s lag p99, flat, $0.079
per MT session-hour (`AZURE_VALIDATION.md` §15).

**Un-deferring is NOT approval to provision.** An `F16als_v6` is a billable
resource; the owner must be asked before it is created. As an **estimate only** —
roughly 4x the `F4als_v6` rate of $0.157/hr, so on the order of **~$0.63/hr** —
a few hours of arms is a few dollars, but that rate must be confirmed against
actual Azure pricing before anyone quotes it. `az vm deallocate` stops billing;
`az vm stop` does not.

**[HISTORICAL — the measurement landed 2026-08-21; see the entry above for what
the freeze now lifts for.]** **The quote-freeze STANDS, unchanged, until the
measurement lands.** No capacity
figure and no price figure may be quoted to anyone — customer, investor, landing
page or README. Every sessions-per-host and cost-per-session-hour figure in this
repository descends from **12-second benchmark arms**, and lag accumulates
whenever a worker is below realtime: the same host read 3.13 s lag at 12 s of
audio and 11.02 s at 30 s under identical load. **Un-deferring the ticket does
not lift the freeze; only completing it does.** See `BACKLOG.md` SR-008 and
SR-033.

### MT/TS accuracy on AMD (SR-091, #59) stays `P1` — asked and answered (2026-08-22)

The SR-070 gate certifies the **single-speaker ASR path** on the published AMD
bytes and explicitly bypasses the diarizer, so MT and TS accuracy on AMD are
ungated. The owner was asked whether that promotes to `P0` and **decided it does
not** — it gates *quoting* an MT/TS accuracy number, not serving, and the
quote-freeze already forbids the quote. It stays `P1`. Do not re-litigate the
priority; do re-read the three SR-070 caveats before writing any accuracy claim.

### Self-serve stack: build all of it; single design partner REJECTED (#63, 2026-08-25)

The owner rejected #63's proposal to serve one hand-onboarded customer and defer
metering, quotas, payments, dashboard and docs. **Build the full self-serve
stack.** #63 is closed as rejected, not done — nothing was built for it.

Doing that exposed a substrate no ticket owned: an API key belongs to nobody.
`KeyRecord` is `key_id`, `label`, `created_at`, `revoked_at`, `last_used_at`
(`dicon_serve/service/keystore.py:58`) — no account, org, plan or usage record,
so metering has no tenant and quotas have no plan. Tracked as **#68** (SR-100),
which carries the full architecture and the rejected alternatives. In brief:

* **Lago, self-hosted** (AGPLv3) for metering + billing (#27, #28) — the
  money-correctness work is solved; do not fork it into a proprietary product.
* **`speechrelay-control`**, a new Next.js + Postgres repo, holds the control
  plane and the dashboard (#34). `dicon_serve` stays a pure inference worker and
  gains no account or billing routes.
* **Worker coupling: extend the existing key store.** The control plane writes
  plan/quota onto the key record; the worker reads it through the
  `_CachingKeyStore` it already uses. Usage flows back asynchronously to Lago.
  A synchronous admission call was rejected: it would put control-plane latency
  on session start and control-plane downtime would stop every new session.
* **Azure Container Apps + Postgres Flexible Server.** Billable, not created,
  owner approval required. The $30–60/mo figure is an estimate, **not a quote**.
* **Stripe**, because Lago's native connectors are Stripe/Adyen/GoCardless;
  Razorpay would be webhook glue we maintain. The India e-mandate and FIRC/GST
  question is real and is an accounting problem, not an engineering one.
* **Auth.js with GitHub + Google OAuth** — no password storage, no reset flow.

Nothing here is built, deployed or measured. The decision record is all that
exists.

### Subscription: stay on Visual Studio Enterprise for now — DEFERRED

Roughly $150/month of credit, and there is no customer traffic to jeopardise
during Phase 1. **This does not stop being a launch blocker.** VS Enterprise is
dev/test-only under Microsoft's terms; serving customer traffic on it breaches
those terms and risks the subscription being disabled mid-traffic. SR-002 must
close before the first external user.

### First market: self-serve developers, anywhere — no data residency

The launch audience is self-serve developers with no geographic restriction, and
**no data-residency guarantee is offered**. The stated public position is that
we do not offer data residency. Processing runs in `centralindia` today; that is
a description of where we run, not a commitment to a customer. This scopes
SR-062 to disclosing the position honestly rather than engineering multi-region
processing, and SR-060's policies must state it plainly.

### Source control: a private GitHub repository

Visibility is settled: **private**. **Created and pushed 2026-08-21:**
`https://github.com/adnan-azmat/speechrelay`, private confirmed via the API
(`isPrivate: true`), remote `origin`, default branch `perf/engine-efficiency`.
Before the first push, the full 57-commit history was scanned for HF tokens,
Azure account keys, SAS signatures, private keys and `.env`/credential files —
**none found**. The only GUIDs present are the public Azure **role-definition**
constants `2a2b9908…` (Storage Blob Data Reader) and `7f951dda…` (AcrPull),
which are documented Microsoft identifiers, not subscription or tenant IDs.

**Only `perf/engine-efficiency` was pushed.** The local branches `se_dicon_en`,
`spike/cow-lanes` and `spike/per-token-quant` remain local-only and are
therefore still exposed to single-disk loss — pushing them was not part of the
2026-08-19 authorisation and needs the owner.

**APPROVED by the owner, 2026-08-19:** creating the private GitHub repository
under `adnan-azmat`, adding it as the remote, and pushing
`perf/engine-efficiency` are authorised. Two conditions hold regardless:
the repository must be **private** (it carries deployment detail and the
gated-checkpoint workflow), and **no secret may enter history** — the HF
token and any Azure subscription/tenant ID stay out of every commit. `gh` is authenticated as
`adnan-azmat` with scopes `gist, read:org, repo, workflow, write:packages` —
`write:packages` was granted by the owner on 2026-08-19 and verified with
`gh auth status`, so GHCR is credential-ready. Relevant to SR-083.

### NOTSOFAR-1 IS in the fine-tuning corpus — the assumption was refuted (2026-08-20)

**The 2026-08-19 assumption that NOTSOFAR-1 was absent from the SE-DiCoN-en
fine-tune is WRONG and is withdrawn.** The owner read the fine-tuning manifest
on 2026-08-20: NOTSOFAR-1 is listed at **weight 6**, at
`se_dicon_ml_v1.yaml:53-54`. That file is in the DiCoNe training tree, outside
this repository, so it cannot be cited from here — the read is the owner's, on
that date, not an agent verification in this repo.

**It does not block anything.** NOTSOFAR-1 is **CC BY 4.0**, verified from the
dataset's `DATA_LICENSE` and the `LICENSE.txt` shipped with the data on Hugging
Face. Commercial use of a model trained on it is permitted; what is owed is
**attribution, not permission**. `NOTICE` §4 now carries it; the
`Adnan256/SE-DiCoN-en` model card does not yet (SR-084). Full text:
`LICENSING.md` §6.

Worth keeping for the shape of the mistake: a recollection-based assumption,
correctly labelled as an assumption, propagated into five documents and was
overturned the moment someone opened the source file. Labelling it helped;
opening the file sooner would have helped more.

**OWNER DIRECTION, 2026-08-20 — do not reopen this.** Licensing is **not a
launch blocker**, and corpus and model licence questions are **not to be
investigated further**. SR-006 is closed on this basis. Do not spend further
effort enumerating corpora or re-reading licences; the remaining work is the
attribution in SR-084 and nothing else.

### EPIC A (cloud-agnostic serving) is premature — demoted to `P3` (2026-08-20)

**Helm, Terraform and multi-cloud abstraction are over-engineering for a product
with no customers, one 4-core dev VM, and no authentication exercised on any
live deployment.** (CI and the registry were both added 2026-08-22, after this
decision; neither changes the reasoning — there is still no customer, still
one dev VM, and nothing has ever been deployed through either.)
Nothing in EPIC A is reachable until there is a second host or a paying customer.
SR-010 (storage-interface abstraction), SR-011 (Helm chart), SR-012 (Terraform
replacing Bicep) and SR-013 (workload identity abstraction) all drop to `P3`.

**Deferred, not rejected** — no ticket body was deleted. **Re-entry trigger:** a
second host, a Kubernetes target, or a second cloud actually being adopted.

**One ticket was pulled out rather than demoted.** SR-014 (pin worker CPU sets
portably) moves into **EPIC E — Operations at `P1`**. The core-selector
lives in `deploy/azure/cloud-init.yaml`, the same file the SR-004 smoke test (job
`2509`, arm 2) proved cannot start the service at all (SR-085). Moving that
selector into the container entrypoint is a **correctness fix in shipped code**,
not cloud-portability speculation. Its fail-closed behaviour when it cannot find
whole cores is retained as a requirement.

### The production run command is broken — fix it next (2026-08-20)

Filed as **SR-085**, `P0`, in EPIC 0, because it blocks every deploy.
`deploy/azure/cloud-init.yaml`'s hardened `docker run` has never started the
service and, as written, cannot: under `--read-only`, numba cannot write its
in-tree cache beside `librosa/core/notation.py`, so NeMo's mel preprocessor fails
to instantiate and uvicorn exits before `/ready`. Measured in smoke job `2509`,
`node01`, 2026-08-20, arm 2. **The image is sound** — arm 1, same image without
`--read-only`, passed all ten gates; the defect is in the run command.

A **second, independent defect** sat behind it: NeMo untars the full
471,367,680 B `sortformer.nemo` into `TMPDIR` on every start, against a 256 MB
`/tmp` tmpfs. Startup never reached the untar, so it was never observed — only
predicted.

### Resolved 2026-08-20 — the fix, and why this one

Smoke job **2600** on `node01` closed both defects with **17 of 17 gates true**,
`complete` derived. The chosen fix changes no image and no engine default: keep
`--read-only`, add `NUMBA_CACHE_DIR=/tmp/numba-cache` and
`MPLCONFIGDIR=/tmp/matplotlib`, and size the tmpfs
`mode=1777,size=768m`.

**Why `NUMBA_CACHE_DIR`.** `numba/core/caching.py:376-382` tries five locator
classes in order. `UserProvidedCacheLocator` is **first** and its only gate is a
non-empty `NUMBA_CACHE_DIR`; its cache path does not depend on the source file's
directory. The two locators that would otherwise apply both call
`ensure_cache_path()` (`:108-112`), which write-probes with
`tempfile.TemporaryFile` — and `site-packages` and `$HOME` are both read-only.
With no locator, `:423` raises rather than degrading to no caching.

**A build-time numba warm-up was measured and REJECTED — it does not work.** On
a read-only test rig with a fully populated, valid `__pycache__` already
present, numba reproduced the identical `RuntimeError`. The locator is chosen in
`CacheImpl.__init__` *before* any read/write distinction exists, so a cache
**hit** still requires a **writable** locator. This is the trap worth
remembering: pre-warming looks like a fix, ships clean, and does nothing.
Startup cost of the redirect is ~0 (`import librosa.filters`: 0.80 s cold vs
0.78 s warm — librosa's `cache=True` functions compile lazily, so nothing is
written at import).

**`--read-only` was kept, deliberately.** It is defence-in-depth, not
load-bearing: the models are already mounted `:ro`, the container is `--rm` from
a digest-pinned image so an attacker's writes vanish on restart anyway, and the
service is unauthenticated regardless (SR-020). What stands between this service
and an attacker is SR-020, not this flag. But keeping it costs exactly two `-e`
flags, so dropping it would trade a real if small posture for nothing.
`MPLCONFIGDIR` is **cosmetic** — matplotlib already fell back successfully; it
only silences a warning. `size=768m` clears the measured 449.5 MiB extracted
tree with ~318 MiB of headroom, and a tmpfs `size=` is a cap, not a
reservation. Peak cgroup charge during the diarizer restore is ~3.94 GB against
`--memory 6g` — **do not shrink `--memory`**.

**This does NOT mean `cloud-init.yaml` works.** It had three independent startup
defects; SR-085 fixed two. The third — `:49`'s `test ... -eq 16`, which demands
exactly 16 whole cores and so cannot start on the 4-core dev VM — is SR-014.
No host has yet executed that file end to end. Deferred to **SR-086**: baking
the two env vars into `docker/Dockerfile`, which is their durable home, on the
next legitimate rebuild. Full evidence: `OPEN_ITEMS.md`; ticket: `BACKLOG.md`
SR-085.

### Key-store lookup throttle: global token bucket, not per-source-IP (SR-097, #65, 2026-08-24)

`DICON_KEYSTORE=table` behind a routable address lets an unauthenticated
caller defeat the negative cache with fresh random-but-well-formed tokens,
forcing one Azure Table point read per request on a CPU-bound inference host.

**Rejected: per-source-IP throttling.** Behind the chosen ingress (#31,
Cloudflare Tunnel), the worker sees a near-constant client address — the
tunnel is the peer — and the real client IP would have to arrive as
`CF-Connecting-IP`, unvalidated client-supplied input. A per-IP control built
on that header would look effective in review and do nothing in production;
worse, it adds a spoofable input to the auth path. Not merely deferred —
rejected as the wrong mechanism for this ingress shape.

**Adopted: a single global token bucket** around lookups that actually reach
storage (`_CachingKeyStore.verify`, `dicon_serve/service/keystore.py`). Cache
hits cost nothing; a successful verification is refunded; an exhausted budget
skips the storage read and returns `None`, which `_authorize` already turns
into a 401. `DICON_KEYSTORE_LOOKUP_RATE` (100/s) / `_BURST` (200), either 0
disables it. Bounds storage reads, not request volume; response time is still
throttle-state-dependent (timing-distinguishable); the defaults are a
judgement call, not measured against any real workload.

### Ingress: `cloudflared` moves to its own subnet tier, `10.42.2.0/24` (SR-040, #31, 2026-08-24, PROVEN 2026-08-28)

The first real deployment of the tunnel assets (RG `sr-tunnel-proof`) found
`cloudflared`, running on a worker in the `workers` subnet
(`10.42.1.0/24`), cannot reach the private LB frontend
(`10.42.1.10:8000`): Azure's internal Standard load balancer does not
hairpin a backend VM back to itself through the frontend. Opening the NSG
to the whole `10.42.1.0/24` range did not fix it — 3/3 attempts still timed
out while `localhost:8000/ready` and the LB health probe both worked, which
rules out the NSG and points at the LB itself.

**Decision: give `cloudflared` its own ingress-tier subnet,
`10.42.2.0/24`, separate from the workers.** This is not a new mechanism —
`main.bicep`'s NSG rule already restricts worker port 8000 to
`ingressSourcePrefix`, defaulted to `10.42.2.0/24` since SR-092, anticipating
exactly this split. The subnet itself was never created and the tunnel was
attached to the wrong tier. From a separate subnet, `cloudflared` reaches the
LB as an external client of the VNet topology rather than a backend member
of it, which is the shape internal Standard LB actually supports.
**Implemented 2026-08-25** (`3764fe6`). `cloudflared` now runs on its own
conditional `dicon-ingress` VMSS in the new `ingress` subnet, configured by a
standalone `cloud-init-ingress.yaml`; the two-half `cloud-init-tunnel.yaml`
splice fragment is deleted and the worker cloud-init is back to the
twice-proven SR-092 bytes minus two comment lines. The same change scopes Key
Vault access per secret and opens the rolling-upgrade health gate below three
instances. Verified offline only at the time.

**PROVEN on a real host 2026-08-28, RG `sr-ingress-proof`, `eastus`** (deployed
and deleted the same day; `southindia` ruled out — it offers zero VM SKUs to
this subscription, not merely a quota shortfall). `Standard_F4als_v6 x1`
worker + `Standard_B2ts_v2 x1` ingress, `enableCloudflareTunnel=true`:
`https://ingress-proof.speechrelay.online/ready` returned 200 over Internet ->
Cloudflare edge -> `cloudflared` in `10.42.2.0/24` -> private LB
`10.42.1.10:8000` -> worker — the exact hairpin path that failed from the
workers subnet. The auth fence held over the tunnel (401/200) and a real
2-speaker MT transcript came back clean. A second `az deployment group create`
against the live scale set reached `Running` and began a rolling upgrade
(both instances non-healthy at the time) instead of deadlocking, confirming
the health-gate fix too. Read narrowly: 30 s clip, one client,
`instanceCount=1`, `ingressInstanceCount=1` — no capacity, RTF or accuracy
claim; the bandwidth funnel through a single `cloudflared` replica remains
unmeasured; `enableCloudflareTunnel` still defaults to false.
Full defect list and the diagnostic that isolated the LB (not the NSG) as the
cause: issue #31 (`gh issue view 31 --comments`), `docs/archive/JOURNAL.md`
2026-08-24/28.

### Control plane: a separate repo coupled by the key-record format, not a call (SR-100, #68, 2026-08-25)

An API key belonged to nobody — `KeyRecord` is five fields with no account,
org, plan or project — so metering (#27) had no tenant and quotas (#29) had no
plan. Owner decision: build the full self-serve stack (#63 rejected), with the
control plane in a **new repo, `speechrelay-control`** (Next.js + Postgres +
Drizzle + Auth.js), metering and billing on **self-hosted Lago**, payments via
**Stripe**. `dicon_serve` stays a pure inference worker and gains no account or
billing routes. Full architecture and the rejected alternatives: issue #68.

**The coupling is the shared key-record format, not a network call.** The
control plane writes the record; the worker verifies it with its own
`_CachingKeyStore` behind the existing 5 s cache. A synchronous admission call
was rejected — it would put control-plane latency on session start and its
downtime would stop every new session fleet-wide. Consequence, stated plainly: a
control-plane outage makes key data **stale**; it does not stop sessions.

Two properties of `keystore.py` this depends on, both now pinned by
`tests/test_control_plane_vendor_pin.py` (6 tests, 0.36 s):

* **Timestamps must be `+00:00` with 6 fractional digits, never `Z`.** The image
  is `python:3.10-slim-bullseye`, and 3.10's `datetime.fromisoformat` rejects a
  `Z` suffix and accepts only 0/3/6 fractional digits. JavaScript's
  `Date.prototype.toISOString()` emits `Z` with 3 — the obvious default on the
  writing side produces records this worker cannot parse.
* **Unknown extra fields survive verification, but not a `FileKeyStore`
  mutation.** `_decode` ignores unknown keys, so the `plan_code`/quota fields
  #27–#29 will attach do not break auth. But `FileKeyStore` rewrites the whole
  file through `_encode` on every mutation — including the routine `last_used_at`
  flush — and drops them. `TableKeyStore` patches with MERGE and preserves them.
  Production is Azure Table, so this is safe; the file backend is **not** a
  faithful stand-in for it.

`speechrelay-control` vendors `keystore.py` byte-for-byte at
`interop/dicon_serve_keystore.py` and runs it against records it writes; the pin
test above fails here if the source drifts, so re-vendoring is forced into the
same change.

### Admission cap now derives from worker width, but only from measured points (#58/#39, 2026-08-28)

`deploy/azure/cloud-init.yaml` set `-e DICON_MAX_SESSIONS=4` as a hard-coded
literal, while `DICON_THREADS` right beside it was correctly parameterised
from `main.bicep`'s `workerCores`. Effect: SR-008's overload-boundary arms on
narrower hosts showed `rejected = 0` — the service kept admitting sessions up
to the stale 16-core value and only dropped them once actually overloaded,
instead of rejecting at the door as designed.

**Decision: derive `DICON_MAX_SESSIONS` from worker width, but only where a
session count has actually been measured.** `dicon_serve/service/config.py`
gains a `MEASURED_MAX_SESSIONS` table (2 cores -> 1 session, 4 cores -> 1
session — both from the existing SR-008/capacity record, `docs/OPEN_ITEMS.md`)
and `resolve_max_sessions()`. Any width not in the table keeps the legacy
default of 4 and logs `admission.width_unmeasured`, so an unmeasured-width
admission cap is visible in the logs rather than silently trusted. Rejected
alternative: interpolating or extrapolating a curve through the two measured
points — this project's standing rule is never to extrapolate capacity, and
two points is not a curve.

This does not create a new capacity number: there is still no trustworthy
`DICON_MAX_SESSIONS` value for any width above 4 cores. `DICON_MAX_ASR_ROWS`
is untouched (see CLAUDE.md invariant `max_asr_batch_rows = 2`, which governs
per-request ASR batching, not this session-admission cap). Fast tier:
341 passed / 13 skipped. `scripts/check_deploy_assets.py`: 29 checks, exit 0.

**Proven on a real host the same day**: `sr-ingress-proof` (`eastus`,
2026-08-28) deployed this `cloud-init.yaml`, and its live 4-core worker
reported `limits.max_sessions = 1` through `/v1/metadata` — the hard-coded 4
would have been served before this change. So the derivation runs correctly in
a real boot script, not just against the offline checker.

One trap this change surfaced, worth remembering: a first attempt expressed the
derivation as a `$(case ...)` substitution introduced by a `#` comment placed
*inside* the backslash-continued `docker run`. That is valid bash **syntax** —
`bash -n` accepts it — but it silently **truncates** the command at the comment
and turns the remaining lines into separate commands, so the worker would never
have started. `check_deploy_assets.py` gained a check for exactly that pattern
(comment inside a line-continued command), verified to fail against the broken
input before being trusted green.

A `security-reviewer` pass then found the first cut of the admission checks
were substring matches dressed as properties: they accepted any `$`-expansion
and only required `$worker_cores` and `max_sessions=` to appear *somewhere* in
the script, so a regression routing the value through an unrelated variable
would have passed. They now bind to `$max_sessions` exactly and **execute** the
shell `case` for each measured width plus an unmeasured control, comparing the
result against `MEASURED_MAX_SESSIONS` parsed out of `config.py` with `ast`
(no package import, so the checker still runs without torch). That also closes
a drift risk nothing else covered — the shell mapping and the Python table are
two representations of one measured fact. Both failure modes were falsified
against broken input.

### Usage journal (SR-030, #27, 2026-08-28): cumulative not delta, processed not submitted, off the scheduler thread

Three decisions from the metering record-and-emit path #27 built, settled
together.

**Records are CUMULATIVE, never deltas.** Each record carries the session's
monotonic running total, so downstream aggregation is
`max(cumulative_audio_seconds)` per `session_id`. That makes replay, duplicate
delivery and same-instance reconnect idempotent by construction. Deltas were
rejected because they double-count on replay, and a metering pipeline gets
replayed by definition — retries, reconnects, shipper redelivery. Cost: each
record is slightly larger and a consumer must aggregate by max rather than
sum. Verdict: keep cumulative. There is a comment at the field saying so; do
not let anyone "optimise" it into deltas.

**Meter audio PROCESSED, not audio submitted.** The first implementation
metered `Session.audio_samples`, which `reserve_audio` advances at
ADMISSION, before inference runs. A session that submits 60 s and is then
cancelled with audio still queued would have been billed 60 s for work never
done — erring against the customer. Now uses
`Session.processed_audio_samples` (`audio_samples - queued_audio_samples`;
non-decreasing, so max-aggregation idempotency still holds).
`cumulative_submitted_audio_seconds` is carried alongside so an invoice
reconciles against the `audio_seconds` in the client-facing
`session.completed` event, which is the SUBMITTED figure and can legitimately
be larger. Consumers must bill on `cumulative_audio_seconds`. The checkpoint
hook moved with it, from the admission site to where audio is consumed — at
admission `reserve_audio` advances the accepted and queued counts together,
so processed audio has not moved and a checkpoint there would never have
fired. Caught by review, not by a test; the defect originated in the spec,
which told the implementer to hook where `audio_samples` advances.

**The journal writes on a dedicated thread, not inline on the scheduler
thread.** The first implementation did a synchronous `fsync`ed write on the
single model-owning scheduler thread. Write ERRORS were caught and counted, so
a full disk degraded accounting without touching inference — but a write that
STALLS has no timeout, so a hung network mount or a FIFO with no reader would
have blocked that thread and stalled inference for every session on the
worker. Now `emit` formats the record on the caller (so it remains a snapshot
of session state rather than a promise about later state) and enqueues on a
bounded queue drained by a dedicated writer thread. The queue is bounded
deliberately: an unbounded one trades a scheduler stall for unbounded memory
growth, which fails later and less legibly. A too-full queue counts as a
dropped record and does NOT consume a `seq`, so `record_id`s never collide and
the gap stays detectable. Cost, accepted: durability narrows to at-most-once
from the queue, fsynced once written — a queued record is lost if the process
dies, the same family of bounded loss the checkpoint interval already
accepts, erring in the customer's favour. `Scheduler.shutdown` drains with a
bounded join, so an orderly shutdown loses nothing and a stalled writer delays
shutdown rather than preventing it. Found by `security-reviewer` on the
implementing change. The pinning test was verified to HANG against the
synchronous version (timeout, exit 124) before being trusted — a "does not
block" test that has never been shown to block is not evidence.

The journal defaults to OFF and has never run on a host. No capacity, RTF or
accuracy number comes from any of this.

## Four-core workers, and a flat $0.90/audio-hour — owner, 2026-08-30

**Decided:** the shipped fleet is **4 x 4-core workers per 16-core VM**, not
8 x 2-core; the provisional list price is **$0.90 per audio-hour**; and it is
**one flat price for every speaker count**.

**Why four cores.** A genuine 4-speaker session costs about twice a 2-speaker
one (§17, measured on AMD). On 2-core workers 4-speaker traffic does not
degrade, it **collapses** — four of eight workers died outright and the
survivors were 29 s behind.

The decisive point is that **configuration cannot fix it**.
`expected_num_speakers` defaults to `"auto"`, and the real number of talkers is
not known until the diarizer has run, so admission cannot refuse the sessions
that kill the worker. Tightening `DICON_MAX_ASR_ROWS` to 2 would refuse every
`auto` request — the default path — and a caller who declares 2 and sends 4
still kills the worker. A worker has to survive whatever arrives, up to the
four speakers we advertise. Four cores is the narrowest width that does.

**What it costs:** four sessions per VM instead of eight, so $0.157 per
session-hour rather than $0.078. Rejected as a real loss: **$0.078 was never
available** to a service selling 4-speaker separation. It is a 2-speaker-only
number on a layout that dies on 4-speaker audio. Four-core workers are also
FLAT on 2-speaker traffic where 2-core workers are only MARGINAL, so this is
safer for the common case as well as the rare one.

**Why one flat price.** On 4-core workers a 4-speaker session and a 2-speaker
session occupy the same worker for the same time, so **they cost us the same**
and speaker-tiered pricing has no cost basis behind it. An earlier
recommendation to tier by `max_speakers` was withdrawn for this reason.

**Why $0.90.** Raw compute is $0.157/session-hour only if every worker is busy
every minute; at 50% utilization it is $0.314 and at 30% it is $0.523.
Utilization moves unit cost 3.3x and **we have no traffic, so it is assumed,
never measured**. $0.90 stays profitable at 30% utilization (42% margin) and
gives 65% at 50%. The commodity floor is ~$0.27/audio-hour (AssemblyAI's entry
tier plus diarization) and premium competitors are $0.57-$0.70; we are
deliberately above them, because separating overlapping speakers and following
one enrolled voice is a different product from labelling turns after the fact,
not a cheaper version of it.

**Provisional.** The owner set $0.90 "for now" and will revisit. #53 (long
soak) still separates the marginal from the flat basis, and #52 (repeats) means
every operating point is still one run of one arm.

**Consequences not yet done:** `main.bicep` and the Azure template still express
a 2-core layout (#38, whose title is now wrong); #58's admission work; and TS
may keep narrow workers but **only if measured** — every TS arm on record used
2-speaker audio.

## Data retention, storage defaults and go-live control — owner, 2026-08-30

Answers #46 (privacy policy, ToS, DPA) and #47 (retention and deletion). **None
of this is built.** The worker persists **no** audio or transcripts today; all
of it is new work.

**Audio and transcripts ARE stored, in account history** — reversing the
"we keep nothing" position I had recommended. Users refer back to their own
sessions in the web app. This makes us a processor of **stored** personal data,
which materially raises what the DPA must cover and makes storage our largest
security surface.

**Storage default is split by surface — owner's decision:**

* **Playground: ON by default.** It is our own demo, the user is usually the
  only speaker, and history is the point of it.
* **API: OFF by default**, opt-in per project. API traffic is real third-party
  audio: the people speaking are **not** our users and never agreed to
  anything. Default-on storage of their voices is the hardest thing to defend
  to a regulator, so the customer must switch it on deliberately and the DPA
  puts the duty to inform speakers on them.

**Retention is tiered.** Owner chose tiered; the concrete durations are my
proposal and are marked as such until confirmed: **playground 7 days, API 30
days**, then automatic deletion. A privacy policy has to state a number, so
these are placeholders that must be settled before publication, not left vague.

**Voiceprint / enrollment cache stays OFF**, but must be **easily togglable**.
Derived voice data used to identify a person is biometric special-category data
under GDPR; enabling it needs consent and a lawful basis, so the toggle must
not be flippable without the policy work that goes with it.

**We never train on customer data**, stated plainly in the policy and on the
marketing site. There is no pipeline that could: the checkpoint is fine-tuned
and frozen.

**No data residency guarantee** (#48 unchanged, and #46 requires this be said
explicitly rather than left for a template to imply).

**Go-live (#69) is deploy-then-deallocate, on the owner's word only.** No
standing production resource. The smallest real deployment is one 16-core
worker plus one small ingress VM; it is stood up when the owner asks, proven,
and torn down the same session — the pattern every proof has used. Nothing
runs between times, so there is no monthly burn.

**Caveat that must not be lost:** these documents can be drafted here, but a
privacy policy and especially a **GDPR Art. 28 DPA carry mandatory clauses and
should be reviewed by a lawyer before publication.** Drafting them is not the
same as being able to rely on them.

## Identity, trading name and mail — owner, 2026-08-30

**Sole trader, trading as "Speech Relay". No company, and the owner's personal
name is NOT to appear publicly beside the product.**

What that does and does not achieve, accurately:

* **Trading under a business name without incorporating is normal and legal.**
  A sole proprietorship needs no incorporation to use a trading name; a bank
  account in that name usually needs some proof of the proprietorship.
* **Stripe keeps the owner's name private from customers.** Stripe must verify
  identity to accept card payments — that is financial regulation, not a
  preference — but customers see only the **statement descriptor**, which can
  be `SPEECHRELAY`. So the payment path already delivers what the owner wants.
* **Incorporating would make the owner MORE public, not less.** Company
  registries publish director names (India's MCA among them). Sole trader plus
  an unpublished name is therefore *closer* to the goal than a company would
  be, which is the opposite of the intuition.
* **The cost is in the legal documents.** As a sole trader the owner IS the
  legal party, so terms naming only "Speech Relay" are what most indie SaaS
  publish but are weaker: harder for us to enforce, and some jurisdictions
  require the proprietor be disclosed. Accepted knowingly for a pre-revenue
  product; revisit if an enterprise customer or a regulator asks for a
  counterparty.
* **This sits uneasily with storing recordings.** "Operator unknown" is a poor
  position to be in if stored customer audio ever leaks. It is a real reason to
  revisit incorporation before the service holds much data.

**No governing-law jurisdiction has been chosen yet** — still outstanding, and
terms cannot be finished without one. A contract with no governing law does not
escape law; it lets a claimant choose the forum.

**GDPR, accurately:** a site merely being reachable from the EU is **not**
"targeting" (Recital 23), so the owner is right that accessibility alone does
not trigger it. Accepting EU signups and taking their money is a different
matter and moves the risk materially. Separately, whichever country the owner
operates from applies its own data-protection law regardless — the
infrastructure sits in `centralindia`, which points at India's DPDP Act as the
regime that actually binds us, not GDPR.

**Cloudflare Email Routing: APPROVED** for `contact@`, and more addresses as
needed. Two blockers, both requiring the owner:

1. **The existing API token cannot do it.** Verified 2026-08-30: the token is
   valid and reads the zone's DNS (0 records) but Email Routing returns
   `10000 Authentication error`. It needs **Email Routing Rules (Zone, Edit)**
   and **Email Routing Addresses (Account, Edit)**, or a new token with them.
2. **Destination verification is a link in the owner's own inbox** and cannot
   be automated at all.

`cloudflared` cannot do any of this — it is the tunnel daemon. Email Routing is
the Cloudflare API or the dashboard.

Note that Email Routing handles **receiving** only. Sending from the domain —
#68's Auth.js login mail and Stripe receipts — additionally needs SPF, DKIM and
DMARC, which the zone still does not publish.


## Overload, quota and the playground cap — 2026-08-30 (second session)

### The overload boundary refuses by speaker count, and the keepalive is chosen (#58)

`MEASURED_MAX_SPEAKERS = {2: 2, 4: 4}`, resolved by worker width exactly as
`MEASURED_MAX_SESSIONS` is, and `Scheduler._create` refuses a declared count
above the cap with the **same retryable `Overloaded`** every other ceiling
raises. Evidence is #51: no 2-core worker served a 4-speaker session
acceptably, and TS was not exempt.

Two consequences that were decided rather than fallen into:

* **`auto` counts as 4.** It already reserves four ASR rows and the true talker
  count is unknown until the diarizer runs, so exempting it would be a hole
  through the cap that every default request takes.
* **On the shipped 4-core fleet the cap is 4, so nothing changes.** This only
  bites a worker configured narrower than its traffic.

`ws_ping_timeout` is now set explicitly to **60 s**
(`DICON_WS_PING_TIMEOUT_SECONDS`). Uvicorn's unchosen 20 s default was
deciding where "degraded" became "dead" — an event loop blocked past it closed
every session with a hard `1011` instead of a retryable `overload`. **60 is a
chosen policy value, not a measurement.** Do not cite it as measured, and note
that changing it moves the collapse boundary, so campaign arms either side of
this change are not comparable on collapse.

### The audio quota warns, then cuts at 1.25x (#29)

Owner's choice among three options. A running session that crosses its key's
quota gets **one** `quota.warning` event and keeps transcribing; it is
cancelled at `quota * 1.25`. **1.25 is a chosen policy value, not a
measurement**, configurable as `DICON_QUOTA_GRACE_MULTIPLIER`.

Rejected: cutting exactly at the quota (stops a paying customer's live
transcript mid-sentence) and enforcing only at admission (the status quo, under
which one session admitted just under its quota could run a full hour unbilled
against its limit).

The three inversions that would be expensive to get wrong, each now pinned by a
test: a `null` quota means **unlimited, not zero**; `key_id is None` is an
operational principal and is never capped; billing counts audio **processed**.

### The playground is capped at two speakers (#33)

Owner decision. The playground sends `expected_num_speakers: 2` rather than
`"auto"` (which meant 4), and points visitors at the API for more. **Whether
this buys more concurrent playground sessions per worker was explicitly
measured rather than assumed** — see `AZURE_VALIDATION.md` §18/§19. Do not
assume a 2-speaker cap doubles playground capacity without reading it.

### The Azure template expresses four workers per VM (#38)

`workersPerVm=4`, `workerCores=4`, worker *i* on port `8000+i` with its own NSG
rule, LB probe and LB rule; a `dicon-serve@.service` template unit; provisioning
moved to a one-shot unit so the model copy happens once per host. **Not
deployed.** Instance health remains a single per-VM signal keyed off worker 0 —
recorded in `OPEN_ITEMS.md` rather than half-solved.

A trap worth keeping: **a Bicep `[for ...]` loop compiles to an ARM `copy`
block and OMITS the property**, so a checker reading `properties["securityRules"]`
raises `KeyError` and any assertion on a literal N-element array is asserting on
something that does not exist. Validate the copy's `count` and `input` instead —
which binds the count to `workersPerVm` rather than to a hard-coded number, and
is the stronger check.

## Retention shortened, and voiceprints will be stored with consent — owner, 2026-08-30 (late)

### Retention: playground **24 hours**, API **7 days**

Supersedes the 7-day / 30-day durations published earlier the same day. Those
were my proposal, confirmed once and then shortened by the owner on the
reasoning that **a shorter promise is cheaper to keep and safer to make, and
shortening a published duration after launch is worse than getting it right
before anyone is relying on it.**

Nothing about the defaults changed: playground storage is still **on** by
default, API storage still **off** and opt-in per project, and usage records
(account id, project id, audio-seconds — no content) still survive content
deletion because they are billing data.

**The storage this describes still does not exist.** The worker persists no
audio and no transcripts. The docs site says so in a sentence pinned by a test,
and that sentence must survive every future edit to these durations.

Open and deliberately unanswered: **the storage cost of even this shorter
policy has never been estimated.** The durations were chosen for prudence, not
from a bill.

### Voiceprints: to be stored, but only behind real opt-in consent

Reverses "the enrollment cache stays off". The owner wants a user to be able to
save their voiceprint and skip re-recording 12 seconds every session.

**This is not a config flag and must never be shipped as one.** A voiceprint is
biometric special-category data — the same legal category as a fingerprint or a
face scan. Building it means, at minimum:

* explicit opt-in consent, with a durable record of **who** consented, to
  **what**, and **when**;
* a stated lawful basis, and a plain-language explanation of what is kept;
* a deletion path that actually removes the voiceprint;
* a look from an actual lawyer.

Until all of that exists, **the privacy policy's "Voice and biometric data are
not stored." stays exactly as written.** It is true today — the service derives
a voiceprint, uses it for the session and discards it — and a true protective
statement must not be softened into "we might" ahead of the machinery that
would make the softer version necessary. This is the one place where the
project's "documents may describe the INTENDED product" rule does **not**
apply, for the same reason the DPA's security-measures list does not: it is a
representation about what we hold, not a roadmap.

Sequencing consequence: this lands **after** #47's storage layer, not with it.
It is weeks of work with a legal dependency, and it is the only part of the
retention story that carries special-category obligations.

## Session content storage: the worker records, a timer ships — 2026-08-30

#47 parts 1+2. The worker persisted no audio or transcripts at all; now it can,
behind a toggle that is **OFF at every layer by default**.

**`ContentRecorder` mirrors `UsageJournal`.** Calls only format and enqueue onto
a bounded queue; a daemon thread owns the spool. The scheduler is the sole
model-owning thread, so a hung mount must degrade to counted dropped content,
never to blocked inference. Same reasoning, same shape — this was not a new
design decision, it was reusing a settled one.

**Three gates, all required:** `DICON_CONTENT_SPOOL` set, `store_content`
exactly `True` on the request, and a positive retention. **Absent, malformed or
dropped means DO NOT RECORD.** That inversion is deliberate and is the opposite
of `scopes`, where `()` means UNRESTRICTED: a bug that drops a scope widens a
token, and a bug that drops this field must not start recording someone's voice.

**Rejected: carrying the toggle on the key record.** That moves the vendored,
sha256-pinned `keystore.py` seam, which is how silent data loss gets shipped.
The fields ride on `SessionCreate` instead, additively. The cost is that the
worker trusts the caller's flag; per-project enforcement lives in the control
plane and is **not** enforced at the worker — recorded in `OPEN_ITEMS.md`.

**Retention is clamped at the worker** to `content_max_retention_seconds`
(604800), so the published 7-day API promise holds whatever a caller asks for.
The default is 86400, the published playground duration. **7/30 is dead** — the
owner shortened it to 24 h / 7 d on 2026-08-30 and the sites already say so.

**Spool contract:** `<session_id>/audio.pcm`, `transcript.jsonl`, and
`manifest.json` written LAST by atomic rename. The manifest's presence is the
only completion signal the uploader gets. On upload the manifest also goes
last, and the local copy is deleted only after all three blobs land —
re-uploading is idempotent, deleting content that never arrived is not.
Blobs partition by `project_id` first so a per-project deletion request never
scans another project's content. `audio_seconds` is `processed_audio_samples`,
matching what billing charges for.

**No storage cost has been estimated**, on either the old durations or the
shortened ones.

## Admission capacity is keyed by (cores, speaker cap) — 2026-08-30

`MEASURED_MAX_SESSIONS` was keyed by worker width alone. Width is the wrong key:
`2x8` carries **three** 2-speaker sessions per worker (§23) but only **one**
4-speaker session (§18), because roughly two thirds of a session's cost is the
per-session diarizer. A width-only table cannot express that, so an 8-core
worker fell through to a legacy default of 4 and over-admitted on both axes.

The speaker cap is now resolved first and fed into the session lookup. The
decision stays **per-worker** — no host-level or cross-worker load model was
introduced, on one run's evidence.

**Rejected: deleting the `(2, 2)` entry.** `8x2:8` ran exactly one 2-speaker
session per 2-core worker — precisely what that entry permits — and every worker
went below realtime (§23). Eight workers each within cap sank a 16-core host.
But deleting the entry falls through to the legacy 4, which is strictly worse,
so it stays at 1 with the caveat recorded in the source: **a per-worker cap only
holds at a measured FLEET layout**, and 2-core workers are not a supported
production layout at 900 s.

**Rejected: keeping the bash capacity table in `cloud-init.yaml`.** It was a
second representation of the same measured fact, guarded by a checker that
compared the two. It could not express the speaker axis at all. Deleting it and
letting the worker derive the value is stronger than policing the duplicate —
one representation cannot disagree with itself.

## Content deletion: the manifest decides, and billing is untouchable — 2026-08-30

Expiry is `ended_utc + retention_seconds` read from the **manifest**, never from
current config, so a later config change can never extend an already-promised
deletion date.

Delete order is the **reverse of upload — manifest first** — so a half-deleted
session reads as incomplete rather than as a manifest promising content that is
already gone. A 404 is success, so a retried tick converges.

Usage records are in a separate container and are **never** touched; the reaper
raises rather than running if the content and usage prefixes overlap. Deleting a
usage record loses revenue; keeping content past its date breaks a published
promise. Both directions are failures, so the isolation is enforced in code
rather than by convention.

## Go-to-market: playground first, API by waitlist — owner, 2026-08-30

The API works and is **deliberately not being opened.** The public product is
the free playground; API access becomes a **waitlist**. The reason is to see
real demand and real playground usage before opening the door — not a technical
limitation, and public copy must not imply one.

* **Playground: free, up to 2 speakers.**
* **Four-speaker sessions: a paid upgrade, built now and switched OFF** until
  real Stripe keys exist. The existing 503 `billing_disabled` gate is what keeps
  it dark.
* **API: waitlist.** The planned price **stays published** — $0.90 USD per
  audio-hour, billed on audio processed — labelled as planned rather than on
  sale. Unpublishing a price we already published reads as evasive, and a
  waitlist with no price fills with people who have no idea what it costs.

**The four-speaker upgrade has a measured cost basis, not an invented one.** On
the playground layout a 2-speaker session costs **$0.104/session-hour** (six fit
a 16-core VM at `2x8`) and a 4-speaker session costs **$0.313** (only two fit) —
see `AZURE_VALIDATION.md` §23 and §18. **A 4-speaker session costs almost
exactly 3x a 2-speaker one.** Whatever the upgrade is eventually priced at, that
is the ratio underneath it.

**Owner overruled a caution, on the record.** I flagged that building a payment
path and leaving it dark means an untested path gets switched on in a hurry. He
chose to build it dark anyway. The agreed mitigation is that it ships **fully
tested** — checkout, webhook grant, replayed-event no-op and bad-signature
rejection all covered — so flipping the switch is not the first time the code
has run.

Copy rules that follow from this, and must not drift: **do not say the API is
unfinished, in beta or overloaded** (two of those are untrue), and **do not
invent scarcity** — there is no seat limit, and inventing one is a lie a
customer could catch.

## Go-live shape — owner, 2026-08-30 (four answers)

1. **Hosting: Vercel + managed Postgres.** All four sites are Next.js. Azure
   keeps only the transcription workers. Accepts two extra vendors in exchange
   for a much faster, cheaper launch.
2. **Launch on the Visual Studio Enterprise subscription; move later.**
   **I flagged the risk and the owner accepted it, on the record:** VS Enterprise
   Azure credits are licensed for dev/test, not public production workloads.
   Microsoft can suspend the subscription, and a suspension takes a live
   playground down with no warning. **#9 stays P0 and becomes urgent the moment
   real users depend on this**, not something to forget.
3. **Day one = the playground, live and registration-gated.** Real sign-ups,
   real transcription. Not the dashboard, not the paid API.
4. **Budget ~$500/month ceiling, but the fleet is NOT always on** (owner,
   clarified same day). That ceiling is a cap, not a plan — the expected bill is
   far lower.

### On-demand, not always-on — which changes the shape of the whole thing

Always-on would be **$457/month** for one `F16als_v6` and eat the entire budget
with no redundancy. On-demand costs **only the hours it runs, plus the disk**:
roughly **$0.63/hour running**, and ~$10-15/month for the OS disk while
deallocated. Two hours a day is about **$50/month**, not $457.

**The mechanism is deallocate/start of one persistent VM, NOT VMSS
scale-from-zero.** The distinction is the disk. A cold VMSS instance runs
cloud-init, pulls the image and downloads the model — `sr-deploy-proof2` took
about **15 minutes** to reach `/ready` that way. A *deallocated* VM keeps its
disk, so the model is already there: `az vm start` had `sr-mt-01` SSH-able in
about a minute on 2026-08-30, and the service loads the checkpoint in ~20 s
(`load_asr_s 18.12`, `load_diar_s 2.02`).

**~1.5-2 minutes deallocated-to-ready is an ESTIMATE ASSEMBLED FROM PARTS, NOT A
MEASUREMENT.** Nobody has timed deallocated → `/ready` end to end. Measure it
before any UI promises a number.

When it is up it carries **six concurrent 2-speaker sessions** (§23); the
seventh gets a retryable `overload` refusal, the graceful boundary proved in
§22. The fleet must be **`2x8`, not the template's current `4x4`** — six
sessions against four on the same VM — with
`DICON_MAX_SPEAKERS_PER_SESSION=2`, which is the opt-in that unlocks
`(8, 2): 3` instead of the safe default of 1.

**SUPERSEDED 2026-09-05:** the operating ceiling is now **four**, not six —
see `AZURE_VALIDATION.md` §§24–26 and the #58 host budget (`One flock per slot
is the host budget`, below). Six remains the §23 bare-host measurement, not
the number to publish. Preserved as history.

**Who starts it is the open design question.** Owner-triggered measures no
demand (visitors find it dark). Scheduled hours are predictable but arbitrary.
Auto-start on first request measures real demand and costs almost nothing, but
needs the control plane to hold Azure credentials — a service principal scoped
to start/deallocate exactly one VM, which is narrow and defensible — plus an
idle auto-deallocate that must never kill a VM with a live session.

### The quota blocker

`centralindia` is **16/20 vCPUs, all 16 held by `sr-mt-01`** — a deallocated VM
still holds its quota. So a second 16-core host cannot be created at all. Either
**#10 (raise the quota — free, just a support request)**, or reuse/delete
`sr-mt-01`, which is the benchmarking rig carrying the `~/sr073` harness.
**Recommendation: file #10 now.** It costs nothing, takes time to be granted,
and blocks everything if left to the last moment.

## Who starts the VM, and what happens when it is full — owner, 2026-08-30

**The owner starts and stops the VM by hand.** No auto-start, no scheduler, no
Azure credential in the control plane. Simplest possible thing, and it removes
the whole service-principal surface.

**At capacity, free users are asked to wait; paid users get priority.**

### The refusal already exists — this is UI work, not scheduler work
*(Numbers superseded 2026-09-05: the enforced ceiling is now four, so the
**fifth** concurrent session gets the refusal — see §26 and #58. The
UI-work point stands.)*

The seventh concurrent 2-speaker session already gets an HTTP 503 with
`{"code": "overload", "retryable": true}`, and §22 proved the sessions already
running are undisturbed by the attempt (p99 moved 0.036-0.079 s). **The
playground only has to render that politely and offer a retry.** Nothing in
admission needs to change to say "please wait".

### Three things flagged to the owner

1. **"We are upgrading our compute soon" is a claim about the future, and there
   is no funded plan behind it.** The budget is a ~$500/month ceiling with one
   on-demand VM. This project's standing rule is that we do not publish things
   that are not true, and a promise of imminent capacity is one a customer can
   later notice we did not keep. **Honest alternative that costs nothing: "All
   sessions are busy right now. Please try again in a few minutes."** Use the
   honest version unless the owner directs otherwise.

2. **There are no paid users yet**, so priority has nothing to prioritise. The
   paid tier is the four-speaker entitlement, which is built and **switched off**
   pending Stripe keys (#28). Priority becomes real work the day that flips, and
   not before.

   When it is built, the shape is **reserved slots, never preemption.** Bumping
   a live free session to admit a paid one kills a transcription mid-sentence —
   that is precisely the failure #58 was opened to remove, and reintroducing it
   deliberately would be worse than the bug. Reserve N of the six slots for
   entitled principals and let admission refuse the rest as it already does.
   *(Six was the ceiling when written; the current ceiling is four — see
   `AZURE_VALIDATION.md` §§24–26.)*

3. **Manual start/stop means the demand experiment produces no data unless the
   misses are captured.** If the VM is off when someone arrives, they see a dark
   playground and we learn nothing — which defeats the reason the API was held
   back. **Log every attempt that arrives while the fleet is down.** That
   "someone wanted a session and we were off" count is the actual demand signal,
   it is cheap, and without it the owner is choosing to run an experiment that
   cannot report a result.

## Measurement: pace from an absolute clock, and report the sender's drift — 2026-09-04

The first live concurrency harness originally paced each chunk with
`await asyncio.sleep(0.32)`. That cumulative sleep accumulates overshoot: at
roughly 1.3 ms per iteration, the client falls ~0.004 s behind its own audio
clock per second of audio. Content latency is `recv_wall - (stream_start +
audio_end_s)`, so that sender drift is reported as rising server lag. Its
signature is indistinguishable from a worker below realtime.

This was measured, not hypothetical, on the live fleet minutes apart with the
same audio and fleet:

| pacing | sessions | slope (s/s) | p50 |
|---|---:|---:|---:|
| cumulative | 1 | **+0.0041** | 2.550 s |
| cumulative | 2 | **+0.0057** | 2.580 / 2.600 s |
| absolute | 1 | **-0.0000038** | 1.737 s |
| absolute | 2 | **-0.000135** | 1.683 / 1.973 s |

The absolute scheduler sleeps to a deadline derived from `stream_start` and
reports `sender_drift_s`, the sender's final displacement from its own
schedule. It read 0.94 ms, 0.78 ms, and 1.12 ms in the runs recorded in
`AZURE_VALIDATION.md`; that is what licenses reading their slope as a statement
about the server. The false conclusion narrowly avoided here was that the
worker was below realtime at one client; the apparent effect belonged entirely
to the measuring instrument.

The same path needed a separate correction: pace **before** each send, not
after. Audio covering `[t-0.32, t)` does not exist until `t` on a real
microphone. Sending it at `t-0.32` runs 320 ms ahead of realtime and biases
latency by -0.32 s. Against a local fake worker holding a fixed 50 ms delay,
p50 was **-0.26 s** (= -0.32 + 0.05) before the correction and **+0.060 s**
after.

**General rule: an instrument that derives its reference clock from its own
progress will report its own deficiencies as the system's.**

## The concurrent-session ceiling is four, and the harness said six was fine — 2026-09-05

`GO_LIVE.md` §0 published **six** concurrent two-speaker sessions. That rested
on §23's `2x8:6` arm: 900 s, FLAT, 94.7% host CPU, measured on a **bare
benchmark host** with an easier clip (overlap 0.243) and no tunnel or nginx.

The same question was measured again on 2026-09-05 through the real path:
Cloudflare edge → cloudflared → nginx `least_conn` → two workers × 8 threads,
one `F16als_v6`, `instanceCount=1`. Each arm ran for 300 s on 321.055 s of
concatenated Libri2Mix two-speaker audio, which is **near-continuously
overlapped and therefore harder than §23's clip**:

| sessions | slope (s per audio s) | verdict |
|---:|---:|---|
| 4 | −2.598e-04 | **FLAT** |
| 5 | +1.401e-03 | marginal |
| 6 | +1.103e-02 | **below realtime** |

**Verdict: publish four.** `GO_LIVE.md` §0 now says four. Five is marginal;
six nearly tripled latency (bucket p50 1.87 s → ~4.6 s), with the p90 tail
still rising at 7.22 s when the audio ran out.

**This does not overturn §23.** Both can be true: §23 measured an easier clip
on a bare host, while today measured a harder clip through production ingress.
The playground serves the harder condition, so four is the number to publish.

Nothing collapsed. Every session in every arm closed **1000** with 0 gaps and
0 errors: this is a latency limit, not a failure limit.

`scripts/soak_concurrent.py` printed `PASS` and `FLAT` for all three arms,
including six, because its default `--max-slope` is 0.02. The harness itself
labels that threshold "a harness heuristic, not a measured system invariant."

**General rule: a threshold verdict is not a measurement; read the curve, not
the PASS line.**

## Do NOT lower MEASURED_MAX_SESSIONS to match the host ceiling — 2026-09-05 — SUPERSEDED

**SUPERSEDED 2026-09-05 by owner decision.** The fleet's enforced capacity
must match the measured host ceiling of four, so `MEASURED_MAX_SESSIONS[(8, 2)]`
was changed from 3 to 2.

The obvious reaction to "the host holds four but admission permits six" is to
change `MEASURED_MAX_SESSIONS[(8, 2)]` from 3 to 2 in
`dicon_serve/service/config.py`. **Rejected.**

That constant is keyed by `(cores, speaker cap)` and is **per worker process**.
Two co-tenant workers each admit 3. The binding constraint measured today is
**per host**, and N=5 shows why the per-worker number is not itself wrong: one
worker carried 3 sessions at p50 2.62 s while its two-session neighbour ran at
1.88 s. Three per worker is achievable; 3+3 on one host is not.

Setting it to 2 would make a per-worker constant stand in for a per-host limit.
It would be wrong for any other layout — a `1x16` worker, or one worker per
host — and it would make the documented number match the wrong model.

`deploy/azure/cloud-init.yaml` deliberately does **not** set
`DICON_MAX_SESSIONS`, precisely so the deployed value cannot drift from the
measured table. Overriding it there was also rejected, for the same reason.

**What is actually missing is a host-level admission budget across co-tenant
worker processes.** Nothing expresses one. §23 already called the width-keyed
constants a modelling gap; this is that gap with production numbers on it. It
is tracked as **#58**, which now carries this evidence.

The consequence is live: until #58 is fixed, **admission will accept a fifth
and sixth session that the host cannot serve at realtime.** The published
capacity is four; the enforced capacity is six.

**CLOSED 2026-09-05:** #58 is closed — the host budget (`One flock per slot is
the host budget`, below; `AZURE_VALIDATION.md` §26) now enforces four across
the co-tenant workers. The sentences above are preserved as the pre-fix
record.

**General rule: a limit measured on the host must not be encoded in a constant
scoped to the process; the fix for a wrong scope is a new mechanism, not a
smaller number.**

## Enforced capacity must match measured capacity — owner, 2026-09-05 — SUPERSEDED by Entry B

**SUPERSEDED by Entry B below.** At a cap of 2 the two workers sum to exactly
four, so the host budget cannot fire; Entry B returns `(8, 2)` to the measured
3.

The owner's instruction is direct: if four is the correct number, use four.

The earlier objection was too strong. The `(8, 2): 3` entry was itself derived
from §23's arm of six sessions across two workers on one host — a **HOST**
measurement divided by `workersPerVm=2`. Replacing it with a fresher host
measurement divided the same way is consistent with how the entry was built,
not a change of scope.

The objection got one important thing right, and it still stands: the table is
keyed by `(cores, speaker cap)`, not `workersPerVm`, so `(8, 2): 2` is a proxy
correct only at two workers per host. A single 8-core worker alone on a host
would be under-admitted by it — today's 600 s run had one worker carrying three
sessions FLAT. The real mechanism is still **#58**.

The deployed change is right for the deployed layout and wrong in general; that
is an accepted, documented trade.

## One flock per slot is the host budget (#58, 2026-09-05)

**Decision: one advisory flock per slot in a shared host directory is the
per-host session budget.** A worker claims a slot with `open()` +
`flock(LOCK_EX | LOCK_NB)`, holds its file descriptor for the session's
lifetime, and reconciliation releases the slot from one site on the sole
model-owner thread. Slots are fungible, so this single reconciliation site is
correct for both claim and release.

The alternatives were rejected for specific failure modes:

* A shared counter file with a lock — **REJECTED**: it leaks a slot whenever a
  worker dies mid-session.
* Reaping stale leases by pid liveness — **REJECTED**: the two workers are
  separate containers with separate PID namespaces, so a pid written by worker
  0 is meaningless to worker 1.
* An nginx `limit_conn` cap — **REJECTED**: it lives on the INGRESS VM, so it is
  a fleet-level cap wearing a host-level name, and it can only emit a bare 503,
  never the protocol's `overload` / `retryable: true`.
* Deriving the host budget from `MEASURED_MAX_SESSIONS` — **REJECTED**: that
  constant is per worker PROCESS and this one is per HOST; keeping them
  separate is the whole point.
* Releasing the slot at each `sessions.pop()` site — **REJECTED**: there are
  five such sites and that is how slots leak. Release is by reconciliation from
  a single site, which works because slots are fungible and both claim and
  reconcile run on the sole model-owner thread.

The kernel is the reaper: on the loopback rig, worker 8100 held 3 slots and was
SIGKILLed with no drain; worker 8101 could claim again 0.31 s later. The kernel
released the flocks, with no reaper and no pid check. The fleet arm then
requested six sessions and served exactly four: each worker created 2 and
refused 1 while holding 2 against its own cap of 3, proving that the shared
host budget refused across process boundaries. The four served sessions closed
1000 with 0 gaps and a combined slope of -6.0526e-04 s per audio second — FLAT;
the refused two closed 1013 with `overload` / `retryable: true`.

## `MEASURED_MAX_SESSIONS[(8, 2)]` returns to 3 (Entry B, 2026-09-05)

**Decision: return `MEASURED_MAX_SESSIONS[(8, 2)]` to 3. This is NOT a
loosening.** At a cap of 2 the two workers sum to exactly 4, so the host budget
can never fire and #58's mechanism is INERT. Under uneven nginx splits, a cap
of 2 also UNDER-admits: a 5+1 split admits 2+1 = 3, a wasted slot. Three is
itself measured by §25's production-path 3+1 split, where the three-session
worker was FLAT.

The admission simulation across every nginx split, with per-worker cap and
budget both derived, is:

| nginx split | admitted | binding limit |
|---|---:|---|
| 3+3 | 4 | host budget refused |
| 4+2 | 4 | host budget |
| 5+1 | 4 | per-worker cap |
| 2+2 | 4 | |
| 6+0 | 3 | per-worker cap |

The 6+0 case is the residual #82 harm and has never been observed on a real
fleet.

## Playground entitlements are scope names, not KeyRecord fields (#87, 2026-09-06)

A playground credential carried the general `asr` scope and nothing else, so
`_enforce_scope(principal, "asr")` was the only authorization on the three
session-creation paths. Such a key could create a TS session or a four-speaker
session directly over the WebSocket. The playground UI hard-coding `mt_asr` is a
client-side restriction, not a security control.

Entitlements are now carried as scope names inside the existing
`KeyRecord.scopes` tuple: `mode_mt` / `mode_ts`, `speakers_1`..`speakers_4`, and
`store_content`, beside `asr`.

**Adding typed fields (`allowed_modes`, `max_expected_speakers`) to `KeyRecord`
was rejected.** It would force a keystore schema change, a Table-storage
serialization change, and a control-plane issuance change *before* the worker
could deploy — and #87 requires worker support to deploy first, so that ordering
is backwards. Scope strings need none of it: `keystore.py` already validates
scopes against `[a-z0-9_]+`, which admits `mode_mt` and `speakers_2`, and
already serializes them as a comma-joined string.

Three rules that are load-bearing and must not be relaxed:

* **Empty `scopes` stays UNRESTRICTED.** Pre-scope records, static fleet
  credentials and anonymous principals all present empty scopes, and the
  documented backward-compatibility contract is what keeps the fleet's own
  health and drain calls working.
* **`auto` counts as four speakers**, mirroring `Scheduler._create`, which
  already reserves four ASR rows for it. Exempting `auto` would leave a hole
  straight through the speaker cap.
* **A malformed `speakers_*` scope fails CLOSED.** Ignoring an unrecognized
  value would let an issuance typo such as `speakers_10` silently leave the key
  unrestricted — widening a grant instead of narrowing it, which is the wrong
  direction for a security control.

## A session id is not a bearer token, and a refusal must not say so (#87, 2026-09-06)

The attach endpoint authorized the caller and then claimed the session mailbox
without ever comparing that caller to the principal that created it, so any
valid key could attach to any other principal's session and receive its
transcript. The resume path had the same hole. Falsified against the unfixed
code: key B attaching to key A's session returned `(1000, 'session completed')`
— it streamed another principal's session to completion.

Ownership is the pair `(principal_kind, key_id)`, recorded under the **same**
`_event_lock` critical section that installs the session mailbox and checked
inside that same lock by `claim()` and `begin_resume()`. Reading the owner
outside the lock and claiming inside would be a time-of-check/time-of-use race.
Owner entries live and die exactly with `_event_queues` at both removal sites: a
leaked entry is a memory leak, a prematurely removed one locks a legitimate
client out of its own session.

**A refusal is byte-for-byte indistinguishable from an unknown session** — 4409
with the identical reason on the claim path, the identical `unknown_session`
`ResumeUnavailable` on the resume path — and the owner check runs **before** the
already-connected check so a non-owner cannot learn that a session is live.
Without that, the endpoint is an oracle for enumerating live session ids. Do not
"improve" these messages by making them more helpful.

**Session ids stay in operator logs, unhashed.** Once ownership is enforced a
session id is a correlation identifier, not a credential — which is what the
endpoint's own comment already claimed and what the code did not yet make true.
Hashing it would cost operators the ability to match a client-reported session
id to its log line, for no security gain. The ownership check is the control.

## The ASR-row cap is derived, never a second measured table (#39, 2026-09-06)

`cloud-init.yaml` applied the 16-core number, `DICON_MAX_ASR_ROWS=16`, to
whatever `workerCores` said. At an 8-thread worker with a 2-speaker cap the
reachable row total is 3 sessions x 2 speakers = 6, so the cap could never bind.
A limit that cannot bind is not an admission control; it is a number that looks
like one, and it hides a misconfiguration instead of catching it.

`resolve_max_asr_rows` derives the ceiling as `max_sessions * max_speakers` —
**arithmetic over caps that are already measured, not a new measured point.**
`Scheduler._create` reserves `expected_num_speakers` rows per MT session and
four for `auto`, both bounded by `max_speakers_per_session`, and exactly one for
a TS session, so no admissible mix can reserve more.

Behaviour is unchanged wherever nothing is measured: an unmeasured width still
resolves to 4 sessions and 4 speakers, so the derived default is 4 x 4 = 16,
identical to the legacy default. It tightens only at a measured point. An
explicitly configured cap is still honoured; one above the reachable ceiling now
warns `admission.rows_unreachable` rather than passing silently.

`DICON_MAX_SORTFORMER_SESSIONS=4` on the same cloud-init line is untouched — it
is the measured four-speaker-slot invariant, not a width-dependent number — and
a positive deploy check now asserts it is still present, so removing the row cap
can never quietly remove the invariant beside it.

## The repository is `ruff format` clean, with two named exclusions (#95, 2026-09-06)

`ce199fb` formatted the eight files that session happened to touch. The other
ninety-nine were left, and `check_text_hygiene.py` gates whole changed FILES
rather than changed lines, so the next commit touching any of them went red for
violations it did not introduce. The repository is now formatted in one commit,
`bfe6359`, and `line-length = 100` was already declared.

The numbers that made this cheap enough to do at all, measured at `ce199fb`
with `ruff 0.14.14` (the CI pin): 106 files would be reformatted and `ruff
check` reported 181 errors; after `ruff format` alone only **18** survived, ten
of which needed a hand fix.

**Two files are excluded rather than formatted, because being byte-stable is
the property they exist to have:**

* `dicon_serve/model/encoder.py` carries NeMo 2.8.0rc0's `forward_internal`
  loop verbatim apart from one conditioning call, deliberately, so the loop
  stays auditably equal to upstream when NeMo is upgraded. Reformatting it
  would destroy the only reason it is written that way.
* `dicon_serve/service/keystore.py` is vendored byte-for-byte into
  `speechrelay-control/interop/dicon_serve_keystore.py` and pinned by sha256
  from both sides. **The formatter did rewrite it on the first pass and
  `tests/test_control_plane_vendor_pin.py` caught it**; it was restored
  byte-identical.

`force-exclude = true` is required beside `exclude`: the hygiene gate passes
paths explicitly on the command line, and ruff otherwise ignores `exclude` for
explicitly-named paths. Without it the exclusion is silently inert.

**How the sweep was proven rather than eyeballed.** `ruff format` left the AST
byte-identical on 94 of the 95 files it was the only change to; the single
exception is `dicon_serve/streaming/asr.py`, where one class docstring was
re-indented, and nothing reads that docstring (no doctests are configured, and
every `__doc__` use in the tree is module-level argparse help). For the ten
hand fixes, every rendered string constant in the five affected files was
compared before and after and is identical, except the one f-string that names
the renamed `lister`.

**Option 3 from #95 — scoping the gate to changed LINES — is not being built.**
It was proposed because reformatting five production modules looked too risky.
Now that the repository conforms, whole-file gating is both correct and
stronger, and a line-scoped gate would only re-admit the drift this removed.

## This repository is the contract's supplier, not its consumer (#87, 2026-09-06)

#87 recorded that the cross-repo contract half needed "a `supplier_revision`
that is a **speechrelay-control** git revision this repo cannot produce", and
that belief is what kept the half blocked. It is wrong. The pinned revision
`d9a9a9648e07…` resolves in **this** repository and does not resolve in
`speechrelay-control` at all.

The direction is: this repository publishes `contracts/v1/`, and
`speechrelay-control` pins a byte-identical copy and verifies it against its
own local bytes — `tests/contracts.test.ts` needs no checkout of ours and no
network. `supplier_revision` therefore names a revision of **this** repository,
and the contract half is workable here.

`playground_entitlement_policy.issued_scopes` is `["asr","mode_mt","speakers_2"]`.
There is deliberately **no `store_content` entry**: `store_content: false` is
expressed by the scope's absence, which is exactly how `_enforce_entitlements`
reads it. `token_record.scopes` stays `"asr"`, because that example describes
what the control plane writes *today* and #87 requires worker support to deploy
before issuance changes — the contract declares the target mapping without
claiming issuance already emits it.

The field is guarded two ways, because asserting the list equals itself would
be decoration: it is **derived** from the policy's other fields and compared,
and a `Principal` carrying exactly those scopes is run through the worker's own
`_enforce_entitlements` with the refusal *message* asserted in each case.
Removing the `expected_num_speakers=2` pin from the retention case fails with
`token is not entitled to this speaker count` — the same trap that made the
earlier store_content test decoration.

## The check receipt is local evidence, and it refuses a dirty tree (#95, 2026-09-06)

`AGENTS.md` asks for a machine-readable check receipt at session end, and until
now nothing wrote one; `.speechrelay/check-evidence.json` existed only as
something a session typed by hand. Worse, the reader reported anything that was
not `"pass"` at the current sha as `"stale"`, so **a check that genuinely failed
at this exact commit was indistinguishable from one merely out of date.**

`session_doctor.py --write-evidence` is opt-in and implies `--run-checks`; the
default path still writes nothing. It records only `{status, sha}` — never
command output, arguments or environment values — writes through a temporary
file plus `os.replace`, and exits non-zero if any check did not pass.

**It refuses to write over a dirty tree, or with no commit sha.** A receipt
names a sha and certifies that sha's content; over a dirty tree the checks ran
against something that is not that commit. This is deliberately strict: a tree
with untracked files can change a check outcome (a stray `conftest.py` is
enough), so untracked counts as dirty.

The receipt is **gitignored**. It was untracked and unignored, so its own
presence made the tree dirty — meaning the first write would have poisoned
every later one through the guard above. Committing it instead is worse: the
sha it certifies is necessarily its own parent, so it would always read back as
stale. It is per-checkout local evidence, and a fresh clone legitimately has
none.

## An env-config parser is wired, or it declares why not (#81, #83, 2026-09-06)

Two of the three `*_config_from_env` parsers in `config.py` were parsed,
documented, unit-tested and called by nothing. `DICON_SESSION_RESUME` and
`DICON_CONTENT_SPOOL` were not switches that were off — they were switches that
were not connected, and setting either in cloud-init would have done nothing at
all, silently.

**Neither is wired up, and neither disposition changes.** Session resume stays
disabled: a detached session holds a worker slot, and slots are the measured
scarce resource on a 16-core host (#81). Content recording stays unwired while
#46/#47 are open (#83). What changes is that the unwired state is now declared
and reviewed instead of accidental.

`tests/test_config_env_reachability.py` finds every parser by parsing
`config.py` with `ast` — so one that is never imported is still found — then
computes which are actually **called** on a path reachable from
`build_app_from_env`, following the call graph among `server.py`'s own
functions. A name merely imported and never called does not count; that is the
exact failure mode being caught. Each parser must then be reachable or a key of
`DELIBERATELY_UNWIRED` with a reason naming the deciding issue.

The guard deliberately does not descend into closures, so a call reachable only
through one is not counted. That errs toward a loud false alarm, which is the
correct failure direction for a guard whose purpose is to stop configuration
from being silently dead.

## Agent tooling is ignored, not tracked — owner, 2026-09-06 (#95)

Four untracked paths kept every checkout permanently dirty: `.agents/`,
`.claude/skills/neon`, `.claude/skills/neon-postgres` and `skills-lock.json`.
That is not cosmetic. `session_doctor.py --write-evidence` refuses to certify a
dirty tree, so the check receipt could only ever be produced from a clean clone
— which means the one machine-readable artifact a session is supposed to leave
behind could not be produced by the checkout that did the work.

**Owner decision: ignore all four.** They are per-checkout agent tooling, not
service content. `skills-lock.json` looks like a lockfile and was the reason to
ask rather than assume; the answer was that it records what an agent fetched
into this checkout, so it is in the same class as the rest.

Demonstrated, not asserted: after the change `--write-evidence` exits 0 with
`"dirty": false`, and `git status --porcelain` is still empty **after** the
write — the receipt being gitignored is what stops its own presence poisoning
the next run through the dirty-tree guard.

## Durable quota accounting is periodic, not only at completion (#29, 2026-09-06)

`Scheduler._emit` called `_on_usage` — `key_store.add_consumption`, the thing
that advances the `consumed_audio_seconds` the control plane charges a
playground account's lifetime allowance against — **only** on the `completed`
event. A session that never reached one wrote nothing, so a worker killed hard
mid-session (SIGKILL, an OOM, a host reboot, a scale-set instance replaced)
billed **zero** for every session it was serving, however much audio those
sessions had processed. N06's falsification list names process death
explicitly; this was the hole it names.

The usage *journal* had already been given the right shape, checkpointing in
the batch loop with a comment saying a hard kill then loses at most one
interval. The durable write-back now does the same thing at the same point, at
`DICON_QUOTA_WRITEBACK_SECONDS` (default 60). **`0` means completion-only**,
which is exactly the previous behaviour, so the off switch is a real one and is
kept reachable — it is deliberately excluded from the `positive` validation
dict for that reason.

Two properties make this safe without touching `keystore.py`, which is vendored
byte-for-byte into `speechrelay-control` and pinned by sha256 from both sides:
deltas are computed in **whole samples**, so they telescope exactly to the
session total, and `add_consumption` was **already additive** and
ETag-conditional, so deltas are what it expects. Sending a running total instead
double-bills, which is what `assert 6.0 == 3` demonstrates when that fault is
reinjected.

`_enforce_quota_grace` is untouched. It sums the admission snapshot with this
session's processed audio, so the warning and the `quota * 1.25` cut fire at
exactly the same points as before.

## A playground grant reserves its allowance the moment it is issued (#29, 2026-09-06)

`reconcileLedger` totalled only consumption **observed on a key record**, so a
grant that had been handed out and not yet spent counted zero against the
lifetime allowance. With `PLAYGROUND_GRANTS_PER_DAY = 5` and
`PLAYGROUND_AUDIO_SECONDS = 300` a user could hold five simultaneously valid
tokens worth 1500 s against a 3600 s lifetime while the ledger reported nothing
used. Two browser tabs were enough to start. The "strict" lifetime gate was not
strict.

An unexpired, unsettled grant now reserves its **unredeemed remainder**
(`quota - settled`), so the reservation shrinks as the grant is spent and is
never double-counted; when it expires unredeemed the row moves to `settled` and
the reservation is released. Availability is `settled + reserved`.

**A NULL `expires_at` counts as already past.** Rows written before this change
have no expiry recorded, and treating them as outstanding forever would
retroactively shrink existing users' remaining allowance. The column is nullable
for that reason, not by accident.

The ledger write is `greatest(existing, new)`, so a replayed or reordered
reconciliation cannot move a settled total backwards. Monotonicity is a property
of the statement, not of the caller's ordering.

**Accounting in integer samples is deliberately NOT done.** N06 asks for it, but
`consumed_audio_seconds` is a float fixed by the key-record contract vendored
into `speechrelay-control` and pinned by sha256 from both sides. Changing it is
a cross-repo contract change, and starting it inside this work would have
coupled a correctness fix to a contract migration.

## Issue the key record after the commit, never inside it — owner, 2026-09-06 (#29)

The playground token route called `getKeyStore().put(record)` **inside** the
database transaction, and its own comment admitted the consequence: a PostgreSQL
COMMIT failure after a successful `put()` leaves an authenticating key record
with no `api_keys` row and no `playground_grants` row — a working token that no
ledger will ever charge.

**Owner decision: fail closed.** The transaction commits first with the grant
`pending`, then the key record is written and the grant becomes `active`. A
failure anywhere in that window leaves a `pending` grant that still counts
against the account's availability, because assuming a possibly-written key is
usable is the only safe assumption.

The trade is stated rather than hidden: this costs one user one grant, which a
retry recovers, instead of handing out uncapped free audio, which nothing
recovers. `pending` and `active` are equivalent for availability; only `settled`
releases.

## A spent allowance is never a sign-in prompt (#89, 2026-09-06)

The playground treated **every** 401 and 403 from `/api/playground/token` as
"sign in". The control plane refuses a spent lifetime allowance with 403 and
`code: "playground_lifetime_exhausted"`, so that user was told to sign in,
signed in successfully, and was told to sign in again — the endless sign-in loop
#89's falsification names.

`tokenFailure(status, code)` maps the endpoint's real answers onto distinct
kinds — `auth`, `unverified`, `exhausted`, `throttled`, `busy`, `unavailable`,
and `unknown` for anything unrecognised — each carrying `signIn` and `retryable`
beside its copy. **`signIn` is false for `exhausted` and `throttled`.** Offering
the sign-in link to someone whose allowance is spent is precisely what turns a
refusal into a loop, so the flag is the decision and the copy follows it.

A related property was pinned with a regression test rather than changed:
`fetchFleetStatus` returns `"unknown"` for a failed readiness probe and only
ever `"down"` for an explicit `{"fleet": "down"}`. The fleet-down copy tells the
visitor the fleet was stopped on purpose, so a probe failure must never render
as a deliberate shutdown.

## `pnpm build` is a real repo check; it needs a placeholder `DATABASE_URL` (#96, 2026-09-06)

#96 recorded two guesses about `speechrelay-control`'s build, and measurement
contradicted both.

CI **does** run `pnpm build` — step 11 of the `test` job — and it passed at
`ad54b7b`. It had only looked absent because `pnpm format:check` is step 7 and
had been failing since `7cb518e`, so nothing after it ever ran. And the local
failure is a missing **`DATABASE_URL`**, not the `AUTH_*` variables: with
`DATABASE_URL=postgresql://replace-me` set and every `AUTH_*` absent the build
succeeds, and with it removed it fails with `Error: DATABASE_URL is required`
under `Failed to collect page data for /api/auth/[...nextauth]`.

So the check is genuine, offline and enforced, and it stays in the checks table
— documented rather than demoted. **No credential is involved**; the placeholder
is never connected to during a build, which is why this could be settled without
setting, reading or printing any `AUTH_*` value.

The general lesson, which has now cost this project twice: **a red CI badge can
mean the gate never ran.** Read which jobs and steps ran, not the conclusion.
The same one-line formatting defect had left five repositories red, and in each
of them lint, typecheck, test and build had not executed since.

## A consumer's pinned contract must be compared to the supplier's, not only to itself (#98, 2026-09-06)

`speechrelay-play` pinned `fixture_sha256 30db9648...` at supplier revision
`d9a9a96`, while `dicon_serve` and `speechrelay-control` both pinned
`bca5fb7b...` at `7e82f0c`. The playground was a full supplier revision behind
and was missing `playground_entitlement_policy.issued_scopes`, the field #87
added.

**No gate anywhere could see it.** Each repository hashes its own fixture
against its own metadata, so both pairs were internally consistent and all
three suites passed while two different contracts were in force. Nothing in any
of the six repositories compares one repo's copy to another's, and by design
nothing may: the consumer test verifies **local bytes only**, with no checkout
of the supplier and no network.

The metadata convention is not broken and was checked before this was filed:
`supplier_git_revision` names the **parent** of the commit that wrote the
fixture, which it must, because the fixture carries its own `supplier_revision`
field and so cannot name the commit containing it. Both pairs obeyed that rule;
the playground's was simply older.

Also checked and NOT a defect: `dicon_serve/service/keystore.py` and
`speechrelay-control/interop/dicon_serve_keystore.py` differ at byte 1 under
`cmp`, because the pin is on the vendored body *after* the header comment.
`tests/test_control_plane_vendor_pin.py` passes and that arrangement works as
designed.

The rule this sets: **updating the contract means updating every consumer in
the same change**, by `cp` plus `cmp` from the supplier, never regenerated on
the consumer side. Two consumers exist today, not one. `.prettierignore` in
each consumer excludes `contracts/v1/*.json` so a formatter cannot rewrite the
pin — that exclusion is load-bearing.

`assertHandledEvents` in the playground used `expect.arrayContaining`, which
reads like a whole-list check and only asserts containment. Made exact, it
immediately showed `session.state` had never been covered. Falsified three
ways by the orchestrator: restoring the stale pair fails naming
`issued_scopes`; dropping `issued_scopes` from the expected object fails with
`to deeply equal ...(8)`; adding a fabricated event type fails the exact list.

## The check receipt now has a producer in all six repositories (#97, 2026-09-06)

`AGENTS.md` in all five sibling repos declared that check evidence is recorded
per SHA in `.speechrelay/state/evidence/<sha>.json`, and `collectEvidence` read
that directory, but **nothing ever wrote one**. Measured 2026-09-06 on clean
trees with green CI, the doctor exited **1** in all five, with
`evidence: unknown` — a reason that had nothing to do with the repos' health. A
signal that is always red carries no information and trains people to ignore
the doctor.

This was #95's defect, fixed in the core repo at `98e40ed` and never ported.
Decided: **port the producer**, not drop the claim.

`--write-evidence` is opt-in; without it the script is as read-only as before.
It keeps the four properties the core producer earned: refuses a dirty tree, a
missing SHA and an invalid manifest; records only check names and
`pass`/`fail`/`unknown`, never command text, output, arguments or environment
values; writes through a temp file plus `renameSync` so an interrupted run
cannot leave truncated JSON the reader swallows; and the receipt is gitignored
per-checkout local evidence. Declared checks get their own 900 s timeout — the
existing 20 s tool timeout would kill `pnpm build`.

**The receipt shape was fixed by the reader that already existed, not invented:**
`{schema: 1, sha, checks: {name: "pass"}}` with bare string values. A producer
whose output its own reader rejects is the same bug one layer down, and that is
exactly what the first falsification demonstrates.

The two repositories keep **different receipt formats on purpose**: the core
repo writes a single `.speechrelay/check-evidence.json`, the siblings write
per-SHA files under `.speechrelay/state/evidence/`. Each producer matches its
own repository's existing reader. Unifying them was rejected as churn with no
reader to serve.

`scripts/session-doctor.mjs` was byte-identical across all five siblings and
stays that way; `tests/session-doctor.test.ts` is now identical across the five
as well, which it was not before. Proven end to end in `speechrelay-control`:
on a clean tree at `8447503` the plain doctor went from exit 1 /
`evidence: unknown` to exit **0** / `overall: ok`, all five declared checks
recorded `pass`, receipt gitignored.

## Preserved results are gated on having results, not on the phase (#89, 2026-09-06)

`session.completed` set the phase to `done`, and the block rendering the
speaker lanes was gated on a phase list that excluded it, so **the transcript
stopped being rendered at the exact moment the final one arrived.** Adding
`done` to that list was rejected: an interrupted session's partial transcript
is the one a user most wants to keep, so the results region is gated on having
results and survives `error`, `at capacity`, `sign in` and `fleet down` too.

`grace_audio_seconds` in `quota.warning` is the **absolute** threshold at which
the worker cancels (`scheduler.py:1247-1261`), not an increment, so the warning
renders `grace - consumed`. Passing the threshold through would have told a
user with a 300 s grant and 375 s grace that they had "375 s" left at the exact
moment their allowance ran out.

Retry is bounded at three token attempts, reset on `session.accepted`, offered
only when the failure is retryable, and **never automatic** — every token
request stays behind a user click, because each one mints a grant against a
strict lifetime allowance.

**Found in review, not by the lane, and not by any test:** all four terminal
screens passed the bare `reset` function as their `onClick`, so React's event
object arrived as the `preserveAttemptCount` parameter and an explicit "start
over" silently kept the spent attempts — two retries instead of three. The
general rule: **a handler whose first parameter is meaningful must never be
passed directly to `onClick`.** A regression test now fails when the fix is
reverted, and the test harness's `Element` type models a handler that receives
an argument, because React's does.

## Owner decisions — 2026-09-06 (fourth session)

Recorded so future sessions do not have to stop and ask. These are the owner's
answers, not an agent's inference.

### Standing authorizations for future sessions

Pre-authorized, no mid-session ask needed:

* **Package installs from public registries** (npm, PyPI) into these
  repositories. A network call, no money.
* **`git push` to the six SpeechRelay repositories.** A push deploys nothing —
  no Azure, Vercel, ACR or DNS write is involved — and CI runs on every push.
* **Issue writes** in the central queue: file, comment, label, close.
* **Slurm job submission** on the existing cluster allocation. No cash cost, but
  it consumes shared compute, so it still goes through Slurm and never a login
  node.

**Azure remains capped, not free.** Future sessions may start the fleet without
asking **up to roughly four hours, under about $3, per session**; they must
**deallocate afterwards** and **report actual hours used**. Anything beyond that
cap stops and asks. Everything else billable — Vercel paid tiers, Neon, ACR,
DNS — still requires an explicit ask. The fleet is at capacity 0 and costs
~$0.68/hr for both scale sets.

### #78 — the TS evidence gate trades toward rejection

Owner decision: **tighten. Prefer a false rejection over a wrong-speaker lock.**

The full-corpus measurement (Slurm `6205`) put wrong-speaker locks at
**9.875%** against **10.875%** false rejections — nearly the same size, which
is not the trade the design claims to make. The reasoning behind the decision:
**a confidently returned wrong-speaker transcript is undetectable by the user**,
while a rejection is visible and recoverable.

The direction is decided; **the operating point is not.** Do not pick a
threshold by judgement. Measure the false-rejection / wrong-lock curve on the
existing corpus first and choose the point from data. This ticket is no longer
`needs-owner`.

### #73 and #80 — both fixed, but they are NOT the same fix

The owner asked for both to be resolved properly. They share a symptom —
a rate limiter holding state in one process — and diverge completely on the
correct answer, so they close on their own evidence rather than together.

* **#80 (worker).** `_FailedAuthThrottle` is per uvicorn process, and there are
  `workersPerVm` (currently 2) per host, so one attacker's effective burst is
  `workersPerVm x 120` rather than the documented 120. Share the bucket across
  the host's worker processes. **No new dependency, no network write on the
  failed-auth path, and no new stored data.** Correct the documented burst
  number in the same change. Do **not** fix this by widening the per-process
  burst — that would make the documentation match the wrong behaviour.
* **#73 (control plane).** Vercel scales horizontally and cold-starts, so a
  module-level `Map` cannot hold a limit. Use a **separate rate-limit table**
  keyed by a **salted hash** of the caller address, with rows **auto-purged
  after one hour**. `playground_attempts` **stays anonymous exactly as it is
  today** — the salted hash goes in its own short-retention table, never into
  the demand-signal table, whose "identifies nobody" property is the reason that
  table is trustworthy as a demand count.

Rejected: putting the worker's throttle state in the control plane's store.
It would put a network write on the failed-auth path and couple the worker to
control-plane infrastructure for a defence-in-depth bound.

**The salted address hash and its one-hour retention are an input to #47** and
must appear in the retention document when that is written.

### #46 and #47 stay with the owner, and engineering does not start them

The owner will write the privacy policy, ToS, DPA and retention position
**together with the assistant in a later session**. Until then future sessions
**leave #46 and #47 alone** — no drafts, no policy prose, no substrate document.
They remain the real launch gate.

### Next-session priority is not pre-committed

The owner declined to fix the next session's first task, on the grounds that
re-triage should decide it fresh. Re-triage has found something material in all
four sessions so far. Start there, not from a plan written the session before.

## Owner decisions — 2026-09-06, launch scope and the storage gate

A long working session with the owner. These supersede nothing above; they
settle #46, #47, #48, #49, #30, #43, #92 and #93, and open new work.

### Launch scope: the free playground only

**Launch is the free, sign-up-gated playground.** Paid plans and the public API
open later. Stripe (#28), the Visual Studio Azure subscription (#9) and Vercel
Hobby (#91) all **stay as they are for now**. But everything must be **ready to
go live before launch** — "later" means not opened, not not-built.

### Two re-triage corrections that changed the picture

* **The privacy policy, ToS and DPA were already written and published.** They
  were recorded as unstarted. `speechrelay-www/src/lib/legal.ts` holds all
  three, and `/privacy`, `/terms` and `/dpa` return **HTTP 200 on the public
  internet today**. `www` auto-deploys on push. Any wording change is therefore
  a live publication, not a draft.
* **#71's control-plane waitlist capture was also already done** —
  `api_access_waitlist`, `POST /api/waitlist`, four tests including one that
  asserts the email is never logged.
* `speechrelay-www/README.md` still says "no deployment yet". That is stale and
  contradicted by `GO_LIVE.md` line 37.

### Session storage IS being built, and it is the launch gate

The owner wants the legal documents written in **present tense**, describing
storage as a live feature. Storage does not exist: `content_config_from_env`
(`config.py:426`) is a stub called from nowhere, and there is no table, no
retention job, no deletion path and no UI.

**The ordering resolves it, and the ordering is binding.** Storage is built
**before** launch, and the policy rewrite is the **last commit** of that work.
Because the pages are already public, publishing present-tense claims first
would put false statements about voice-data processing on a live site. Do not
push the wording ahead of the feature.

Add a check that fails when the published policy claims storage while the
storage path is switched off, so the words and the code cannot drift apart.

**Decided shape:**

* **Audio and transcripts are both stored.** The owner chose this over a
  transcripts-only v1 after being shown that transcripts-only keeps "we never
  store your audio" true.
* **Audio lives in Azure Blob Storage**; transcripts in the existing Postgres.
  No new vendor, no new sub-processor, and lifecycle rules do most of the
  retention work.
* **Playground: history ON by default. API: OFF by default, per project.**
* **30 days by default, both.** Adjustable in settings to a **fixed set** —
  Off / 7 / 30 / 90 days — never a free-form number, which is a support and
  compliance burden for no benefit.
* **Users can download their own sessions.** The DPA's "data export is not
  currently offered" line goes.

### Consent: nobody agrees to anything today

Verified, not assumed: `speechrelay-control/src/app/page.tsx` is a heading and a
"Sign in" link, and the whole control codebase contains **no match for "terms"
or "agree"**. There is no agreement at sign-up at all.

Two things are therefore required before recording is on by default (#49):

1. **An agreement at sign-up** — "By continuing you agree to the Terms and
   Privacy Policy", with working links. This is missing entirely and is needed
   regardless of storage.
2. **A line where the microphone button is** — recorded, kept 30 days, and how
   to turn it off. This is what covers **the other speakers**, who never visited
   the site and never signed anything. Multi-talker mode records two people; only
   one of them is a user.

The owner was shown the bystander problem twice and confirmed audio-on-by-default
for the playground both times. Recorded as decided, with the mitigation above.

### The DPA's voice claim has to change

"Voice and biometric data are not stored" becomes false once audio is stored.
Replacement keeps the valuable and still-true part: **we store session audio
when history is on; we do not create voiceprints or biometric identifiers from
it, we do not use it to identify anyone, and we never use it to train models.**

### #30 pricing: $0.90 per audio-hour stands

Price from the **$0.157/session-hour** figure (4x4 cores, lag genuinely flat),
**not** the $0.078 one — that cheaper arm's lag rises ~0.32 s over 120 s and was
never established for hour-long calls. $0.90 is roughly 6x the sturdy figure,
leaving gateway, storage, egress, support and margin. The number is already
published as planned, and `speechrelay-www` pins the allowlist to exactly
{0.90, 2, 4}.

### #43 CI/CD: build and publish only

CI builds the worker image, publishes it by digest, and runs the paired accuracy
gate before any model or precision change. **Deployment stays manual**, matching
how the fleet is actually operated. No staging environment — that would be a
second always-on bill while #91 is open.

### #92 and #93 are deferred, but the fleet is open

The runbook (#92) and the release-acceptance gate (#93) are not scheduled.
Separately, the owner widened Azure access — see below.

### Azure: no per-session cap for development

Superseding the "~4 hours, under $3" cap recorded earlier the same day: sessions
may **bring the fleet up whenever needed** for testing, debugging, or making the
site live. **Two rules remain hard: always return capacity to zero when
finished, and always report actual hours used.** At ~$0.68/hr the risk is not one
session; it is a fleet left running overnight because a session ended badly.

### The websites are barely started, and that is now in scope

Measured: 21 pages across five apps, and **no CSS anywhere except the
playground** (173 lines). `www`, `docs`, `app` and `status` are unstyled HTML.
There is no shared header, footer or navigation, and nothing links the sites to
one another.

* **One shared design system across all five**, so they read as one product.
  Use good front-end tooling where it helps; keep the backend lean and
  unbloated.
* **The apex is the front door.** `speechrelay.online` is the entry point;
  `play`, `docs`, `app` and `status` stay as subdomains with a shared header
  linking them. Current Vercel projects and DNS stay exactly as they are — the
  work is navigation and consistency, not moving anything.

### Code quality: gates, and the comment rule that matters

Existing baseline is good and should not be re-litigated: Prettier everywhere,
ESLint with `no-explicit-any`, TypeScript `strict` **and**
`noUncheckedIndexedAccess`, the text-hygiene gate. The gap is Python — the core
repo's ruff selects only `E` and `F`.

Adding: wider ruff rules; dead-code and unused-export detection; duplicate-code
detection; complexity and file-size limits. **Advisory first, then blocking** —
turning four new gates on at once across six repositories would go red
everywhere, and a gate that everyone disables is worse than no gate.

**On comments, the distinction is load-bearing.** Delete comments that restate
what the code plainly does. **Keep and require the ones that explain why a
non-obvious choice was made.** `speechrelay-play/eslint.config.mjs` carries a
comment explaining that wrapping an already-flat config makes ESLint die on a
circular plugin graph; delete it and someone reintroduces the crash. This
project has repeatedly rediscovered problems a comment had already recorded.

Also to be added to `AGENTS.md` / `CLAUDE.md`: **write plain, standard English.**
Some models drift into cryptic or ornamental phrasing. Instructions, comments,
commit messages and customer copy should all be readable by someone who has not
been in the conversation.

## The session prompt is versioned, symlinked, and gated — 2026-09-07

Two handoff files existed and neither worked.

* `docs/SESSION_PROMPT.md` was version-controlled but **two weeks stale**. It
  named `perf/engine-efficiency` as the default branch and stated "there is no
  `main`", which had stopped being true.
* `~/repos/SpeechRelay/session-kickoff.md` held the current text but was
  **untracked and outside any git repository** — one lost machine or wiped
  directory from gone, with no history and no review.

And `AGENTS.md` said "no prose handoff", which contradicted the existence of
both.

**Resolved:** `docs/SESSION_PROMPT.md` is the single canonical copy, and
`session-kickoff.md` is now a **symlink** to it. The paste path a human uses and
the version-controlled content are the same bytes, so they cannot drift.

The contradiction is resolved rather than ignored: **the issues and check
receipts carry machine-readable state** — what landed, what was verified, what
is ready. **The prompt carries what an issue cannot** — what is worth doing
next, what the owner decided, and the traps this repo has sprung. Both are
required; neither replaces the other.

`tests/test_session_prompt.py` enforces the mechanical half: the branch it names
must match `.speechrelay/repo.json`, no superseded `perf/*` branch may be named,
every `dicon_serve` SHA it cites must resolve, the date must parse, and the
maintenance contract must still be present. It **cannot** tell whether the prose
is true — that is judgement and belongs to the session that ends.

The gate found a real gap the moment it ran: the prompt never named the default
branch at all, so a session had nothing to check against. Falsified three ways —
reintroducing the exact `perf/engine-efficiency` staleness, citing a
non-existent SHA, and deleting the maintenance contract each fail a named test.

**If the prompt and reality disagree, reality wins and the prompt is the bug.**

## Cloudflare Email Routing is fully configured — verified 2026-09-07

Supersedes the 2026-08-30 entry above, which recorded two blockers. **Both are
resolved and the earlier text is now wrong.**

Verified against the Cloudflare API with the `cloudflare_token` credential,
which **can** read Email Routing — the 2026-08-30 note that no token could is
out of date. Five addresses forward to the owner's mailbox and all are enabled:
`privacy@`, `contact@`, `support@`, `security@` and `dmarc@`. The destination
address is **verified**. The catch-all is deliberately off (drop). Public DNS
agrees: MX points at `route1/2/3.mx.cloudflare.net` and SPF publishes
`v=spf1 include:_spf.mx.cloudflare.net ~all`.

This matters because `privacy@speechrelay.online` is published on three live
public pages as the route for data requests. That commitment is now confirmed
to work rather than assumed.

**Correction, same day: DKIM and DMARC both DO exist.** An earlier sentence here
said the zone published neither. That was wrong, and it was wrong because the
check was a guess-list of common DKIM selector names (`google`, `default`,
`selector1`) rather than a listing of the zone. Listing the zone's records is
authoritative; guessing selector names is not.

* `cf2024-1._domainkey.speechrelay.online` — `v=DKIM1; h=sha256; k=rsa; p=...`,
  provisioned by Cloudflare for Email Routing.
* `_dmarc.speechrelay.online` — `v=DMARC1; p=none; rua=mailto:dmarc@speechrelay.online; fo=1`.

**DMARC stays at `p=none`, deliberately.** `p=none` monitors and reports without
blocking, so the domain remains spoofable. Raising it to `quarantine` or
`reject` is the real improvement available, and it was **not** applied because
it can bounce the owner's own mail: if Gmail's "Send mail as" is set up for
`contact@` or `privacy@`, those replies are not SPF- or DKIM-aligned for the
domain, and `p=reject` would refuse them — including replies to privacy
requests, which is the exact opposite of what the published policy promises.

The owner does not currently know whether send-as is configured. **The existing
`rua` reports answer this from data**: aggregate DMARC reports already arrive at
`dmarc@speechrelay.online`, which forwards to the owner's mailbox. After a few
weeks they show whether anything sends as the domain. Decide the policy from
those, not from a guess.

Email Routing still handles **receiving** only. No token value was printed at
any point.

### The failed-auth throttle bucket is shared per host, not per process (#80, 2026-09-07)

`_FailedAuthThrottle` held its token buckets in one uvicorn process's memory.
A host runs `workersPerVm` of them — currently two — so one source's effective
burst against a host was up to `workersPerVm x 120`, and a legitimate client's
budget was split across independent buckets, making the 401 it received
irreproducible. Observed on 2026-09-05 while proving #75: two failed
authorizations from two addresses landed on two different worker processes.

**Fixed host-locally**, with a new opt-in directory `DICON_AUTH_THROTTLE_DIR`.
`HostFailedAuthThrottle` (`dicon_serve/service/auth_throttle.py`) keeps one
small file per source, locked with `flock(LOCK_EX)` for the read-modify-write of
a token bucket. This reuses the mechanism `host_slots.py` already established
for sharing state between the two co-tenant workers — an advisory lock on a
host-local tmpfs directory — rather than introducing a second one. It is not the
same data structure: a host slot lock is held for a session's lifetime and the
lock *is* the slot, whereas this lock is held only across one bucket update.

Decisions inside it that are not obvious:

- **The filename is the sha256 of the source, never the source.** The key can
  come from a trusted proxy header (`DICON_THROTTLE_CLIENT_HEADER`), so a raw
  name would be an attacker-controlled path.
- **`exhausted()` never creates a file.** It runs on the authorization path for
  every request presenting a non-static credential, including every legitimate
  one, and a legitimate client never records a failure. Creating state there
  would put a write on the success path.
- **`time.monotonic()`, not wall time.** On Linux `CLOCK_MONOTONIC` is
  boot-relative and shared by every process on the host, and the store is
  host-local by definition, so both workers read one timeline — and it cannot
  jump backwards under NTP. Refill clamps elapsed time at zero so a file left
  from a previous boot cannot grant extra tokens.
- **Fail open on any `OSError`.** This is a defence-in-depth bound on
  `key_store.verify()`, not an authorization control: the constant-time static
  comparison runs first and completes fully, and a wrong credential is rejected
  every time regardless of bucket state. A broken state directory must degrade
  to today's unthrottled behaviour, never to an outage for valid credentials.
  The first failure logs `auth_throttle.store_unavailable` once per process and
  never the source or the path.

**Rejected: routing this through the control plane's store.** #80's body
suggested it was "probably the same answer" as #73. It is not. That would put a
network write on the failed-auth path and couple the worker to control-plane
infrastructure, for a bound that is not an authorization control. **#73 and #80
close on their own evidence and do not close together.**

**Rejected: widening the per-process burst to 240 so the documentation matches.**
That makes the number agree with the wrong behaviour instead of correcting it.

The bucket's scope had never been written down, which is how this went
unnoticed. `docs/CONFIGURATION.md` now states it: unset means one bucket per
worker process, set means one bucket per host, and **neither setting creates a
fleet-wide bucket.** The 120-token burst and 1-per-second refill are documented
there for the first time as well.

Still not measured, and the ticket's caveat stands: nobody has driven a source
to `throttle_exhausted: true` on the live fleet. The burst and refill remain
unit-tested only.

### The rate limit is a Postgres counter on a salted hash in its own table (#73, 2026-09-07)

`speechrelay-control` had two module-level `Map` limiters. On Vercel a route is
a serverless function with many short-lived copies, so the effective limit was
per-instance per address and reset on every cold start. It mattered most for
`POST /api/playground/attempts`, which takes no authentication by design.

**Option 1 (record that it is best-effort and move on) was rejected by the
owner**; it had already been done on 2026-09-01 and changed no behaviour.
**Option 3 (Vercel KV or managed rate limiting) was rejected** as an unnecessary
dependency and bill. **Option 2 was chosen with one amendment:** the salted
address hash goes in a **separate** `rate_limit_hits` table, so
`playground_attempts` keeps the "identifies nobody" property that makes it
trustworthy as a demand count. It stores no address, hash, user agent or email,
and a test now pins its column set.

Decisions inside it:

- **The salt is a seeded database row, not an environment variable.** There is
  then no configuration in which the limiter silently stops limiting or starts
  identifying people, and nothing to forget when a new environment is created.
- **The bucket name is part of the hashed input**, so the same caller hashes
  differently in the waitlist and attempts buckets and the table cannot
  correlate one person across features.
- **Retention is enforced by the write path**, inside the same transaction as
  the count: every call deletes rows older than an hour. There is deliberately
  no scheduled job, because a scheduled job can stop running while rows sit past
  the window. That is what makes the one-hour retention a property rather than
  an intention.
- The two limiters became **one** `src/lib/rate-limit.ts`. `clientAddress` was
  duplicated identically in both route files and now has one definition.

**The salted hash and its one-hour retention are an input to #47** and must
appear in the retention document.

**#73 and #80 do not close together.** They share a symptom — a limiter holding
state in one process — and have different correct answers. See the #80 entry.

### One design system, vendored byte-for-byte, and Status is not linked (#100, 2026-09-07)

Measured 2026-09-06: 21 pages across five apps, **no CSS anywhere except the
playground**, no shared header or footer, and nothing linking the five sites to
each other. Four of five were unstyled HTML on live public domains.

**The five apps cannot import from one package**, which #100 required be said
explicitly with the reason: they are five separate git repositories with five
separate Vercel projects, there is no private package registry, and publishing
to the public npm registry is an outward-facing action nobody authorised. So
`speechrelay-www/src/design/` is the canonical copy and every other app vendors
it byte-for-byte — the pattern `contracts/v1/` already established here rather
than a second mechanism.

**What the per-repo manifest proves, and what it does not.** Each repo hashes
its own `src/design/` files against its own `manifest.json`. That catches a
local edit. It proves **nothing** about whether the copy still matches the
supplier — which is exactly the failure #98 was: two repos internally consistent
against two different contract revisions, with every suite green. Cross-repo
drift is caught by updating every consumer in the same change with `cp` plus
`cmp`, and by review. `src/design/README.md` says so in those words.

**The shared header links only surfaces that resolve.** `sites.ts` carries all
five, and `status` is `live: false`: it has no Vercel project and no DNS record
(`GO_LIVE.md` §3 lists four projects and says `speechrelay-status` is not part
of day one). A header link to a hostname that does not resolve is worse than no
link. The status app still receives the design system and the header so it is
consistent the day it is deployed; deploying it is one boolean.

**Dark only.** The playground is the one app already styled and declares
`color-scheme: dark`; a light theme is scope this ticket does not have. **No web
font is loaded** — a `@font-face` or a Google Fonts link would add a network
fetch to every page for a styling problem, so the system font stack is the
decision.

**The content-policy tests changed from "no absolute URL" to "no non-SpeechRelay
origin".** The rule those tests guard is *no third parties, no external network
calls*; a link to our own sibling site is neither, and it is followed only when
a reader clicks. Pinning an exact list of links was considered and rejected: it
goes stale on every navigation change and invites pasting in the new list rather
than thinking about it.

`speechrelay-play` and `speechrelay-control` are a second pass and were not
touched, because lanes on #88 and #73 owned files in both.

### Retention cap raised to 90 days, superseding the 24-hour / 7-day durations (#99, owner, 2026-09-07)

The worker clamps content retention at `content_max_retention_seconds = 604800`
(seven days), which is what made the published seven-day API promise hold
whatever a caller asked for. #99 specifies a fixed Off / 7 / 30 / 90 set, so the
clamp and the set were in direct conflict. Three options were put to the owner —
ship Off/7 only for now, raise the cap to 30, or raise it to 90.

**The owner chose 90.** `content_max_retention_seconds` becomes `7776000`, the
full Off / 7 / 30 / 90 set is buildable, and every published duration is
rewritten in the same change as the legal rewrite, which #99 already requires be
the final commit of that work.

**This explicitly supersedes "Retention: playground 24 hours, API 7 days"
(owner, 2026-08-30)** above. That entry shortened an earlier 7/30 proposal on
the reasoning that "a shorter promise is cheaper to keep and safer to make, and
shortening a published duration after launch is worse than getting it right
before anyone is relying on it." That reasoning is why this is being settled
**before** launch rather than after, and it is why nothing is published until
the feature exists. #99 (owner, 2026-09-06) had already moved past 24h/7d by
specifying a 30-day default for both; this makes the supersession explicit
rather than leaving two contradictory entries in the record.

**Every place a duration is published, enumerated 2026-09-07 rather than
assumed.** Change all of them in one commit or none: the worker clamp and
default (`service/config.py:252-253`), the docs retention page
(`speechrelay-docs/src/lib/content/retention.ts:27`, live), the privacy policy
and the DPA (`speechrelay-www/src/lib/legal.ts:41,191`, both live on a site that
auto-deploys on push), the two references in this file, and the clamp assertion
in `tests/test_content_toggle.py:43`. The cross-repo contract carries no
retention field, so no consumer needs updating; that was checked, not assumed.

**The playground default is settled too (owner, 2026-09-07): 30 days, history
ON by default, for free users.** This supersedes the published 24-hour playground
promise, so `content_default_retention_seconds` moves from `86400` to `2592000`
and the 24-hour figure is rewritten everywhere it appears alongside the API
durations. **API storage stays OFF by default, per project**, exactly as #99 and
the 2026-08-30 entry both had it.

**Both surfaces are user-selectable across the whole fixed set.** A playground
user can turn history off or choose 7, 30 or 90 days; a project can turn API
storage on and choose the same. The defaults differ — playground on at 30 days,
API off — but neither is a ceiling on what the user may pick, and the cap for
both is the worker's 90 days. The set stays **Off / 7 / 30 / 90 and never a
free-form number of days**, as #99 requires, so no caller can name a duration
the reaper was not built to honour.

### Four owner decisions closing out the fifth session (2026-09-07)

**Deploy the fleet next session and discharge #87's ordering requirement.**
#87's issuance half has been blocked for several sessions on "worker support must
be deployed first". That support landed in `speechrelay` at `936d4d2`; the fleet
has simply been at capacity 0 ever since. The next session brings the fleet up on
the current image, confirms the entitlement and ownership behaviour on a real
host, then **returns capacity to zero and reports actual hours used**. At
~$0.68/hr the risk is not one session, it is a fleet left running overnight, and
the session that starts it owns stopping it.

**The legal rewrite is drafted by the assistant and edited by the owner before it
ships.** #46/#47 could not be written until retention was decided, and now it is.
The draft is written against the decided durations; the owner reviews the exact
wording; and it lands only as #99's **final** commit, after storage actually
works. This changes who types the first draft, not who has the final say on
words published on a live public site.

**The storage cost estimate is deliberately deferred.** Recorded here so it does
not silently vanish: the retention decision raised the retained volume roughly
**30x for the playground** (24 hours to 30 days) and **13x for the API** (7 days
to 90 days), and this project has still never estimated the blob storage bill for
even the shorter policy. The owner's call is that the free playground is small
and nobody is using it yet. **This is a known unestimated cost on a
launch-gating feature**, and it should be estimated before the playground is
publicised, not before it is built.

**DMARC stays at `p=none` for now, and the blocker is named.** Queried from
public DNS on 2026-09-07:

* SPF is `v=spf1 include:_spf.mx.cloudflare.net ~all` — Cloudflare Email
  Routing's **forwarding** include, and nothing else. There is **no**
  `include:_spf.google.com`.
* DMARC is `v=DMARC1; p=none; rua=mailto:dmarc@speechrelay.online; fo=1`.
* MX is Cloudflare Email Routing, which is **receive-only and cannot send**.

The consequence: if Gmail "Send mail as" is configured for `contact@` or
`privacy@`, that mail is **already failing both SPF and DKIM alignment today** —
SPF because Google's senders are not in the record, DKIM because Gmail signs as
`gmail.com`. Under `p=none` that failure is reported and not enforced, so nobody
would have noticed. Raising the policy is what would turn it into filtered mail.

So the question is not whether raising it is risky in the abstract; it is
strictly **whether any such sending happens at all**. Two ways to settle it, and
neither is available to an agent: the owner checks Gmail Settings, Accounts,
"Send mail as" (about thirty seconds), or someone reads the `rua` aggregate
reports already arriving at `dmarc@speechrelay.online`, which enumerate every
source sending as the domain. **Do not read the owner's mailbox and do not change
the DNS record without an explicit ask** — DNS writes are not covered by the
standing authorizations.

If the answer is "receive only", the safe path is `p=quarantine` first, watch the
`rua` reports, then `p=reject`. If sending does happen, add the correct SPF
include and confirm alignment **before** raising anything. A `pct=` ramp
(`p=quarantine; pct=10`) is the standard way to raise it without betting the
whole domain on one change.

## 2026-09-07, sixth session — storage, the fail-closed content gate, and the image that was never built

**`store_content` fails closed for an unrestricted key, and the clause that
narrows it to key-backed principals is load-bearing.** `_enforce_entitlements`
(`dicon_serve/service/app.py:958`) returned early for a key with no scopes, so a
key issued before scope support — deliberately treated as unrestricted for
backward compatibility — skipped the content check entirely and could have had
its audio recorded. The empty-scopes rule protects capabilities that existed when
those keys were issued; content recording did not exist then, so no such key can
have been intended to carry it.

The check now runs **before** the early return, and only when
`principal.key_id is not None`. `Principal` has three kinds and only `key`
carries a key record: `static` and `anonymous` both pass `None`. Dropping that
clause was tried and measured — an unauthenticated request then gets
`403 token is not entitled to content retention` when there is no token at all,
and the two `test_disabled_worker_refuses_*` tests fail with `assert 403 == 400`.
That 400 is #83's deliberate choice; it states a fact about the **worker**, and
blaming a caller's token there would be false. **Do not simplify the condition
by removing the `key_id` clause.**

**Retention schema: the owner's Off / 7 / 30 / 90 set is enforced twice, on
purpose.** `src/lib/retention.ts` validates it in application code and a database
`check` constraint validates it again on `projects.content_retention_seconds`,
`playground_settings.retention_seconds` and `stored_sessions.retention_seconds`.
The two are independent, and `tests/retention.test.ts` proves each rejects
`86400` — the previously published 24-hour playground duration — on its own. A
duration published on a live legal page is not something to guard once.

**`stored_sessions` freezes `retention_seconds` and `expires_at` at write time**
rather than deriving them from the current setting, so shortening a setting later
still expires old sessions on their original schedule and lengthening it never
resurrects content a user was told had gone. **Zero is not an allowed value
there:** "Off" means no row is written at all, not a row with a zero window.
Deletion is a **soft** delete that nulls the content columns and keeps the row,
because billing usage records must stay reconcilable — which is what the
published policy already promises.

**The ownership refusal is one query, not two agreeing branches.** Every read
path puts the ownership predicate in the `WHERE` clause, so each handler has
exactly one `return` that can produce a 404 and there is nothing to drift apart.
`tests/sessions.test.ts` asserts indistinguishability by comparing the
someone-else's-session response to the unknown-session response — status, parsed
body and headers — rather than each to a literal. A test comparing each to a
literal would still pass after the two branches diverged.

**Session download is transcript-only, and that is a stated limit, not an
oversight.** The audio lives in Azure Blob Storage and the control plane has no
blob credential. Giving it one is an infrastructure decision nobody has made, and
it widens what a compromised control plane reaches. Deletion nulls the blob path,
which records the intent to delete; **it does not delete the blob.** Whoever
builds that must not read these routes as having done it.

**The in-image test gate deselects `requires_repo_checkout`, and this is a
deselection, not a weakening.** ACR run `cua` (2026-09-07) failed
`fast-test-tier` with `23 failed, 682 passed, 24 skipped ... 5 errors`, blocking
all publication. 27 of those read the repository checkout — no `.git`, no
`contracts/`, no `docs/`, no `AGENTS.md` in a production image —
across `test_session_doctor.py` (14), `test_session_prompt.py` (5),
`test_agent_entrypoints.py` (3) and `test_contract_fixtures.py` (5). Each module
now carries the marker; only `deploy/azure/acr-task.yaml` deselects it. CI runs
`pytest tests -q -rs` with no `-m` flag and is unaffected, and the amd64 and
196/196 pin gates are untouched. Measured: full run 721 passed / 13 skipped
unchanged; image selection 694 passed / 13 skipped / 27 deselected; the marker
alone selects and passes exactly 27.

**The 28th failure was a real race**, not an environment artefact.
`test_recorder_writes_bit_exact_pcm_transcript_and_manifest_last` signalled its
event on the **first** transcript write and then asserted two had landed. It now
signals on the second. That flake would have reached CI.

**#87's blocker was never fleet capacity; it was that no image contained the
work.** The newest image in `speechrelayacr/dicon-serve` was built 2026-09-05 and
`936d4d2` is dated 2026-09-06. Deploying would have booted code from before this
ticket's own implementation. The template default was even older (`cu5`,
2026-08-29), though the last actual deployment overrode it with the 2026-09-05
digest — **note that `check_deploy_assets.py` guards the template's default, not
what a deployment passes**, so an unlisted digest can still reach a host.

**`api.speechrelay.online` resolves, and `docs/DEPLOYMENT.md` section 12 is
stale.** That document records the `api` record as not existing and names
creating it as a go-live act. It resolves to Cloudflare proxy addresses today.
The consequence is operational: deployment parameters carry
`enableCloudflareTunnel: true` with `tunnelHostname: api.speechrelay.online`, so
**the ingress tier is the public-exposure switch**, not the worker tier. Nothing
is publicly reachable only because both scale sets sit at capacity 0. Any test
deploy must set `ingressInstanceCount: 0`; raising it is a public-exposure act
that needs its own authorization, separate from "bring the fleet up".

## 2026-09-07, owner decisions taken at the end of the sixth session

Eleven decisions, all taken by the owner in session. They supersede the matching
open questions above wherever they conflict.

**The ingestion seam: the control plane reads Blob; the worker never gets
database access.** A sync path in `speechrelay-control` lists content manifests
from Blob Storage and materialises `stored_sessions` rows and transcript text.
This needs a **read-only** blob credential scoped to the content container in
the control plane. Rejected: giving the worker the control plane's
`DATABASE_URL`, because a fleet worker is the most exposed component in the
system and that would let a compromised one read every account's data; and a
worker-to-control ingestion endpoint, because it adds a new authenticated write
path on the public control plane plus a shared secret on every worker.

**The fleet stays at capacity 0 and `docs/DEPLOYMENT.md` section 12 is the bug.**
The `api.speechrelay.online` CNAME was **created 2026-08-31**, pointing at
`7da6b5e5-…cfargotunnel.com`, the same tunnel id the deployment parameters
carry. It was created during that date's go-live work and the document was never
updated. Nothing is publicly reachable because both scale sets are at 0, and
**every test deploy passes `ingressInstanceCount=0`**.

**ACR pushes and worker-tier deploys are now STANDING authorizations**, on two
conditions: `ingressInstanceCount` stays 0, and capacity returns to 0 with
actual hours reported. Raising the ingress tier is a separate act that still
needs an explicit ask, because that is what makes the fleet publicly reachable.
This replaces the previous rule that reserved ACR for an explicit ask — that
rule cost the sixth session a stall while three weeks of worker commits sat
unpublished.

**DMARC is at `p=reject`, applied 2026-09-07 and verified from public DNS.**
The owner confirmed no Gmail "Send mail as" is configured for `contact@` or
`privacy@`, which was the single unknown blocking it, and chose to skip the
`p=quarantine` ramp because the domain sends no outbound mail. The record is now
`v=DMARC1; p=reject; rua=mailto:dmarc@speechrelay.online; fo=1`. SPF and the
`api` CNAME were deliberately not touched. **The authorization was for the
`_dmarc` TXT record only**; DNS writes are otherwise still not standing.

The ideal end state, recorded so it is not re-derived: a domain that sends no
mail belongs at `p=reject`; SPF keeps `include:_spf.mx.cloudflare.net` because
that is Email Routing's forwarding include; DKIM `cf2024-1._domainkey` already
exists. **When transactional mail is added** (password resets, receipts), use a
real provider with its own SPF include and DKIM CNAMEs and confirm alignment
before it matters.

**The launch bar for the free playground is exactly two things** (#93, owner):
**#99's storage working end to end, and the legal rewrite live.** Explicitly
**not** launch-gating: cost reconciliation (#91), the subscription move (#9),
consent (#49), regional residency (#48), and capacity evidence on the real
fleet. Those stay open and stay labelled, but they do not hold the playground.

**A consequence worth stating once:** #49 (consent for recording) is not in the
launch bar, and the playground will record by default. **The legal rewrite is
therefore the only place consent is addressed**, so it has to carry that
language rather than only describing retention. Written here so the drafting
session does not treat it as out of scope.

**Playground issuance changes land with the legal rewrite, as #99's final
commit.** Turning history on by default means `playground_entitlement_policy`
stops pinning `store_content: false` and issued grants carry the
`store_content` scope. That is a contract change, so the byte-identical pinned
copies in `speechrelay-control` and `speechrelay-play` change in the same
commit. Rejected: landing the contract change earlier, which would open a window
where the playground records voice while live pages say storage is unavailable.

**#9 and #91 stay untouched for now**, by owner decision, and are no longer
treated as launch-gating given the bar above.

**The next session finishes #99**: the dashboard UI, the ingestion seam, the
legal rewrite draft. **The legal rewrite is drafted next session but NOT
committed** — the owner edits it, and it still lands last. **A back-of-envelope
storage cost estimate** (about twenty minutes, labelled as arithmetic and not a
measurement) goes in the same session, so a number exists before the playground
is publicised. **#80 and #73 get an adversarial review** and are closed only if
they genuinely hold.

## 2026-09-07, the #99 build decisions — taken by the owner, in session

Thirteen more, taken after the eleven above. These decide how the remaining half
of #99 is actually built. **Two of them overturn something already shipped**, and
both are cheap to change now because nothing has been stored yet.

### Retention is enforced by Azure, not by a machine that is usually off

**Blob expiry moves to Azure Blob lifecycle management rules**, three of them,
keyed on a retention-tier blob prefix. They run server-side whether or not any
VM exists. This matters because the reaper is a **daily systemd timer on the
worker VM** (`deploy/azure/cloud-init.yaml`, `OnUnitActiveSec=1d`) and the fleet
sits at capacity 0 essentially always — so **nothing was enforcing retention at
all**, while a 30-day deletion promise was about to be published on a live page.
The worker reaper stays as a second pass; it is no longer the mechanism.

**Lifecycle rules are the backstop, not the precise control.** They guarantee
nothing outlives its tier even if every other component stops. The **control
plane enforces the exact per-session window**, because of the next decision.

**Lowering a retention setting applies to sessions that already exist; raising
it does not.** Someone reducing 90 days to 7 means "keep less of my data", and
it must take effect on what is already stored. Raising the setting never
resurrects or extends content a user was told had a shorter life. **This
overturns the freeze-at-write-time behaviour shipped in `5b02c71`**, whose
`why` comment must be rewritten with it.

That combination is why the control plane needs **delete** and not only read:
lifecycle rules cannot shorten an existing blob's life, and the worker reaper
cannot be relied on to run.

### The blob layout is load-bearing in two directions

`content/<retention-tier>/<account>/<session>/…`

The **tier prefix** is what lifecycle rules filter on. The **account prefix**
makes "everything belonging to this person" a single list operation, which is
what closes the deletion gap below. The worker's `content ship` step writes this
layout.

### Ingestion: sync on view, no cron

When a signed-in user opens their history, the control plane syncs **that user's
own** sessions from Blob and then renders. No cron job and no Vercel plan
upgrade — Hobby restricts cron to roughly daily, which would mean a user who
just finished a session sees nothing, and that reads as data loss. A session
nobody views is never indexed, and lifecycle rules expire it regardless.

**The deletion gap that follows, and how it is closed.** An unviewed session has
no Postgres row, so an account deletion would not know it exists. Account
deletion therefore **deletes by the account blob prefix directly**, whether or
not a row was ever created, rather than iterating rows.

### The Azure identity, and exactly how far it reaches

A **new scoped service principal** in the tenant, with `Storage Blob Delegator`,
`Storage Blob Data Reader` and `Storage Blob Data Contributor`, **scoped to the
content container alone** — never the models or usage containers. Vercel cannot
use Azure managed identity, so the alternative was a storage account key in an
environment variable, which is full read/write/delete over the whole account.
Rejected. `content_reap.py:183` already asserts the content prefix cannot
overlap the usage prefix; **mirror that assertion on this path too.**

The assistant creates the identity and the role assignments, and sets the Vercel
environment variables. No credential value is ever printed.

### Audio download is offered, and never transits Vercel

`content ship` **wraps the PCM in a WAV header when uploading**, so the stored
blob is directly playable. The control plane **mints a short-lived SAS scoped to
that one blob and redirects**. A thirty-minute session is roughly 58 MB, which
is not something to stream through a serverless function, and the raw
`audio.pcm` is useless to a user without a header.

**The recorder keeps writing bit-exact PCM to the spool.** The format concern
sits at the upload boundary precisely so the existing bit-exactness test stays
untouched.

### Transcripts keep their structure

**The stored transcript is the raw JSONL**, not flattened text. A
`transcript.final` line carries `speaker`, `text`, `start_s`, `end_s` and
`target_confidence`, and multi-talker diarization is the product's whole
differentiator — a transcript with no speakers is a strange thing to hand a
user. Download renders plain text by default and offers JSON. **This overturns
the single `transcript_text` column shipped in `5b02c71`.**

### History appears on both surfaces

The dashboard **and** the playground. The playground panel reaches the sessions
API through the **already-decided cross-origin path** — a short-lived scoped
token minted by `app` (#21), never a shared cookie, because `app`'s session
cookie is host-only by design. Do not invent a second mechanism.

### Account deletion keeps the anti-abuse ledger

Stored sessions, transcripts and blobs are deleted. **The `playground_ledger`
row survives**, holding only provider, provider account id and seconds consumed.
Deleting it would make the lifetime free-tier limit resettable by deleting and
recreating an account, which is exactly what #74 built the ledger to prevent.
It is a pseudonymous identifier retained on legitimate-interest grounds, so
**the privacy policy must disclose it** — this is an input to the legal draft,
not an implementation detail.

### Scope

**All of #99 ships, however many sessions it takes.** No partial release of the
storage feature.

## 2026-09-07, seventh session — the account segment, and what storage costs

### The blob path uses `key_id`, and the control plane maps it to an account

The decided layout was `content/<retention-tier>/<account>/<session>/…`, with
the account prefix chosen so that deleting everything belonging to one person is
a single list operation. **The worker cannot write that path**: a `KeyRecord`
carries `key_id` and `project_id` and nothing else (`service/keystore.py:73-85`),
and no part of a session or its manifest identifies the person.

The owner chose `key_id` as the segment. The layout is
`<prefix>/<tier>/<owner>/<session_id>/`, where `owner` is `project_id` for an API
session, `key_id` for a playground one, and `_anonymous` when neither exists.
`speechrelay-control` maps a playground `key_id` back to an account through
`playground_grants`, whose primary key is exactly that column.

**This carries one binding ordering rule.** Account deletion must delete the
blobs **before** it deletes the `playground_grants` rows. The grant rows are the
only key_id-to-account mapping there is; delete them first and the blobs are
orphaned until a lifecycle rule expires them, which is up to 90 days of content
belonging to someone who asked for it to be gone.

Rejected: adding an account reference to `KeyRecord`, which would honour the
one-prefix property exactly. It changes the sha-pinned keystore contract and
forces a re-vendor of `speechrelay-control/interop/dicon_serve_keystore.py`,
which the standing rules say not to touch, and it puts an account identifier on
every fleet worker. The cost was judged higher than a bounded set of prefix
deletes — a free playground account holds few grants.

### Retention was enforced by nothing, and now Azure enforces it

Recorded because it is the finding that most changed the build. The content
reaper is a daily systemd timer on a worker VM
(`deploy/azure/cloud-init.yaml`, `OnUnitActiveSec=1d`) and the fleet sits at
capacity 0 essentially always, so a 30-day deletion promise about to be
published on a live legal page had **nothing behind it at all**. Three Azure
Blob lifecycle rules, keyed on the tier prefix, now delete server-side whether
or not a VM exists (`ef80747`). They are the backstop; the control plane still
enforces each session's exact window, because lowering a setting must apply to
existing content and a lifecycle rule cannot shorten one blob's life.

**A check written the wrong way round, kept as a lesson.** The containment check
in `check_deploy_assets.py` first forbade prefixes beginning `content/models`
and `content/usage` — strings that can never occur, because those blobs live in
their own containers and their prefixes begin `models/` and `usage/`. A
lifecycle rule aimed at the model container would have passed it. It now
requires every prefix to resolve to a non-empty string **inside** the content
container, and a mutation aiming a rule at `models/` was run and caught.

### Storage cost — ARITHMETIC, not a measurement

Twenty minutes of arithmetic, so a number exists before the playground is
publicised. **Nothing here was measured**; no session has been stored yet.

The governing fact is that `PLAYGROUND_LIFETIME_AUDIO_SECONDS` defaults to
**3600** — one hour of audio per account, for the lifetime of the account. Audio
is 16 kHz mono int16, so 32,000 bytes per second:

* one 30-minute session: **57.6 MB**
* one account at its lifetime cap: **115.2 MB** of audio, plus roughly
  **0.18 MB** of transcript JSONL — call it **0.115 GB**

Retention length does **not** multiply this. The cap is a lifetime one, so an
account cannot accumulate more than its hour no matter how long each session is
kept. Retention decides only how long the ceiling is occupied.

| accounts at the cap | stored | storage/month | one full download |
|---|---|---|---|
| 1,000 | 115 GB | ~$2.42 | ~$10 |
| 10,000 | 1.15 TB | ~$24 | ~$100 |
| 100,000 | 11.5 TB | ~$242 | ~$997 |

**The unit prices are list-price assumptions and have not been checked against a
bill**: $0.021/GB/month Hot LRS and $0.0864/GB egress. Verify both before either
number is quoted anywhere. The shape worth noticing is that **egress can exceed
storage**: one full download of everything costs about four months of storing
it, and audio download is now an offered feature. Transactions are negligible —
three blobs per session.

At the current free tier this is not a launch risk. It becomes one only if the
lifetime cap is raised or paid plans store audio by default.

## 2026-09-07, the content blob identity — created, measured, and one scope widened

The scoped service principal for #99 now exists. `sr-content-control`, created
with `az ad sp create-for-rbac`. **No credential value appears in this
repository or in any log.** If the value is lost, `az ad app credential reset`
issues a new one; nothing else has to change.

### The role shape, and why one of them is not on the container

| role | scope |
|---|---|
| Storage Blob Data Reader | container `content` |
| Storage Blob Data Contributor | container `content` |
| Storage Blob Delegator | **storage account** |

The decision said "scoped to the content container alone". Two of the three are.
**`Storage Blob Delegator` cannot be**, and this was measured rather than
assumed. Its only action is
`Microsoft.Storage/storageAccounts/blobServices/generateUserDelegationKey/action`,
which is performed at the account resource — above a container — so a
container-scoped grant does not confer it. Assigned at container scope, the
assignment succeeds and minting a user-delegation SAS is still refused, with
RBAC confirmed live by a successful list on the same container in the same
second. The owner authorised account scope for this role on 2026-09-07.

**The widening does not widen reach, and that was proven over the wire, not
argued.** The role carries **no dataActions** — it mints a key and grants no
data access. A user-delegation SAS is bounded by the intersection of the SAS
permissions and the signer's RBAC data access, and the data roles stay on
`content`. Measured with the identity itself:

* Write a probe blob to `content`, mint a read SAS for it, fetch it: **HTTP 200**,
  bytes byte-identical. The probe was deleted; the container is back to 0 blobs.
* `az storage blob list` on `models` and on `usage`: **refused**.
* A SAS string for a real `models` blob **can be produced** — signing is a local
  HMAC operation, so producing a string proves nothing — and the service answers
  **HTTP 403** when it is used. That 403 is the containment evidence.

Recording the third bullet explicitly because it is a trap: someone checking
this by seeing whether a SAS string comes back will conclude the identity has
access to the models container. It does not.

### Rejected

A storage account key in an environment variable: full read/write/delete over
every container, including the immutable model artifacts. A second service
principal holding only Delegator: more moving parts and a second credential in
Vercel for no additional isolation, since the first identity's data roles bound
the SAS either way.

### The Vercel variables are set

Five variables across Production, Preview and Development on the
**`speechrelay-app`** project — `AZURE_CONTENT_CLIENT_ID`,
`AZURE_CONTENT_CLIENT_SECRET`, `AZURE_CONTENT_TENANT_ID`,
`AZURE_CONTENT_ACCOUNT` (`speechrelayartifacts`) and
`AZURE_CONTENT_CONTAINER` (`content`). Fifteen entries, confirmed by
`vercel env ls`. All three environments point at the same, currently empty,
`content` container, so a preview branch can exercise the ingestion path before
it merges.

**The control plane's Vercel project is named `speechrelay-app`, not
`speechrelay-control`.** The repository and the project do not share a name;
`vercel project ls` is how to find it. Worth knowing before someone links the
wrong project.

`vercel link` writes `.env.local` containing the pulled-down environment, so
that file now holds the credential on this host. It is gitignored (`ff5c194`
narrowed the rule `vercel link` added, which was broad enough to hide the
tracked `.env.example`).

## 2026-09-07, eighth session — the ingestion seam, and three decisions taken in session

### Sync-on-view is the ingestion seam, and it reads only the caller's own prefixes

`stored_sessions` had readers, a delete path and a dashboard, and no writer at
all. `GET /api/sessions` now materialises the caller's own sessions from Blob
storage before listing them (`speechrelay-control` `966bf36`). Sync-on-view
rather than a cron was already the owner's decision: Vercel Hobby cron is
roughly daily, and a user who has just finished a session and sees nothing
reads that as data loss.

Three properties are load-bearing and each was falsified rather than assumed:

* **The prefix set comes only from the caller's own rows** — playground key_ids
  granted to their account within the 90-day retention cap, and projects they
  are a member of. Removing the account filter makes the sync request nine
  prefixes instead of six and fails the test. The lane's first version of that
  test seeded no second account, so it would have passed that mutation; the
  test now asserts the **exact** prefix set, not the absence of one value.
* **A manifest is data, not control input.** Its session id must match the
  directory it was found under and its owner must match the prefix that
  produced it. No blob path is ever built from a manifest field.
* **`onConflictDoNothing`, never an upsert.** `deleteSession` leaves the row
  with `deletedAt` set while the blob may still exist, so an overwriting insert
  would resurrect content someone asked us to delete. Sessions already in the
  table are also skipped before any blob is read, without which every page load
  re-downloads the account's entire history — found by security review, and the
  read-count test fails with 4 reads instead of 2 when the filter is removed.

**Nothing in this repository has ever reached the storage account.** Every test
drives a fake through an injected `ContentBlobClient`. Real authentication with
`sr-content-control`, real listing and the lifecycle rules are all unverified
over the wire.

### An address-less caller is refused, rather than sharing one bucket (#73)

Decided in session, and it is a behaviour change worth knowing about. The
limiter returned `"unknown"` when `x-forwarded-for` was absent, collapsing every
address-less caller into one bucket in front of an **unauthenticated write**.
`x-real-ip` is now tried as a fallback and, with neither header, the request is
refused and logged once as `rate_limit.client_address_missing` with no header
values. The refusal is the same shape as an ordinary one, so it is not an
oracle.

The alternative — a much larger limit for the unknown bucket — was rejected
because it keeps serving an ungated unauthenticated write. The cost if the
assumption is ever wrong is that the waitlist and playground attempt routes
refuse everything; on Vercel the header is always present, so its absence means
a misconfiguration or an unexpected host. The owner has been asked to confirm.

The one-hour window is now also stated in the count query, deliberately
redundant with the retention delete so it survives that delete ever being
moved, and `retryAfterSeconds` is computed in SQL so only the database clock is
involved.

### The TS operating-point curve is now an offline calculation (#78)

The evidence gate is two numbers — a `0.5` per-frame probability threshold and
a cumulative-active-frame count of `13` — applied to one column of the diarizer
output, with `primed_slot` and `reference_slot` both decided before it and the
ASR decode running only after it. So the whole false-rejection / wrong-lock
curve is recomputable from the primed-slot trace, and costs one run instead of
one run per operating point.

`--dump-slot-activity` records the traces; `scripts/sweep_ts_operating_point.py`
computes the curve. **No gate value moved** and `_assert_serving_defaults` is
untouched — choosing an operating point stays the owner's decision.

Two limits are recorded so they are not rediscovered: **the existing
`result-6205.json` cannot be swept**, because its per-session rows carry no
per-frame evidence score, so this needs one new run; and **cpWER at an alternate
operating point is not obtainable offline**, because it needs the decode that
happens after admission. The sweep prints that limitation itself.

### The design system is vendored in all five front ends (#100)

`speechrelay-control` was the last consumer. Copied with `cp`, verified with
`cmp`, never regenerated on the consumer side, and the manifest test came with
it. The layout owns a single `<main id="main">`; three pages that rendered their
own `<main>` now return a fragment, because nesting the landmark is invalid and
produces two of them.

## 2026-09-15 — the TS admission curve and a conditional operating point (#78)

### The gate operating point is recorded, but not adopted

Slurm `11247` (gate-eligible, `--dump-slot-activity`) reproduced job `6205`
exactly — 1902 correct / 261 false rejections / 237 wrong locks (9.875%) / 2
absent accepts, mean correct lock `1.550241850683491 s` — and the sweep at
`0.5 / 13` reproduced those counts, so the offline curve and the harness agree
on real data. The curve is in `docs/ACCURACY.md` §9f.

**Owner decision (2026-09-15): record `0.8 / 13` as the target operating point,
but do not adopt it.** It removes 40 of 237 wrong locks (9.875% -> 8.21%) for 16
correct locks (79.25% -> 78.58%) and +0.14 s mean lock. It is chosen from data,
and the threshold is the efficient knob — the same wrong-lock reduction by
raising the frame count costs more correct locks and much more latency.

**The condition:** Libri2Mix-max `mix_clean` is two speakers, fully overlapping
and clean, with close-mic enrollment; it is not far-field meeting audio. The
service runs at 24.83% DER (AMI-SDM) and 19.73% DER (NOTSOFAR ≤4-speaker), where
wrong output is dominated by diarization rather than the evidence gate. **No TS
admission curve exists on real or meeting audio.** Adoption requires a
real/meeting-domain admission curve; until then **no production default moves**,
and the harness stays at `0.5` / `13` with the engine's
`target_min_evidence_seconds` unchanged.

### The TS evidence gate has three formulations, and that is now its own issue

The harness admission is `probability >= 0.5` accumulated to 13 frames; the live
engine requires `int(target_min_evidence_seconds * 12.5)` active frames in a
rolling double window (12 in 24 at the default `1.0`); `docs/API.md` and this
file describe 13 active frames in a rolling 26-frame window (1.04 s). On the
3000 recorded traces they give 1902/237, 1902/236 and 1900/224 respectively.
**Owner decision (2026-09-15): file it as its own issue rather than bundle it
into #78.** Filed as #111; it must be resolved before the conditional operating
point is implemented so the service matches the measurement.

**Resolved 2026-09-15 (#111).** The gate is now one shared rolling 13-in-26 in
`dicon_serve/service/target_evidence.py`; see the entry near the top of this
file. On the 3000 recorded traces the canonical gate admits 1900 correct / 224
wrong / 276 rejected / 2 absent.


## 2026-09-27: N3 and 800 ms nominal serving defaults (owner request)

The owner requested replacing SF v2.1 with released
`nvidia/Nemotron-3-Diarization`, with 800 ms nominal buffering in both
diarizer and ASR. N3 uses chunk8/right2, cache/FIFO264 and update222;
ASR uses [70,9]. This supersedes the historical12:4 and [70,13] defaults.
It is a custom800 ms configuration, not an NVIDIA recommended named preset.

Keep the served ASR checkpoint/artifact, per-channel int8 policy, RNNT decoder,
blank bias, FDDT, enrollment and two-row forward ceiling unchanged. N3 has
eight internal slots; retain the public four-speaker capacity limit and include
all internal slots in other-speaker conditioning. The ASR NeMo/Torch pins must
not change. Historical SF capacity/accuracy numbers do not establish N3 capacity.

Implementation is isolated on defaults/n3-800ms-review. Another coding session
must review, verify and merge; this session must not merge or deploy. Nominal
buffer settings do not establish live word latency.

Independent review and merge task: https://github.com/adnan-azmat/speechrelay/issues/249.

## 2026-09-27: Complete review, Azure verification and merge (#249)

The owner now authorizes this session to review, verify and merge the prepared
N3/800 ms branch, including use of an Azure VM for up to one hour. This
supersedes the earlier instruction to leave merging to another session.
Validation may use an isolated temporary VM; stop/deallocate or delete it
within the one-hour limit and verify cleanup. Do not roll out the live fleet.
Record the review honestly as a separate self-review pass, not independent
approval. Preserve the ASR checkpoint, decoder, quantization and dependency pins.


## 2026-09-27: Reuse the existing fleet for UI/backend verification (#249)

The owner clarified that verification should reuse the existing Azure VM and
requested an end-to-end UI/backend test with the new models and settings.
Temporarily stage the candidate on the existing worker scale set and open the
existing ingress for the test, within the original one-hour total window.
Preserve the VMSS model and published model bundle; scale both tiers back to
zero after verification. Delete the mistakenly created temporary VM and group.
This supersedes the preceding temporary-VM-only verification wording.

The owner also requested an always-on hosting/options comparison. That is a
planning request, not approval of a recurring spend or permanent deployment.
