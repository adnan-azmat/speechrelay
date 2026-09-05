# Backlog — the queue lives in GitHub Issues

**The ticket queue is [GitHub Issues](https://github.com/adnan-azmat/speechrelay/issues)
in `adnan-azmat/speechrelay`, and it is the sole authority for live work
status.** This file is navigation only. It carries no task list, no checkboxes,
and no mutable status.

## Where things live

- **What to work on:** `gh issue list --label P0 --state open`, worked top-down
  within priority. One ticket at a time; say which issue you are taking before
  writing code, and close it as part of the work.
- **Order and rationale:** [`ROADMAP.md`](ROADMAP.md) owns sequencing and
  durable reasoning — not live checkboxes.
- **Stable evidence (read before changing a default):**
  [`DECISIONS.md`](DECISIONS.md) (what was tried, with evidence),
  [`AZURE_VALIDATION.md`](AZURE_VALIDATION.md) (the benchmark record,
  §§24–26 for the current four-session ceiling),
  [`OPEN_ITEMS.md`](OPEN_ITEMS.md) (measured limits and honest edges),
  [`GO_LIVE.md`](GO_LIVE.md) (the playground runbook).
- **Session workflow:** [`HANDOFF.md`](HANDOFF.md) describes how a session
  starts (doctor + queue + take a ready issue) and how it hands off (through
  the issue, plus a machine-readable state/check receipt).

## Label and status rules

- Exactly one priority label and one workflow label per issue:
  `status:ready`, `status:in-progress`, `status:review`, or `status:blocked`.
- Add applicable `repo:*` labels; retain useful existing epic labels.
- `needs-owner` is an additional blocker label, not a second workflow. Every
  such issue states the exact action, required permission, spending ceiling if
  relevant, safe credential channel, and the evidence that unblocks it.
- Keep sibling issue trackers disabled. Do not add Linear, a second backlog,
  or a manually synchronized project board.

## Retired index

The former SR-number-to-issue index was removed from this file under
[#84](https://github.com/adnan-azmat/speechrelay/issues/84) because it
duplicated mutable status the issues already own. It remains recoverable from
git history (`git log --follow -- docs/BACKLOG.md`). Live work is discoverable
only by GitHub issue/title/search.
