# Session bootstrap prompt

**This file is the maintained handoff read at the start of every session.**
`~/repos/SpeechRelay/session-kickoff.md` is a symlink to it, so the paste path
and the versioned copy can never drift apart.

Last updated: **2026-09-17** (second session, #43 activation. The live queue
still had **no `status:ready` issue**, and the host was found to have a working
`az` login that could see `speechrelayacr`, so the earlier "the sandbox blocks
identity creation" premise was false. On the owner's authorization the
orchestrator created the #43 Azure identity and proved the CI publish-by-digest
path: run `35129930875` pushed
`speechrelayacr.azurecr.io/dicon-serve@sha256:35eec6f6…` at source `c2dc37e`. The
first live runs exposed and fixed three real gaps — GitHub's immutable OIDC
subject (`AADSTS700213`), AcrPush being insufficient to schedule an ACR task,
and an interface test that read the workflow at import time and broke the
in-image fast tier. Nothing was deployed. #43 is now `status:review` (the
publish half is proven; manual deploy/promote is #107's). The owner **holds
#107** until further notice, and #35/#108 stay in review on their dependent
items, so the next session re-verifies the queue and CI and waits).

## Paste this same prompt every time

```text
Continue SpeechRelay in /home3/adnan/repos/SpeechRelay.
Read dicon_serve/AGENTS.md and dicon_serve/docs/SESSION_PROMPT.md,
then follow the repeatable session cycle there. Check the live GitHub
queue, complete the next ready task, and verify your work. Before
finishing, ask any necessary questions with your recommended option
to unblock the next session. Record my answers and update the existing
handoff yourself so I can reuse this exact prompt next time.
```

This prompt deliberately names no issue, revision, or model that could become
stale. On another machine, change only the workspace path. The agent must have
access to the six checkouts and central queue; a chat without repository/tool
access cannot carry out this workflow. No new handoff document or manual copy
of the last chat is needed.

This workflow is agent-agnostic: any coding agent with the necessary file,
command and repository access can run a session, and a different agent can run
the next one. Read the Markdown explicitly if automatic instruction loading is
unavailable. No named model, provider plugin, chat memory or subagent feature
is required. Delegation is optional; see DELEGATION.md's portability rules.
Keep durable instructions and results out of agent-private memory and temporary
scratch paths. Use ordinary text questions when interactive question tools are
unavailable. Missing access is reported honestly, never treated as verification.

## Repeatable session cycle

### Start and choose

1. Read this current section, core AGENTS.md, the applicable sibling AGENTS.md,
   and the latest central issue bodies/comments. Read DECISIONS.md for relevant
   decisions and DELEGATION.md before using implementation lanes. Historical
   notes below are evidence to check, not current instructions.
2. Check actual branches, dirty files, active worktrees and each affected
   repository's doctor from that repository's directory. Preserve other work.
   Do not reset or overwrite a local checkout to make it match the handoff.
3. Inspect the previous session's issue and any pending owner question first.
   Prefer finishing its remaining unblocked work; otherwise select the highest
   priority ready child in the current plan. A parent waiting on children is
   not a second implementation task. Verify readiness against code and latest
   comments. Do not take an issue another active session owns.
4. Take the 2 to 5 tasks the handoff names (owner, 2026-09-15), in order. Claim
   each with exactly one status label, status:in-progress, when you start it.
   Record the acceptance criteria, owned paths, invariants, tests and evidence
   required before editing. Tell the owner the intended user-visible outcome.
   Finish, verify and record each task before starting the next; do not turn a
   session into an unbounded backlog sweep.

### Implement and verify

Make routine implementation choices autonomously within the accepted scope.
Test real behaviour and real failure modes, not every line; keep code and tests
concise and readable, with no bloat (owner, 2026-09-15). Run the repository's
required checks. Review the final files and diff, including security review
where required. Never label a fake-store test as a live integration proof.
Keep GitHub progress sufficient to recover if the session is interrupted.
Commit completed work and the handoff with explicit paths; leave unrelated
user changes alone. Pushing reviewed commits is a standing permission (owner,
2026-09-15, DECISIONS.md); cloud deployment, public exposure, legal publication
and spending retain their existing authorization boundaries.

### Resolve next-session questions before final handoff

Choose the next session's 2 to 5 tasks before closing out: fewer when they are
large, more when they are small. For each, check whether it is ready or will
immediately need a product choice, access or approval. Check existing decisions
and authorization first, so the owner is not asked the same thing twice. Ask at
discovery if current work depends on the answer; otherwise ask once this
session's work is done, before the final handoff.

Each question states the linked issue, the concrete decision/action needed,
the **recommended option**, a short reason and the effect on the next task.
Give a reviewable proposal before asking for approval. Ask in plain language;
never ask for credentials in chat. Do not ask the owner to choose internal
function names, routine test cases or other ordinary engineering details.

When the owner replies, record the decision and date in docs/DECISIONS.md,
update the affected issue's criteria/dependencies, remove needs-owner only if
the owner blocker is resolved, and set status:ready only when all blockers are
gone. Refresh the handoff after incorporating the answer. A reply received
after a summary still requires updating the durable records, not merely saying
"confirmed" in chat.

If there are no questions, say **"No owner input needed for the next task."**
Do not manufacture a confirmation step. If there is no answer, keep the
question pending: silence and a recommended option are not approval. Save an
interim handoff with the exact unresolved question and a safe alternate ready
task. Do not call the dependent task unblocked or postpone saving progress
while waiting for the owner.

### Persist the handoff and finish

Update the existing records, not a new dated handoff file or second tracker:

- **Affected GitHub issue:** outcome, acceptance still unmet, repository and
  branch/worktree, base/result revisions, actual check commands/results,
  deployed versus local state, linked decisions, and next safe action. Use
  status:review for implementation awaiting review, status:blocked plus the
  precise blocker when needed; close only after acceptance is verified.
- **This file:** refresh current navigation, dated baseline, remaining traps,
  next recommended issue and safe alternate, and links to pending questions.
  Remove or clearly mark superseded current instructions. Keep detailed task
  status in GitHub. Never replace the stable kickoff with a task-specific one.
- **docs/DECISIONS.md:** accepted owner decisions, not unanswered proposals.
- **Check receipts:** use the existing producer where required on a clean
  checkout, tied to the actual commit. Old receipts remain stale until rerun.

Run the handoff checks, commit the handoff, and verify the final git state.
Record local commit IDs and whether they were pushed. With authorized pushes,
publish only the reviewed explicit commits and confirm the remote result.
Without push authority, keep the local commit and put the operational summary
in GitHub; say that another machine needs the unpublished commit before using
its changed files. If GitHub is unavailable, preserve the handoff locally,
report that queue synchronization is pending and do not claim it succeeded.

The final message should be short: what improved, verification, any unresolved
owner question, and what the next session should take. Link this existing
handoff and say **"Reuse the same kickoff prompt."** Do not require the owner
to assemble or paste a new recap. This is a workflow for agent sessions, not
a background scheduler; the owner still starts each session.

### Current next-session navigation

**2026-09-17 second session — #43 activation landed.** The live queue still had
**no `status:ready` issue**. Unlike the earlier session, the host's Azure CLI
was found to be logged in and able to see `speechrelayacr`, so the premise that
the sandbox blocks identity creation did not hold. The owner authorized the
orchestrator to run the activation script and dispatch the publish job once, and
that path is now proven end to end.

**What landed (2026-09-17, `dicon_serve` `c2dc37e`).**
- `scripts/create_publish_identity.sh` ran against the real subscription:
  created the Entra app (no stored secret), the immutable main-branch federated
  credential, and **AcrPush + Container Registry Tasks Contributor** on
  `speechrelayacr`; set `AZURE_ACR_CLIENT_ID`, `AZURE_TENANT_ID` and
  `AZURE_SUBSCRIPTION_ID` (no id printed).
- The script now derives the immutable OIDC subject from the GitHub API and
  migrates a name-only credential in place instead of refusing it.
- `tests/test_publish_identity.py` pins the immutable subject, the two roles and
  no stored secret; its file reads are fixtures, so the in-image tier skips them.
- `docs/DEPLOYMENT.md` §13 records the first digest and the three gaps;
  `docs/DECISIONS.md` records the owner's authorization.

**Proven.** Run
[`35129930875`](https://github.com/adnan-azmat/speechrelay/actions/runs/35129930875)
at source `c2dc37e`: every job green — governance, fast tier, deploy assets,
then Azure OIDC login, ACR build + push and the `image-receipt-<sha>` artifact.
Digest
`speechrelayacr.azurecr.io/dicon-serve@sha256:35eec6f6eaa19e585916a4f4566f440b1cd61690e6083acbb8b1ceae9f3d171b`
(tag `cud`) confirmed in the registry. **Nothing was deployed**; no capacity,
RTF or accuracy claim comes from the run.

**What failed first, then was fixed (real, dated).** The first two dispatches
failed: `azure/login` with `AADSTS700213` because the credential subject was
name-only; then `az acr run` could not find the registry with AcrPush alone; then
the in-image fast tier failed collection because the interface test read
`.github/workflows/ci.yml` at import time.


**The #112 measurement (2026-09-16, closed), in one line each:**

- Whole-meeting TitaNet cosine separates: correct 0.52, wrong/absent accept
  ~0.20. A `0.30` reject calibrated on NOTSOFAR and reported on AMI keeps
  **218/231** correct (−5.6%), removes **52/86** wrong locks (−60.5%) and
  **61/77** absent accepts (−79.2%).
- **But a live gate must decide at the lock, and the causal cosine is flat:** at
  the lock, half the trials have no embeddable slot audio and AMI correct (0.07)
  ≈ absent (0.08); lock +3/+5 s separates on NOTSOFAR but keeps 0/3 correct on
  AMI. The §9j win needs accumulated meeting audio.
- Reject-on-ambiguity is inverted and cache-profile matching is flat on both
  corpora — both refuted at full size.
- **No gate value moved**; TS stays unexposed; **nothing is wired into serving**.

**#106, #109, #73, #32, #112 and #35's audit are closed/landed; #35 itself is
`status:review`; #108 remains in review and is owner-gated on #107** (its
browser review happens there).

**Next session: tasks, in order.**

