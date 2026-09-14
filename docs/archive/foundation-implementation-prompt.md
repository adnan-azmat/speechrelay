FIRST, A CONTEXT CHECK. You are being resumed into an existing session that
already contains a roadmap you wrote for SpeechRelay (sections: where the product
stands, gap inventory A-E, ordered phases 1-5, a ready-to-file ticket set with
N## aliases, deferred items, owner decisions).

If you can see that plan in this conversation, proceed.

If you CANNOT see it, **stop immediately and say so.** Do not re-plan, do not
re-audit, and do not improvise a substitute. A recovered copy exists at
`/home3/adnan/repos/SpeechRelay/codex-proposed-plan.md` — read that file first
and work from it, and say in your report that you did so.

---

Implement **Phase 1 only** of the plan you just produced — Foundation tickets
N01–N04 — then file the whole roadmap as issues. You have autonomy: commit,
merge and push your own work.

Continue in this session; you already hold the plan and the repository context.
Do not re-audit and do not re-plan. Build it.

## What this session is for

1. **Raise the quality of the repositories** so agents can work in them safely.
2. **Turn your roadmap into a tracked issue queue.**
3. **Write down how future sessions work**, so continuity stops depending on a
   hand-written prompt. Section 5 below gives you the facts to encode.

## What this session is NOT for

**Do not fix product defects.** Not the two P0 security findings (mode/scope
entitlement; session ownership on the attach path), not playground audio
resampling or connection lifecycle, not quota reservation, alerting or
retention. Those are Phases 2–5 of your own plan and belong to later sessions.
**File them as issues. Leave that code alone.**

The exception is code you add as part of the tooling itself — the session
doctor, contract fixtures, gate scripts and their tests.

---

## 1. N01 — Consolidate tracking without losing evidence

GitHub Issues in `speechrelay` owns all work status. Reconcile open issues
against their latest comments; migrate unique unresolved content out of
`BACKLOG.md`/`HANDOFF.md` duplication into issues; replace what remains with
navigation. Install issue forms and your label scheme (one priority label, one
`status:*` label, `repo:*` labels, `needs-owner` as a blocker). Keep sibling
trackers disabled; do not introduce a second backlog.

**Preserve evidence.** `DECISIONS.md` and `AZURE_VALIDATION.md` are the
project's memory — mark superseded entries as superseded, never delete them.
Correct stale status that contradicts closed work (#58, #74, #76, #79).

## 2. N02 — Portable agent entrypoints and a read-only session doctor

A concise `AGENTS.md` per repo owning stable instructions, with `CLAUDE.md`
referencing rather than duplicating. A validated repo manifest declaring role,
default branch, toolchain, check commands and the central issue URL. A local
read-only doctor reporting dirty state, worktrees, actual branch, tool
availability, environment-variable **presence and never values**, and check
evidence tied to a SHA.

The load-bearing property: **anything the doctor cannot verify must report
unknown or stale, never success.** That is what replaces the hand-written
session prompt, which could drift with nothing to catch it. Verify it from a
fresh worktree, a dirty worktree, the wrong branch, a missing tool, and offline.

**Section 5 of this brief is required content for `AGENTS.md`.**

## 3. N03 — PR gates, default-branch migration, lane hygiene

PR template, `CODEOWNERS`, issue templates, CI wired to the new gates alongside
the existing fast tier and deploy-asset jobs. Ruff/format checks with a
separately reviewed baseline. Rename the core default branch to `main` only
after updating branch-sensitive CI, keeping a recovery reference. Inventory all
31 local `lane*` branches; delete only proven-integrated work.

**Do not bulk-reformat the repository** — a factual landmine, not a preference.
`speechrelay-control`'s vendored `interop/dicon_serve_keystore.py` is sha-pinned
by `dicon_serve/tests/test_control_plane_vendor_pin.py`; editing it even in a
comment fails the tier. Scope the gate to changed files, exclude vendored paths,
verify out-of-scope files stay byte-identical.

Include the negative test you specified: **a removed final newline must fail the
gate.** That is the real defect from the last two sessions — a delegated agent
silently dropping a trailing newline from a file it was told not to reformat,
caught only by a human reading `git diff --stat`.

## 4. N04 — Versioned cross-repo contracts

Supplier-owned fixtures for token records, playground policy, session events,
error codes and quota outcomes. Consumers pin source revision and fixture hash
and test without sibling checkouts. Preserve the existing vendored-file
integrity check. Negative test: a changed required field or an incompatible enum
fails the consumer suite.

---

## 5. Encode the working model — required content for `AGENTS.md`

Future sessions are run by **Claude Code (Opus) as orchestrator**, delegating
implementation to CLI models in isolated git worktrees. Write the following into
the repo as durable instructions. These are measured operational facts from
prior sessions, not preferences — do not soften or reword them into vagueness.

### Roles

The orchestrator **investigates, judges evidence, decides, reviews, verifies,
commits and integrates**. It does not type implementation. Lanes type.

### The three delegate models, and how to route work

All three are capable. Route by **task shape — blast radius and how much
judgement about this repo's invariants is required** — not by a quality ranking.

| model | invocation | route here |
|---|---|---|
| **codex `gpt-5.6-terra`** | `codex exec -m gpt-5.6-terra --sandbox workspace-write --skip-git-repo-check -C <worktree> "$(cat spec.md)"` | multi-file implementation, security-sensitive files, anything where a wrong answer is expensive |
| **opencode `qwen3.8-max`** | `opencode run -m opencode-go/qwen3.8-max --variant medium "$(cat spec.md)"` | same tier as terra; use to parallelize hard work across lanes |
| **opencode `muse-spark-1.3`** | `opencode run -m opencode/muse-spark-1.3-contributor-free --variant high "$(cat spec.md)"` | bounded single-file edits, applying exact text already decided, docs, config, boilerplate |

**The prefixes are not interchangeable**: qwen is `opencode-go/`, muse-spark is
`opencode/`. Stagger opencode launches. `deepseek-v4-flash` and `ox-alpha-free`
are retired.

Evidence from 2026-09-05: eight lanes, seven on terra and one on muse-spark, all
landed. The muse-spark lane produced an exact 53-line documentation insertion
with zero unintended deletions. Route to it with a precise spec and it performs.

### Running lanes

```bash
R=/home3/adnan/repos/SpeechRelay; SP=<scratchpad>
git -C $R/<repo> worktree add -b laneN/topic $R/wt-lN <base>
nohup timeout 21600 codex exec -m gpt-5.6-terra --sandbox workspace-write \
  --skip-git-repo-check -C "$R/wt-lN" "$(cat $SP/specN.md)" > $SP/lN.log 2>&1 < /dev/null &
```

* Run **three to six lanes at once** whenever work is independent. Lanes must own
  **disjoint file sets** — two agents in one file corrupts it.
* `--sandbox danger-full-access` is blocked. `nohup codex exec` needs
  `< /dev/null` or it exits immediately.
* **Lanes have no outbound network and cannot bind a local socket.** The
  orchestrator has neither restriction and must run every network- and
  socket-level verification itself.
* Lanes routinely cannot finish `pytest tests -q` inside their foreground limit.
  **That is not a pass.** The orchestrator re-runs it.
* **Lanes hand back a working tree and never commit.** `git merge laneN/topic`
  reports "Already up to date" — expected, not a failure. Copy files into the
  main checkout, re-verify there, commit there. One agent commits at a time.
* **Never `git checkout <file>` inside a running lane's worktree** — it silently
  discards that lane's uncommitted work. Copy the file aside and `cp` it back.
* **Kill only on stall**: static log AND clean `git status` AND no CPU. Never on
  elapsed time. Always check exit status — `124` (or `143` through a pipe) means
  the run produced nothing and looks like success if you only read the tail.
* Foreground `sleep` is blocked in the Claude Code harness; wait with a
  backgrounded `timeout N bash -c 'while pgrep -f ...; do sleep 20; done'`.
  **Never `pkill -f`** — it has matched and killed the orchestrator's own shell,
  silently skipping the commit that followed.

### Writing a spec that decides

1. Decided values, not options — say which alternatives were rejected and why.
2. **Owned file paths**, plus "touch nothing else".
3. **What must NOT change, and why.**
4. **EDIT vs REWRITE**, explicitly.
5. Verification commands with baselines the orchestrator measured itself.
6. **Prove each new check FAILS against broken input** — a test that passes on a
   broken implementation is worse than no test, and a check that *hangs* instead
   of failing is a defect in the check.
7. **Do not commit. Never `git add -A`** — an untracked `.env` holds live
   credentials.
8. When several lanes need the same numbers, write one fact sheet and append it
   to every spec.

### Reviewing what comes back

* **Read the final file, never the lane's summary of it.**
* **Verify every `file:line` citation** — these models copy bad citations through.
* **Check `git diff --stat` line counts against what you expect.** A lane
  silently deleted a trailing newline in two consecutive sessions; the count
  mismatch is the cheap detector.
* Re-run the full verification yourself before committing.

### Session start and end

Start: run the doctor, read the issue queue, pick a `status:ready` issue, say
which one you are taking. End: update state, hand off through the issue and the
state file — **not** through a hand-written prose prompt.

---

## 6. File the whole roadmap as issues

Write the plan to `docs/ROADMAP.md` — it currently exists only in this session's
transcript and is otherwise lost. Then create GitHub issues for **every phase**,
not just Phase 1, so the next session can start Phase 2 without re-reading the
plan. Amend existing issues rather than duplicating: you mapped the overlaps to
#9, #29, #30, #41, #43, #45, #46–49, #52–56, #59, #71, #74, #78, #81, #82, #83.
Apply your priorities, make the changes you recommended (#82 → P3), and replace
your `N##` aliases with real issue numbers in `docs/ROADMAP.md`.

Every issue needing something from the owner gets `needs-owner` and states the
exact action, the permission or spending ceiling involved, and what evidence
unblocks it.

## 7. Hard limits

* **No cloud mutations. Nothing that costs money.** No Azure, Vercel, Neon, ACR,
  Key Vault or DNS writes; no scaling, deploys or resource creation. Owner's
  standing rule. `gh` issue writes are fine.
* **Do not change any measured invariant**: 4 diarizer slots,
  `max_asr_batch_rows=2`, int8 ASR-only with an fp32 diarizer,
  `att_context [70,13]`, 12 s TS enrollment, x86 artifacts. Each is recorded in
  `DECISIONS.md` with its evidence.
* **Never invent a measurement, a benchmark, a cost, or an issue number.**
* Keep commits coherent and separately describable.

## 8. Verification

```bash
/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q
/home3/adnan/conda-envs/dicon-cpu/bin/python scripts/check_deploy_assets.py; echo "exit=$?"
```

Baselines at `d9a9a96`: fast tier **651 passed, 13 skipped**; deploy gate
**59 checks, exit 0**. Both must hold. If a number moves, explain why — "I added
tests" is fine, "it was already failing" is not. Run this before you push.

Prove every new gate FAILS against broken input, not merely that it passes.

## 9. Scope honesty

You estimated Phase 1 at 3–5 sessions. If you cannot finish N01–N04 here, that
is expected. **Work them in order and stop cleanly** — do not rush the later
ones to claim completion. Leave the queue and the repo resumable.

Report at the end: files changed per repo, commits pushed, issues created and
amended with real numbers, branches deleted, the verification output you
actually observed, and — separately and plainly — **what you did not finish and
what you could not verify.** Keep "not run" distinct from "passed".
