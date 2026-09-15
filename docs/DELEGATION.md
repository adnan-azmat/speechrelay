# Delegating work to lanes

This file is the one authority for handing implementation to other CLI models
across all six SpeechRelay repositories: who does what, the exact commands, and
the rules that keep lanes safe. Every repository's `AGENTS.md` points here, and
so do `docs/SESSION_PROMPT.md` and `.claude/skills/delegating-lanes/`. When a
model, a prefix or a flag changes, change it here and nowhere else.

The durable safety rules of each repository (secrets, invariants, what may not
be touched) stay in that repository's `AGENTS.md`. This file adds the lane
mechanics on top; it never relaxes a repository rule.

Everything here is a local CLI on the cluster login node calling a hosted API.
None of it needs a billable cloud resource, and running the CLIs is not
compute-heavy, so it is fine on a login node. **Anything a lane RUNS** (tests,
builds, containers) obeys the usual rule: fast tier only, everything heavier
through `slurm/`.

The sections up to *Measured history* are current instructions. Everything
under *Measured history* is a dated record of what happened, kept because the
lessons are real; it is not a current instruction.

Last routing change: 2026-09-04 (`muse-spark` 1.2 → 1.3). Current as of
2026-09-14.

---

## Roles

### Agent portability — owner direction, 2026-09-15

The session workflow is agent-agnostic. "Orchestrator" is a role held by the
current coding agent, not a requirement to use Claude Code, Opus, Codex or any
particular provider. Plain repository Markdown, GitHub issues, git revisions
and check results are the handoff. A successor must not need the previous
agent's chat history, memory, session ID or private scratch directory.

Delegation is optional. The routing table below is guidance when those tools
are available and authorized; do not install or buy a tool just to satisfy it,
invent a model name, or block a ready task because a listed model is missing.
With no suitable lane available, the current agent implements locally, then
performs an explicit separate review of final files and reruns verification.
Report self-review honestly; do not claim an independent reviewer ran. If an
issue explicitly requires independent approval, that gate still applies.
Delegated implementers never commit; the current orchestrator commits after
review. Existing lane isolation rules apply whenever delegation is used.

Use equivalent available tools for git, shell and GitHub operations. If the
agent does not load AGENTS.md automatically, read it explicitly. If it cannot
write GitHub, save the exact pending update in the existing local handoff and
report synchronization as pending. It must not claim the queue was updated.
Task work that needs an inaccessible system stays blocked; independent local
work may proceed from a verified specification. Credentials never go in the
handoff. These portability rules supersede provider-specific role assumptions
and mandatory lane counts elsewhere in this file and historical session notes.

The orchestrator **investigates, judges evidence, decides, reviews, verifies,
commits and integrates**. When delegation is used, lanes type implementation
from a decided spec and hand back a working tree; they never commit. One agent
commits at a time. Single-agent operation follows the portability rules above.

## Which model gets the work

Route by **task shape** — blast radius, and how much judgement about the
repository's invariants the task needs — not by habit.

| work | who | invocation |
|---|---|---|
| Investigation, judging evidence, deciding, reviewing, verifying, committing, merging | the orchestrator — never delegated | — |
| Hard: multi-file implementation, security-sensitive or vendored files, anything where a wrong answer is expensive | codex `gpt-5.6-terra` | `codex exec -m gpt-5.6-terra --sandbox workspace-write --skip-git-repo-check -C <worktree> "$(cat spec.md)"` |
| Hard, in parallel with terra | opencode `qwen3.8-max` | `opencode run -m opencode-go/qwen3.8-max --variant medium --auto --dir <worktree> --title <unique> "$(cat spec.md)"` |
| Bounded: applying exact text already decided, single-file edits, docs, config, boilerplate | opencode `muse-spark-1.3` | `opencode run -m opencode/muse-spark-1.3-contributor-free --variant high --auto --dir <worktree> --title <unique> "$(cat spec.md)"` |
| Prose that needs repository judgement (deciding which passages became false) | a Sonnet subagent from `.claude/agents/` | the `Agent` tool |
| Cluster and Slurm work | a Claude `general-purpose` subagent | the `Agent` tool — codex cannot submit Slurm jobs, because `workspace-write` blocks the controller |

Capability order for delegated work: `terra` ≈ `qwen3.8-max` > Sonnet >
`muse-spark`. `muse-spark` gets bounded work with a precise spec only; if a task
needs judgement about invariants, it is a terra, qwen or Sonnet task.

Rules that go with the table:

- **Prefixes are not interchangeable.** qwen is `opencode-go/`, muse-spark is
  `opencode/`. `opencode models` is the authority.
- **Variants are per model.** qwen takes `medium`; muse-spark takes `high`.
  `--variant max` was a deepseek-era value and is valid for neither.
- **`deepseek-v4-flash` and `ox-alpha-free` are retired.** Do not use them.
- **`--sandbox danger-full-access` is blocked.** Codex lanes use
  `--sandbox workspace-write`.
- **Stagger opencode launches** by a few seconds; concurrent launches die with
  `database is locked`.
- **Either hard-tier provider can be out of quota at any moment**, and both
  were at once on 2026-09-07 (codex `You've hit your usage limit`, qwen
  `Insufficient balance`). Launch the critical-path lane first, check a lane's
  log for a provider error before assuming it is still working, and if qwen
  dies on balance, fall back to terra rather than retrying.
- **Name the files or edits that go to the cheap tier.** "Delegate downward" in
  the abstract does not get followed. If work genuinely cannot be split, say so
  in the report as a decision with a reason.

## Isolation

- Every lane gets its own git worktree, never the main checkout. Lanes own
  **disjoint file sets**: two agents in one file corrupts it. Disjoint paths is
  the real constraint; two lanes in one repository on disjoint paths is fine.
- Run **three to six lanes at once** whenever work is independent.
- **Lanes have no outbound network and cannot bind a local socket.** The
  orchestrator runs every network-, socket- and browser-level verification
  itself.
- Add a shared dependency in the main checkout and commit it **before**
  branching lanes; lanes cannot install anything.
- A JS lane can run its own tests if the worktree gets a `node_modules`
  symlink: `ln -s <repo>/node_modules <worktree>/node_modules` after
  `git worktree add`. Remove the symlink before `git worktree remove`.
- A codex lane that writes to a second repository must declare it:
  `-c 'sandbox_workspace_write.writable_roots=["/abs/path"]'`.
- **Never `git add -A`**: live credentials sit in an untracked `.env`. Stage
  explicit paths.

## Launching

Put the spec in a file in the scratchpad, never in the repository. Put any text
a lane must reproduce in its own file with an instruction to copy it verbatim.
Launch in the background with a generous ceiling:

```bash
R=/home3/adnan/repos/SpeechRelay; SP=<scratchpad>
git -C "$R/<repo>" worktree add -b laneN/topic "$R/wt-lN" <base>
WT="$R/wt-lN"

nohup timeout 21600 codex exec -m gpt-5.6-terra \
  --sandbox workspace-write --skip-git-repo-check -C "$WT" \
  "$(cat "$SP/specN.md")" > "$SP/lN-codex.log" 2>&1 < /dev/null &

nohup timeout 21600 opencode run -m opencode-go/qwen3.8-max \
  --variant medium --auto --dir "$WT" --title "srXXX-task" \
  "$(cat "$SP/specN.md")" > "$SP/lN-qwen.log" 2>&1 < /dev/null &

nohup timeout 21600 opencode run -m opencode/muse-spark-1.3-contributor-free \
  --variant high --auto --dir "$WT" --title "srXXX-task" \
  "$(cat "$SP/specN.md")" > "$SP/lN-muse.log" 2>&1 < /dev/null &
```

- `nohup codex exec` needs `< /dev/null` or it exits immediately.
- `--dir` is always explicit for opencode; `--title` must be unique and
  greppable.
- Iterate in the **same** opencode session, which keeps context:
  `SID=$(opencode session list | awk '/srXXX-task/{print $1; exit}')`, then
  `opencode run --session "$SID"` with the same model and variant. `opencode
  session delete <id>` cleans up.
- `codex exec resume --last` continues the previous codex session; `-o <file>`
  writes its last message to a file.

## Waiting and killing

- Wait in the background. A run that is genuinely working may take hours.
  **Never kill on elapsed time.**
- **Kill only on stall**, when all three hold: the log has stopped growing,
  `git status` in the worktree is clean, and the process uses no CPU. Some
  opencode runs buffer their log for many minutes, so a static log alone is not
  a stall.
- Foreground `sleep` is blocked in the Claude Code harness. Wait on explicit
  PIDs with a backgrounded loop, for example
  `timeout N bash -c 'while kill -0 <pid> 2>/dev/null; do sleep 20; done'`.
  `pgrep -f 'codex exec'` matches the waiter's own command line, so a loop
  written that way never exits. On this shared login node scope any process
  check with `-U $(id -u)` or
  `ps -u "$(id -u)" -o pid,etime,pcpu,comm | awk '$4=="opencode"'`.