1. **There is no ready work.** [#107](https://github.com/adnan-azmat/speechrelay/issues/107)
   is **held by the owner** until further notice: do not start the release, the
   legal edit, the production Neon migrations `0007`–`0012`, #87 rollout or the
   signed-in browser verification. Re-verify the queue and CI, run the
   maintenance contract on this file, and wait.
2. **[#35](https://github.com/adnan-azmat/speechrelay/issues/35)** is
   `status:review`: the audit is landed and verified. Its remaining items (SDK
   page #26, retention prose #99/#46) are dependent, so do not re-audit and do
   not move the retention durations early.
3. **[#108](https://github.com/adnan-azmat/speechrelay/issues/108)** is
   `status:review`, owner-gated on #107's signed-in verification; do not take it
   early.
4. **[#43](https://github.com/adnan-azmat/speechrelay/issues/43)** is
   `status:review`: publish-by-digest is proven (run `35129930875`, source
   `c2dc37e`). The manual deploy/smoke/promote half is #107's; do not re-dispatch
   unless a change needs a new image.

**[#107](https://github.com/adnan-azmat/speechrelay/issues/107) (release) is
owner-gated** and stays so: it needs the owner's edit of the legal draft, #87
rollout, and migrations `0007`–`0012` applied to production Neon (manual; needs
authorization). The owner **holds it until further notice** (2026-09-17): do not
start the activation or the migration.

**Owner decisions 2026-09-17, recorded in `docs/DECISIONS.md`:**
- **#107 hold:** asked what the next session should take now that #43 is done,
  the owner chose to hold #107 until they say to start it. The next session
  re-verifies the queue and CI, keeps this file true and waits.
- **#43 activation:** after the host was found to have a working `az` login, the
  owner authorized the **orchestrator** to run the identity script and dispatch
  the publish job once. This supersedes the earlier same-day clause that the
  owner runs it. The script deploys nothing.

**Owner decisions 2026-09-16, recorded in `docs/DECISIONS.md`:**
- **#73:** an address-less caller stays fail-closed; #73 is closed.
- **#43:** CI publishes by digest through a GitHub-OIDC Azure app with AcrPush
  and no stored secret; the owner must create the app, federated credential and
  role assignment. Deployment stays manual.
- **#43 trigger (this session):** publishing stays **manual** — the publish job
  runs only on `workflow_dispatch` with `publish=true`, never on push.
- **#43 next path (this session):** with #35 audited and no `status:ready` issue
  left, the owner chose **create the #43 Azure identity** as the next session's
  path, not #107's release. #43 activation follows once the identity and
  variables exist.
- **#32/#35:** the standing push covers ordinary docs and marketing copy; the
  legal documents stay owner-gated.
- **#112 (earlier the same day):** measure **both** speaker verification and
  reject-on-ambiguity on a small pooled probe, then the full corpora, then test
  the early-decision form before building. All three were done (§9i, §9j, §9k),
  and #112 closed as measured/no-build.

**Everything else below is decided.**
- #112's diagnosis (2026-09-16): wrong locks are ~40% shared-slot ambiguity and
  ~60% other-speaker; absent accepts light clean present speakers
  (`docs/ACCURACY.md` §9h).
- #112's full measurement (2026-09-16): TitaNet cosine separates (correct ~0.52,
  bad ~0.20); a calibrated `0.30` reject keeps 218/231 correct and removes
  52/86 wrong and 61/77 absent accepts; cache profile flat, ambiguity margin
  inverted (`docs/ACCURACY.md` §9j).
- #112's causal test (2026-09-16): the lock-time cosine is flat and often
  unavailable, and +3/+5 s fails on AMI, so the build is stopped
  (`docs/ACCURACY.md` §9k, `docs/DECISIONS.md`).
- The conditional `0.8 / 13` target is **dropped** (owner, 2026-09-16). The
  meeting-domain curve does not support it; the gate stays `0.5` / `13` and no
  production default changed (`docs/ACCURACY.md` §9g, `docs/DECISIONS.md`). The
  fix path was #112, which is now closed as measured/no-build.
- #78's real-domain measurement used **one harness on both AMI-SDM and
  NOTSOFAR ≤4-speaker**, reported per corpus (owner, 2026-09-15).
- The canonical-gate Libri2Mix cpWER is **measured** (25.20% micro) as of
  2026-09-16, Slurm `11359`.
- The TS evidence gate is one shared rolling 13-in-26 definition (#111).
- Retention is enforced by a daily Vercel Cron (#106, closed); the owner sets
  `CRON_SECRET` in the `speechrelay-app` Vercel project, and its value is never
  asked for or printed.
- #108's browser review happens during #107's signed-in verification.
- Account-content erasure removes the user's playground history only; API
  project content stays with the organization, even for a sole member (#104).
- Each handoff names 2 to 5 tasks; questions are asked after the session's
  work and before the handoff.
- Tests cover real behaviour and failure modes, not every line; concise code
  and tests with no bloat.

### Traps learned in the #104–#111 sessions

- **The TS evidence gate is one shared rolling 13-in-26 now (#111, resolved
  2026-09-15), and the old three-way split is what to remember.** The gate lives
  in `dicon_serve/service/target_evidence.py`; engine, harness, prefill screen
  and sweep all call it. Before reconciliation the harness admitted on
  cumulative-13, the engine on 12-in-24 (it truncated `12.5` to 12 with `int`),
  and the docs already said 13-in-26. Never reintroduce a local gate: use
  `required_frames` / `first_active_frame` / `update_activity_window`.
- **`ceil` is the correct second-to-frames conversion, not `int` or `round`.**
  At 12.5 frames/s, `1.0 s` is 12.5 frames; `int` gives 12 (0.96 s, below the
  configured minimum) and Python's `round` gives 12 (half-to-even). `ceil`
  gives the documented 13.
- **A streaming gate must evaluate after every frame, not once per chunk
  (#111, 2026-09-15).** The engine feeds a diarizer chunk (up to 12 frames) to
  `update_activity_window`; checking only at chunk end can miss a 13-in-26
  window that exists transiently inside the chunk. `first_active_frame`
  (batch) and `update_activity_window` (streaming) must agree on a whole trace;
  a model-free test pins them frame-by-frame and chunked.
- **`docs/ACCURACY.md` §9f's tables are derived from the sweep, not
  hand-written.** When the gate changes, regenerate `sweep-11247.json` and
  rewrite all three tables (frontier, threshold, frames), not just the
  production row; the Reading numbers move with them.
- **Changing the harness gate changes the meaning of every recorded harness
  result.** Jobs `6205`/`11247` produced their `admitted`/`correct_slot` rows
  and cpWER under cumulative-13. A recorded `slot-activity.jsonl` can be
  re-swept for admission, but cpWER needs a new decode; say "not re-measured"
  rather than extrapolating.
- **Libri2Mix-max is not real audio, and the gate curve is a property of that
  corpus (#78, 2026-09-15).** It is two speakers, fully overlapping, clean,
  close-mic enrollment; the service's real domain is far-field meetings
  (AMI-sdm 24.83% DER, NOTSOFAR ≤4-speaker 19.73% DER) where wrong output is
  dominated by diarization. No TS admission curve exists on real or meeting
  audio. A curve from this corpus is a direction, never a validated production
  value — the owner recorded `0.8 / 13` as conditional for exactly this reason.
- **Verify the sweep against the run only when both use the same gate.** The
  model-free test pins the solver's arithmetic; it cannot say the recorded
  traces are real. Job `11247`'s `result-11247.json` summary was cumulative-13
  (1902 correct / 237 wrong), so the canonical sweep deliberately differs
  (1900 / 224). Re-derive the run's admission under the canonical gate from its
  `slot-activity.jsonl` and compare that, not the old summary.
- **Record the smoke run before the long one.** A `--limit 8` Slurm job
  (`11246`, ~2 min) wrote the JSON-Lines activity file and the sweep read it,
  proving the `--dump-slot-activity` path end to end before the gate-eligible
  run. The full 3000-cut run took **04:19:00** on `node08`; submit it with
  `sbatch` and poll, never load the checkpoint on a login node.
- **Production Neon migrations are manual.** GO_LIVE.md last records migration
  `0006` as applied; `0007`–`0011` exist in `drizzle/`. A push to control `main`
  deploys to Vercel without migrating. Applying them is part of #107's release
  matrix and needs authorization; do not run `pnpm db:migrate` against
  production on your own.
- **Deletion passes only run when the user acts** until #106's cron lands.
- **`integration.test.ts` times out at 5s under login-node load** (load ~18,
  three times this session, including once when run alone). Rerun it alone,
  more than once if needed, before believing it.
- Test fakes implementing `ContentBlobClient` must gain any new method; the
  type check, not the test run, reports it first.
- **Control has no DOM test library** (vitest `environment: "node"`). Put
  client request and guard logic in a plain module (`src/app/dashboard/requests.ts`)
  and test that; `renderToStaticMarkup` covers only the initial render.
- **ESLint's `react-hooks/set-state-in-effect` rejects a synchronous setState
  reached from an effect,** including through a helper. Start loading state as
  the initial value and set state only after an `await`.
- **The Write tool can turn a `\u0000` escape into a real NUL byte.** Do not use
  sentinel control characters in source.
- A `sed` mutation that does not match silently proves nothing: check the file
  changed (docs' multi-line `<SiteHeader>` needed a line-range edit).
- `pnpm build` on this host prints SWC glibc warnings and falls back; judge it
  by the exit code and route table.
- **A schema edit only reaches the tests through `pnpm db:generate`.**
  `tests/helpers/db.ts` replays `drizzle/meta/_journal.json` and each
  `drizzle/00NN_*.sql`, so a new table without the committed migration, journal
  entry and snapshot is invisible to PGlite. Adding the #106 cursor meant
  generating `0012_loud_darkstar` and committing all four.
- **The cron refuses everything until `CRON_SECRET` is set.** The route returns
  401 without it, which is the safe pre-activation state. Never ask for or print
  the value; the owner sets it in Vercel.
- **A batch cap alone starves owners.** The #106 sweep rotates owners through
  the `content_sweep_state` cursor and resumes at the first owner whose scan
  failed; ordering owners and taking a fixed prefix would rescan the same ones
  forever.
- **Express the retention rule in SQL as `least(stored_retention, current_setting)`.**
  `make_interval(secs => ...)` and `least(...)` both work in PGlite, which is
  real Postgres in-process. Off is a separate `= 0` clause so a future-dated
  `started_at` is still expired.
- **`pnpm format` can leave a file that `format:check` still flags.** Run
  `pnpm exec prettier --write <file>` on that file directly before believing the
  formatter finished.
- **Keep history visibility and the #106 sweep on one expression.** Both compute
  `least(stored_retention, coalesce(current_setting, default))`, treat `0` as its
  own clause, and compare `started_at + make_interval(...)`. If only one changes,
  a row can be hidden without ever being swept, or swept while still visible.
  The clock is passed as a bound JS `Date`, never SQL `now()`, so fake timers
  stay exact.
- **`BlobClient.exists()` swallows only a 404; do not replace it with
  `.catch(() => null)`.** The #109 size check reads `getProperties()` for
  `contentLength`, and a blanket catch would turn an auth or network outage into
  "no stored sessions" silently. Catch `statusCode === 404` and rethrow the rest.
- **The `integration.test.ts` 5s timeout is load, not the change.** It recurred
  at load ~18.7 and passed 12/12 on the second rerun alone; the first rerun alone
  also timed out. Rerun more than once before reporting it as a failure.
- **Give batch tests a typed row helper.** A `Record<string, unknown>` factory
  for `stored_sessions` inserts loses the required columns to TypeScript even
  though the rows are complete; type the helper's input fields.

### Traps learned in the #78 session (2026-09-16)

- **The TS evidence gate cannot fix meeting-domain admission, because the failure
  is slot assignment.** On AMI-SDM the correct/wrong counts are identical from
  `0.3 / 8` to `0.7 / 25` and rejections are **zero at every point**; on
  NOTSOFAR tightening removes wrong locks only by adding rejections, and absent
  false accepts never fall below ~63%. A future "tighten the gate" proposal for
  meeting audio is already refuted by `docs/ACCURACY.md` §9g.
- **Non-leaky meeting enrollment does not exist in the training indices and must
  be built.** `enroll_solo_spans_ami.json` and `enroll_solo_spans_nsf*.json` cover
  train/dev meetings only, and no eval speaker appears in them. The eval pools
  themselves carry the same speakers in sibling recordings (AMI scenarios
  `TS3003a–d`, `IS1009a–d`; NOTSOFAR eval recordings), so compute solo spans from
  the eval cuts and always exclude the meeting under test.
- **NOTSOFAR `nsf_eval_small_gt` is not ≤4-speaker.** Two of its four cuts have 5
  and 7 reference speakers. Filter `≤4` before indexing; the full eval cutset
  (`..._eval_small_with_GT_cutset.jsonl.gz`) has 160 recordings, 70 of them ≤4.
- **Long meetings dominate wall time, and every target speaker needs its own
  pass.** A diarizer pass over a meeting costs ~0.2× its duration, and a
  different enrollment changes the prefill, so trials cannot share it: ~8 min
  per trial on a 34-min AMI meeting against ~1 min on a 6-min NOTSOFAR one.
  Shard by session across Slurm jobs; a 2-way AMI split took ~6.9 h, a 4-way
  split ~1.9 h.
- **A run started on a dirty tree records `git_dirty: true` and cannot be cited
  cleanly.** Commit the harness (or work from a clean checkout) before
  submitting; the report captures `git_commit` and `git_dirty` at model load.
- **The meeting harness initialises `status: "failed"` and only writes `"passed"`
  at the end,** so an intermediate checkpoint looks failed. Cosmetic, but start
  it at `"running"` (the Libri2Mix harness already does) and treat a `"failed"`
  checkpoint with no `traceback` as still running.

### Traps learned in the #112 diagnosis session (2026-09-16)

- **The `slot-activity-*.jsonl` dump has no `target_speaker`.** The harness writes
  exactly the five sweep keys, so a wrong lock can only be attributed by joining
  each shard's `result-*.json` trials to its dump **by index** (the result's
  `trials[i]` is the trace's line `i`). Do not try to match on
  `(session_id, primed_slot, reference_slot)`; it collides. The concatenated
  `slot-activity-*-all.jsonl` cannot be joined at all.
- **Attribute with the manifest the run actually used.** The #78 AMI manifest is
  `.../manifests/ami/ami-sdm_cutset_test.jsonl.gz` (16 cuts) and NOTSOFAR is the
  full 160-cut `notsofar1_sdm_eval_set_240629.1_eval_small_with_GT_cutset.jsonl.gz`
  under `/home3/adnan/DICOW/mt-asr-data-prep/manifests/`; the
  `cpu_eval_20260802/master_manifests/` copies are smoke subsets and their hashes
  do not match the run. Match `manifest_sha256` from the result JSON.
- **A gate reproduction is the instrument check.** Recomputing admission from the
  dump and comparing with the run summary is what proves the oracle frame grid is
  aligned; do it before believing any attribution number.
- **`# noqa: E402` is an unused directive here.** Ruff's E402 is not enabled in
  this repo, so a script that does `sys.path.insert` then imports must **not**
  carry the noqa; `ruff check` fails with RUF100. The other scripts import this
  way without it.
- **Wrong locks are not one bug.** About 40% sit on a primed slot the target
  really occupies (shared-slot ambiguity) and ~60% on another identity's slot.
  Any fix that treats them as one population will be judged against the wrong
  denominator.

### Traps learned in the docs/review session (2026-09-16)

- **Documented protocol capability is not available access.** The docs home said
  "Two modes are offered" for `mt_asr` and `ts_asr`; the free playground runs
  only `mt_asr` with up to 2 speakers and limited availability, and the API is
  not open. Any page that names a mode or speaker count must separate the wire
  protocol from what a reader can use now. `speechrelay-docs`
  `tests/availability.test.ts` pins the distinction — do not drop it in a copy
  edit.
- **www and docs have different content rules.** `speechrelay-www`'s
  `tests/content-policy.test.tsx` forbids **any digit** in rendered home copy
  (write "two speakers", never "2"); `speechrelay-docs` deliberately allows
  protocol numbers but still forbids claim words. Copy that passes one site can
  fail the other.
- **Pushing `main` publishes.** The Vercel-served sites — `docs`, `www`,
  `play` and `app` — auto-deploy on push (`status` is not deployed). The
  standing push permission covers ordinary docs and marketing copy; the legal
  documents (`/privacy`, `/terms`, `/dpa`) are owner-gated (owner, 2026-09-16,
  `docs/DECISIONS.md`).
- **The control repo's local `test` receipt is unreliable under login-node
  load.** `tests/integration.test.ts` spawns `python3`; under a load average
  over ~20 it exceeds vitest's 5 s default, so
  `session-doctor.mjs --write-evidence` records `test: fail` for an otherwise
  green SHA. Run that file alone (it passes 12/12) and treat CI on a dedicated
  runner as authoritative; do not report the repo's tests as broken from the
  receipt alone.
- **Keep the shared retention expression in one shape.** `sessions.ts`
  `visiblePredicate` and `retention-sweep.ts` `selectExpiredSessions` must both
  compute `least(stored_retention, coalesce(current_setting, default))` with
  `effective = 0` as its own clause. If only one changes, a row can be hidden
  without ever being swept, or swept while still visible. #109 widened the tests
  around this; keep them aligned.
- **The core doctor caps each check at 10 s** (`_COMMAND_TIMEOUT_SECONDS`). On a
  loaded login node `governance_tests` exceeds that in process startup even
  though the three files report ~1.2 s of test time (18 s wall clock) and the
  receipt records it `unknown`, not `fail`. Run the three governance files
  directly for a real count.

### Traps learned in the #32/#43 session (2026-09-16)

- **A homepage CTA to a sibling site passes the www content-policy test; a digit
  does not.** `PLAYGROUND_CTA.href` to `play.speechrelay.online` is allowed (the
  test asserts the URL's origin), but the two-speaker limit must stay words
  ("two speakers"). Put the availability distinction in `FEATURES` data so it is
  testable, and pin it in `tests/availability.test.tsx` rather than in page code.
- **An owner-blocked publish pipeline can still be drafted without risking CI.**
  Gate the job with `if: github.event_name == 'workflow_dispatch' &&
  inputs.publish` and `needs` the checkout-only jobs: a push never runs it, and
  the `needs` supplies the negative proof in a dispatch (a failed required check
  blocks publication). Keep the ACR Task (shipped-image tier) separate from the
  checkout fast tier. Do not claim a digest until a real run writes the receipt.
- **`pnpm lint` on `speechrelay-www` exceeds a 120 s command timeout under
  login-node load**; it finished clean with a longer budget. Re-run with a larger
  timeout before calling it a failure, as with every other loaded-node check.
- **A workflow YAML edit must be parse-checked before commit.** There is no
  workflow linter in this repo; `yaml.safe_load` proves it parses but says
  nothing about action semantics. Say the publish step is unverified, because it
  is.

### Traps learned in the #35 docs-audit session (2026-09-16)

- **A page written before an `API.md` change silently keeps looking complete.**
  The site's authentication, resume, streaming, limits and pricing pages predated
  `f27c03c` (entitlement scopes, session ownership, the corrected `4404`) and
  `990f0d2` (quota warning and grace), so five pages disagreed with the source of
  truth while every test passed. Audit by diffing each page's own commit date
  against `git log -- docs/API.md`, not by reading the page for internal
  consistency.
- **The retention page's 24 hours / 7 days is deliberately stale, not a bug.**
  `docs/DECISIONS.md` (owner, 2026-09-07) requires every published duration — the
  worker clamp and default, the docs page, the privacy policy, the DPA and the
  clamp test — to change in one commit, which is #99's final commit. Fixing the
  page alone would publish a half-updated promise; it already says storage is not
  available. Leave it for #99.
- **A protocol audit catches omissions as well as wrong sentences.** The
  authentication page was not incorrect about `asr`/`admin`; it simply never
  mentioned the entitlement scopes that narrow a key, which is exactly what a
  reader needs to tell documented capability from open access. A page can be
  locally true and still mislead.
- **Pin protocol facts at the content layer, not the DOM.** The new
  `speechrelay-docs` `tests/protocol-parity.test.ts` asserts against `DOC_PAGES`,
  the same modules the pages render, so it is fast, model-free and does not need
  a browser. Prove it by reverting the old wording and watching it fail.

### Traps learned in the 2026-09-17 session

- **A whole queue can be genuinely blocked, and that is not a prompt bug.** With
  no `status:ready` issue left the session's honest work is to re-verify the
  queue and CI, prepare the owner's unblock and ask — not to relabel a blocked
  issue to manufacture a task. The maintenance contract still applies: re-measure
  the baseline and leave this file true.
- **A CLI stub that exits non-zero on "not found" tests the wrong contract.**
  The first mock `az` let `set -e` return 1 when `az ad app list --query
  '[0].appId'` found nothing, which would have aborted the real script under
  `set -e`. Real `az ... list --query` returns 0 with empty output, so the script
  was already correct. Match the real tool's exit status in a stub, or you will
  "fix" correct code.
- **A stub run is real verification here, and it is cheap.** Mocking `az` and
  `gh` in a temp directory exercised the create path, the idempotent re-run and
  the drifted-subject refusal, and proved no id reaches stdout. The script has
  still never touched Azure; say so rather than implying the identity exists.
- **Hand the owner a reviewed script when the sandbox blocks the command — but
  check that it actually does.** `scripts/create_publish_identity.sh` was
  prepared because one session recorded "identity creation is blocked here".
  The next session found `az account show` succeeding and `az ad app list`
  returning, so the orchestrator could run it after owner authorization. Verify
  the capability (`az account show`, `az acr show --name speechrelayacr`)
  instead of trusting a recorded blocker.

### Traps learned in the #43 activation session (2026-09-17, `dicon_serve` `c2dc37e`)

- **GitHub's OIDC subject is now immutable, and a name-only federated credential
  fails `AADSTS700213`.** The token presents
  `repo:adnan-azmat@29392962/speechrelay@1341063257:ref:refs/heads/main`. Derive
  the ids from `gh api repos/$REPO` (`--jq .owner.id`, `.id`) and build the
  subject; do not hard-code names alone. Existing repos keep the name-only form
  until they opt in, so an identity script should migrate a known name-only
  credential in place rather than refusing it (migration doc: Microsoft Entra
  workload-identities-github-immutable-subjects).
- **`AcrPush` is data-plane only; it cannot schedule an ACR task.** It grants
  `pull/read` and `push/write`, not `Microsoft.ContainerRegistry/registries/read`
  or `scheduleRun`, so `az acr run`/`az acr build` fail with "resource ... could
  not be found in subscription" even though `az login` succeeded. Assign
  **Container Registry Tasks Contributor** (control plane) alongside AcrPush at
  the registry scope.
- **A `requires_repo_checkout` test must not read files at import time.** Pytest
  imports every module during collection and applies the `-m "not
  requires_repo_checkout"` deselection afterwards, so a module-level
  `Path.read_text()` of `.github/workflows/ci.yml` still runs in the shipped
  image and errors the whole collection. Put the reads in fixtures, as
  `tests/test_session_prompt.py` does.
- **The in-image fast tier is a separate population from the checkout tier.**
  `.dockerignore` keeps `.github` out of the image, and the ACR task runs
  `pytest tests/ -q -m "not requires_repo_checkout"`. Simulate it locally by
  copying a test file to a tree without `.github`/`scripts` and running that
  filter; a green checkout tier does not prove the image tier.
- **The `azure/login` step prints the client-id, tenant-id and subscription-id
  into the public-ish Actions log.** They are repository variables, not secrets,
  but they are still account identifiers: read them to diagnose, never copy them
  into an issue, commit or handoff. `scripts/acr_build.sh` already redacts the
  subscription and tenant from its own output.
- **The publish job's prerequisite jobs take ~3 minutes and the ACR build ~4.**
  A full green dispatch is under 10 minutes; poll with `gh run view` rather than
  assuming a long ACR Task.

## Start here: current plan and evidence

The central [execution plan in #99](https://github.com/adnan-azmat/speechrelay/issues/99)
owns the current queue. Its original inventory is explicitly historical.
Read the current issue body and latest comments before choosing work.

The owner's latest recorded launch decision remains binding: the free,
sign-in-gated playground launches after storage works end to end and the
owner-reviewed legal rewrite is live. Playground history defaults to 30 days;
API history defaults Off; choices remain Off / 7 / 30 / 90 days. Paid API
opening, #9/#91, #48/#49 and capacity research are not additional launch gates.
Do not infer permission to expose public ingress from development-test authority.

Pick up the following bounded work, using the live status labels:

1. **#102 and #103 — done 2026-09-15.** The worker records full wire events and
   a manifest `surface` (schema 2) taken from the key's `surface_playground`
   scope; playground content ships under the key id. `contracts/v1` pins
   recorder-derived `stored_transcript_lines` and `stored_playground_manifest`.
   Regenerate those through `tests/test_contract_fixtures.py` and copy the two
   vendored files (`metadata.json`, `speechrelay-contracts.json`) to control and
   play; the consumers do not vendor the schema.
2. **Before #107 activation:** confirm `stored_sessions` has no API rows pointing
   at a Playground-slug project (read-only; expected empty).
3. **#104 and #105 — done 2026-09-15** (control `ed7b699`, `0f1d628`).
4. **#106 — done 2026-09-15, verified and closed 2026-09-16** (control `9af8aa0`). The daily
   `CRON_SECRET`-guarded sweep hides expired `stored_sessions` rows, records
   intents for them and for unsynced blobs, and deletes through the #104 path,
   with a batch, a time budget and an owner cursor. Not deployed; migration
   `0012` is unapplied like `0007`–`0011`.
5. **#109 — done 2026-09-15, verified and closed 2026-09-16** (control `aa6b3d2`). History visibility
   and ordering run in SQL before `LIMIT` with an opaque `(started_at,
   session_id)` cursor; `GET /api/sessions` returns `next_cursor` and the
   dashboard loads older pages instead of cutting at 100. Sync caps per-owner
   directory enumeration, manifest/transcript size and inserted rows per
   request, and resumes on the next request because known sessions are skipped
   before download. Not deployed.
6. **#78 — measured 2026-09-16, closed; its follow-up #112 is also closed as
   measured/no-build (§9h–§9k).** The one harness
   `scripts/evaluate_ts_admission_meetings.py` (`dicon_serve` `ded35b6`) ran on
   both corpora; `docs/ACCURACY.md` §9g has the curve. The gate is nearly inert
   on meetings: production-gate wrong locks are 17.5% (AMI, 11/63) and 28.6%
   (NOTSOFAR, 75/262); absent false accepts 87.5% (14/16) and 90.0% (63/70).
   `0.8 / 13` does not transfer; the owner dropped it. No gate value moved.
7. **#111 — done 2026-09-15, cpWER now measured 2026-09-16.** One gate
   definition, `dicon_serve/service/target_evidence.py`: hard `0.5`,
   `ceil(min_seconds * 12.5)` active frames in a rolling double-length window
   (13-in-26 at the default). Engine, harness, prefill screen and sweep all call
   it. On the 3000 recorded traces the canonical gate admits 1900 correct /
   224 wrong / 276 rejected / 2 absent (9.33% wrong locks). The fresh
   gate-eligible run (`11359`, clean `c87ac34`) recorded the canonical-gate
   **cpWER 25.20% micro / 27.29% macro**.
8. **#107:** coordinated feature activation, actual adapter/storage/browser
   proof and a revision-linked release receipt, after #102–#106 and #87 rollout.
   The owner edits the existing legal draft in #99/#46; #93 is final acceptance.
   Owner-gated: do not activate publicly or migrate production without approval.

Independent useful work: **#35's audit landed** (`speechrelay-docs` `600ce40`)
and the issue is `status:review`; its left-over items wait on #26 and #99/#46.
**#32 landed and is closed** (`speechrelay-www` `06d3023`), and **#43's publish
workflow is proven** (`dicon_serve` `c2dc37e`; first digest 2026-09-17) and is
`status:review`. #106, #109, #73, #32 and #112 are closed; **#108 remains
owner-gated on #107**. These do not expand the owner's launch bar. Do not
recreate closed #83/#84/#85/#86/#88/#89/#90, #97/#98/#100/#101 or #105 from
historical descriptions. #87 remains open for rollout and issuance work.

### Baseline measured on 2026-09-17 (second session, #43 activation)

dicon_serve was on `main`, clean, at `73940db`; this session's script, test,
docs and handoff sit on top, with the fix landed at `c2dc37e`. Only
dicon_serve's working tree was opened and measured; the five siblings were read
at their HEADs and their latest CI checked, nothing more. All commands were run
by the orchestrator in the main checkout. The identity was created against the
real subscription and the publish job was dispatched; nothing was deployed.

| Repository | Revision | Checks run |
|---|---|---|
| dicon_serve | `73940db` -> `c2dc37e` | `ruff check` + `ruff format --check` clean (141 files); governance tests **22 passed**; full fast tier **789 passed / 13 skipped** (2:05) on the final tree and **788 / 13** (6:51) at `73940db` before the test change; text hygiene 3 changed paths, 0 violations; `create_publish_identity.sh` run against real Azure (app, immutable credential, AcrPush + Container Registry Tasks Contributor, three repository variables) and re-verified offline against a mock `az`/`gh` (create, idempotent reuse, legacy-subject migration, drift refusal, no id leaked); in-image collection simulated with `-m "not requires_repo_checkout"` (6 deselected, no error) |
| speechrelay-docs | `600ce40` | not opened this session; latest CI **success** |
| speechrelay-www | `06d3023` | not opened this session; latest CI **success** |
| speechrelay-control | `aa6b3d2` | not opened this session; latest CI **success** |
| speechrelay-play | `11c3bb4` | not opened this session; latest CI **success** |
| speechrelay-status | `d7456e0` | not opened this session; latest CI **success** |

**#43 publication proof (2026-09-17):** run `35129930875` at source `c2dc37e`,
every job green; the ACR task's printed RepoDigest and the
`image-receipt-<sha>` artifact agreed on
`speechrelayacr.azurecr.io/dicon-serve@sha256:35eec6f6…` (tag `cud`). Nothing
was deployed.

Read-only CTA check (previous session, not re-run this session):
`speechrelay.online`, `play`, `docs` and `app` each returned HTTP **200**;
`status.speechrelay.online` does not resolve, and the shared header already
filters it (`sites.ts` `live: false`).

Run each doctor **from its own repository directory**; running a sibling's script
from the workspace parent reports a missing manifest for that parent. Refresh
check receipts only with the existing producer on a clean checkout. Never reuse
historical counts as current evidence. **The control receipt at `aa6b3d2`
records `test: fail` purely from the login-node load timeout (the file passes
12/12 alone); CI on that exact SHA is green — do not read the local receipt as a
code failure.**

### Corrections that prevent repeated work

- `service/server.py` already calls `content_config_from_env`; #83 is closed.
- `stored_sessions` already has a sync-on-view writer. Real TypeScript adapter
  integration is still distinct from the historical credential containment proof.
- Deletion removes blobs through `content_deletions` intents (#104). Audio
  downloads through a 60-second SAS redirect (#105), unproven against real
  storage. Settings change visibility; physical retention is enforced by the
  #106 daily sweep, now verified and closed, and offline-tested only until #107.
- History is cursor-paginated in SQL (#109, control `aa6b3d2`), verified and
  closed; it supersedes the old "`listSessions` filters in JS and slices to 100"
  follow-up. Sync work is capped per request. Both are offline-only until
  deployed.
- The rate limiter is Postgres-backed (#73, closed): a salted per-bucket hash in
  a one-hour table with retention on the write path, and an address-less caller
  fails closed. Do not bring back a module-level `Map`.
- **#78 has two curves now, and they disagree, which is the point.**
  Libri2Mix (`docs/ACCURACY.md` §9f, dump under
  `/home3/adnan/data/TS_ASR/sr091_ts_accuracy_20260915/`) is gate-sensitive.
  Meeting audio (§9g, `/home3/adnan/data/TS_ASR/sr091_ts_admission_20260916/`)
  is not: the gate barely moves wrong locks or absent false accepts. A recorded
  `slot-activity-*.jsonl` re-sweeps admission; `result-11247.json` still carries
  its old cumulative-13 summary and is superseded by the fresh canonical run.
  Do not quote the Libri2Mix gate curve as if it governed meetings.
- **#112 is measured out: the whole-meeting voice check works, the causal one
  does not, and the other two mechanisms are refuted** (2026-09-16,
  §9i/§9j/§9k). The TitaNet enrollment-to-primed-slot cosine separates correct
  locks (~0.52) from wrong locks and absent accepts (~0.20) **when computed over
  the whole meeting**. At the lock it is flat and half the trials have no
  embeddable slot audio; lock +3/+5 s separates on NOTSOFAR but keeps 0/3 correct
  on AMI. The cache profile is flat and the ambiguity margin is *inverted*
  (correct 0.11–0.16 against absent 0.28–0.29). **Do not rebuild any of the
  three; a live gate needs a different mechanism.**
- **A score that needs the whole recording is not a gate.** The §9j reduction
  looked strong (−60% wrong locks, −79% absent accepts for −5.6% correct) and was
  not deployable, because the live engine locks at ~1–2 s. Always ask *when* the
  score is available, not just whether it separates somewhere.
- **Do not propose an embedding stage as if it were new, and do not quote the
  cosine as a serving default.** On Libri2Mix embedding matchers were rejected
  (TitaNet 23–50% identification, weighted WeSpeaker 59.4%, Sortformer-cache
  cosine 62.5%, ReDimNet2 23.3% at zero observed false accepts; §9,
  `docs/RESEARCH.md`), and the production path loads no verification model. The
  §9j cosine is measured over the **whole meeting's** soft-masked primed-slot
  audio, not causally at lock time, and a rejected lock suppresses output — so a
  live gate needs the causal form re-measured before any threshold is adopted.
  No serving default has moved.
- **A clean tree is part of the measurement, not paperwork.** On 2026-09-16 an
  uncommitted `docs/DECISIONS.md` edit while the full run was loading marked 11
  of 15 shards `git_dirty`. They were cancelled and resubmitted at `672670e7`.
  Commit everything **before** submitting; the harness records
  `git status --porcelain` at model load and any dirty path invalidates the run.
- All five front ends contain the shared design system and pin tooling.
  Status remains an explicitly labelled placeholder, not an operational monitor.
- A single git commit cannot span separate repositories. #107 must coordinate
  worker/consumer/policy revisions and activation while keeping legal publication
  last; a green fixture alone cannot prove a deployed feature.

### What the owner must eventually supply

Edits/approval of the existing legal draft; `CRON_SECRET` in the
`speechrelay-app` Vercel project before the #106 cron activates (the #43
GitHub-OIDC Azure app now exists — immutable main-branch credential, AcrPush +
Container Registry Tasks Contributor, and the three repository variables — so
the manual publish job runs); confirmation that the published privacy/contact
mailboxes receive mail and are monitored; an independently signed-in OAuth
account driven by the owner for final verification; approval of the concrete
release receipt and public exposure. Do not request credentials in chat or
issues. Ask only when the relevant task has a reviewable result.

Claim one ready issue with `status:in-progress`, record owned paths and
dependencies, implement and verify, then move to review or record the precise
blocker. Leave actual revisions/checks and the next safe action on the issue.
The queue remains the only status tracker; this file is navigation and context.

## The maintenance contract — this is the part that keeps working

This file is the ONLY human bootstrap. `AGENTS.md` says the handoff is the
issues and the check receipts, and that is still true for machine-readable
state: what landed, what was verified, what is ready. This file carries the
things an issue cannot — what is worth doing next, what has already been
decided, what traps this repo has sprung, and what a lane got wrong last time.

**Every session must leave this file true.** Not "update it if you changed
something" — leave it true. That means, at the end of every session:

1. **Rewrite the queue and baseline sections from what you measured**, not from
   what this file said when you started. Every SHA and test count here must be
   one you personally ran, dated, at a SHA you name.
2. **Add what you learned to the traps and lane-lessons sections.** A trap that
   cost you an hour will cost the next session an hour unless it is written
   here. Delete traps that no longer apply.
3. **Move decisions the owner made into `docs/DECISIONS.md`** and summarise them
   here. This file points at the record; it is not the record.
4. **Update the `Last updated` date above.**
5. **Commit it.** It is version-controlled precisely so a lost laptop, a wiped
   scratch directory or a bad session cannot destroy the handoff.

`tests/test_session_prompt.py` enforces the mechanical half: the branch named
here must be the repo's actual default branch, every `dicon_serve` SHA named
must resolve, and the date must parse. It cannot tell whether the prose is
still true. That part is judgement, and it is the job.

**If this file and reality disagree, reality wins and this file is the bug.**

---

## Historical session notes — 2026-09-07

Everything below this heading is a dated record, not the current queue or a
grant of authority. The current plan above and latest issue decisions supersede
old next-step lists, claims of missing code, deployment state and test counts.
Retain the operational lessons where still applicable; recheck them in source.

You are the SpeechRelay engineering orchestrator. Start by reading `AGENTS.md`
in this repo — it owns the working agreement and the safety invariants — and
`docs/DELEGATION.md`, which owns the delegation routing table and the lane
rules for all six repositories. **Do not expect a long prompt; that is
deliberate.** Repo-resident instructions, a session doctor and a GitHub issue
queue replaced the hand-written prompt. Use them.

```bash
PATH=/home3/adnan/conda-envs/dicon-cpu/bin:$PATH python scripts/session_doctor.py --json --probe-github
```

Start here: `/home3/adnan/repos/SpeechRelay/dicon_serve`

Branch: `main` in every one of the six repositories. Verify with
`git -C <repo> rev-parse --abbrev-ref HEAD` rather than trusting this line;
it named a superseded branch for two weeks once.

Queue: <https://github.com/adnan-azmat/speechrelay/issues>

## This session's intent

**Move fast and go wide.** The owner wants throughput: run **4-6 lanes at once**
on disjoint file sets, take several issues per session, and keep lanes busy.
Your job is deciding, specifying, reviewing, verifying, committing and
integrating — not typing. Delegate per the routing table in `docs/DELEGATION.md`.

**Budget roughly half the session for orchestrator verification.** Lanes cannot
run a browser, bind a socket, or reach a network. In the sixth session every
Playwright run, every Azure call and every full-suite rerun was the
orchestrator's, and **two lanes reported success on work that was broken** —
one because it ran only its own test file, one because it wrote a duplicate
early return that defeated its own fix. Reading the final diff caught both.

**The login node is shared and was at load 45-50 for much of the sixth
session.** A `pnpm test` that normally takes three minutes took seventeen, and
one vitest run failed with a worker RPC timeout that was pure load. **Re-run
before believing a failure**, and do not shorten a suite to make it finish.

## First: re-triage, then trust nothing you are told is done

Re-triage has paid for itself in **every** session so far, five for five. Do it
yourself — it is judgement, not typing. **Read the acceptance criteria and check
the code and docs against them, one at a time.** Do not trust a `status:` label,
and do not trust a ticket's own narrative about what is left.

2026-09-07 (fifth session) found the largest one yet:

* **#99 says "What exists today: Nothing." For the worker half that is wrong,
  and the difference is most of the ticket.** `ContentRecorder`
  (`service/content.py:30`), an Azure Blob shipper using managed identity
  (`service/content_ship.py:28,107`), a retention reaper that deletes expired
  blobs and refuses to touch the usage prefix (`service/content_reap.py:183`),
  a `dicon-serve content ship|reap` CLI (`cli.py:160-235`), systemd units for
  both in `cloud-init.yaml:395,421`, a private blob container in
  `main.bicep:19`, blob writer and reader role modules, and **29 passing tests**
  all already exist. `DICON_CONTENT_SPOOL` is already set on the deployed worker
  (`cloud-init.yaml:257`). The only thing holding it off is that
  `content_config_from_env` (`config.py:426`) is called from nowhere, which
  `tests/test_config_env_reachability.py` declares deliberately. **Turning the
  worker half on is one line plus updating that declaration.** The real work in
  #99 is entirely control-plane and UI. Written up in full as a comment on #99.

Earlier sessions found: a playground pinned a whole contract revision behind
with every suite green (#98); three of #71's six checklist items already done;
two of #89's acceptance criteria already met. Also re-check the reverse:
something recorded as done whose evidence has drifted.

## Where the queue actually stands

**Landed and pushed on 2026-09-07 (eighth session), every number below re-run
by the orchestrator in the main checkout, not reported by a lane:**

* `dicon_serve` at **`2df9a86`** — `2df9a86` **#78's offline operating-point
  sweep**: `--dump-slot-activity` on the accuracy harness plus
  `scripts/sweep_ts_operating_point.py`. No gate value moved.
* `speechrelay-control` at **`c5593ca`** — `7f91311` the Azure Blob SDK on its
  own commit so lanes branched from a settled lockfile; `5922f7d` **#100 pass
  two**, the vendored design system in the last consumer; `966bf36`
  **`stored_sessions` finally has a writer** — sync-on-view content ingestion;
  `c5593ca` **#73's three review findings**, including the fail-closed change
  for an address-less caller.

**#80 and #101 are CLOSED**, both re-verified at `61cc30a` before closing rather
than trusted from the previous session's comment. **#73's three findings are
fixed** and it wants closing once the owner is content with the fail-closed
choice — that one is a real behaviour change and it is called out in the issue.
**#100 is done** across all five front ends and wants closing.

**The critical path on #99 is closed: `stored_sessions` has a writer.** What is
left on #99 is deletion by blob prefix, the SAS audio redirect, and the legal
rewrite as the final commit.

**Nothing was deployed, no Azure resource was created or changed, and the fleet
stayed at capacity 0 throughout, at a cost of $0.00.** No network call reached
Azure at all this session.

## Re-triage found the prompt itself wrong twice — check it, do not trust it

Re-triage has now paid for itself in **six** sessions out of six. This time both
findings were against **this file**, which is the thing a session trusts most:

* **It said #78 was "Not started".** It was not: `ae431c0` (2026-09-05) already
  landed `scripts/analyze_ts_lock_failures.py` and the finding that wrong locks
  concentrate ~6x by relative talk time. A lane specified from the stale claim
  **refused to overwrite the landed work and said why**, which is exactly the
  behaviour the spec asked for and the reason nothing was lost.
* **It said `docs/DEPLOYMENT.md` §12 "still says the `api` record does not
  exist".** §12 now says the opposite, correctly, and says it was corrected on
  2026-09-07. That trap is deleted.

Before specifying any lane, `git log --oneline -- <the paths you intend to own>`.
It costs seconds and it caught a whole wasted lane here.

## The blob credential exists — start from here, do not recreate it

`sr-content-control` is created and **the five Vercel variables are set** across
Production, Preview and Development on the **`speechrelay-app`** project (the
control plane's project is not called `speechrelay-control`; `vercel project ls`
is how to find it). Names: `AZURE_CONTENT_CLIENT_ID`,
`AZURE_CONTENT_CLIENT_SECRET`, `AZURE_CONTENT_TENANT_ID`,
`AZURE_CONTENT_ACCOUNT`, `AZURE_CONTENT_CONTAINER`.

Roles: **Data Reader and Data Contributor on the `content` container, Delegator
at the storage account.** That last scope is a deliberate, owner-authorised
widening — `generateUserDelegationKey` is an account-level action and a
container-scoped grant does not confer it. It does not widen reach, and that was
proven over the wire, not argued: see `docs/DECISIONS.md`.

**The trap to know:** this identity CAN produce a SAS string for a `models`
blob, because signing is a local operation. The service answers **403** when it
is used. Do not conclude from a returned SAS string that the identity has
access — check the HTTP status.

So the control plane now has everything it needs, and
**`stored_sessions` still has no writer.** That is the critical path.


## The next session's plan

**Read `docs/DECISIONS.md` first.** The owner decisions from the sixth and
seventh sessions decide how #99 is built, and the eighth session added four more
entries at the end. The short version of what is left, in the order it is worth
taking:

1. **Prove the blob credential works over the wire.** This is now the biggest
   unverified thing in the project. `stored_sessions` has a writer, but
   **nothing in `speechrelay-control` has ever reached the storage account** —
   every test drives a fake through the injected `ContentBlobClient` seam. The
   five Vercel variables exist and `sr-content-control` has its roles. One real
   list against the `content` container, from somewhere that can reach Azure,
   tells you whether the seam is right. Remember the recorded trap: this
   identity CAN mint a SAS for a `models` blob and the service answers **403** —
   check the HTTP status, not the returned string.
2. **Account deletion by blob prefix.** An unviewed session has no row, so
   deletion cannot iterate rows. **Binding ordering rule: delete the blobs
   BEFORE the `playground_grants` rows** — those rows are the only
   key_id-to-account mapping there is, and the sync now depends on them too.
   Mirror `content_reap.py:183`'s assertion that the content prefix cannot
   overlap the usage prefix.
3. **Audio download by short-lived SAS redirect.** `content ship` uploads a
   playable `audio.wav` and `audioBlobPath` is now recorded on every synced row,
   so the control plane has exactly what it needs to mint a SAS for one blob and
   redirect, keeping a ~58 MB file off Vercel.
4. **The legal rewrite, still #99's FINAL commit.** A full draft is a comment on
   #99, keyed to line numbers in `speechrelay-www/src/lib/legal.ts`. The owner
   edits it; the assistant does not ship it unedited. It lands in the same commit
   as the contract change that puts `store_content` in `issued_scopes`.
5. **#78's curve.** The infrastructure landed this session and the measurement
   did not. One Slurm run of the gate-eligible configuration with
   `--dump-slot-activity`, then `scripts/sweep_ts_operating_point.py`, and the
   operating-point decision is the owner's with data behind it. Two limits are
   already established: `result-6205.json` **cannot** be swept (no per-frame
   evidence score in its rows) so it needs a new run, and cpWER at an alternate
   operating point is not obtainable offline at all.
6. **#29, #71** remain blocked as described below.

**A follow-up left deliberately undone, still undone:** `listSessions`
(`speechrelay-control/src/lib/sessions.ts`) filters effective expiry in JS and
slices to 100, so it reads every non-deleted row for the account first. Bounded
in the playground by the one-hour lifetime cap; an API project with many sessions
wants that arithmetic pushed into SQL as
`least(expires_at, started_at + interval)`.

**A second follow-up, new:** the sync lists three tier prefixes per owner on
every view. That is bounded by the caller's own grants and projects and costs
nothing per already-known session, but an account with very many grants inside
the 90-day window will make many list calls per page load. Worth revisiting if
grant counts grow.

## What the owner is handling — do not wait on it

**#46 and #47** are the real launch gate, and the owner is writing them with the
assistant in a later session — do not start them. Everything still labelled
`needs-owner` — #9, #30, #43, #46, #47, #48, #49, #52, #53, #87, #91, #92, #93 —
is owner-action-blocked, not engineering-blocked. Do not treat those as workable.

**#52 and #53** need the Azure fleet, which is pre-authorized up to the cap in
*Standing rules* — so they are reachable without a mid-session stop, provided
you deallocate and report actual hours.

**#87 is `needs-owner` and that is correct.** What is left is gated on worker
support being **deployed** first, which is the ticket's own ordering requirement.
Nothing is deployed; the fleet is at capacity 0.
## Decisions already made — do not re-litigate

* **This repository is the contract's SUPPLIER**, and it has **two** consumers,
  not one: `speechrelay-control` and `speechrelay-play`. Both pin a
  byte-identical copy of `contracts/v1/` and verify it locally with no checkout
  of ours and no network. **Updating the contract means updating every consumer
  in the same change**, by `cp` plus `cmp`, never regenerated on the consumer
  side. `supplier_git_revision` names the **parent** of the commit that wrote the
  fixture — it must, because the fixture carries its own `supplier_revision` and
  so cannot name the commit containing it. `.prettierignore` in each consumer
  excludes `contracts/v1/*.json`; that exclusion is load-bearing.
* **`dicon_serve/service/keystore.py` and
  `speechrelay-control/interop/dicon_serve_keystore.py` differ at byte 1 under
  `cmp`, and that is CORRECT** — the pin is on the vendored body *after* the
  header comment. Do not "fix" it. Do not touch the vendored file.
* **MT and TS accuracy on AMD were measured and both arms FAILED
  non-inferiority** (MT +0.173 pp, TS +0.274 pp against a +0.10 pp rule). #59 is
  closed because the measurement and the record are complete — **not** because
  the answer was good. `DEPLOYMENT.md` §9 says MT and TS output on AMD may not be
  advertised, quoted or sold as accuracy-validated. Every serving host is AMD.
  Closing a ticket does not license a claim.
* **The 9.875% wrong-speaker TS lock rate is a property of the MODEL, not the
  host** — every locking metric is bit-identical across Intel and AMD.
* **Playground entitlements are scope names** (`mode_mt`, `speakers_2`,
  `store_content`) in the existing `KeyRecord.scopes` tuple. Empty scopes stay
  UNRESTRICTED; `auto` counts as four speakers; a malformed `speakers_*` scope
  fails closed.
* **An ownership refusal must stay byte-for-byte indistinguishable from an
  unknown session**, with the owner check before the already-connected check.
* **Content recording is now WIRED, and this entry supersedes the old "do not
  enable it".** `content_config_from_env` is called from `build_app_from_env`
  (`66b0937`) and the `DELIBERATELY_UNWIRED` declaration for it is gone.
  **"We store no audio" is still true, and what holds it is the entitlement, not
  the wiring:** `store_content` needs the `store_content` scope, no issued key
  carries it, and since `b06dc40` it **fails closed for an unrestricted key
  too**. `test_configured_spool_still_writes_nothing_without_store_content` is
  the test that pins it. Before any key is ever issued with that scope, the live
  legal pages must be rewritten — they still carry the old 24-hour and 7-day
  durations.
* **The repository is `ruff format` clean and stays that way**, with two named
  exclusions (`encoder.py`, `keystore.py`) and `force-exclude = true`.
* **The check receipt has a producer in all six repositories now** (#95 core,
  #97 siblings). It is opt-in, refuses a dirty tree, records only check names and
  statuses, writes atomically, and is gitignored. **The two formats differ on
  purpose**: the core repo writes a single `.speechrelay/check-evidence.json`,
  the siblings write per-SHA files under `.speechrelay/state/evidence/`. Each
  matches its own repo's existing reader. Unifying them was rejected as churn.
* **A playground grant reserves its unredeemed remainder from the moment it is
  issued**, and a NULL `expires_at` counts as already past (#29).
* **The playground key record is written AFTER the database commit, never inside
  the transaction** (owner, 2026-09-06).
* **`signIn` is false for a spent or throttled allowance** (#89), and the
  playground's results region is gated on **having results**, not on the phase,
  so a completed or interrupted transcript survives every terminal screen.
* **`quota.warning`'s `grace_audio_seconds` is the ABSOLUTE threshold at which
  the worker cancels** (`scheduler.py:1247-1261`), not an increment. The client
  renders `grace - consumed`.
* **Vercel Hobby and the Visual Studio Azure credit stay for now** (owner,
  2026-09-06; #91, #9).
* **GitHub branch protection is not enabled** — 403, private repos need a paid
  plan. Accepted; CI runs on every push. Do not spend money to fix it.
* **The failed-auth throttle bucket is shared per HOST when
  `DICON_AUTH_THROTTLE_DIR` is set, and per worker PROCESS when it is not.
  There is no fleet-wide bucket in either case** (#80). Routing it through the
  control plane was rejected: that puts a network write on the failed-auth path.
  Widening the per-process burst to 240 was rejected: that makes the
  documentation agree with the wrong behaviour. Any filesystem error **fails
  open**, because this bounds `key_store.verify()` and is not an authorization
  control.
* **`playground_attempts` stays anonymous** (#73). The salted address hash lives
  in a separate `rate_limit_hits` table, its **salt is a seeded database row and
  not an environment variable**, and **retention is enforced by the write path**
  — every call deletes rows older than an hour in the same transaction, because
  a scheduled job can stop running while rows sit past the window. That hash and
  its one-hour retention are an input to #47.
* **The five front-end apps cannot import one package, and vendor
  `speechrelay-www/src/design/` byte-for-byte instead** (#100) — five separate
  repos, five separate Vercel projects, no private registry, and publishing to
  the public npm registry is an outward-facing action nobody authorised. Each
  repo's `manifest.json` proves only that its own copy is internally consistent;
  it cannot prove the copy still matches the supplier, which is exactly what
  #98 was. Update every consumer in the same change with `cp` plus `cmp`.
* **The shared header links only surfaces that resolve.** `status` is in
  `sites.ts` with `live: false` because it has no Vercel project and no DNS
  record. Deploying it is one boolean.
* **The site content-policy tests assert the ORIGIN of every absolute URL, not
  the absence of absolute URLs.** The rule is *no third parties, no external
  network calls*; a link to our own sibling site is neither. Pinning an exact
  list of links was rejected — it goes stale on every navigation change.
* **The playground does not reconnect by itself, and must not start** (#88).
  After an abnormal close, "Try again" calls `reset()` back to idle and a new
  capture needs a fresh "Start microphone" gesture. Two clicks, not one.
* **The worker constants now hold the decided values** —
  `content_max_retention_seconds = 7776000` and
  `content_default_retention_seconds = 2592000` since `66b0937`. The six other
  published places still carry the old durations and are rewritten with the
  legal pages, as #99's final commit.
* **Retention is fully decided (#99, owner, 2026-09-07), superseding the
  2026-08-30 "playground 24 hours, API 7 days" entry.** The cap is **90 days**
  (`content_max_retention_seconds` becomes `7776000`). The **playground defaults
  to history ON at 30 days** for free users (`content_default_retention_seconds`
  `86400` -> `2592000`); the **API stays OFF by default, per project**. **Both
  are user-selectable across the whole set** — Off / 7 / 30 / 90, and **never a
  free-form number of days**. The defaults differ; neither is a ceiling. Every published duration is rewritten in
  the same commit as the legal rewrite, and `docs/DECISIONS.md` lists all eight
  places one appears — two of them live on sites that auto-deploy on push.
  **Change all of them or none.** The cross-repo contract carries no retention
  field; that was checked, not assumed.
* Everything in `docs/DECISIONS.md` and the launch plan in `docs/GO_LIVE.md`.

## Waiting on the owner — do not do these

* **DMARC is DONE, 2026-09-07 — do not re-open it.** The owner confirmed no
  Gmail "Send mail as" for `contact@` or `privacy@`, and authorised the change.
  `_dmarc.speechrelay.online` is now
  `v=DMARC1; p=reject; rua=mailto:dmarc@speechrelay.online; fo=1`, verified from
  public DNS through 1.1.1.1 rather than from the API response. SPF and the
  `api` CNAME were deliberately left alone. **That authorization covered the
  `_dmarc` TXT record only — other DNS writes still are not standing.**
  Working tokens live in the untracked `.env`: `cloudflare_token` and `cf_t2`
  both authenticate against the zone; `cf_t3` is invalid and `cf_zonesettings`
  is 403 on DNS. Never print any of them.

* **Stripe keys (#28), #91 cost reconciliation, #9 subscription.** All staying
  as they are for now.

## Email, verified 2026-09-07 — do not re-litigate

Cloudflare Email Routing is fully working. `privacy@`, `contact@`, `support@`,
`security@` and `dmarc@` all forward to the owner's mailbox, all enabled,
destination verified. DKIM (`cf2024-1._domainkey`) and DMARC both exist.

Two traps this cost: a guess-list of DKIM selector names reported "no DKIM" when
`cf2024-1` was there all along — **list the zone's records, never guess selector
names**; and a self-addressed test looks like a delivery failure because Gmail
deduplicates mail it also has in Sent — **test from a different address**.

## Standing rules

**Pre-authorized by the owner, 2026-09-06 — do NOT stop to ask for these:**

* **Package installs** from public registries (npm, PyPI) into these repos.
* **`git push`** to the six SpeechRelay repositories. A push deploys nothing and
  CI runs on every push.
* **Issue writes** — file, comment, label, close.
* **Slurm job submission** on the existing allocation. Still never a login node.
* **ACR builds and pushes**, and **worker-tier deploys** (owner, 2026-09-07) —
  on two conditions: `ingressInstanceCount` stays **0**, and capacity returns to
  0 with actual hours reported. **Raising the ingress tier is NOT covered**: it
  is what makes the fleet publicly reachable, and it needs its own ask.

**Azure is open for development, with two hard rules.** Bring the fleet up
whenever you need it — testing, debugging, making the site live. **Always return
capacity to zero when you finish**, and **always report actual hours used**. At
~$0.68/hr the risk is not one session; it is a fleet left running overnight
because a session ended badly. The session that starts it owns stopping it.
Vercel paid tiers, Neon, ACR and DNS still need an explicit ask.

* **Never invent a measurement.** If it was not measured, say so.
* Preserve every measured invariant listed in `AGENTS.md`.
* Do not touch `speechrelay-control/interop/dicon_serve_keystore.py` — sha-pinned.
* **The assistant drafts the legal rewrite; the owner edits it before it ships**
  (owner, 2026-09-07). #46/#47 could not be written until retention was decided,
  and now it is. Draft against the decided durations, hand the owner the exact
  wording to review, and land it only as #99's **final** commit. This changed who
  types the first draft, not who has the final say on words published live.
* **Do not rewrite the legal pages before storage works.** `/privacy`, `/terms`
  and `/dpa` are **live on the public internet** and `www` **auto-deploys on
  push**, so a wording change is a publication. The owner wants them in present
  tense describing session storage; storage is being built first (#99), and the
  rewrite is that work's **last commit**.

## Baselines to hold, measured 2026-09-07 at the SHAs named

Every number below was run by the orchestrator in the main checkout at the SHA
named, this session. None is carried forward.

* `dicon_serve` at `2df9a86`: fast tier **734 passed, 13 skipped**;
  `scripts/check_deploy_assets.py` **60 checks, exit 0**; `ruff check .` and
  `ruff format --check .` clean; `session_doctor.py` clean with both receipts
  `pass`. (726/13 was also re-measured at `61cc30a` before any lane landed.)
* `speechrelay-control` at `c5593ca`: `pnpm test` **23 files, 216 tests**;
  lint, typecheck and format:check clean; `DATABASE_URL=postgresql://replace-me
  pnpm build` exits 0. The placeholder is still needed for both the build and a
  green check receipt.
* `speechrelay-play` `093f301`: **re-measured this session** — `pnpm test`
  **14 files, 125 tests**, and `pnpm test:e2e` **13 Playwright tests passed** in
  1.5 minutes. The sixth session's carried-forward numbers were correct.
* `speechrelay-www` `a331dd7` **9 files, 67 tests**; `speechrelay-docs`
  `b42aa2e` **9 files, 72 tests**; `speechrelay-status` `2cf9934` **7 files,
  50 tests**. **These three were NOT re-run this session** and no commit touched
  them; they are the seventh session's measurements. Re-measure before quoting.
* All seven files of `speechrelay-www/src/design/` were re-confirmed
  **byte-identical** by `cmp` against the `docs`, `status`, `play` **and now
  `control`** copies, this session.

**The in-image tier has NOT been re-measured since image `cub`** (684 passed,
24 skipped, 27 deselected, from `b06dc40`). Five commits have landed since. The
image does not contain them, and `KEYSTORE_CAPABLE_IMAGE_DIGESTS` still names
`cub`'s digest. Nothing is deployed, so nothing is wrong — but do not describe
the fleet as running any of this session's work.

Re-run these yourself before every commit. A lane's foreground timeout is not a
pass, and a lane's reported test count is not evidence.

## Traps this repo has already sprung — do not fall in again

**A pinned tool can print its own upgrade notice (#110, 2026-09-15).** CI pins
Bicep, so `az` prints "a new Bicep release is available", and the lint check
treated that as a finding. The checker now removes that exact line only. If a
new tool notice appears, filter its exact text; never ignore all WARNING lines.

**`project_id` is not an owner (#103, 2026-09-15).** Playground keys carry the
organization's Playground project for usage, so any storage or visibility rule
keyed on project_id alone exposes one member's playground history to the whole
organization. Use the manifest `surface`.

**The consumers vendor two contract files, not three.** `speechrelay-control`
and `speechrelay-play` track `metadata.json` and `speechrelay-contracts.json`;
copying the schema too leaves an untracked file.

**Two modules can agree with their own fakes and not with each other (fixed
2026-09-15, `1685d10`).** The reaper's tests used a hand-written layout, so they
passed for weeks while it deleted nothing the shipper had uploaded. The layout
now lives only in `content_ship.session_blob_prefix`, and a ship→reap round trip
pins it. Test producer and consumer together when they share a format.

**An issue's diagnosis can be half right (#102, 2026-09-15).** It said the
worker writes `type` and the control plane reads `event`. The worker actually
wrote neither: `Scheduler._emit` passed the bare payload to the recorder before
building the event envelope. Checking what the producer really writes, by
running it into a temp spool, found this in minutes. Pin a stored format with a
fixture produced by the real producer, never a hand-written line.

**This file has been wrong twice, and it is the thing a session trusts most.**
It called #78 "Not started" when `ae431c0` had landed its first half four days
earlier, and it described a `DEPLOYMENT.md` error that had already been fixed.
**Before specifying a lane, run `git log --oneline -- <the paths it will own>`.**
Seconds of cost; it would have saved a whole lane here.

**A lane refusing a spec can be the correct outcome, and worth more than
compliance.** The #78 lane was told to create two files, found them already
tracked and implementing a different analysis, and stopped without writing
anything rather than overwriting landed work — exactly as its spec's "if you
think an existing file must change, stop and say so" clause instructed. **Put
that clause in every spec.** The re-spec it enabled produced better work than
the original would have.

**A test can assert an ownership fence and prove nothing.** The ingestion lane's
fence test asserted that another account's prefixes were absent — but never
seeded that other account, so it would have passed even if the sync listed the
whole container. Rewritten to seed the second account for real and assert the
**exact** prefix set, it catches the mutation (9 prefixes instead of 6).
**A negative assertion about an id nobody created is vacuous.**

**`node_modules` symlinked into a JS worktree makes lanes able to run their own
tests**, and it worked first time: `ln -s <repo>/node_modules <worktree>/node_modules`
after `git worktree add`. Both control lanes ran vitest and typecheck this
session, where the seventh session recorded a lane that "could not initialise
vitest at all". Remove the symlink before `git worktree remove`. It does mean a
lane's greps wander into `node_modules`, which is noisy but harmless.

**Add a shared dependency in the main checkout and commit it BEFORE branching
lanes.** Lanes have no outbound network and cannot install anything, and two
lanes each running `pnpm add` would collide in the lockfile. One commit up front
removed the whole class of problem.

**Both hard-tier lane providers can be exhausted at the same time, and were.**
On 2026-09-07 codex returned `You've hit your usage limit` mid-run on two lanes
simultaneously, and the fallback `opencode-go/qwen3.8-max` returned
`Insufficient balance` instantly — the same qwen failure recorded on 2026-09-06,
so it has now failed twice and should not be assumed available. The only tier
left was `muse-spark`, which is bounded-edit only. **Plan for this: launch the
critical-path lane first**, and expect that finishing a cut-off lane may fall to
the orchestrator. Check a lane's log for a provider error before concluding it
is still working — a dead lane and a thinking lane look identical from
`git status`.

**A containment check can guard strings that cannot occur.** The #99 lifecycle
check first forbade blob prefixes beginning `content/models` and
`content/usage`. Those blobs live in their own containers, so their prefixes
begin `models/` and `usage/` — the check would have passed a lifecycle rule
aimed straight at the model container. **Write containment checks as an
allowlist ("must be inside X"), never as a denylist of names you guessed.** The
mutation that proves it is aiming a rule at the thing you meant to protect.

**"Expires at started_at" is not the same as "hidden".** Retention Off collapses
the effective expiry to `started_at`, so a `started_at > now` comparison leaves a
future-dated row visible after the user asked to keep nothing — and clock skew
between a worker and the control plane is enough to produce one. A test fixture
dated three hours ahead of its own fake clock caught this. **State a terminal
condition explicitly rather than letting it fall out of arithmetic.**

**`git diff` piped to a patch and then `git apply` in the same worktree fails on
every file**, because the changes are already there. It reads like a corrupt
patch and is not. Generate in the lane worktree, apply in the main checkout.

**Ruff's E501 does not flag a line made long only by a trailing `# noqa`**, so
`ruff check` can pass with lines well over the declared 100 columns. If you add
noqa comments in bulk, check `awk 'length > 100'` separately. Putting the reason
once at the top of the file beats repeating it on ten lines.

**The sandbox classifier blocks `az ad sp create-for-rbac`**, the same way it
blocks `az vmss run-command invoke`. Owner authorization does not get past it.
If a session needs to create an Azure identity, ask for the Bash permission at
the start or hand the owner a script — do not discover it mid-task.


**Raising the INGRESS tier is a public-exposure act, and the worker tier is
not.** `api.speechrelay.online` **resolves** to Cloudflare proxy addresses
today, and the deployment parameters carry `enableCloudflareTunnel: true` with
`tunnelHostname: api.speechrelay.online`. Nothing is publicly reachable only
because both scale sets sit at capacity 0, so no `cloudflared` runs and the
tunnel has no origin. **Any test deploy must pass `ingressInstanceCount=0`.**
`docs/DEPLOYMENT.md` section 12 now states this correctly — it was corrected on
2026-09-07 and re-read on 2026-09-07 (eighth session) to confirm it.

**`check_deploy_assets.py` guards the template's DEFAULT image digest, not what
a deployment actually passes.** `KEYSTORE_CAPABLE_IMAGE_DIGESTS` is checked
against `parameters["containerImage"]["defaultValue"]`. The 2026-09-05
deployment overrode the parameter with a digest that was never in that set, and
no check saw it. Adding a digest there is a claim that its build reported
196/196 pins — do not add one without that evidence.

**A "deploy the fleet" instruction can be blocked by something no ticket
mentions: no image contains the code.** #87 sat blocked for several sessions on
"worker support must be deployed first" while the real blocker was that the
newest image in ACR predated the commit implementing it. **Check image build
dates against the commit you care about before spending anything on compute.**

**The in-image test tier is not the local test tier, and it rots silently.**
The image carries no `.git`, no `contracts/`, no `docs/` and no `AGENTS.md`, so
every governance test added since the last image build fails inside it. That
broke the whole publication path between 2026-08-29 and 2026-09-07 and nobody
noticed, because nothing had been published in between. New repository-reading
tests must carry `pytestmark = pytest.mark.requires_repo_checkout`.

**A lane that runs only its own test file will report a clean pass over three
broken tests.** Measured: the `store_content` lane ran
`pytest tests/test_playground_entitlements.py`, reported success, and had broken
two tests in `test_content_toggle.py` and one of its own. **Always rerun the
full suite yourself in the main checkout before committing.**

**A test that reuses an open `TestClient` gets 503, not 200.** The worker test
config admits a single session, so a second request inside the same client is
refused for capacity. A lane added an assertion that way and read the 503 as a
real failure of the change. One fresh `create_app` per asserted request.

**Under load, vitest fails with `Timeout calling "fetch"` and a whole file
reports as failed with zero failing tests.** Seen at load ~50 with 891 s of the
run in `transform`. `Test Files 1 failed | 18 passed` with `Tests 178 passed` is
the signature. Re-run before believing it.

**`cmd | tail` reports `tail`'s exit status, not the command's.** This session's
very first check of #97 read `exit=0` from five repos whose doctors were all
exiting 1. Capture the status before piping, or use `PIPESTATUS`.

**A mutation that does not compile falsifies nothing.** A falsification run this
session reported "no tests" because a shell-quoting slip broke the file; that
result is worthless and had to be redone. **Typecheck the mutation, then run.**

**A green CI badge can mean the gate never ran.** `format:check` is the first
step of the check job in every JS repo, so one byte of Markdown hides lint,
typecheck, test and build behind it. Read which *jobs and steps* ran. This is
also why #90's browser suite is a **separate job**.

**A ticket's diagnosis is a hypothesis, not a finding.** #96 named `AUTH_*` as
the cause of a build failure and claimed CI never ran the build. Both were wrong
and both were cheap to test.

**A test asserting a status code proves nothing about which branch produced it.**
#87 shipped a `store_content` test that passed for the *speaker* reason. Pin the
other inputs out of the way **and assert the refusal message**.

**A formatter will rewrite a file whose whole job is to be byte-identical
somewhere else.** Before any mechanical sweep, ask which files are pinned,
vendored, or tracking upstream.

**`expect.arrayContaining([...])` reads like a whole-list check and only asserts
containment.** Made exact in `speechrelay-play` this session, it immediately
revealed that `session.state` had never been covered.

**`expect.poll(() => async () => x)` hands the assertion a FUNCTION**, not the
awaited value, and reports `Received: [Function anonymous]`. Three instances in
one lane's output.

**A handler whose first parameter is meaningful must never be passed straight to
`onClick`** — React's event object arrives as that argument. This shipped a real
bug in #89 (`reset(preserveAttemptCount)`), caught in review, not by any test.

**An implicit ARIA role has no `role` attribute to match.** A `<section
aria-labelledby>` is a region; an xpath for `@role='region'` finds nothing. Use
Playwright's role engine.

**A generated file will trip a hand-written gate.** drizzle-kit writes migrations
with no final newline; `pnpm add` leaves `pnpm-lock.yaml` failing `prettier`.
Prefer a glob; check the gate before generating.

**A lane's `pnpm build` failure is usually its sandbox, not your code.** Three
lanes in the fifth session reported `pnpm build` exit 1 with "Could not parse
output from TypeScript's --showConfig". All six builds exit 0 when the
orchestrator runs them. Re-run before believing a build failure, and before
re-specifying a lane to fix one.

**A lane that is told "touch nothing else" may refuse to run the formatter.**
The #100 lane wrote correct files, never ran `pnpm format`, and left
`format:check` red in three repos. Running the repo's own formatter is
integration, not implementation — but note that formatting `src/design/`
**invalidates the sha256 manifest**, so format first, then regenerate every
consumer's manifest, then re-check the copies are byte-identical.

**A test that forbids absolute URLs will fight a shared header.** `www` and
`docs` both had `expect(html).not.toMatch(/https?:\/\//)` in their content
policy. The rule being guarded is *no third parties*; assert the origin instead.
`status` did not fail only because its test renders the page without the layout.

**Read what a button actually does before asserting a journey.** The first
reconnect gate assumed "Try again" starts a new session. It calls `reset()`,
which returns the page to idle; the new session needs a second click on
"Start microphone". The browser found this in five seconds; reading the ticket
never would have.

**A gate can be shadowed by a stronger neighbour.** Removing the generation
guard alone does not fail the new reconnect test, because `reset()` disposes the
socket first and the late message can no longer enter the app. The lane said so
unprompted, which was worth more than a clean-sounding report. Ask what a new
gate does *not* prove and write it in the file.

**A file named "new" in a spec may already exist.** The #80 spec called
`tests/test_auth_throttle.py` a new file; it was a 90-line existing one. The lane
extended it correctly (101 insertions, 1 deletion), but `git diff --stat` is what
confirmed that rather than the report. Check before writing "NEW" in a spec.

## Lane lessons, measured

* 2026-09-07 (eighth session): **four lane runs over three lanes, three
  landed.** Two `gpt-5.6-terra` lanes in `speechrelay-control` (the #99
  ingestion seam, the #73 rate-limiter findings) and one in `dicon_serve` (the
  #78 sweep) all produced correct working trees. The fourth was a
  `muse-spark-1.3` lane that correctly refused a spec written from a stale
  claim; re-specified onto real work and given to terra, it landed.
* **Two lanes ran concurrently in the SAME repository on disjoint paths with no
  collision** — `src/lib/content-blob.ts` + `session-sync.ts` + the sessions
  route against `src/lib/rate-limit.ts` — integrated sequentially into the main
  checkout and committed one at a time. The earlier rule of one lane per
  repository is stricter than it needs to be; disjoint paths is the real
  constraint.
* **Every lane reported honestly what it could not verify**, and all three were
  right to. One could not run `pnpm lint` (25-second sandbox stop), two could
  not finish `pnpm test`, and one said its 19%-complete pytest run was not a
  pass. **All three had defects the orchestrator's own full run found**, and one
  of those — five broken tests in `playground-attempts.test.ts` from the
  fail-closed change — is the second recorded instance of a lane passing its own
  file over a suite it broke.
* **A security review paid for itself on a change with no security finding.**
  The `security-reviewer` agent cleared every fence on the ingestion seam and
  found the real defect anyway: the sync re-read a manifest and a transcript for
  every already-known session on every page load, growing without bound. Run it
  on anything touching credentials or ownership even when you expect it to come
  back clean.
* **Falsify with a mutation that compiles, then run.** Four mutations this
  session (ownership filter, already-synced filter, the `gte` window clause, the
  sweep's `>=`) each failed the intended test and only the intended test. Each
  was typechecked first.

* 2026-09-07 (seventh session): **five lane runs, three landed clean.** Three
  `gpt-5.6-terra` lanes (content ship layout, lifecycle rules, control schema)
  all produced correct working trees. Two more were killed mid-run by the
  provider usage limit and were finished by the orchestrator.
* **Two of the three landing lanes could not run their own verification and
  said so** — one hit a 30-second sandbox timeout on pytest, one could not
  initialise vitest at all. **Both were right to report that rather than claim a
  pass**, and both had real defects the orchestrator's own run found. That is
  the behaviour to keep asking for in a spec.
* **A lane's own new test failing is a good sign, not a bad one.** The control
  schema lane's retention-Off test failed when the orchestrator ran it, and the
  failure was a real product bug, not a broken test.
* **A lane will faithfully implement a wrong spec.** The lifecycle containment
  check guarded impossible strings because the spec said so. The lane did
  exactly as told. **Review the spec's claims, not just the lane's diff.**
* **A cut-off lane can leave a large, coherent, completely unverified tree.**
  The #101 lane changed 82 files without ever running pytest. Running the suite
  on its tree first — before touching it — was what made it safe to finish
  rather than discard, and it happened to be green.


* 2026-09-07 (sixth session): **six lane runs, all `gpt-5.6-terra`, five
  landed** — #99 worker wiring, #99 control schema, #100 play design system,
  the ACR gate fix, and #99's sessions API. The sixth, the fail-closed content
  gate, **had to be re-specified and rerun** after its first attempt broke three
  tests it never ran.
* **Codex lanes CAN spawn `git` for read commands** in this configuration —
  a lane ran `git diff --stat` and `git diff` successfully. The older note that
  lanes cannot spawn git applies to the OpenCode sandbox, not this one. They
  still cannot reach a network or bind a socket.
* **A lane will invent a plausible-looking defeat of its own fix.** The
  fail-closed lane's first correction added a *second*
  `if not principal.scopes: return` **above** the check it had just moved, which
  restored the exact hole it was closing. Its own tests then caught it and it
  self-corrected — but only because the spec demanded a falsification run.
  **Read the final diff; do not read the summary.**
* **Put the measured failure INTO the re-spec.** The second attempt succeeded
  first time because the spec quoted the actual `assert 403 == 400` and
  `assert 503 == 200` failures and named the exact condition to use. Re-specs
  that just say "fix it" get another guess.
* **Lanes honour "list what you could not map, do not invent" very well.** The
  design-system lane returned an exact list of the colour literals outside its
  mapping table instead of inventing tokens for them.
* **One lane per repository still avoided every collision.** Two lanes ran in
  `speechrelay-control` this session but sequentially — the schema lane landed
  and was committed before the API lane branched from it, which is what the
  fifth session's note recommended.

* 2026-09-07 (fifth session): **five lanes, all `gpt-5.6-terra`, all landed** —
  #88 browser gates in `speechrelay-play`, #80 shared throttle in `dicon_serve`,
  #73 rate-limit table in `speechrelay-control`, #100 design system across
  `www`, `docs` and `status` in one lane with three worktrees, and a second #88
  lane fed the real Playwright failure log.
* **One lane can own three repositories** if you declare the extra worktrees:
  `-c 'sandbox_workspace_write.writable_roots=["/abs/one","/abs/two"]'`. It
  worked first time and kept the three vendored copies byte-identical.
* **Two cycles on a browser suite is still normal.** The first #88 lane produced
  12 of 13 passing tests; the thirteenth failed on a real product behaviour it
  could not observe. Feeding the actual failure log to a second lane fixed it in
  one pass. Run the thing, then re-spec.
* **Lanes cannot spawn `git`** (`spawnSync git EPERM`), so any suite with a
  fixture that shells out to git reports failures that are not real. Two lanes
  reported 24 and "several" failures from this. Re-run before reacting.
* **Every falsification in this session was run by the orchestrator**, and every
  one of them passed only after `pnpm typecheck` confirmed the mutation
  compiled. Budget for this: two browser mutations cost roughly ten minutes of
  build-and-run each.
* **Plan for cross-lane file collisions before launching.** Five lanes ran over
  six repositories with no collision because each repository had exactly one
  lane. That is the constraint that decided the session's scope: `#100` skipped
  `play` and `control` precisely because `#88` and `#73` were in them.

* 2026-09-06 (fourth session): **five lanes, all `gpt-5.6-terra`, all landed** —
  #89 recovery in `speechrelay-play`, #97 doctor producer in
  `speechrelay-control`, #98 contract catch-up, and **two** lanes on #90 (the
  second fixing the first's browser suite once the orchestrator had run it).
* **A lane's sandbox cannot spawn `git` (`spawnSync git EPERM`) and cannot bind
  sockets.** Every lane this session correctly reported the resulting failures as
  unverifiable rather than claiming a pass. **Budget for the orchestrator running
  every falsification** — that is where all of this session's evidence came from.
* **Two cycles on a browser suite is normal, not failure.** The #90 lane could
  not run Playwright, so its first suite failed 11/11 on a cause no amount of
  reading would have found: the fake `WebSocket` had captured **Next's
  dev-server HMR socket**. Feeding the real failure log back to a second lane
  fixed it. Run the thing, then re-spec.
* **Read the final diff, not the lane's summary.** A 4958-line `pnpm-lock.yaml`
  diff looked like a lane rewrite this session and turned out to be the
  orchestrator's own `pnpm add`; `cmp` settled it in one command. Conversely,
  #89's `reset` bug was invisible in the summary and obvious in the diff.
* **Verify every `file:line` in a lane's report.** All five citations in the #90
  lane's report checked out exactly; that is worth two minutes to confirm.
* **`pgrep -f 'codex exec'` matches the waiter's own command line**, so a
  wait-loop written that way never exits. Wait on explicit PIDs. This is a shared
  login node: scope every process check with `-U $(id -u)`, and never `pkill -f`.
* `opencode-go/qwen3.8-max` died instantly with `Insufficient balance` on
  2026-09-06 (first session). **Always check exit status and `git status` in the
  worktree**, not a log tail.
* **Plan for cross-lane file collisions before launching.** Three lanes ran in
  `speechrelay-play` simultaneously this session on disjoint paths
  (`src/app/` + playground tests / `contracts/` + `tests/contracts.test.ts` /
  `e2e/` + config) and none collided.

## Environment notes

* Playwright is pinned to `@playwright/test@1.61.1` because it uses chromium
  revision **1228**, already cached at `~/.cache/ms-playwright` (Chrome for
  Testing 149). Bumping it demands a browser download. Verified to launch
  headless on this host.
* On this login node `next build` falls back to Next's slow JS compiler —
  `@next/swc-linux-x64-gnu` needs `GLIBC_2.29`, which this host lacks. CI on
  `ubuntu-latest` is unaffected. It costs build time, nothing else.

## Ending the session

Hand off through the **issues and the state file**, not a prose summary. Update
each issue you touched with what actually landed and what was verified, refresh
the check receipt in every repository whose HEAD moved (`--write-evidence`, and
it will refuse a dirty tree — that is the guard working), record decisions in
`docs/DECISIONS.md`, and leave the queue accurate for whoever starts next. Then
update this file so the next session starts from what is true, not from what was
true two sessions ago.
