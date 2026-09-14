---
name: delegating-lanes
description: Use when handing work to codex/opencode CLI models or .claude/agents subagents in this repo - covers worktree isolation, writing specs that decide, the stall-not-elapsed kill rule, and verifying what came back. Invoke before launching any delegated lane.
---

# Delegating lanes

The expensive model does the thinking and the reviewing; the cheap models do the
typing. **Hand them the answer to type, not the problem to solve.**

Read [`docs/DELEGATION.md`](../../../docs/DELEGATION.md) before the first lane in
a session. It is the one authority for current models, exact launch commands
and lane rules across all six repositories, so nothing here repeats it. Work
through its sections in order:

1. *Which model gets the work* — pick the tier by task shape.
2. *Isolation* — one worktree per lane, disjoint owned paths.
3. *Writing a spec that decides* — the checklist every spec meets.
4. *Launching* and *Waiting and killing* — background, hours of timeout, kill
   only on stall.
5. *Reviewing what comes back* and *Integrating* — read the final file, rerun
   verification yourself, commit from the main checkout.

The repository's own safety rules in `AGENTS.md` still apply to every lane.
