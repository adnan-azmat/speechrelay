# Session bootstrap prompt

**This file is the prompt pasted at the start of every orchestrator session.**
`~/repos/SpeechRelay/session-kickoff.md` is a symlink to it, so the paste path
and the versioned copy can never drift apart.

Last updated: **2026-09-07** (fifth session).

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

You are the SpeechRelay engineering orchestrator. Start by reading `AGENTS.md`
in this repo — it owns the working agreement, the delegation routing table, the
lane rules and the safety invariants. **Do not expect a long prompt; that is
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

**Move fast and go wide.** The owner wants throughput: run **4–6 lanes at once**
on disjoint file sets, take several issues per session, and keep lanes busy.
Your job is deciding, specifying, reviewing, verifying, committing and
integrating — not typing. Delegate per the routing table in `AGENTS.md`.

**The owner set this session's order on 2026-09-07: #99 first with most of the
lanes, then go wide with what is left.** See *This session's plan* below, which
also says how to split lanes inside one repository without colliding — the
constraint that decided the previous session's scope.

**Budget roughly half the session for orchestrator verification.** Lanes cannot
run a browser, cannot bind a socket, cannot spawn `git`, and cannot reach a
network. Every browser suite, every falsification mutation, every `pnpm build`
and every deploy-asset check in the fifth session was run by the orchestrator,
and three of them changed the answer. Four lanes finished inside an hour;
verifying and integrating them took longer than writing their specs.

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

**#80, #73, #88 and #100 all landed on 2026-09-07** across five repositories,
all pushed, all green on CI with every job and step confirmed to have run.
**#88, #89 and #90 are CLOSED** — the browser gates they were waiting on exist
and run in CI. #80 and #73 are in `status:review`. #100 is one of two passes.

## This session's plan, decided by the owner on 2026-09-07

**Start with #99 and give it most of the lanes, then go wide with what is
left.** Not #99 alone, and not the small tickets first.

**The hard part is that all of #99's remaining work is in one repository.**
Every other session split lanes by repository, one lane each, and never
collided. That does not work here: `speechrelay-control` holds the schema, the
settings, the history API and the dashboard UI. Split #99's lanes **by file
set inside `speechrelay-control`**, and write the owned paths into every spec:

* schema, migration and the retention setting — `src/db/schema.ts`, `drizzle/`,
  `src/lib/retention*`
* the history and download API — `src/app/api/sessions/`, its tests
* the dashboard UI — `src/app/dashboard/`, its tests

Those three are disjoint and can run at once. **Do not put a fourth lane in that
repo**, and note that the schema lane must land and be committed before the
other two can run their migrations — so either sequence it first or have all
three share one agreed migration written up front.

**Also this session, decided by the owner on 2026-09-07: bring the fleet up and
discharge #87.** Its issuance half has been blocked for several sessions on
"worker support must be deployed first". That support landed in `speechrelay` at
`936d4d2`; the fleet has just been at capacity 0. Deploy the current image,
confirm entitlement and ownership behaviour on a real host, then **return
capacity to zero and report actual hours used**. The session that starts it owns
stopping it. This is pre-authorized — do not stop to ask.

**Going wide with what is left, without colliding:**

* `speechrelay-play` is free — give it **#100 pass two**.
* `dicon_serve` is free — give it **#101's ruff half**.
* `www`, `docs`, `status` are free — give them **#101's JS half**, but
  **`pnpm add` the tooling yourself first**; a lane has no network and cannot
  install anything.
* **`speechrelay-control` gets no design work this session.** #100 pass two
  covers `play` only. Control's design pass waits until #99 is out of it.

### #99 — session storage, retention and deletion. The launch gate.

Read the two 2026-09-07 comments on it before anything else. Two things are
settled that the ticket body does not say:

1. **The worker half already exists**, is tested and is provisioned. Recorder,
   Azure Blob shipper on managed identity, retention reaper, `content ship|reap`
   CLI, systemd units, blob container, role modules, 29 passing tests.
   `DICON_CONTENT_SPOOL` is already set on the deployed worker. Turning it on is
   **one line** — call `content_config_from_env` from `build_app_from_env` — plus
   updating the `DELIBERATELY_UNWIRED` entry in
   `tests/test_config_env_reachability.py`. Everything else left in #99 is
   control-plane and UI.
2. **Retention is fully decided** (owner, 2026-09-07). Cap 90 days:
   `content_max_retention_seconds` becomes `7776000`. Playground defaults to
   history ON at **30 days** for free users: `content_default_retention_seconds`
   becomes `2592000`. API stays **OFF by default, per project**. Both surfaces
   are user-selectable across Off / 7 / 30 / 90 and never a free-form number.
   See `docs/DECISIONS.md` for the full list of places a duration is published —
   **change all of them in one commit or none**, and two of them are live on
   sites that auto-deploy. Nothing there is left for you to guess.

**The storage cost is deliberately not estimated, and that is the owner's call
(2026-09-07), not an oversight.** Recorded so it does not vanish: the retention
decision raised retained volume roughly **30x for the playground** and **13x for
the API**, and the blob bill has never been estimated for even the shorter
policy. The reasoning is that the free playground is small and unused. **Estimate
it before the playground is publicised**, not before it is built. Do not spend a
session on it now.

What remains to build: transcript storage in the existing Postgres; the fixed
Off/7/30/90 setting per account and per project; session history and download;
the ownership rule on every read path (**an ownership refusal stays
byte-for-byte indistinguishable from an unknown session**); a deletion request
that removes content and leaves billing records; and the legal rewrite as the
**final** commit. Playground issuance still pins `store_content: false` in the
contract, which is #87's issuance half and is correctly ordered after deploy.

### The rest, in the order it is worth taking

