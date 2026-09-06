# SpeechRelay core working agreement

This repository is the core service. Read `docs/DECISIONS.md` before changing a default and use the central queue: <https://github.com/adnan-azmat/speechrelay/issues>. At start, run `PATH=/home3/adnan/conda-envs/dicon-cpu/bin:$PATH python scripts/session_doctor.py --json --probe-github`, identify the `status:ready` issue and its owned paths, and announce it. On another host, activate any README-supported Python >=3.10 environment instead. At end, update the issue and any machine-readable state/check receipt required by that issue; do not invent completed measurements. The issues and receipts carry machine-readable state — what landed and what was verified. `docs/SESSION_PROMPT.md` is the one human bootstrap (`~/repos/SpeechRelay/session-kickoff.md` symlinks to it) and carries what an issue cannot: what is worth doing next, what the owner has decided, and the traps this repo has sprung. **Every session leaves it true and commits it** — rewrite its queue and baseline sections from what you measured yourself, add what you learned to its traps and lane lessons, and update its date. `tests/test_session_prompt.py` enforces only the mechanical half.

## Non-negotiable evidence and safety rules

- Preserve measured defaults: exactly four Sortformer speaker slots; `max_asr_batch_rows = 2`; per-channel int8 for ASR only; diarizer, RNNT decoder, and joint stay fp32; `att_context=[70, 13]`; full 12-second TS enrollment; architecture-specific x86 FBGEMM artifacts; no arm64 artifact; diarizer cadence `12:4`, `fifo_len=188`, right context 4, `min_active_s=1.0`, and FDDT fusion on.
- Capacity claims need >=120-second sessions, flat lag, and measured worker layout. Do not extrapolate or turn a short/proxy result into accuracy, capacity, RTF, or deployment evidence.
- No cloud resources, public exposure, network calls, sockets, credentials, or billable action without owner authorization. Never print tokens, credential contents, subscription IDs, tenant IDs, or environment values.
- Heavy checkpoint tests and benchmarks go through Slurm, never a shared login node. The fast tier remains deterministic and model/network/sleep-free.

## Roles: Opus decides, lanes type

Opus investigates, judges evidence, decides, reviews, verifies, commits, and integrates. It does not type implementation. Lanes type implementation from a decided spec and return working trees; they never commit.

## Routing table (exact)

- Hard tier, multi-file/security-critical/expensive-to-get-wrong: `codex exec -m gpt-5.6-terra --sandbox workspace-write --skip-git-repo-check -C <worktree> "$(cat spec.md)"`.
- Hard tier, parallel hard work, same tier as terra: `opencode run -m opencode-go/qwen3.8-max --variant medium "$(cat spec.md)"`.
- Bounded tier only, exact docs/config/boilerplate/bounded edits: `opencode run -m opencode/muse-spark-1.3-contributor-free --variant high "$(cat spec.md)"`.
- Provider prefixes are not interchangeable (`gpt-5.6-terra`, `opencode-go/qwen3.8-max`, `opencode/muse-spark-1.3-contributor-free`); variants are per-model (qwen `medium`, muse `high`). Stagger OpenCode launches (concurrent launches die with `database is locked`). `deepseek-v4-flash` and `ox-alpha-free` are retired and must not be used.
- Cluster/Slurm work goes only to Claude `general-purpose` subagents.
- Measured 2026-09-05: eight lanes ran (seven terra, one muse) and all landed; muse made one exact 53-line documentation insertion with zero unintended deletions.

## Lanes: isolation, count, network

- Run 3-6 independent lanes when work permits (eight only when independently specified), each in its own worktree, on disjoint files. Two agents in one file corrupts it.
- `--sandbox danger-full-access` is blocked; codex lanes use `--sandbox workspace-write`. `nohup codex exec` needs `< /dev/null` or it exits immediately.
- Lanes have no outbound network and cannot bind sockets; the orchestrator runs all network/socket verification.
- A foreground test timeout is not a pass; the orchestrator reruns it.

## Launch sample (full)

```bash
SP=<scratchpad>; WT=/home3/adnan/repos/SpeechRelay/wt-lane-x
git worktree add -b lane-x/topic "$WT" <base>

nohup timeout 21600 opencode run -m opencode/muse-spark-1.3-contributor-free \
  --variant high --auto --dir "$WT" --title "srXXX-task" \
  "$(cat $SP/spec.md)" > $SP/ox.log 2>&1 < /dev/null &

nohup timeout 21600 opencode run -m opencode-go/qwen3.8-max \
  --variant medium --auto --dir "$WT" --title "srXXX-task" \
  "$(cat $SP/spec.md)" > $SP/qwen.log 2>&1 < /dev/null &

nohup timeout 21600 codex exec -m gpt-5.6-terra \
  --sandbox workspace-write --skip-git-repo-check -C "$WT" \
  "$(cat $SP/spec.md)" > $SP/codex.log 2>&1 < /dev/null &
```

## Wait and kill

- Give background runs generous timeouts (hours) and wait in the background. Never kill on elapsed time.
- Kill only when ALL THREE hold: static log AND clean `git status` in the worktree AND no process CPU.
- Exit `124`, and `143` when piped, mean timeout/termination with no result, not success.
- Foreground `sleep` is blocked; wait with backgrounded `timeout N bash -c 'while pgrep -f <pattern>; do sleep 20; done'`. Never `pkill -f` (it kills unrelated sessions).

## Spec list (exact)

Every lane spec states: decided values and rejected alternatives; owned files plus touch-nothing-else; what MUST NOT change and why; EDIT vs REWRITE (`edit this file in place; do NOT rewrite it` plus the style contract); verification to run with the orchestrator baseline; proof that new checks fail on broken input and do not hang; no commit and no `git add -A` (a live `.env` sits untracked); the shared fact sheet (fast-tier command, never-print secrets, four speaker slots, `max_asr_batch_rows = 2`, int8/fp32 boundary, `att_context`, Slurm rule).

## Return, review, integrate

- Lanes return working trees and never commit. A merge saying `Already up to date` is expected; the orchestrator copies selected files into the main checkout, reverifies, and commits there. One agent commits at a time.
- Never `git checkout` a file inside a lane worktree; copy it aside and `cp` it back.
- Review reads the final file, never the lane summary; verifies every `file:line` citation; checks `git diff --stat` (large deletions on an extend task mean a rewrite); and reruns the full verification itself.
- Before typing, write the decided-spec checklist (issue/acceptance and falsification, owned paths, invariants, interfaces, tests, evidence required, owner action). If an item is undecided, stop for the owner. Make the smallest complete change; no drive-by formatting or refactors.
- Review asks: in owned paths, every invariant preserved, no cloud/network/secret behavior, acceptance and falsification met, focused negative test where relevant, exactly what was run stated. Reject mutable HEAD/test-count/deployment-status prose and claims without dated evidence. Do not commit/push unless the owner explicitly assigned that role.

## Writing: plain English, and comments that earn their place

- **Write plain, standard English.** In instructions, comments, commit messages,
  issue updates and customer-facing copy. No ornamental or cryptic phrasing, no
  padding. A reader who was not in the conversation should understand it.
- **Delete comments that restate what the code plainly does.** Keep and require
  comments that explain **why** a non-obvious choice was made — a constraint, a
  measurement, a bug that a naive change would reintroduce. Those are the most
  valuable text in this project and several actively prevent regressions.
- Prefer reuse and small modules over repetition. Do not add a second way to do
  something that already has one.
