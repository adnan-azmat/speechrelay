# SpeechRelay — strategic planning session

You are planning the path from "a working prototype with real measurements" to
"a production-grade product." **This session produces a PLAN, not code.** Write
no implementation. Change no configuration. Your entire output is a decision
document and a ticket set that other agents will execute.

Everything you plan will be implemented by **Claude Code sessions**, one session
at a time, by an Opus orchestrator that delegates typing to `codex` and
`opencode` lanes running in git worktrees. Plan for that executor: work must
arrive as self-contained tickets with acceptance criteria that a fresh agent
with no memory of this conversation can pick up and finish.

---

## 1. What SpeechRelay is

A **CPU-only streaming speech-AI service** being turned into a commercial API at
`speechrelay.online`. It does two things off-the-shelf ASR APIs mostly don't:

* **Multi-talker (MT)** — separating simultaneous speakers out of one mixed stream.
* **Target-speaker (TS)** — transcribing only an enrolled voice, ignoring everyone else.

Pipeline: streaming Sortformer diarizer (fp32, 4 speaker slots) → STNO masks →
DiCoN encoder + RNNT ASR (dynamic per-channel int8), fed in 320 ms chunks behind
a FastAPI/WebSocket service.

**Business shape, already decided by the owner — do not re-litigate:**

* Day one is **the playground only**, registration-gated. Not the dashboard, not
  the paid API.
* Hosting is **Vercel + Neon**; Azure runs only the inference workers.
* Budget ceiling **~$500/month**. The worker VM costs ~$0.63/hr.
* **The owner starts and stops the inference VM BY HAND.** No scheduler, no
  Azure credential in the control plane.
* Free tier: **one hour per account, once**, OAuth only.
* Provisional price **$0.90/audio-hour**, published as *planned*.
* Sole trader trading as "Speech Relay".
* **Never train on customer data. No unmeasured number is ever published.**

---

## 2. The estate you are planning for

**Six separate GitHub repositories**, no monorepo, no cross-repo tooling:

| repo | role | branch |
|---|---|---|
| `speechrelay` (local dir `dicon_serve`) | the inference worker, Azure deploy, the model | default branch is **`perf/engine-efficiency`** |
| `speechrelay-control` | control plane, API keys, quota, metering | `main` |
| `speechrelay-play` | the playground UI | `main` |
| `speechrelay-www` | marketing site | `main` |
| `speechrelay-docs` | documentation site | `main` |
| `speechrelay-status` | status page | `main` |

Infrastructure: Azure VMSS worker (`Standard_F16als_v6`) + ingress VM
(`Standard_B2ts_v2`) in `centralindia`, fronted by a Cloudflare tunnel; Neon
Postgres in `aws-ap-southeast-1`; Vercel Hobby for the four web properties;
Azure Container Registry for worker images; Key Vault for the worker credential.
Regional quota is **20 vCPU** and the owner has decided **not to raise it**.

---

## 3. What you must read before forming any opinion

Read these in the `dicon_serve` repo. They are the authoritative record and they
are unusually good — most of your answers are already partly there.

* `CLAUDE.md` — the working agreement, and the **hard invariants**.
* `docs/HANDOFF.md` — current state, one page.
* `docs/OPEN_ITEMS.md` — the honest list of known limits. **Start here for gaps.**
* `docs/DECISIONS.md` — what was tried and REJECTED, with evidence. Large. Read
  it before proposing anything technical, or you will propose something already
  measured and refused.
* `docs/GO_LIVE.md` — the launch runbook and what blocks it.
* `docs/AZURE_VALIDATION.md` — the complete cloud benchmark record including the
  mistakes. §24, §25, §26 are the current capacity story.
* `docs/DEPLOYMENT.md`, `docs/API.md`, `docs/CONFIGURATION.md`, `docs/DESIGN.md`.
* `docs/BACKLOG.md` — an SR-number → GitHub issue index.
* `.github/workflows/ci.yml` — the entire CI, such as it is.

Then the live ticket queue:

```bash
gh issue list --state open --limit 100
gh issue list --state closed --limit 40
```