- **Never `pkill -f`**: it has matched and killed the orchestrator's own shell.
  Kill by PID.
- Always check the exit status. `124` (or `143` through a pipe) means the run
  was cut off, not that it produced nothing. Inspect the working tree and
  verify any partial result before accepting it; a log tail cannot prove success.
  `cmd | tail` reports `tail`'s status; use `PIPESTATUS`.

## Writing a spec that decides

These models follow explicit instructions faithfully and redesign whatever is
left open. Hand them the answer to type, not the problem to solve. Every spec
states:

1. **Decided values, not options**, and which alternatives were rejected and
   why.
2. **Owned file paths**, plus "touch nothing else". Before writing a path as
   new, check it does not already exist, and run
   `git log --oneline -- <owned paths>` so the spec is not written from a stale
   claim.
3. **What must NOT change, and why**: invariants, proven bytes, security
   fences, vendored or pinned files.
4. **EDIT vs REWRITE.** For a file that must survive, say "edit this file in
   place; do NOT rewrite it", name the file, and state the style contract. The
   diff on that file should be additive.
5. **"If you think an existing file must change beyond this spec, stop and say
   so."** A lane refusing a stale spec has saved landed work.
6. **Verification to run**, with baselines the orchestrator measured itself,
   and the requirement to report what the lane could **not** verify.
7. **Proof that each new check fails against broken input** and does not hang.
   A check that hangs instead of failing is a defect in the check.
8. **Do not commit. Never `git add -A`.**
9. When several lanes need the same facts, write **one fact sheet** and append
   it to every spec. For core-repository work it carries at least: the fast-tier
   command (`/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q`,
   with the pass/skip baseline you measured this session); never print the HF
   token, any Azure subscription or tenant ID, or any credential; exactly four
   Sortformer speaker slots; `max_asr_batch_rows = 2`; per-channel int8 on the
   ASR only, never the diarizer; `att_context [70, 13]`; read
   `docs/DECISIONS.md` before changing a default; no models, benchmarks or
   containers on the login node.

Verify every `file:line` you paste into a spec against the real file first.
These models copy bad citations straight through.

## Reviewing what comes back

- **Read the final file, never the lane's summary of it.**
- **Verify every `file:line` citation** in the lane's report.
- **Check `git diff --stat` against what you expect.** A large deletion count on
  a file you asked to extend means it rewrote instead. A one-line count
  mismatch is how a dropped trailing newline is caught.
- **Diff the inventory, not the count**: extract the assertion or check messages
  before and after and compare the sets. A rewritten checker once reported more
  checks while covering less.
- **Rerun the full verification yourself** in the main checkout. A lane's
  foreground timeout is not a pass, and a lane that ran only its own test file
  has more than once reported success over tests it broke.
- For any new check, **prove it fails against broken input**, with a mutation
  that compiles (typecheck it first), before trusting it green.
- Run the `reviewer` subagent after any non-trivial implementation, and
  `security-reviewer` before anything touching exposure, auth, credentials or
  ownership.
- Reject the bad artifact, keep the good ones. One bad file does not condemn a
  lane.

## Integrating

- `git merge laneN/topic` reports "Already up to date" because the lane never
  committed. That is expected. Copy the selected files into the main checkout,
  re-verify there, and commit there.
- **Never `git checkout <file>` inside a running lane's worktree**; it silently
  discards the lane's uncommitted work. Copy the file aside and `cp` it back.
- `git diff` piped to a patch and applied with `git apply` in the same worktree
  fails on every file, because the changes are already there. Generate in the
  lane worktree, apply in the main checkout.
- Remove finished worktrees and their branches once the work is integrated.

## Readiness state and check receipts: `.speechrelay/`

A lane's result is verified in the main checkout, and the check receipt is what
records that verification against a commit. Each repository has a tracked
manifest and an ignored receipt under `.speechrelay/`, read and written by its
own session doctor. The core repository and the five JavaScript repositories
use **different layouts on purpose**: each matches its own doctor, and unifying
them was rejected as churn (`docs/SESSION_PROMPT.md`, *Decisions already made*).

