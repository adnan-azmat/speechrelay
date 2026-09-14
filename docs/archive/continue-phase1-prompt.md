CONTINUE WHERE YOU STOPPED. You were cut off mid-run by a ChatGPT usage limit,
not by an error. The limit has been lifted. Finish Phase 1.

Do not re-plan, do not re-audit, and do not redo work that already landed. The
state below was verified independently after your run stopped — trust it over
your own recollection, and re-check anything you are unsure of with git rather
than assuming.

## Verified state right now

**Core repo `dicon_serve`** — four commits on branch
`phase1/foundation-integration`, **pushed to origin**:

```
c2bb46f Make session diagnostics fail safely offline
a135615 Add versioned cross-repository contract fixtures
9f231fc Make GitHub issues the single roadmap authority
4959eff Add agent foundation and repository governance gates
```

Independently re-run and confirmed green on that branch:

* fast tier **664 passed, 13 skipped** (baseline was 651/13, so +13 of your tests)
* `scripts/check_deploy_assets.py` **59 checks, exit 0**
* `tests/test_control_plane_vendor_pin.py` **6 passed** — the vendored file is
  byte-intact, exactly as required
* `scripts/session_doctor.py` runs and behaves correctly: `"unknown"` for
  unrun checks, `"network": "unknown"`, environment variables reported as
  booleans, `branch_status: "unexpected"` off the expected branch

**Already done, do not repeat:** all 31 stale `lane*` branches are deleted (0
remain). Issues #84–#93 are filed with `status:*`, `repo:*`, `needs-owner`
labels and the priority changes (#82 → P3).

## What remains — finish these

**1. The five sibling repositories have your work applied but UNCOMMITTED.**
`speechrelay-control`, `-play`, `-www`, `-docs`, `-status` each carry modified
`.github/workflows/ci.yml`, `CLAUDE.md`, `package.json` plus untracked
`AGENTS.md`, `.speechrelay/`, `scripts/`, `tests/`, `.github/CODEOWNERS` and
`.github/PULL_REQUEST_TEMPLATE.md`. Review each, run each repo's own checks,
then **commit and push** them. Do not leave that work stranded.

**2. Ten leftover worktrees** under `/home3/adnan/repos/SpeechRelay/wt-phase1-*`,
plus lane branches `phase1/contracts-core`, `phase1/core-foundation`,
`phase1/tracking-docs`. Integrate anything still needed, then remove the
worktrees and delete the branches.

**3. Integrate `phase1/foundation-integration`.** It is 4 commits ahead of the
default branch and nothing has been merged. Merge it.

**4. The default-branch rename to `main` did not happen** — GitHub still reports
`perf/engine-efficiency` as default. Complete it as N03 specifies: update
branch-sensitive CI first, then rename, then verify CI still passes, and keep a
recovery reference. If you judge the rename unsafe to finish in this run, **say
so plainly and leave it** rather than half-doing it.

**5. Close out the tracker.** #84, #85, #86 are `status:in-progress`; #43 and
#55 are too. Move each to its true state and comment what actually landed. Do
not mark anything complete that is not.

## Unchanged constraints

* **Do not fix product defects.** Not the P0 security findings (#87), playground
  audio/lifecycle (#88), quota reservation, alerting or retention. Those are
  Phases 2–5. Tooling code you are adding remains in scope.
* **No cloud mutations. Nothing that costs money.** No Azure, Vercel, Neon, ACR,
  Key Vault or DNS writes. `gh` issue writes are fine.
* **Do not bulk-reformat**, and do not touch
  `speechrelay-control/interop/dicon_serve_keystore.py` — it is sha-pinned and
  currently intact. Re-verify it is intact when you finish.
* **Do not change any measured invariant**: 4 diarizer slots,
  `max_asr_batch_rows=2`, int8 ASR-only with an fp32 diarizer,
  `att_context [70,13]`, 12 s TS enrollment, x86 artifacts.
* **Never invent a measurement, a benchmark, a cost, or an issue number.**

## Verification before you push

```bash
/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q
/home3/adnan/conda-envs/dicon-cpu/bin/python scripts/check_deploy_assets.py; echo "exit=$?"
```

Must hold: **664 passed, 13 skipped** and **59 checks, exit 0**. If either
moves, explain why. Plus each sibling repo's own test command before its commit.

## If you run low again

You were cut off once already. **Work in the order above and commit as you go**,
so an interruption never strands finished work uncommitted again — that is the
single thing that went wrong last time. If you sense you are near a limit, stop
at a clean boundary and say exactly what remains.

Final report: commits and pushes per repo, worktrees and branches removed,
whether the default branch was renamed, issue statuses changed, the verification
output you actually observed, and — separately — **what you did not finish and
what you could not verify.** Keep "not run" distinct from "passed".