If `gh` has no network in your environment, say so plainly in your output and
work from `docs/BACKLOG.md` — do not invent issue numbers or statuses.

Also skim the sibling repos' READMEs and `package.json` scripts to understand
what actually exists in the web tier versus what is aspirational.

---

## 4. Constraints you must respect

These are not preferences. Violating one makes your plan unusable.

**Measurement discipline.** This project's core value is that capacity and
accuracy claims carry evidence or are not made. Never state a number you did not
read from the docs. Never extrapolate capacity. If you recommend work whose
payoff depends on an unmeasured quantity, say explicitly that it is unmeasured
and make measuring it a prerequisite ticket.

**Hard technical invariants** (from `CLAUDE.md`, each one measured):

1. Sortformer has exactly **4 speaker slots**. There is no larger checkpoint.
2. `max_asr_batch_rows = 2` — an accuracy invariant, not a throughput knob.
3. Keep int8 (per-channel, ASR only). **Never quantize the diarizer.**
4. `att_context` default `[70, 13]` is optimal on both latency and accuracy.
5. TS enrollment must be the full 12 s.
6. The int8 artifact is build-architecture- and torch-version-specific.
7. arm64 is ruled out — the artifact is FBGEMM-packed x86.

**The capacity ceiling, and it is the strategic fact of this whole plan:** one
16-core host serves **four concurrent 2-speaker sessions**, measured through the
production path. Five is marginal, six goes below realtime. This is enforced by
a per-host flock-based slot budget across two co-tenant worker processes
(issue #58, closed and proven on the fleet 2026-09-05,
`AZURE_VALIDATION.md` §26). With `instanceCount=1`, a 20 vCPU quota the owner
will not raise, and a VM started by hand, **the product currently supports four
simultaneous users, only while the owner is awake.** Confront this directly.

**Do not re-litigate owner decisions** listed in §1. You may flag a consequence
the owner may not have priced in — that is useful — but do not reopen the choice.

---

## 5. The questions this session must answer

Organise your thinking around these five areas. For each, find what is missing,
not just what is ticketed. **Untracked gaps are the most valuable thing you can
produce** — the issue tracker records what someone already thought of.

### A. Product and service reliability

What stands between "four users while the owner is awake" and a service someone
would pay for? Consider availability, redundancy, what happens when the single
host dies, degradation behaviour, capacity headroom versus the budget ceiling,
and whether the current cost model survives contact with real usage. Is
hand-starting the VM tenable, and if not, what is the smallest change that fixes
it without putting an Azure credential in the control plane (which the owner has
refused)?

### B. Backend, infrastructure and operations

CI runs only the fast test tier and an offline deploy-asset check. There is no
staging environment, no CD, no alerting, no on-call story, no backup or restore
runbook, no SLO. Metrics exist on the worker (`/metrics`) but nothing scrapes,
stores or alerts on them. Secrets live in an untracked `.env`. Assess what is
genuinely needed at this stage versus what is premature for a sole trader with a
$500/month ceiling — **be honest about over-engineering**; a plan that demands a
full observability stack before first revenue is a bad plan.