| | core (`dicon_serve`) | `speechrelay-control`, `-play`, `-www`, `-docs`, `-status` |
|---|---|---|
| doctor | `python scripts/session_doctor.py` | `node scripts/session-doctor.mjs` (`pnpm doctor`) |
| tracked manifest | `.speechrelay/repo.json`, validated against `.speechrelay/repo.schema.json` | `.speechrelay/manifest.json` (`schema: 1`), validated inside the doctor |
| declared checks | `checks`: name → argv list (`text_hygiene`, `governance_tests`) | `checks`: name → command string (`format`, `lint`, `typecheck`, `test`, `build`) |
| issue queue field | `central_issue_url` | `central_queue` |
| environment names | `environment` | `env` |
| receipt path (gitignored) | `.speechrelay/check-evidence.json`, one file, overwritten | `.speechrelay/state/evidence/<sha>.json`, one file per commit |
| receipt shape | `{"<check>": {"status": "pass"\|"fail"\|"unknown", "sha": "<sha>"}}` | `{"schema": 1, "sha": "<sha>", "checks": {"<check>": "pass"\|"fail"\|"unknown"}}` |
| write a receipt | `--write-evidence` (runs the declared checks) | `--write-evidence` (runs the declared checks) |

Both writers refuse a dirty tree, and both doctors report a receipt for any
other commit as stale rather than as a pass. A receipt certifies one checkout at
one commit; it is never shared state and never copied between repositories.

## Subagent models

