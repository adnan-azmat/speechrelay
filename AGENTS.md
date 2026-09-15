# SpeechRelay core working agreement

This repository is the core service. Read `docs/DECISIONS.md` before changing a default and use the central queue: <https://github.com/adnan-azmat/speechrelay/issues>, where this repository's work carries the `repo:speechrelay` label (`gh issue list -R adnan-azmat/speechrelay --label repo:speechrelay --label status:ready`). The five sibling repositories file their work in the same queue under their own `repo:*` labels. At start, run `PATH=/home3/adnan/conda-envs/dicon-cpu/bin:$PATH python scripts/session_doctor.py --json --probe-github`, identify the `status:ready` issue and its owned paths, and announce it. On another host, activate any README-supported Python >=3.10 environment instead. At end, update the issue and any machine-readable state/check receipt required by that issue; do not invent completed measurements. The issues and receipts carry machine-readable state — what landed and what was verified. `docs/SESSION_PROMPT.md` is the one human bootstrap (`~/repos/SpeechRelay/session-kickoff.md` symlinks to it) and carries what an issue cannot: what is worth doing next, what the owner has decided, and the traps this repo has sprung. **Every session leaves it true and commits it** — rewrite its queue and baseline sections from what you measured yourself, add what you learned to its traps and lane lessons, and update its date. `tests/test_session_prompt.py` enforces only the mechanical half.

## Reusable session workflow

Every session started with the reusable kickoff follows the
[session cycle in docs/SESSION_PROMPT.md](docs/SESSION_PROMPT.md#repeatable-session-cycle),
including sessions whose implementation is entirely in a sibling repository.
The owner reuses one prompt; the orchestrator maintains the handoff itself.
"Orchestrator" means whichever coding agent is running the session, not a
specific model or product. Read the Markdown explicitly if the tool does not
automatically load AGENTS.md. No prior chat, private memory, provider-specific
skill, subagent tool or model is required; use the portability rules in
docs/DELEGATION.md when a named tool or lane is unavailable.
Read the current handoff and live issues, complete the session's scoped tasks,
then check what would block the next session. The handoff names 2 to 5 tasks
for the next session, depending on their size (owner, 2026-09-15). Once the
work is done, and before the final handoff, ask only necessary owner questions,
each with a recommended option, rationale and the issue it unblocks. Record
answers in docs/DECISIONS.md and the affected issue, then refresh and commit the
handoff. An unanswered question stays pending; a recommendation is not consent.
Save progress even if the owner cannot answer.

The owner has assigned the orchestrator local review, verification and commit
of completed scoped work and its handoff, and (owner, 2026-09-15) pushing
those reviewed commits to `main` in the six repositories, then confirming CI;
see docs/DECISIONS.md. This does not grant deployment of cloud resources,
public exposure, legal publication or spending authority. Respect
existing specific approvals and platform permissions; report any persistence
failure instead of claiming the next session can see unavailable work.

## Non-negotiable evidence and safety rules

- Preserve measured defaults: exactly four Sortformer speaker slots; `max_asr_batch_rows = 2`; per-channel int8 for ASR only; diarizer, RNNT decoder, and joint stay fp32; `att_context=[70, 13]`; full 12-second TS enrollment; architecture-specific x86 FBGEMM artifacts; no arm64 artifact; diarizer cadence `12:4`, `fifo_len=188`, right context 4, `min_active_s=1.0`, and FDDT fusion on.
- Capacity claims need >=120-second sessions, flat lag, and measured worker layout. Do not extrapolate or turn a short/proxy result into accuracy, capacity, RTF, or deployment evidence.
- No cloud resources, public exposure, network calls, sockets, credentials, or billable action without owner authorization. Never print tokens, credential contents, subscription IDs, tenant IDs, or environment values.
- Heavy checkpoint tests and benchmarks go through Slurm, never a shared login node. The fast tier remains deterministic and model/network/sleep-free.
- Never `git add -A`: a live `.env` sits untracked. Stage explicit paths.

## Roles and the review standard

The orchestrator investigates, judges evidence, decides, reviews, verifies, commits, and integrates. Implementation may be delegated; delegated implementers do not commit. In a single-agent session the orchestrator may implement, then perform a separate review and verification pass before committing. One agent commits at a time, and nobody commits or pushes unless the owner assigned that role.

- Before typing, write the decided-spec checklist (issue/acceptance and falsification, owned paths, invariants, interfaces, tests, evidence required, owner action). Resolve routine implementation choices within the accepted scope yourself. If a material product decision or required authority is missing, stop only the dependent work, prepare a recommendation and continue independent work. Make the smallest complete change; no drive-by formatting or refactors.
- Review asks: in owned paths, every invariant preserved, no cloud/network/secret behavior, acceptance and falsification met, focused negative test where relevant, exactly what was run stated. Review reads the final file, never a summary, and reruns the verification itself. Reject mutable HEAD/test-count/deployment-status prose and claims without dated evidence.

## Delegating to other CLI models

Routing, launch commands, worktree isolation, and the wait/kill and review rules for codex and opencode lanes live in one place for all six repositories: [`docs/DELEGATION.md`](docs/DELEGATION.md). Read it before launching a lane. It adds lane mechanics on top of this file and never relaxes a rule above.

## Commands

| command | proves |
|---|---|
| `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q` | the fast tier (deterministic, model-free) |
| `ruff check .` and `ruff format --check .` | lint and formatting (two named exclusions in `pyproject.toml`) |
| `python scripts/check_text_hygiene.py --base <sha> --head HEAD` | changed-file hygiene: final newline, trailing whitespace, tab indentation, Ruff on changed Python; never rewrites |
| `python -m pytest tests/test_session_doctor.py tests/test_check_text_hygiene.py tests/test_session_prompt.py -q` | the governance tests CI runs in its own job |
| `python scripts/check_deploy_assets.py` | offline deploy-asset checks (needs `az` with Bicep, and `cloudflared`) |
| `python scripts/session_doctor.py --json --probe-github` | read-only readiness report; anything it cannot verify is unknown or stale, never success |

`.speechrelay/repo.json` is the tracked manifest the doctor validates. `python scripts/session_doctor.py --write-evidence` records a check receipt in the gitignored `.speechrelay/check-evidence.json`; it refuses a dirty tree. The five JavaScript repositories use a different manifest and receipt layout on purpose; `docs/DELEGATION.md` has the mapping.

## Claude Code

`CLAUDE.md` is a symlink to this file, so there is one agreement. Claude Code additionally reads `.claude/agents/` (subagents: `implementer`, `investigator`, `reviewer`, `security-reviewer`, `benchmark-reviewer`, `docs-handoff`; reviews are read-only) and `.claude/skills/` (`delegating-lanes`, `azure-proof-deploy`, and the vendored Neon skills). Other agents can read those files as plain Markdown.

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
- **Test what matters** (owner, 2026-09-15). Add tests for real behaviour and
  real failure modes, not for every line. Keep them neither verbose nor too
  narrow, and do not restate what another test or a framework guarantee already
  covers. Code and tests are concise, correct, clean and easy to read, with no
  bloat.