Also assess a specific class of defect found on 2026-09-05: **configuration that
is deployed but never wired.** `DICON_CONTENT_SPOOL` is set by cloud-init, its
volume mounted, its ship and reap timers enabled — and the worker never reads it,
so `store_content` is silently a no-op (issue #83). `DICON_SESSION_RESUME` has
the identical gap. Every automated check passed. What structural change catches
this class, not just these two instances?

### C. The customer-facing surface: API, playground, website, docs

Evaluate the actual developer and user experience end to end. The WebSocket
protocol, error semantics, and what a client can and cannot learn (note: a
client currently **cannot** tell which admission limit refused it — the worker
sends a generic message by design). Onboarding, key issuance, the playground's
first-run experience, what happens to a user when the fleet is at capacity or
switched off, docs quality, and whether the four web properties are coherent as
one product. Where is the UX actively bad, not merely incomplete?

### D. The agentic engineering setup

This is a first-class deliverable, not an afterthought. The product is built by
AI agents session after session and that machinery has real gaps:

* The GitHub default branch for the core repo is **`perf/engine-efficiency`** —
  a branch named after a long-finished performance experiment. There is no
  `main`. Is that worth fixing, and what is the safe sequence?
* **Zero pull requests have ever been opened.** Every commit lands directly on
  the default branch. No `CODEOWNERS`, no PR template, no issue templates, no
  review gate.
* **No linting or formatting configuration exists** — no `ruff.toml`, no
  `pre-commit`, nothing. Consequence, observed twice in two sessions: a
  delegated lane silently deleted a trailing newline from a file it was told not
  to reformat, and only a human reading `git diff --stat` caught it.
* Roughly ten stale `lane-*` branches from previous sessions were never deleted.
* Session-to-session continuity is a **hand-written 450-line prompt** the
  orchestrator rewrites every session. It works well, but it is manual, it can
  drift from reality, and nothing verifies its claims.
* The six repos have no shared tooling, no cross-repo CI, and one sha-pinned
  vendored file (`speechrelay-control/interop/dicon_serve_keystore.py`) as the
  only enforced seam.

Propose what would make agent sessions faster, safer and more self-correcting.
Weigh each proposal against the cost it imposes on every future session — a
process that agents route around is worse than none. Consider especially:
**what machine-readable state would let a session start without a human-written
prompt**, and **what automated gate would have caught the trailing-newline
defect and the deployed-but-unwired-config defect.**

### E. Sequencing and honest risk

Given the constraints, what is the correct ORDER? What is genuinely blocking,
what merely feels urgent, and what should be explicitly deferred or dropped?
Name the things most likely to be got wrong, and the assumptions in your own
plan that would most damage it if false.

---

## 6. What to produce

A single planning document, written to `docs/ROADMAP.md` in the `dicon_serve`
repo. **This file is your only output.** Do not modify any other file.

Structure it as:

1. **Where this product actually stands.** Six to ten sentences, blunt. What
   works, what does not, and the single biggest thing standing between it and
   real users. No hedging.

2. **The gap inventory.** Everything you found, grouped by area A–E. For each
   gap: what it is, the evidence you saw (cite `file:line` or a doc section),
   its consequence, whether an issue already exists, and severity. **Mark
   clearly which gaps are NOT currently tracked** — those are the point of this
   exercise.

3. **The plan, in ordered phases.** Give each phase a goal a human can judge as
   met or not met ("a second user can sign up and get a transcript without the
   owner intervening"), not a list of activities. For each phase say what it
   unblocks and roughly how many Claude Code sessions it costs.

4. **The ticket set.** For every item you want implemented, write a ready-to-file
   GitHub issue: title, priority (P0–P3), the area it belongs to, the problem,
   **acceptance criteria a fresh agent can verify**, dependencies on other
   tickets, and — where relevant — how to prove the fix works, including what a
   test would look like if it were broken. Mark which are new versus which map
   to existing issue numbers. Keep these tight enough that an orchestrator can
   paste one into a lane spec with little editing.

5. **Explicitly deferred and dropped**, with the reason for each. This section
   is as important as the plan; a roadmap that defers nothing is a wish list.

6. **Open questions for the owner.** Only decisions you genuinely cannot make
   from the evidence — each with your recommendation and what it depends on.
   Keep this short; do not push routine judgement calls back to the owner.

---

## 7. How to write it

* **Be direct and specific.** "Add observability" is not a plan. "Scrape
  `/metrics` from the worker into X, alert on Y crossing Z, because today
  nothing would tell you the fleet is down" is a plan.
* **Disagree where the evidence supports it.** If something the project believes
  looks wrong to you, say so with the evidence. That is explicitly wanted.
* **Prefer the smallest change that removes a real risk.** This is one person
  with a $500/month ceiling, not a funded team.
* **Distinguish what you verified from what you inferred.** If you did not read
  it, say you did not read it.
* **Never invent a measurement, a benchmark, an issue number, or a cost.**
* Match the existing docs' voice: plain, evidence-first, comfortable saying "this
  was not measured".

Do not create billable cloud resources. Do not run benchmarks. Do not modify
code, tests, configuration, or any document other than `docs/ROADMAP.md`.
