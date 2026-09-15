# SpeechRelay: repository foundations and playground launch roadmap

> **Status authority:** GitHub Issues in
> [`adnan-azmat/speechrelay`](https://github.com/adnan-azmat/speechrelay/issues)
> is the sole authority for live work status. This file owns sequencing and
> durable rationale — not live checkboxes. Do not add status checkboxes here;
> change an issue label or comment instead.

## Current sequencing — reconciled 2026-09-15

The owner's 2026-09-07 decision on #93 supersedes the original phase plan:
**storage works end to end (#99), then the owner-reviewed legal rewrite is
published, then the free sign-in playground can launch.** Retention is part
of launch, not an optional later phase. Paid API opening remains later.
#9/#91, #48/#49 and new capacity measurements were explicitly left outside
that launch bar. Preserve the restriction on unmeasured public claims.

The [current #99 execution plan](https://github.com/adnan-azmat/speechrelay/issues/99)
links the implementation slices: #102 transcript event compatibility;
#103 storage ownership; #104 physical deletion; #105 audio download;
#106 retention with inference stopped; #107 integration proof and coordinated
activation. #106 depends on #104; #107 follows #102–#106 and #87 rollout.
Legal review remains #46/#99 and final acceptance remains #93.

#32/#35 improve the public explanation; #108 improves history interaction;
#109 bounds growing history queries. #43 retains the owner-decided build and
publish scope with manual deployment. They are useful agent work without
introducing another launch gate or tracker. Existing design, doctor, contract,
configuration and browser-test foundations must not be rebuilt from old prose.

Each issue has evidence, owned paths, acceptance, negative proof, verification,
dependencies and owner actions. Future sessions claim ready issues, coordinate
shared paths and attach actual revision-specific results. Product deployment
and legal publication require their existing approvals, not just green tests.

## Historical assessment and original phase proposal

The remainder is the earlier assessment and rationale. Its missing-feature
claims, "new" ticket descriptions and phase ordering are historical, not live
status. Later owner decisions and the current sequencing above take precedence.

## 1. Where the product stood at the original assessment

SpeechRelay has a working speech engine, deployed authentication, and a browser playground that has produced real transcripts. The current production-path evidence supports **four concurrent two-speaker MT sessions on one host**, not six; the shared host admission budget is implemented and verified (`AZURE_VALIDATION.md` §26). That evidence does not establish continuous availability, broad workload performance, or accuracy. The latest recorded deployment was subsequently shut down; historical deployment evidence is not a live health check. The four deployed Vercel applications are control, playground, marketing, and documentation—not the status application. Registration and lifetime accounting exist, but concurrent grants and token reuse need stronger enforcement before “one hour, once” is reliable. The browser experience also needs correctness work around audio resampling, connection lifecycle, error handling, and retaining the final transcript. The engineering foundation contains substantial useful evidence, but competing handoffs, checklists, and issue descriptions obscure which facts remain current. The biggest launch obstacle is now **making the limited free playground trustworthy**, not adding more product surfaces.

Code-derived risks below are distinguished from measured failures.

## 2. Gap inventory

Existing issues should be amended rather than duplicated.

### A. Product and service reliability

| Gap and evidence | Consequence | Tracking / severity |
|---|---|---|
| One manually operated host; four-session ceiling. `AZURE_VALIDATION.md` §§24–26. | A limited-availability demo, not a continuously available paid service. Host failure interrupts every active user. | Existing #41, #53; explicit operating contract **new, P1**. |
| Older documents and #71 retain six-session economics. Current topology also includes ingress, NAT, load balancer, storage, and public IP resources. `GO_LIVE.md` §2; Azure Bicep resource declarations. | Capacity and budget decisions can be based on obsolete figures; stopping compute does not eliminate every charge. | Existing #30; full-cost reconciliation **new, P1**. |
| The latest host-budget proof is one run; broader repeats and longer representative sessions remain outstanding. `AZURE_VALIDATION.md` §26. | Four is the operating cap, not a guarantee across arbitrary audio and durations. | Existing #52, #53; **P1 before wider promotion**. |
| #82’s original severity no longer matches its latest comment: the residual all-to-one split has not been observed. | Unnecessary balancer work could disturb healthy admission and auto-repair behavior. | Existing #82; **downgrade to P3**. |
| Accuracy non-inferiority remains unresolved; TS target locking has a separate known failure. `OPEN_ITEMS.md` accuracy sections; #59, #78. | No improved-accuracy claim; TS must remain unavailable to playground credentials. | Existing #59, #78; preserve research gates, not a reason to build TS UI. |

### B. Backend, infrastructure, and operations

| Gap and evidence | Consequence | Tracking / severity |
|---|---|---|
| Production app construction omits content/resume configuration bindings. `service/server.py`; #83. | Deployment checks pass while configured features silently do nothing. | Existing #83, #81; structural integration gate **new, P1**. |
| Token issuance reads remaining allowance without reserving outstanding grants; PostgreSQL transaction contains an Azure write. Control token route and `playground-ledger.ts`. | Inferred concurrent overspending and an explicitly acknowledged cross-store orphan failure window. | Existing #29/#74 cover related work; distinct corrective issue **new, P0**. |
| Worker admission checks general `asr` scope, not playground mode entitlement. `service/app.py:280`, `:324`, `:382`. | Hiding TS in the UI does not prevent direct requests with a playground token. | **New, P0**. |
| Initial session attachment authenticates a caller but does not visibly compare it with the creating principal before `claim`. `service/app.py:304`; `scheduler.py:345`. | A session identifier must not become an authorization capability. Requires an adversarial ownership regression test. | **New, P0**. |
| Worker metrics lack an end-to-end alerting loop; worker and ingress health checks cover different failure layers. Deployment health configuration; #41. | A listening ingress or one healthy worker can mask a broken customer path. | Existing #41; **P1**. |
| Storage producer wiring, retention enforcement, consent, and deletion are not one proven deployed system. #83, #46–49; deployment ship/reap timers. | Enabling the missing binding could unexpectedly begin collection. Timers on stopped workers cannot alone enforce wall-clock expiry. | Existing issues; offline-expiry gap **new, P0 before storage**. |
| No demonstrated complete recovery procedure spanning identity, ledger, Azure keys, and secrets. #45; deployment documentation. | Restoring one store can revive access or reset allowance inconsistently. | Existing #45; **P1**. |
| Hosting eligibility needs reconciliation. `GO_LIVE.md` records Vercel Hobby; #9 remains open. | Public commercial launch cannot rely on an accepted-risk note overriding provider terms. | Existing #9 plus **new Vercel gate, P0**. |

Vercel explicitly restricts Hobby to personal, non-commercial use. Microsoft’s Visual Studio credit offer is for development and testing. Verify the actual subscriptions and approve compliant production hosting before public launch. [Vercel terms](https://vercel.com/docs/plans/hobby), [Microsoft offer terms](https://azure.microsoft.com/en-us/pricing/member-offers/credit-for-visual-studio-subscribers/).

### C. Customer-facing experience

| Gap and evidence | Consequence | Tracking / severity |
|---|---|---|
| Stateless per-buffer resampling rounds each chunk independently. Playground `src/lib/audio.ts`. | Inferred sample-count drift and discontinuities; browser behavior is not covered by existing server-rendered UI tests. | **New, P1**. |
| Connection cleanup, pre-accept audio, stale callbacks, and bounded sending need explicit lifecycle handling. Playground `playground.tsx`, `session.ts`. | Leaked sessions, misleading elapsed audio, and unstable retries. | **New, P1**. |
| Completed transcript is not retained in the normal result view; several authorization failures lead back to sign-in. `playground.tsx`, message mapping. | A successful session can end without a useful result; exhausted users encounter misleading recovery steps. | **New, P1**. |
| A failed readiness probe is described as intentional shutdown. Playground fleet-state handling. | The product claims knowledge it does not have and disguises outages. | **New, P1**. |
| UI tests do not exercise actual microphone capture, browser WebSockets, cross-origin authentication, or final transcript interaction. Web test configuration. | Green checks do not establish the customer journey. | **New, P1**; expands existing #55. |
| Website, docs, and issue descriptions disagree on capacity, availability, implemented features, and launch scope. Sibling READMEs/CLAUDE files; #35, #71. | Users and coding agents receive contradictory instructions. | Existing #32, #35, #71; **P1**. |

### D. Agentic engineering

| Gap and evidence | Consequence | Tracking / severity |
|---|---|---|
| GitHub, BACKLOG, HANDOFF, OPEN_ITEMS, and GO_LIVE duplicate mutable status. #76 is closed and verified while older summaries still describe unfinished cleanup. | Repeated investigation and accidental reopening of completed work. | **New consolidation task, P1**. |
| Core default is `perf/engine-efficiency`; no PR history; missing review templates and ownership routing. | Direct pushes bypass an auditable acceptance boundary. | Existing #43/#54; **P1**. |
| Core lacks consistent formatting gates; lane instructions already document accidental rewrites. Thirty-one local `lane*` branches exist. | Small unintended changes and abandoned work become difficult to distinguish. | Existing #54; concrete guardrails **new, P1**. |
| Agent instructions mix stable rules with changing deployment facts and test counts. | Every new session must reconstruct the truth manually. | Existing #54/#56; **P1**. |
| Cross-repository contracts are mostly prose plus a pinned keystore interop file. | Independently green repositories can still be incompatible. | **New, P1**. |

Private-repository branch protection availability depends on the GitHub plan. Check eligibility before promising an enforced gate; do not substitute a written convention and call it protection. [GitHub documentation](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches).

### E. Sequencing and honest risk

The principal sequencing errors would be enabling recording while fixing configuration, treating a merged PR as deployed proof, building paid billing before a trustworthy free journey, and allowing research issues to obscure launch-critical account isolation. Another would be introducing a second task system to solve duplication.

Keep current model invariants unchanged: four diarizer slots, ASR-only per-channel int8, fp32 diarizer/RNNT, two ASR batch rows, `[70, 13]` attention context, full twelve-second TS enrollment, and compatible x86 artifacts.

## 3. Ordered phases

Session estimates are planning estimates—not measurements or guarantees. Owner approvals and research time are excluded.

| Phase | Human-observable completion condition | Sessions |
|---|---|---:|
| **1. Establish one operating system for work** | A fresh Claude session can select a ready issue, discover verified repo state, implement in isolation, and hand off without a handwritten session prompt. | 3–5 |
| **2. Make access and audio trustworthy** | Two accounts remain isolated; multiple tabs cannot multiply allowance; playground credentials cannot invoke TS; a completed browser session leaves a usable transcript. | 5–8 |
| **3. Make the limited service operable** | The owner can manually open, observe, close, and recover service using tested instructions; hosting and total spending are approved. | 3–5 |
| **4. Validate and release the free playground** | A new external user can register and obtain a transcript without intervention while the fleet is available, and receives truthful recovery guidance otherwise. | 2–4 |
| **5. Add optional retained history safely** | An opted-in recording can be retrieved only by its owner and expires even with inference stopped. | 3–5 |

Phases 1–4 are the launch path. Phase 5 is not a prerequisite for launching without retained content. Paid API, TS exposure, and wider availability remain separate gated milestones.

### Tracking and multi-session rules

- **GitHub issues in `speechrelay` own all work status.** Keep sibling issue trackers disabled. Do not add Linear, a second backlog, or a manually synchronized project board.
- Use exactly one priority label and one workflow label: `status:ready`, `status:in-progress`, `status:review`, or `status:blocked`. Add applicable `repo:*` labels; retain useful existing epic labels.
- `needs-owner` is an additional blocker label, not a second workflow. Every such issue states the exact action, required permission, spending ceiling if relevant, safe credential channel, and evidence that unblocks it.
- Issues own acceptance criteria, dependencies, implementation PRs, and the latest session handoff. The roadmap owns sequencing and durable rationale—not live checkboxes.
- Preserve historical benchmark and decision records. Replace obsolete active trackers with short redirects after migrating their unique unresolved content.
- One Opus orchestrator investigates, specifies, reviews, verifies, and integrates. Implementation lanes get one repo/worktree and disjoint owned paths. Do not run six overlapping setup agents.
- A lane returns changes and verification evidence, not a merge. The orchestrator checks the actual diff and reruns acceptance checks.
- When blocked, record the blocker and continue another ready issue. Never bypass a gate to keep a session busy.

## 4. Ready-to-file ticket set

Every ticket uses this common form: target repo, problem, owned paths, invariant links, acceptance criteria, dependencies, verification commands, deployment requirement, and owner actions. A handoff records branch/worktree, base and head SHAs, actual checks and outcomes, remaining work, and the next safe command. “Not run” must remain distinct from “passed.”

### Foundation

**[#84](https://github.com/adnan-azmat/speechrelay/issues/84) — Consolidate tracking without losing evidence**
**P1 · D/E · all repos · new; extends #54/#56.**
Problem: conflicting mutable status.
Acceptance: reconcile open issues against latest comments; preserve closed #58/#74/#76/#79; migrate unique remaining tasks; replace BACKLOG/HANDOFF task duplication with issue navigation; mark historical decisions as superseded where appropriate; correct stale sibling setup descriptions. Install central issue forms and labels. Record roadmap aliases → real issue URLs once, without creating another numbered task system.
Dependencies: none. Verification: a fresh session finds one authoritative status for every migrated item.

**[#85](https://github.com/adnan-azmat/speechrelay/issues/85) — Portable agent entrypoints and read-only session doctor**
**P1 · D · each repo independently · new; extends #54/#56.**
Acceptance: concise `AGENTS.md` owns stable instructions; CLAUDE references it without duplicating facts. A small validated repo manifest declares role, default branch, toolchain, check commands, and central issue URL. A local read-only doctor reports dirty state, worktrees, actual branch, tool availability, environment-variable presence—not values—and check evidence tied to SHA. Missing network reports unknown/stale, not success.
Dependencies: #84. Verification: run from a fresh worktree, dirty worktree, wrong branch, missing tool, and offline environment.

Use repository-scoped agent instructions as documented, rather than another large startup prompt. [OpenAI agent-instructions guidance](https://developers.openai.com/codex/guides/agents-md).

**[#43](https://github.com/adnan-azmat/speechrelay/issues/43) — PR gates, safe default-branch migration, and lane hygiene**
**P1 · D · all repos · existing; extends closed #54.**
Acceptance: required CI where the account supports it; PR template; CODEOWNERS routing; explicit orchestrator review; no expectation that the sole owner can approve their own PR. Add core Ruff/format checks with a separately reviewed baseline, preserve existing web checks, and verify out-of-scope files remain byte-identical. Include a negative test for removed final newline. Rename core default to `main` only after updating branch-sensitive CI and validating protections; retain a recovery reference. Inventory all 31 lane branches; remove only proven-integrated work after checking worktrees and uncommitted changes.
Dependencies: #84, #85; hosting-plan approval if required.

**[#86](https://github.com/adnan-azmat/speechrelay/issues/86) — Versioned, independently tested cross-repo contracts**
**P1 · B/D · worker, control, play · new.**
Acceptance: supplier-owned fixtures cover token records, playground policy, session events, error codes, and quota outcomes. Consumers pin source revision and fixture hash and test locally without sibling checkouts or cross-repo CI. Preserve the existing vendored-file integrity check. Producer changes link dependent consumer issues; incompatible deployments remain blocked until consumers are ready.
Dependencies: #43. Negative test: a changed required field or incompatible enum fails the consumer contract suite.

### Access, quota, and configuration

**[#87](https://github.com/adnan-azmat/speechrelay/issues/87) — Enforce playground entitlements and session ownership**
**P0 · B · worker/control · new.**
Acceptance: playground credentials authorize only MT with at most two speakers, no administrative access, and no retained content at launch. Apply policy to every creation transport. Initial and resumed attachment verify the session’s creating identity; another valid key cannot claim it. Add explicit policy/version information to the keystore contract; deploy worker support before issuing new credentials, then expire/revoke legacy playground credentials lacking restrictions. Preserve separately tested operational credentials.
Dependencies: #86. Negative tests: direct TS request, excess speakers, another account’s session ID, and legacy playground token all fail safely.

**[#29](https://github.com/adnan-azmat/speechrelay/issues/29) — Strict lifetime reservations and single-use playground grants**
**P0 · B · control/worker · existing; follows closed #74.**
Acceptance: serialize allowance reservations per durable OAuth ledger identity; outstanding grants count against remaining allowance. Atomically redeem each grant once across workers. Enforce its accepted-audio budget in integer samples without the generic soft-overrun allowance; finish already accepted audio cleanly. Make reconciliation monotonic and idempotent. Failed, provably unredeemed starts release reservations; uncertain worker outcomes retain reservations until safely reconciled. Introduce durable issuance state/outbox handling so cross-store failure cannot create an unaccounted usable grant.
Dependencies: #86, #87. Tests: simultaneous tabs, token replay across workers, delayed usage, reordered reconciliation, database commit failure, Azure failure, process death, and account deletion/re-registration. Explain temporarily reserved allowance to users; do not silently count it as confirmed usage.

**[#83](https://github.com/adnan-azmat/speechrelay/issues/83) — Test the real configuration composition boundary**
**P1 · B/D · worker · extends #83; #81 remains disabled.**
Acceptance: one typed app-construction path binds supported runtime configuration. Inventory deployed environment variables by their actual consumer. Test rendered deployment configuration against the real app factory with a fake engine, including enabled, disabled, invalid, and intentionally unsupported settings. Report sanitized effective capabilities. Reject unsupported `store_content=true` explicitly; leave recording and resume off.
Dependencies: #43. Negative test: deleting a binding makes CI fail even though its parser tests still pass.

### Browser and customer journey

**[#88](https://github.com/adnan-azmat/speechrelay/issues/88) — Correct streaming audio conversion and socket lifecycle**
**P1 · C · play · new.**
Acceptance: stateful streaming resampling preserves fractional phase and bounded buffering; test duration and chunk-partition invariance at supported browser sample rates. Do not count dropped pre-accept audio as transmitted. Bound outgoing WebSocket buffering; terminate cleanly on sustained backpressure. Dispose sockets and audio on stop/unmount; isolate callbacks by session generation.
Dependencies: #86. Tests: uneven audio chunks, slow network, permission denial, immediate stop, reconnect, and component unmount.

**[#89](https://github.com/adnan-azmat/speechrelay/issues/89) — Preserve results and make recovery truthful**
**P1 · C · play/control · new.**
Acceptance: final or interrupted transcript stays visible until explicit reset; copy and local download work without server retention. Distinguish authentication, lifetime exhaustion, issuance throttling, busy, unavailable, and unknown states. Render quota warnings. A failed probe cannot claim deliberate shutdown; generic admission refusal cannot claim an exact binding limit. Retry is bounded and does not silently consume another grant.
Dependencies: #29, #88.

**[#90](https://github.com/adnan-azmat/speechrelay/issues/90) — Add actual browser journey gates**
**P1 · C/D · play/control · new; extends #55.**
Acceptance: Playwright tests cover synthetic microphone input, protocol events, final transcript, errors, cleanup, accessibility basics, and cross-origin control interaction using isolated test fixtures. Chromium is the PR gate; WebKit and Firefox run before release. Real OAuth and live inference receive a separate owner-authorized smoke test; do not automate real provider credentials in CI.
Dependencies: #87, #29, #83, #88, #89. Negative test: removing audio transmission or hiding the final transcript fails the suite.

### Operations and release

**[#91](https://github.com/adnan-azmat/speechrelay/issues/91) — Reconcile subscriptions and all-in cost before launch**
**P0 · A/B · operations · extends #9/#30; new Vercel subtask.**
Acceptance: verify current provider plans, permitted production use, quotas, and actual billed resources. Obtain owner approval before subscription changes. Cost sheet includes stopped-fleet standing charges, web/database subscriptions, ingress/networking, build/storage costs, and inference uptime. Calculate cost per delivered audio-hour from actual usage; remove stale six-session assumptions. Configure budget notifications and a manual owner response before the approximately $500 ceiling.
Dependencies: #84. Blocker: owner approves the exact plan/migration and spending estimate. Alerts are not represented as a hard spending cap.

**[#92](https://github.com/adnan-azmat/speechrelay/issues/92) — Manual operating-window and recovery runbook**
**P1 · A/B · worker/play · new.**
Acceptance: exact current VMSS commands replace deleted-VM examples. Distinguish scale-to-zero from deallocation and test the chosen retained-instance procedure before promising faster restart. Owner manually marks intended availability, starts, verifies both workers and the public path, drains, stops, and confirms the resulting state. No control-plane Azure credentials or automatic VM scheduling. Host-loss instructions explicitly abandon interrupted sessions and guide users to a fresh session.
Dependencies: #83, #91. Verify startup, shutdown, failed startup, and stale availability declaration.

**[#41](https://github.com/adnan-azmat/speechrelay/issues/41) — Minimal useful monitoring and owner alerts**
**P1 · B · worker/control · extends #41.**
Acceptance: collect bounded per-worker metrics and structured operational logs without customer content. Add a credential-free external readiness probe every minute and alert after three consecutive failures during owner-declared operating windows; these are chosen policy thresholds, not measured SLOs. Alert on a missing worker, repeated server failures, and usage-write failures. A lightweight scheduled GitHub workflow can provide the external probe, with its scheduling limitations documented; it must never start Azure compute. Test alert delivery and recovery notification.
Dependencies: #92. No Grafana/Loki deployment required.

**[#44](https://github.com/adnan-azmat/speechrelay/issues/44) / [#45](https://github.com/adnan-azmat/speechrelay/issues/45) — Isolated previews and a demonstrated restore**
**P1 · B · control/worker · extends #44/#45.**
Acceptance: Vercel previews use isolated OAuth configuration, nonproduction keys, and a schema-only or sanitized Neon branch. No copied customer data by default. Use existing Drizzle migrations; verify actual backup retention and restore a disposable dataset. Reconcile restored ledger and Azure key state before permitting issuance; revoke inconsistent credentials rather than restoring access optimistically. Document owner recovery steps and measured recovery time.
Dependencies: #29, #91. No second F16 host or persistent duplicate inference environment.

**[#43](https://github.com/adnan-azmat/speechrelay/issues/43) — Reproducible release evidence and rollback**
**P1 · B/D · all deployed repos · existing; extends closed #54.**
Acceptance: retain existing Vercel deployment integration and ACR Tasks. Gate release on repo-specific checks; build worker once and promote by digest. Record source SHA, image/config/artifact hashes, actual gates, deployment time, and probe results in a release receipt. Never equate current HEAD with the deployed image. Exercise rollback to the previous compatible release; migration changes remain backward compatible through rollback. Missing deploy-check dependencies fail rather than silently skip.
Dependencies: #83, #44, #45, after the Phase 1 PR-gate portion of #43 has completed.

**[#52](https://github.com/adnan-azmat/speechrelay/issues/52) / [#53](https://github.com/adnan-azmat/speechrelay/issues/53) — Repeat the measured ceiling and test failure recovery**
**P1 · A/B · worker · extends #52/#53.**
Acceptance: owner-approved bounded runs retain the four-session cap and test repeats, representative audio, clean overload refusal, worker loss, and resource recovery. Separate expected refusal from failed admitted sessions in harness output. Evaluate latency bucket series as well as verdict labels; record every workload, duration, hash, and limitation. Stop on a predetermined spend/time budget. Do not increase capacity based on completion alone.
Dependencies: #92, #41, #44, #45, #43. No new measurement is assumed by this roadmap.

**[#32](https://github.com/adnan-azmat/speechrelay/issues/32) / [#35](https://github.com/adnan-azmat/speechrelay/issues/35) / [#71](https://github.com/adnan-azmat/speechrelay/issues/71) — Align launch copy, API examples, and waitlist**
**P1 · C · www/docs/play/control · extends #32/#35/#71.**
Acceptance: coherent navigation and design tokens without a shared runtime package; accurate MT-only, two-speaker, limited-availability messaging; one-hour policy and temporary reservations explained; planned price clearly marked planned. Publish working protocol examples and safe retry guidance. Keep dashboard/paid API unavailable; ensure waitlist and support contact work. Every performance claim links its evidence and scope.
Dependencies: #87, #29, #83, #88, #89, #90, #92, #52, #53.

**[#93](https://github.com/adnan-azmat/speechrelay/issues/93) — Public playground release acceptance**
**P1 · C/E · all deployed repos · new.**
Acceptance: a new non-owner OAuth account completes the full journey; another account cannot access its session; exhausted allowance cannot be renewed through tabs or token replay; busy/offline states are useful; stop releases capacity; the transcript remains usable. Capture release receipts and rollback reference. Launch requires #91 approval and applicable privacy/terms publication, with retained content disabled.
Dependencies: #87, #29, #83, #88, #89, #90, #91, #92, #41, #44, #45, #43, #52, #53, #32, #35, #71, and #46/#48’s launch disclosures.

### Post-launch gates

**[#46](https://github.com/adnan-azmat/speechrelay/issues/46) / [#47](https://github.com/adnan-azmat/speechrelay/issues/47) / [#48](https://github.com/adnan-azmat/speechrelay/issues/48) / [#49](https://github.com/adnan-azmat/speechrelay/issues/49) / [#83](https://github.com/adnan-azmat/speechrelay/issues/83) — Complete consented storage as one end-to-end feature**
**P0 before enablement · B/C · worker/control/play · extends #46–49/#83.**
Acceptance: approved disclosures, explicit consent, server-owned retention limits, tenant-scoped retrieval/deletion, deployed spool-to-storage proof, and expiry that continues with inference off. Verify backup/version/soft-delete behavior against the actual deletion promise. Test worker death, partial upload, duplicate shipping, immediate deletion, and expiry. Use lifecycle enforcement independent of inference, with its actual deletion timing disclosed. Keep disabled until the entire gate passes.
Dependencies: #83, #44, #45, #93; owner-approved retention/legal policy.

**[#59](https://github.com/adnan-azmat/speechrelay/issues/59) / [#78](https://github.com/adnan-azmat/speechrelay/issues/78) — Time-box accuracy work without changing launch claims**
**Existing #59/#78 · A/E · worker.**
Acceptance: preserve established non-inferiority and enrollment criteria; retain reproducible failing examples and confidence intervals. Investigate within an approved research budget. No relaxed threshold, new checkpoint claim, TS exposure, or diarizer quantization as a shortcut. “No improvement found” is a valid research outcome, not permission to close the exposure gate.
Dependencies: none for offline investigation; approved compute window for measurements.

## 5. Explicitly deferred and dropped

- **Paid dashboard, Stripe, production billing, SDK expansion, and batch API:** defer #34/#28/#27/#26/#25 until free onboarding, quota, recovery, and demand are demonstrated. Existing usage infrastructure stays; no speculative Lago deployment.
- **Always-on or redundant paid service:** not promised under the current manual operation, budget, and quota constraints. A future availability commitment requires a separate owner decision and measured cost.
- **Quota increase and multi-cloud expansion:** drop #10 from the active launch queue; defer #16–19. These contradict or exceed current constraints.
- **Autoscaling and scheduled VM startup:** defer #42; do not introduce indirectly through monitoring.
- **Standalone status application:** defer #36. First provide honest availability messaging and owner alerts.
- **Resume:** keep #81 off until routing, ownership, configuration, and replay behavior are independently proven.
- **Load-balancer redesign:** downgrade #82 to its documented P3 residual. Never make readiness mean “has free capacity.”
- **Further worker-layout optimization, forking, and diarizer quantization:** defer optimization investigations; retain the measured layout and reject diarizer quantization.
- **Large observability platforms, cross-repo orchestration tooling, and a new task database:** unnecessary at this stage.

For frontend implementation, recommend the official [Anthropic frontend-design skill](https://github.com/anthropics/skills/tree/main/skills/frontend-design), reviewed and pinned before installation. Use it for production UI work, not as a substitute for browser and accessibility tests. Retain the existing delegation and Azure deployment skills, updating obsolete branch examples during foundation work. Use the installed Neon guidance for database tasks. Existing CLIs are sufficient initially; no additional plugin subscription is required.

## 6. Owner decisions and remaining approvals

Already confirmed:

- Enforce a strict shared lifetime allowance.
- Make commercially permitted hosting a public-launch gate.
- Preserve manual inference operation and the approximately $500 total monthly ceiling.

Remaining owner actions belong on their issues, not in a recurring questionnaire:

1. **#91:** approve the verified subscription changes and all-in estimate before purchase or migration.
2. **#46/#48 and #46–#49/#83:** provide the legal business/contact details and approve applicable disclosures; use appropriate legal review before retained recording.
3. **#41:** choose the owner notification address/channel when connecting alerts.
4. **#52/#53/#93:** authorize a bounded live validation window and an external test account.

Routine repo setup, ticket decomposition, test design, and agent coordination require no further product decisions.
