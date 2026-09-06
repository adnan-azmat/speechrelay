# Session bootstrap prompt

**This file is the prompt pasted at the start of every orchestrator session.**
`~/repos/SpeechRelay/session-kickoff.md` is a symlink to it, so the paste path
and the versioned copy can never drift apart.

Last updated: **2026-09-07** (fourth session).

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

## First: re-triage, then trust nothing you are told is done

Re-triage has paid for itself in **every** session so far, including the last
one. Do it yourself — it is judgement, not typing. **Read the acceptance
criteria and check the code and docs against them, one at a time.** Do not trust
a `status:` label, and do not trust a ticket's own narrative about what is left.

2026-09-06 (fourth session) found three things this way, none of them in any
ticket:

* **`speechrelay-play` pinned a contract one supplier revision behind, and no
  gate anywhere could see it.** Supplier and `speechrelay-control` both pinned
  `bca5fb7b…` at `7e82f0c`; the playground pinned `30db9648…` at `d9a9a96`, so
  it was missing `issued_scopes` — the field #87 added. Every repo hashes its
  **own** fixture against its **own** metadata, so both pairs were internally
  consistent and all three suites passed while two different contracts were in
  force. Filed as #98 and fixed.
* **Three of #71's six checklist items were already finished and tested** — the
  `www` pricing/waitlist pages, the `docs` copy, and `play`'s
  `SpeakerLimitNotice`. The ticket's checklist was simply stale. Only the
  `control` items remain, correctly blocked on #28.
* **Two of #89's own acceptance criteria were already met** — `fetchFleetStatus`
  returns `unknown`, never `down`, on a failed probe (`fleet.ts:21-24`), and no
  refusal copy names a numeric limit. Worth checking before specifying a lane to
  "fix" them.

Also re-check the reverse: something recorded as done whose evidence has drifted.

## Where the queue actually stands

**Everything the previous sessions listed as workable has landed.** #89, #90,
#97 and #98 all closed or moved to `status:review` on 2026-09-06, across six
repositories, all pushed and green on CI.

**Launch scope is now settled: the free, sign-up-gated playground only.** Paid
plans and the public API open later, but must be ready before launch. Stripe
(#28), the Visual Studio subscription (#9) and Vercel Hobby (#91) all stay as
they are.

A long owner session on 2026-09-06 cleared most of the queue's owner-blocks and
opened three new tickets:

* **#99 — session storage, history, retention and deletion. This is the launch
  gate.** P0. Read it before anything else.
* **#100 — one shared design system and real navigation across the five sites.**
  Measured: 21 pages, and **no CSS anywhere except the playground**.
* **#101 — repo-wide code quality gates** (dead code, duplication, complexity,
  wider ruff), advisory first then blocking.