All six agents in `dicon_serve/.claude/agents/` are `model: sonnet` (as of
2026-08-22; previously `inherit`, which ran every one of them on the
orchestrator's Opus and exhausted a spend limit mid-ticket). The orchestrator
can override per call through the `Agent` tool's `model` parameter. Spend the
upgrade on investigation where being wrong is expensive, not on routine work.

---

## Measured history

Dated records. They explain why the rules above exist. They are not current
instructions, and a model name in them is not a routing recommendation.

### 2026-09-05 — eight lanes, all landed

Eight lanes ran: seven on terra and one on muse-spark, and all landed. The
muse-spark lane made one exact 53-line documentation insertion with zero
unintended deletions: with a precise spec, the bounded tier performs. One lane
needed a fix in review: it silently dropped a trailing blank line in a file it
was told not to reformat, caught by `git diff --stat` (3 insertions / 2
deletions where 1/1 was expected). That was the second session in a row with
that exact failure.

### 2026-09-04 — muse-spark moved from 1.2 to 1.3

**muse-spark moved 1.2 -> 1.3 on 2026-09-04, by owner instruction, and 1.3 was
verified before the docs were switched — not assumed from the model listing.**
`opencode models` lists both `opencode/muse-spark-1.3-contributor-free` (free,
the one this project uses) and `opencode-go/muse-spark-1.3-contributor`. 1.3 was
smoke-tested on a throwaway git repo with an exact one-line substitution, which
it applied correctly and without collateral edits, and `--variant high` was
accepted unchanged. It then performed the repo-wide 1.2 -> 1.3 substitution in
this file, `CLAUDE.md` and `.claude/skills/delegating-lanes/SKILL.md` — 13
occurrences across 3 files, 13 insertions and 13 deletions, zero leftovers and
zero mangled strings, with the provider prefixes and the `high` variant left
intact. Every measured statement elsewhere in this file about muse-spark's past
behaviour refers to **1.2** and was deliberately left unrewritten.

The current opencode pairing (qwen for difficult work, muse-spark for bounded
work) was set by owner instruction on 2026-08-31. qwen was re-enabled that day
with a caution rather than a ban: on 2026-08-30 it exhausted the account balance
mid-lane (`Error: Insufficient balance`) and produced nothing, and it failed the
same way again on 2026-09-06. On 2026-08-30 three opencode runs started at once
and two died instantly with `database is locked`.

### 2026-08-25 — say "EDIT, do not REWRITE"

**`gpt-5.6-terra` replaced a documented 671-line file with 64 lines of minified
code.** Given the SR-040 ingress-tier spec, it did the Bicep and cloud-init work
well, then rewrote `scripts/check_deploy_assets.py` wholesale: 1-space indents,
semicolon-chained statements, one-letter names, list comprehensions used for
side effects. Every comment recording *which deployed defect each check exists
for* was destroyed — in this repo that documentation is the point.

Worse, it was a net **loss of security coverage** while reporting "23 checks,
exit 0" — more checks than the 22 it replaced. Silently dropped: the
`no secret reaches argv or a log line` assertion, `no template parameter carries
a credential value`, `compiled ARM carries the secret URL, no secret value`, the
`/etc/cloudflared` 0750/0640 mode-and-ownership check, the GID 2001 assertion,
and the `DICON_FORWARDED_ALLOW_IPS` proxy-trust check — the last of which the
spec listed under MUST NOT CHANGE. It also added a formatting-dependent
`s.count('natGateway: { id: nat.id }')==2` whose own regression proof stripped
the *wrong* occurrence, so the proof did not test what it claimed.

**A green exit code from a rewritten checker proves nothing.** The check count
went UP while coverage went DOWN, which is exactly the shape that survives a
glance at the summary.

The Bicep half of the same run was good. Reject the bad file, keep the rest —
do not throw away a whole lane for one bad artifact.

### 2026-08-23 — judge by progress, not the clock

Both CLIs were driven successfully on 2026-08-23 once specs were passed from a
file and launched in the background. Both failures that day came from a short
caller-side `timeout`, not from the models:

- `codex` was given a two-file documentation rewrite under `timeout 1800` and
  was killed at exactly 30 minutes having written **zero bytes**.
- `opencode` was given a trivial single-file insertion under `timeout 600` and
  was killed at exactly 10 minutes, likewise having written nothing.

In both cases the working tree was clean afterwards — no partial edits, nothing
to unwind — but the wall-clock was spent and the work still had to be redone.
In a later run the same `CLAUDE.md` section replacement landed at **t=105 s**.

Two further lessons from that day:

- **Stage large documentation work; do not hand it over in one shot.** The same
  spec split into "update file A", then "update file B" is two bounded jobs,
  each of which fails cheaply.
- **Prefer a Sonnet `.claude/agents/` subagent for prose that needs repo
  judgment.** `codex` is strongest at multi-file *code* implementation from a
  precise spec. Deciding which existing passages have become false is a Sonnet
  task — it has the repo context and it commits in stages.

### 2026-08-23 — the tier that gets skipped

**On 2026-08-23 an entire session ran without invoking `codex` or `opencode`
once.** Verified after the fact: no session files under `~/.codex` or
`~/.local/share/opencode` had been touched that day. Every piece of work went
to the orchestrator or to a Sonnet subagent. The session still shipped #61 and
most of #12, so the output was not wrong — it was simply paid for at a higher
rate than it needed to be.

Two ways it got skipped, both of which sound reasonable in the moment:

1. **"Verifying its output costs the same as writing it."** A subagent given an
   explicit instruction to delegate declined on exactly these grounds, arguing
   that the subtle part of its spec (an implicit Bicep `dependsOn` on
   `vmss.id`) was precisely what a weaker model would get wrong. That reasoning
   is correct *for the subtle part* and wrong for everything around it — the
   `vmssId` → `seedId` rename across three modules, the `@description`
   rewrites and the placeholder plumbing were pure typing. **Split the task
   instead of accepting the all-or-nothing framing.**
2. **Nobody reaches for it under time pressure.** With a build running and a
   comparison waiting, the orchestrator does the next small thing itself
   because that is the shortest path in the moment. Repeated a few times, the
   whole tier quietly disappears.

### 2026-08-22 — the first verified invocations

The CLIs were first verified working on the cluster login node on 2026-08-22.
The codex invocation recorded then used `--sandbox danger-full-access`; that
sandbox mode has since been blocked, and `workspace-write` is the only one
lanes use.

### Retired models

`deepseek-v4-flash` (`opencode-go/deepseek-v4-flash`) and `ox-alpha-free` are
**retired** and must no longer be used as the current opencode model. The
measurements below are kept as the record of what they did — do not delete.

**opencode / deepseek-v4-flash**, over two real tasks:

- Follows a detailed spec faithfully and **invents nothing** when the spec is
  complete. Good at "write this file with these contents".
- **Cannot audit.** It copied three wrong `file:line` citations straight out of
  a brief without noticing, because it has no way to check them. It catches
  none of your errors — only its own.
- **Mangled a comment mid-edit** and self-repaired only because the round
  happened to finish. A timeout would have left the tree broken.
- Dropped a trailing newline. Timed out once at 10 min with zero changes
  applied and needed re-invocation.
- **It correctly refused a wrong instruction once** — when a spec block did not
  match the file, it stopped rather than forcing the edit. That is worth
  something: a refusal from it usually means your brief is wrong.

**Therefore:**

1. **Verify every line number you hand it** against the real file first.
2. **Read the final file, never the model's summary of it.**
3. For a large `bash -euo pipefail` script with a `trap`, or anything where a
   half-applied edit is dangerous, have it produce the BLOCKS and apply them
   yourself.
4. Budget for a retry.
5. Forbid drive-by edits explicitly: "do not reformat, refactor or improve
   anything you were not asked to change; no new dependencies."

Per-session lane scorecards from the fourth session onward are in
`docs/SESSION_PROMPT.md` under *Lane lessons, measured*.
