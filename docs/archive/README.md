# Archive

Files here are historical records, kept byte-for-byte so their evidence and
recovery information survive. None of them describes current state or gives a
current instruction. Relative links inside them resolve against the directory
they were written in, not this one.

Where things live now: work status is the
[issue queue](https://github.com/adnan-azmat/speechrelay/issues); sequencing is
[`../ROADMAP.md`](../ROADMAP.md); the session bootstrap is
[`../SESSION_PROMPT.md`](../SESSION_PROMPT.md); decisions are
[`../DECISIONS.md`](../DECISIONS.md); lane routing is
[`../DELEGATION.md`](../DELEGATION.md).

## Session and planning prompts from the product root

These sat untracked at `~/repos/SpeechRelay/`, outside every repository, until
2026-09-14. The date is the file's last modification time before it moved.

| file | last modified | what it was | why it is archived |
| --- | --- | --- | --- |
| `planning-session-prompt.md` | 2026-09-05 | The brief for the planning session that produced the roadmap. | Its output is `ROADMAP.md`. |
| `codex-proposed-plan.md` | 2026-09-05 | The roadmap as first drafted, with `N01`–`N20` aliases before issues were filed. | `ROADMAP.md` is the filed version with real issue numbers. Kept for the alias names, which the two phase-1 prompts below still use. |
| `next-session-prompt.md` | 2026-09-05 | The third session's hand-written handoff: state, baselines, go-live plan, Azure traps. | Replaced by `SESSION_PROMPT.md`. Its still-true Azure and logging traps were copied into `.claude/skills/azure-proof-deploy/SKILL.md` on 2026-09-14; the rest is in `DECISIONS.md`, `GO_LIVE.md` and `DEPLOYMENT.md`. Its SHAs, baselines and costs are that day's figures, not current ones. |
| `foundation-implementation-prompt.md` | 2026-09-06 | The brief for implementing phase 1 (N01–N04). | Done under #84–#86. Its lane working model became the agreements and now lives in `DELEGATION.md`. |
| `continue-phase1-prompt.md` | 2026-09-06 | The resume prompt after that session was cut off. | Its remaining steps (commit sibling work, rename the default branch to `main`, close out the tracker) are done. |

## Recovery record

`pruned-branches-20260831.txt` lists the local branches deleted on 2026-08-31
with the commit each one pointed at. Recreate any of them with
`git branch <name> <sha>` in the repository named above it.