Also unblocked and workable: **#78, #73, #80, #30, #43, #49, #92**. Three sit in
`status:review` (#88, #89, #90), and **#88 has real work left**.

**The owner explicitly declined to pre-commit the next session's first task**,
on the grounds that re-triage should decide it fresh. Re-triage has found
something material in all four sessions — including, in this one, that the legal
documents were already written *and already public* when the record said they
were unstarted. Start there.

The remaining engineering, in the order it is worth taking:

* **#88** (`status:review`) — the closest thing to workable. #90's Chromium suite
  now covers permission denial and immediate-stop cleanup in a real browser, but
  **slow network / sustained backpressure and reconnect are still not covered in
  a browser**, and those are on this ticket's own falsification list. #90 built
  exactly the harness needed: the fake `WebSocket` in `e2e/fixtures.ts` can hold
  `bufferedAmount` high to drive backpressure, and can be closed and
  reconstructed to drive reconnect. This is a well-shaped lane.
* **#89 and #90** (`status:review`) — both landed and both verified; they sit in
  review rather than closed because their remaining evidence is #88's subject.
  Read their comments before reopening anything.
* **#29** — still open. Reservations, durable write-back and this session's work
  are in; what remains is integer-sample accounting (blocked on the sha-pinned
  key-record contract, a genuine cross-repo contract change), fleet-wide rather
  than per-worker caps, and the unverifiable `FOR UPDATE` concurrency property.
* **#78** — no longer `needs-owner`. The owner decided the **direction**: prefer
  a false rejection over a wrong-speaker lock, because a confidently wrong
  transcript is undetectable by the user. The **operating point is deliberately
  not decided** — measure the false-rejection / wrong-lock curve on the existing
  corpus and pick the point from data. Do not choose a threshold by judgement.
* **#73 and #80** — no longer `needs-owner`. Both are to be fixed properly, and
  they are **not the same fix** despite sharing a symptom. #80: share the
  throttle bucket across the host's uvicorn processes — no new dependency, no
  network write on the failed-auth path, no new stored data — and correct the
  documented burst, which is currently `workersPerVm` times too loose. Never fix
  it by widening the per-process burst. #73: a **separate** rate-limit table
  keyed by a **salted** address hash with rows **purged after one hour**;
  `playground_attempts` stays anonymous exactly as it is, because its
  "identifies nobody" property is what makes it trustworthy as a demand count.
  That hash and its retention are an input to #47.
* **#71** — three of six items done (see above). The rest is blocked on #28.
  Note before picking it up: `control`'s waitlist capture is an
  **unauthenticated write**, which is exactly the surface #73 flags. Read those
  two together.

`speechrelay-control` and the other sibling repos are checked out beside this one
at `/home3/adnan/repos/SpeechRelay/`, and their toolchains work offline
(node 24.3.0, pnpm 10.15.0). A lane needs `node_modules` symlinked into its
worktree to run tests there.

## What the owner is handling — do not wait on it

**#46 and #47** are the real launch gate, and the owner is writing them with the
assistant in a later session — do not start them. **#78 item 2 has now been
decided** (see the queue section); it is engineering work, not an owner
question. Everything still labelled `needs-owner` — #9, #30, #43, #46, #47, #48,
#49, #52, #53, #87, #91, #92, #93 — is owner-action-blocked, not
engineering-blocked. Do not treat those as workable.

**#52 and #53** need the Azure fleet, which is now pre-authorized up to the cap
in *Standing rules* — so they are reachable without a mid-session stop, provided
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
* Everything in `docs/DECISIONS.md` and the launch plan in `docs/GO_LIVE.md`.

## Waiting on the owner — do not do these

* **#46 / #47 legal wording.** The owner writes these with the assistant. Do not
  start them, and do not rewrite `speechrelay-www/src/lib/legal.ts` text outside
  #99's final commit.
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
* **Do not rewrite the legal pages before storage works.** `/privacy`, `/terms`
  and `/dpa` are **live on the public internet** and `www` **auto-deploys on
  push**, so a wording change is a publication. The owner wants them in present
  tense describing session storage; storage is being built first (#99), and the
  rewrite is that work's **last commit**.

## Baselines to hold, measured 2026-09-06 at the SHAs named

All six repositories are pushed and **green on CI at these SHAs**, with the jobs
and steps confirmed to have actually run, not just the conclusion read.

* `dicon_serve` at `026c53e`: fast tier **709 passed, 13 skipped**;
  `scripts/check_deploy_assets.py` **59 checks, exit 0**;
  `tests/test_control_plane_vendor_pin.py` + `tests/test_contract_fixtures.py`
  **11 passed**; `ruff check .` and `ruff format --check .` clean repo-wide;
  `session_doctor.py` exits **0**; CI green on all three jobs.
* `speechrelay-control` at `6d8082a`: `pnpm test` **17 files, 139+7 = 146 tests**;
  format, lint, typecheck, hygiene clean; CI green on both jobs.
  `pnpm build` needs a placeholder: `DATABASE_URL=postgresql://replace-me pnpm build`,
  and the same placeholder is needed to produce a green check receipt.
* `speechrelay-play` at `d53297e`: `pnpm test` **12 files, 122 tests**;
  `pnpm test:e2e` **10 Playwright tests passing on Chromium**; format, lint,
  typecheck, build, hygiene clean; CI green on `build`, `hygiene` and
  `e2e-chromium`, with `e2e-other-browsers` correctly **skipped** on push.
* `speechrelay-www` `e90c661` **7 files, 63 tests**; `speechrelay-docs` `03c9b86`
  **7 files, 68 tests**; `speechrelay-status` `30459ff` **5 files, 46 tests**.
  All three green on every job.
* **All five sibling session doctors now exit 0** with `overall: ok`, having been
  given receipts at these SHAs. They exited **1** in every session before this
  one.

Re-run these yourself before every commit. A lane's foreground timeout is not a
pass, and a lane's reported test count is not evidence.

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

## Lane lessons, measured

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
