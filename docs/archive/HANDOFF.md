# SpeechRelay — session boundary

This file defines the boundary between sessions: how a session starts, and how
it hands off. It carries no mutable status of its own.

**Status authority:** [GitHub Issues](https://github.com/adnan-azmat/speechrelay/issues)
in `adnan-azmat/speechrelay` owns all live work status. Sequencing and durable
rationale live in [`ROADMAP.md`](ROADMAP.md). Settled reasoning lives in
[`DECISIONS.md`](DECISIONS.md), measured limits in
[`OPEN_ITEMS.md`](OPEN_ITEMS.md), the benchmark record in
[`AZURE_VALIDATION.md`](AZURE_VALIDATION.md). Historical deployment evidence
found in those files is a record of what was measured — it is not a live
health check, and this file repeats none of it: no test counts, no HEAD
pointer, no deployment health, no task checklist.

## Session start

Begin every session with the same reproducible sequence, and report what each
step found rather than assuming it:

1. **Doctor.** Establish verified repo state first: dirty working tree,
   worktrees, actual branch, tool availability, and environment-variable
   presence (never values). Missing network reports unknown/stale, never
   success. (Portable entrypoint and read-only doctor:
   [#85](https://github.com/adnan-azmat/speechrelay/issues/85).)
2. **Queue.** Read the central queue (`gh issue list`, top-down within
   priority) and the applicable evidence files above — never a stale summary.
3. **Take a ready issue.** Say which issue you are taking before writing code.
   One ticket at a time, on disjoint owned paths; when blocked, record the
   blocker on the issue and continue another ready issue rather than bypassing
   a gate.

## Session end

Hand off through the issue, not through a rewritten summary file:

1. Record on the issue itself: branch/worktree, base and head SHAs, the actual
   checks run and their outcomes, remaining work, and the next safe command.
   “Not run” must remain distinct from “passed.”
2. Attach a machine-readable state/check receipt to the handoff (source SHA,
   commands, gate outcomes) so the next session — or the orchestrator's
   verification — can re-run acceptance checks without reconstructing context.
3. Leave the working tree in a reviewable state: implementation lanes return
   changes and verification evidence, never a merge; only the orchestrator
   reviews, re-runs verification, and integrates.
