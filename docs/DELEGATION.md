# Delegating work to other CLI models

Verified working on the cluster login node **2026-08-22**. This exists so a
later session does not re-derive the invocations, and does not over-spend a
large model on mechanical work.

Everything here is a **local CLI on this login node**. None of it needs a
billable cloud resource. Running these is not compute-heavy — they call a
hosted API — so they are safe on a login node, but **anything they RUN**
(tests, builds, containers) obeys the usual rule: fast tier only, everything
heavier through `slurm/`.

---

## Which model for what

| work | who |
|---|---|
| Investigation, judging evidence, deciding, reviewing, verifying, committing, merging | the orchestrator (Opus) — never delegated |
| Difficult or long work: multi-file implementation from a spec, security-critical or vendored files, anything where a wrong answer is expensive | `codex -m gpt-5.6-terra`, or `opencode -m opencode-go/qwen3.8-max --variant medium` |
| Medium or easy work: new files against a precise spec, applying exact text, bounded single-file edits, config, boilerplate | `opencode -m opencode/muse-spark-1.3-contributor-free --variant high` |
| Cluster/Slurm work | a Claude `general-purpose` subagent — codex cannot submit Slurm jobs (`workspace-write` blocks the controller) |

**Capability order for delegated work is `terra` ≈ `qwen3.8-max` > `sonnet` > `muse-spark`.**
Match the model to the DIFFICULTY of the task, not to habit. `muse-spark` gets
easy/medium work only — if a task needs judgment about this repo's invariants, it
is a Sonnet, terra or qwen task. The orchestrator still does the thinking and the
reviewing; what changes is that the typing tier now has four rungs, and picking
the bottom rung for a hard task wastes more time in correction than it saves.

**Parallelize by default.** Independent tasks on DISJOINT file sets should run at
the same time, not in sequence — a long build, a docs write-up and an unrelated
implementation are three concurrent jobs, not three turns. The constraint is
correctness, not politeness: two agents in the same file corrupts it, and only
one agent commits at a time (explicit paths, never `git add -A`). If the work is
genuinely serial — build, compare, diagnose, rebuild — say so rather than
pretending to parallelize.

---

## opencode — `opencode-go/qwen3.8-max` and `opencode/muse-spark-1.3-contributor-free`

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

Current opencode models (owner instruction 2026-08-31):
`opencode-go/qwen3.8-max --variant medium` for difficult/long work and
`opencode/muse-spark-1.3-contributor-free --variant high` for medium/easy
work. The provider prefixes are NOT interchangeable — qwen lives under
`opencode-go/` and muse-spark lives under `opencode/` (`opencode models` is
the authority). Variant values are per-model and NOT interchangeable:
`qwen3.8-max` takes `medium`, `muse-spark-1.3-contributor-free` takes `high`.
`--variant max` was a deepseek-era value and is not a valid variant for either
current model.

```bash
REPO=/home3/adnan/repos/SpeechRelay/dicon_serve
# difficult/long work — qwen takes --variant medium
timeout 7200 opencode run \
  -m opencode-go/qwen3.8-max \
  --variant medium \
  --auto \
  --dir "$REPO" \
  --title "sr0xx-<stage>" \
  "<the full spec>" 2>&1 | tail -40

# medium/easy work — muse-spark takes --variant high
timeout 7200 opencode run \
  -m opencode/muse-spark-1.3-contributor-free \
  --variant high \
  --auto \
  --dir "$REPO" \
  --title "sr0xx-<stage>" \
  "<the full spec>" 2>&1 | tail -40
```

- `--variant medium` (qwen) / `--variant high` (muse-spark) = per-model
  reasoning effort. `--auto` auto-approves tools.
- `--dir` always explicit. `--title` must be unique and greppable.
- **Iterate in the SAME session** — this is the point, it keeps context:

```bash
SID=$(opencode session list | awk '/sr0xx-<stage>/{print $1; exit}')
# resume with the same model/variant you started with
timeout 7200 opencode run --session "$SID" \
  -m opencode-go/qwen3.8-max --variant medium --auto --dir "$REPO" \
  "Your X has these problems: ... Fix only those." 2>&1 | tail -40
# or for muse-spark:
timeout 7200 opencode run --session "$SID" \
  -m opencode/muse-spark-1.3-contributor-free --variant high --auto --dir "$REPO" \
  "Your X has these problems: ... Fix only those." 2>&1 | tail -40
```

`opencode session list` shows ids; `opencode session delete <id>` cleans up.

## codex — `gpt-5.6-terra`

```bash
timeout 7200 codex exec \
  -m gpt-5.6-terra \
  --sandbox danger-full-access \
  --skip-git-repo-check \
  -C /home3/adnan/repos/SpeechRelay/dicon_serve \
  "<the full spec>" 2>&1 | tail -60
```

- `--sandbox danger-full-access` gives it real tool access; drop to
  `workspace-write` if it only needs to edit files.
- `codex exec resume --last` continues the previous session.
- `-o <file>` writes the last message to a file, useful for long reports.

---

## Running them so they finish — the pattern verified 2026-08-23

Both CLIs were driven successfully this way on 2026-08-23. Both failures that
day came from a short caller-side `timeout`, not from the models.

Put the spec in a **file** and `cat` it in rather than inlining a long quoted
string, and put any text they must reproduce in its own file with an explicit
instruction to copy it **verbatim**. Then launch in the background with a
generous ceiling:

```bash
SP=/tmp/.../scratchpad          # spec and log live here, never in the repo
REPO=/home3/adnan/repos/SpeechRelay/dicon_serve

# opencode — medium/easy: muse-spark --variant high
nohup timeout 7200 opencode run -m opencode/muse-spark-1.3-contributor-free \
  --variant high --auto --dir "$REPO" --title "sr0xx-<stage>" \
  "$(cat "$SP/spec.md")" > "$SP/oc.log" 2>&1 &
# opencode — difficult/long: qwen --variant medium (stagger launches by a
# couple seconds; three at once on 2026-08-30 died with "database is locked")
# nohup timeout 7200 opencode run -m opencode-go/qwen3.8-max --variant medium
# --auto --dir "$REPO" --title "sr0xx-<stage>" "$(cat "$SP/spec.md")" >
# "$SP/qwen.log" 2>&1 &

# codex — multi-file implementation from a written spec
nohup timeout 7200 codex exec -m gpt-5.6-terra \
  --sandbox danger-full-access --skip-git-repo-check -C "$REPO" \
  "$(cat "$SP/spec.md")" > "$SP/codex.log" 2>&1 &
```

Then decide whether to keep waiting by watching the log grow and the tree
change — never by elapsed time:

```bash
for i in $(seq 1 40); do
  s=$(stat -c%s "$SP/oc.log" 2>/dev/null || echo 0)
  d=$(git status --porcelain | wc -l)
  echo "t=$((i*15))s log=${s}B changed=$d"
  [ "$d" -gt 0 ] && { echo "edit landed"; break; }
  sleep 15
done
```

A log whose byte count has stopped moving while `git status` stays clean is
stalled — kill that one. A log still growing is working, however long it has
been running. Measured: the `CLAUDE.md` section replacement landed at
**t=105 s**, and the same task had earlier been killed at 600 s by a short
timeout having written nothing at all.

Afterwards always `git diff` and **read the final file**. Never accept the
model's own summary of what it changed.

## Say "EDIT, do not REWRITE" — measured 2026-08-25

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

**Therefore, when a file must survive rather than be regenerated:**

- Say **"EDIT this file in place; do NOT rewrite it"**, and name the file.
- State the style contract explicitly — this repo's checkers and tests are
  heavily commented on purpose, and terseness is a defect here, not a virtue.
- Require the diff to be **additive**: `git diff --stat` on that file should show
  few deletions. A large deletion count on a file you asked to extend is the
  signal.
- **Diff the check inventory, not the check count.** Extract the assertion
  messages before and after and compare the sets.

The Bicep half of the same run was good. Reject the bad file, keep the rest —
do not throw away a whole lane for one bad artifact.

## Retired models — measured history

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

---

## Judge by progress, not the clock — measured 2026-08-23

**Judge a delegated CLI run by PROGRESS, not by the clock — measured
2026-08-23.** Two runs were lost that day to a caller-side timeout, not to the
models:

- `codex` was given a two-file documentation rewrite under `timeout 1800` and
  was killed at exactly 30 minutes having written **zero bytes**.
- `opencode` was given a trivial single-file insertion under `timeout 600` and
  was killed at exactly 10 minutes, likewise having written nothing.

In both cases the working tree was clean afterwards — no partial edits, nothing
to unwind — but the wall-clock was spent and the work still had to be redone.

**A run that is genuinely working may legitimately take longer than 30
minutes. That is fine; do not kill it.** What is not fine is waiting on a run
that has stopped doing anything. So:

- Give these CLIs a **generous** timeout (hours, not minutes), and run them in
  the background rather than blocking a turn on them.
- Decide whether to keep waiting by **checking for progress**: is the output
  file still growing, and has anything in the working tree changed? A stalled
  run shows a byte count that does not move and a clean `git status`.
- Kill on **stall**, never on elapsed time alone.
- Always check the exit status. `124` (or `143` once it has been through a
  pipe) means the run produced nothing — which looks identical to success if
  you only read the tail of its output.

Two further lessons about which model to hand what:

- **Stage large documentation work; do not hand it over in one shot.** The same
  spec split into "update file A", then "update file B" is two bounded jobs,
  each of which fails cheaply.
- **Prefer a Sonnet `.claude/agents/` subagent for prose that needs repo
  judgment.** `codex` is strongest at multi-file *code* implementation from a
  precise spec. Deciding which existing passages have become false is a Sonnet
  task — it has the repo context and it commits in stages.

## The tier that gets skipped — measured 2026-08-23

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

**The rule this produced: name the specific files or edits that go to the cheap
model.** A brief that says "delegate downward" in the abstract does not get
followed — today's did not. If the work genuinely cannot be split, that belongs
in the agent's report as a decision with a reason, never as a silent omission.

## Facts to paste in, because these models cannot know them

- Fast tier: `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q`
  → **291 passed / 13 skipped** on a login node. On a 2-vCPU GitHub runner it is
  **289 / 15** — both correct; the runner exposes two SMT siblings of one core,
  so two `tests/test_cpuset.py` tests self-skip.
- **Never print** the HF token, any Azure subscription or tenant ID, or any
  credential value.
- Sortformer has exactly **4** speaker slots. `max_asr_batch_rows = 2`. Keep
  int8; never quantize the diarizer. `att_context` stays `[70, 13]`.
- Read `docs/DECISIONS.md` before changing any configuration default.
- **Do not run models, benchmarks or containers on the login node.** Use
  `slurm/`.
- Commit only when asked; the working tree is the deliverable.

---

## Subagent models

All six agents in `.claude/agents/` are `model: sonnet` as of 2026-08-22
(previously `inherit`, which silently ran every one of them on the
orchestrator's Opus and is what exhausted a spend limit mid-ticket).

The orchestrator can still override per call — the `Agent` tool takes a `model`
parameter that beats the frontmatter. Spend the upgrade deliberately, on
investigation where being wrong is expensive, not on routine work. For
reference, the investigation that found the `crun` + one-intermediate-id
`--uidmap` route to uid 1000 — overturning six files that called it impossible —
was worth a large model. Writing a workflow file was not.