* **#100 pass two — `speechrelay-play` and, later, `speechrelay-control`.**
  `play` already has a 173-line stylesheet, which is where `tokens.css`'s
  palette came from, so this is mostly replacing local values with tokens.
  Vendor `speechrelay-www/src/design/` with `cp` plus `cmp` — never regenerate
  it on the consumer side — and add each app's navigation test.
* **#101 — repo-wide quality gates.** Measured on 2026-09-07 at `cbb8172` so the
  next session does not repeat it: widening ruff would flag `I` 46 (all
  auto-fixable), `UP` 75 (67 auto-fixable), `C4` 6, `RET` 4, `RUF` 64 (37
  auto-fixable), `B` 49 (39 of them `B905` zip-without-strict), `SIM` 42. Reject
  `PTH` (~35, pure churn over working `os.path` code), `ARG` (61, mostly methods
  conforming to an interface) and `PL` (397 `PLR2004` magic values, 134
  `PLC0415` — the lazy imports in `cli.py` are deliberate). For complexity,
  `C901` flags 34 functions at 10, 24 at 12, 16 at 15, 5 at 20; the worst are
  `_run` 40 and `create_app` 39. A threshold that fails everything on day one
  gets deleted, so run it advisory and say in the config which mode it is in.
* **#29** — integer-sample accounting (blocked on the sha-pinned key-record
  contract), fleet-wide rather than per-worker caps, and the unverifiable
  `FOR UPDATE` property.
* **#78** — the owner decided the **direction**: prefer a false rejection over a
  wrong-speaker lock, because a confidently wrong transcript is undetectable by
  the user. The **operating point is deliberately not decided** — measure the
  false-rejection / wrong-lock curve on the existing corpus and pick the point
  from data. Do not choose a threshold by judgement. This needs Slurm, so it
  goes to a Claude `general-purpose` subagent, not a codex lane.
* **#71** — three of six items done; the rest is blocked on #28. `control`'s
  waitlist capture is an unauthenticated write, now behind the real limiter #73
  built.

`speechrelay-control` and the other sibling repos are checked out beside this
one at `/home3/adnan/repos/SpeechRelay/`, and their toolchains work offline
(node 24.3.0, pnpm 10.15.0). A lane needs `node_modules` symlinked into its
worktree to run tests there.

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
* **Do not enable content recording.** `content_config_from_env` is deliberately
  called from nowhere, and `tests/test_config_env_reachability.py` declares that
  rather than leaving it accidental. "We store no audio" is still true.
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

* **DMARC is blocked on one fact only the owner has**, and it is worth thirty
  seconds of theirs. Public DNS on 2026-09-07: SPF is
  `v=spf1 include:_spf.mx.cloudflare.net ~all` with **no** `_spf.google.com`,
  DMARC is `p=none; rua=mailto:dmarc@speechrelay.online; fo=1`, and Cloudflare
  Email Routing is receive-only. So if Gmail "Send mail as" is configured for
  `contact@` or `privacy@`, that mail already fails SPF **and** DKIM alignment
  today and `p=none` is hiding it. Settle it by asking the owner to check Gmail
  Settings, Accounts, "Send mail as", or by reading the `rua` reports.
  **Do not read the owner's mailbox, and do not change the DNS record without an
  explicit ask** — DNS writes are not in the standing authorizations. Full
  reasoning and the safe ramp are in `docs/DECISIONS.md`.
* **DMARC policy.** `_dmarc.speechrelay.online` is at `p=none`, so the domain is
  monitored but still spoofable. Raising it was NOT done because it can bounce
  the owner's own replies if Gmail "Send mail as" is configured for `contact@`
  or `privacy@`, and that is unknown. The existing `rua` reports arrive at
  `dmarc@speechrelay.online` and answer it from data. Do not change the policy
  without the owner confirming.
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

All six repositories are pushed and **green on CI at these SHAs**, with the jobs
and steps confirmed to have actually run, not just the conclusion read.

* `dicon_serve` at `8a941db`: fast tier **720 passed, 13 skipped**;
  `scripts/check_deploy_assets.py` **59 checks, exit 0**;
  `ruff check .` and `ruff format --check .` clean, 128 files;
  `session_doctor.py` exits **0**; CI green on all three jobs, 10/10, 10/10 and
  11/11 steps. The commit after it is documentation only and changes no code.
* `speechrelay-control` at `1fa5f37`: `pnpm test` **18 files, 153 tests**;
  format, lint, typecheck clean; CI green on both jobs, 15/15 and 7/7 steps.
  `pnpm build` needs a placeholder: `DATABASE_URL=postgresql://replace-me pnpm build`,
  **and the same placeholder is needed to produce a green check receipt** — the
  doctor reports `build [stale]` without it, which reads like a real failure.
* `speechrelay-play` at `56513c7`: `pnpm test` **12 files, 122 tests**;
  `pnpm test:e2e` **13 Playwright tests passing on Chromium**; format, lint,
  typecheck, build, hygiene clean; CI green on `build`, `hygiene` and
  `e2e-chromium`, with `e2e-other-browsers` correctly **skipped** on push.
* `speechrelay-www` `a331dd7` **9 files, 67 tests**; `speechrelay-docs`
  `b42aa2e` **9 files, 72 tests**; `speechrelay-status` `2cf9934` **7 files,
  50 tests**. All three green on every job, and all three `pnpm build` exit 0
  in a main checkout.
* **All five sibling session doctors exit 0** with `overall: ok`, having been
  given receipts at these SHAs.

Re-run these yourself before every commit. A lane's foreground timeout is not a
pass, and a lane's reported test count is not evidence — in the fifth session one
lane reported 72 tests for `www` where the real number was 67, and three lanes
reported `pnpm build` failing where it exits 0 outside their sandbox.
## Traps this repo has already sprung — do not fall in again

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
