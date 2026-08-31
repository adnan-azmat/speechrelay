---
name: delegating-lanes
description: Use when handing work to codex/opencode CLI models or .claude/agents subagents in this repo - covers worktree isolation, writing specs that decide, the stall-not-elapsed kill rule, and verifying what came back. Invoke before launching any delegated lane.
---

# Delegating lanes in dicon_serve

The expensive model does the thinking and the reviewing; the cheap models do the
typing. **Hand them the answer to type, not the problem to solve.**

Full measured history: `docs/DELEGATION.md`. Read it before your first lane in a
session. This skill is the checklist.

## Pick the model by difficulty

| work | who |
|---|---|
| Investigation, judging evidence, deciding, reviewing, verifying, committing, merging | the orchestrator (Opus) — never delegated |
| Difficult or long work: multi-file implementation from a spec, security-critical or vendored files, anything where a wrong answer is expensive | `codex -m gpt-5.6-terra`, or `opencode -m opencode-go/qwen3.8-max --variant medium` |
| Medium or easy work: new files against a precise spec, applying exact text, bounded single-file edits, config, boilerplate | `opencode -m opencode/muse-spark-1.2-contributor-free --variant high` |
| Cluster/Slurm work | a Claude `general-purpose` subagent — codex cannot submit Slurm jobs (`workspace-write` blocks the controller) |

`deepseek-v4-flash` and `ox-alpha-free` are **retired**.

**Current opencode models, by owner instruction (2026-08-31):
`opencode-go/qwen3.8-max --variant medium` for difficult/long work and
`opencode/muse-spark-1.2-contributor-free --variant high` for medium/easy
work.** The provider prefixes are NOT interchangeable — qwen lives under
`opencode-go/` and muse-spark lives under `opencode/` (`opencode models` is
the authority). Variant values are per-model and NOT interchangeable:
`qwen3.8-max` takes `medium`, `muse-spark-1.2-contributor-free` takes `high`
(and `--variant max` was a deepseek-era value that is not valid for either
current model). `qwen3.8-max` is RE-ENABLED for difficult/long work by owner
decision 2026-08-31; it carries a caution, not a ban: on 2026-08-30 it
exhausted the account balance mid-lane (`Error: Insufficient balance`) and
produced nothing, which looks identical to success if you only read the tail
of a log. So always check exit status and `git status` in the worktree, and if
it dies on balance, fall back to `codex -m gpt-5.6-terra` rather than
retrying.

**Stagger opencode launches.** Three started at once on 2026-08-30 and two died
instantly with `database is locked`.

## Isolate every lane in its own worktree

```bash
git worktree add -b lane-x/topic /home3/adnan/repos/SpeechRelay/wt-lane-x perf/engine-efficiency
# ... lane runs ...
git merge --no-ff lane-x/topic && git worktree remove /home3/adnan/repos/SpeechRelay/wt-lane-x
```

Parallel lanes are fine and encouraged — **on disjoint file sets**. Two agents in
one file corrupts it. Name the owned paths in every spec. Only one agent commits
at a time, and **never `git add -A`**: a live Cloudflare token sits in an
untracked `.env`.

## Write a spec that decides

These models follow explicit instructions faithfully and **redesign whatever you
leave open**. A spec must state:

1. The design, as decided values — not options.
2. **Owned file paths**, and an explicit "touch nothing else".
3. What must **NOT** change, and why (invariants, proven bytes, security fences).
4. **EDIT vs REWRITE.** If a file must survive rather than be regenerated, say
   *"edit this file in place; do NOT rewrite it"* and state the style contract.
   Measured 2026-08-25: terra replaced a documented 671-line checker with 64
   lines of minified code and silently dropped six security checks while
   reporting a HIGHER check count.
5. The verification to run, and the requirement to report what it did **not**
   verify.
6. **Do not commit** — the working tree is the deliverable.

Verify every `file:line` before you paste it in. They copy bad citations
straight through.

## Launch in the background, with hours of timeout

```bash
SP=<scratchpad>; WT=/home3/adnan/repos/SpeechRelay/wt-lane-x

nohup timeout 21600 opencode run -m opencode/muse-spark-1.2-contributor-free \
  --variant high --auto --dir "$WT" --title "srXXX-task" \
  "$(cat $SP/spec.md)" > $SP/ox.log 2>&1 < /dev/null &

nohup timeout 21600 opencode run -m opencode-go/qwen3.8-max \
  --variant medium --auto --dir "$WT" --title "srXXX-task" \
  "$(cat $SP/spec.md)" > $SP/qwen.log 2>&1 < /dev/null &

# `--sandbox danger-full-access` is BLOCKED; `workspace-write` passes.
# `nohup codex exec` needs `< /dev/null` or it exits immediately.
# A codex lane writing to a SECOND repo must declare it:
#   -c 'sandbox_workspace_write.writable_roots=["/abs/path"]'
nohup timeout 21600 codex exec -m gpt-5.6-terra \
  --sandbox workspace-write --skip-git-repo-check -C "$WT" \
  "$(cat $SP/spec.md)" > $SP/codex.log 2>&1 < /dev/null &
```

A 2–3 hour run is fine. **Never kill on elapsed time.**

## Kill only on stall

Stall means all three at once: log not growing **and** clean `git status` in the
worktree **and** no process CPU.

`ox` buffers its log for many minutes — a static log alone is not a stall.

```bash
ps -eo pid,etime,pcpu,comm | awk '$4=="opencode"'   # never pgrep -f: it matches itself
```

Always check exit status. `124` (or `143` through a pipe) means it produced
nothing, which looks identical to success if you only read the tail.

## Verify what came back — this is not optional

- **Read the final file. Never the model's summary of it.**
- **Run the verification yourself.** Do not believe a commit message or a
  reported test count.
- On a file you asked to EXTEND, check `git diff --stat`. A large deletion count
  is the signal it rewrote instead.
- Diff the **inventory**, not the count: extract assertion or check messages
  before and after and compare the sets.
- For any new check, **prove it fails against broken input** before trusting it
  green. #31's four real defects survived 20 offline checks, and one of those
  checks actively enforced a defect.
- Run `reviewer` after any non-trivial implementation, and `security-reviewer`
  before anything touching exposure, auth or secrets.

Reject the bad artifact, keep the good ones. One bad file does not condemn a lane.
