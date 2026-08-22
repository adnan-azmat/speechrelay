# Backlog — moved to GitHub Issues

**The ticket queue now lives in GitHub Issues: <https://github.com/adnan-azmat/speechrelay/issues>.**
This file is no longer the queue. It is an index, kept so that the many
`BACKLOG.md SR-xxx` references throughout `docs/` still resolve to something.

Migrated 2026-08-21 under SR-083: all 57 tickets became issues, and the 10 that
were already `DONE` were created and immediately closed so the record and its
evidence survive with full text. Nothing was dropped.

## How to work here now

- **The queue is `gh issue list --label P0 --state open`**, worked top-down
  within priority. Labels carry what the old status keys did: `P0` ship-blocker,
  `P1` needed for launch, `P2` needed to scale, `P3` later, plus `epic-*` and
  `blocked`.
- **Close the issue as part of the work**, not after — same rule the old file
  had for updating docs.
- **Evidence still belongs in `docs/`.** An issue records *what to do* and *what
  happened*; the durable reasoning goes in [`DECISIONS.md`](DECISIONS.md),
  measured limits in [`OPEN_ITEMS.md`](OPEN_ITEMS.md), the benchmark record in
  [`AZURE_VALIDATION.md`](AZURE_VALIDATION.md), and chronology in
  [`JOURNAL.md`](JOURNAL.md). Do not let an issue thread become the only place a
  measurement exists — it is the one part of this project not readable offline.
- **Offline caveat, stated plainly:** the queue now requires network and an
  authenticated `gh`. On a cluster login node with no GitHub reachability, this
  index tells you the ticket numbers and titles but not their current state.

## Index — SR number to issue

| ticket | issue | P | epic | title |
|---|---|---|---|---|
| `SR-001` | [#1](https://github.com/adnan-azmat/speechrelay/issues/1) | `P0` | EPIC 0 | ~~Resolve model and code licensing for commercial use~~ |
| `SR-002` | [#9](https://github.com/adnan-azmat/speechrelay/issues/9) | `P0` | EPIC 0 | Move off the Visual Studio Enterprise subscription |
| `SR-003` | [#10](https://github.com/adnan-azmat/speechrelay/issues/10) | `P0` | EPIC 0 | Raise regional vCPU quota |
| `SR-004` | [#12](https://github.com/adnan-azmat/speechrelay/issues/12) | `P0` | EPIC 0 | Publish and smoke-test the container image |
| `SR-004a` | [#11](https://github.com/adnan-azmat/speechrelay/issues/11) | `P0` | EPIC 0 | ~~Build the container image on Slurm, gated~~ |
| `SR-005` | [#15](https://github.com/adnan-azmat/speechrelay/issues/15) | `P0` | EPIC 0 | ~~Publish the model artifact to object storage~~ |
| `SR-006` | [#2](https://github.com/adnan-azmat/speechrelay/issues/2) | `P0` | EPIC 0 | ~~Confirm the fine-tuning corpus provenance~~ |
| `SR-007` | [#3](https://github.com/adnan-azmat/speechrelay/issues/3) | `P1` | EPIC 0 | ~~Ship LICENSE and NOTICE files~~ |
| `SR-008` | [#5](https://github.com/adnan-azmat/speechrelay/issues/5) | `P0` | EPIC 0 | Re-measure capacity with realistic session lengths |
| `SR-009` | [#8](https://github.com/adnan-azmat/speechrelay/issues/8) | `P2` | EPIC 0 | Profile the diarizer as the fixed per-session cost |
| `SR-010` | [#16](https://github.com/adnan-azmat/speechrelay/issues/16) | `P3` | EPIC A | Abstract artifact fetch behind a storage interface |
| `SR-010b` | [#6](https://github.com/adnan-azmat/speechrelay/issues/6) | `P3` | EPIC 0 | Preload-and-fork to share model memory |
| `SR-011` | [#17](https://github.com/adnan-azmat/speechrelay/issues/17) | `P3` | EPIC A | Helm chart for the worker |
| `SR-011b` | [#7](https://github.com/adnan-azmat/speechrelay/issues/7) | `P2` | EPIC 0 | Re-verify the "fork from a warm parent" claim |
| `SR-012` | [#18](https://github.com/adnan-azmat/speechrelay/issues/18) | `P3` | EPIC A | Terraform modules replacing Bicep |
| `SR-013` | [#19](https://github.com/adnan-azmat/speechrelay/issues/19) | `P3` | EPIC A | Workload identity abstraction |
| `SR-014` | [#37](https://github.com/adnan-azmat/speechrelay/issues/37) | `P1` | EPIC E | ~~Pin worker CPU sets portably~~ |
| `SR-020` | [#20](https://github.com/adnan-azmat/speechrelay/issues/20) | `P0` | EPIC B | ~~API gateway with authentication~~ (closed 2026-08-21 — enforced **in-process**, not in a gateway; the fence, not the lock) |
| `SR-021` | [#21](https://github.com/adnan-azmat/speechrelay/issues/21) | `P1` | EPIC B | API key issuance and management |
| `SR-022` | [#22](https://github.com/adnan-azmat/speechrelay/issues/22) | `P1` | EPIC B | Session routing by mode |
| `SR-023` | [#23](https://github.com/adnan-azmat/speechrelay/issues/23) | `P1` | EPIC B | Public parameter surface with safe defaults |
| `SR-024` | [#24](https://github.com/adnan-azmat/speechrelay/issues/24) | `P1` | EPIC B | Decide the latency-tier product |
| `SR-025` | [#25](https://github.com/adnan-azmat/speechrelay/issues/25) | `P2` | EPIC B | Batch transcription endpoint |
| `SR-026` | [#26](https://github.com/adnan-azmat/speechrelay/issues/26) | `P2` | EPIC B | Client SDKs |
| `SR-030` | [#27](https://github.com/adnan-azmat/speechrelay/issues/27) | `P1` | EPIC C | Usage metering pipeline |
| `SR-031` | [#28](https://github.com/adnan-azmat/speechrelay/issues/28) | `P1` | EPIC C | Subscription and payments |
| `SR-032` | [#29](https://github.com/adnan-azmat/speechrelay/issues/29) | `P1` | EPIC C | Quota and rate limiting |
| `SR-033` | [#30](https://github.com/adnan-azmat/speechrelay/issues/30) | `P1` | EPIC C | Pricing model |
| `SR-040` | [#31](https://github.com/adnan-azmat/speechrelay/issues/31) | `P1` | EPIC D | Domain, DNS and TLS |
| `SR-041` | [#32](https://github.com/adnan-azmat/speechrelay/issues/32) | `P2` | EPIC D | Marketing site |
| `SR-042` | [#33](https://github.com/adnan-azmat/speechrelay/issues/33) | `P1` | EPIC D | Live playground |
| `SR-043` | [#34](https://github.com/adnan-azmat/speechrelay/issues/34) | `P1` | EPIC D | Customer dashboard |
| `SR-044` | [#35](https://github.com/adnan-azmat/speechrelay/issues/35) | `P1` | EPIC D | Documentation site |
| `SR-045` | [#36](https://github.com/adnan-azmat/speechrelay/issues/36) | `P2` | EPIC D | Status page |
| `SR-050` | [#41](https://github.com/adnan-azmat/speechrelay/issues/41) | `P1` | EPIC E | Observability stack |
| `SR-051` | [#42](https://github.com/adnan-azmat/speechrelay/issues/42) | `P2` | EPIC E | Autoscaling on the right signal |
| `SR-052` | [#43](https://github.com/adnan-azmat/speechrelay/issues/43) | `P1` | EPIC E | CI/CD pipeline |
| `SR-053` | [#44](https://github.com/adnan-azmat/speechrelay/issues/44) | `P1` | EPIC E | Staging environment |
| `SR-054` | [#45](https://github.com/adnan-azmat/speechrelay/issues/45) | `P2` | EPIC E | Backup, DR and runbooks |
| `SR-060` | [#46](https://github.com/adnan-azmat/speechrelay/issues/46) | `P0` | EPIC F | Privacy policy, ToS, DPA |
| `SR-061` | [#47](https://github.com/adnan-azmat/speechrelay/issues/47) | `P0` | EPIC F | Data retention and deletion |
| `SR-062` | [#48](https://github.com/adnan-azmat/speechrelay/issues/48) | `P1` | EPIC F | Regional data residency |
| `SR-063` | [#49](https://github.com/adnan-azmat/speechrelay/issues/49) | `P1` | EPIC F | Consent for recording |
| `SR-070` | [#50](https://github.com/adnan-azmat/speechrelay/issues/50) | `P0` | EPIC G | ~~Paired accuracy gate on the serving CPU~~ (closed 2026-08-21, passed — ASR path only) |
| `SR-071` | [#51](https://github.com/adnan-azmat/speechrelay/issues/51) | `P1` | EPIC G | Measure 4-speaker MT concurrency |
| `SR-072` | [#52](https://github.com/adnan-azmat/speechrelay/issues/52) | `P2` | EPIC G | Confidence intervals on capacity |
| `SR-073` | [#53](https://github.com/adnan-azmat/speechrelay/issues/53) | `P2` | EPIC G | Long-session soak |
| `SR-080` | [#54](https://github.com/adnan-azmat/speechrelay/issues/54) | `P1` | EPIC H | ~~Repo conventions for agents~~ |
| `SR-081` | [#55](https://github.com/adnan-azmat/speechrelay/issues/55) | `P1` | EPIC H | Fast deterministic test tier |
| `SR-082` | [#56](https://github.com/adnan-azmat/speechrelay/issues/56) | `P1` | EPIC H | ~~Benchmark harness runnable anywhere~~ |
| `SR-083` | [#57](https://github.com/adnan-azmat/speechrelay/issues/57) | `P1` | EPIC H | Move this backlog to GitHub Issues |
| `SR-084` | [#4](https://github.com/adnan-azmat/speechrelay/issues/4) | `P1` | EPIC 0 | Attribute NOTSOFAR-1 on the SE-DiCoN-en model card |
| `SR-085` | [#13](https://github.com/adnan-azmat/speechrelay/issues/13) | `P0` | EPIC 0 | ~~The production run command could not start the service~~ |
| `SR-086` | [#14](https://github.com/adnan-azmat/speechrelay/issues/14) | `P2` | EPIC 0 | ~~Bake the cache env vars into the Dockerfile~~ |
| `SR-087` | [#38](https://github.com/adnan-azmat/speechrelay/issues/38) | `P2` | EPIC E | Express a 2x2-core worker layout in the Azure template |
| `SR-088` | [#39](https://github.com/adnan-azmat/speechrelay/issues/39) | `P2` | EPIC E | Scale the admission set with the worker width |
| `SR-089` | [#40](https://github.com/adnan-azmat/speechrelay/issues/40) | `P3` | EPIC E | `README.md`'s container transcription example is wrong |
| `SR-090` | [#58](https://github.com/adnan-azmat/speechrelay/issues/58) | `P1` | EPIC E | No graceful degradation at the overload boundary |
| `SR-091` | [#59](https://github.com/adnan-azmat/speechrelay/issues/59) | `P1` | EPIC G | MT and TS accuracy on AMD are still ungated |
| `SR-092` | [#60](https://github.com/adnan-azmat/speechrelay/issues/60) | `P0` | EPIC B | ~~No supported way to deliver an auth credential~~ (closed 2026-08-22 — Key Vault secret → `/etc/dicon/credential` → `DICON_AUTH_HEADER_FILE`; proven on a real host 2026-08-22, uid 1000 reading it via group 2000) |
| `SR-093` | [#61](https://github.com/adnan-azmat/speechrelay/issues/61) | `P0` | EPIC 0 | The deployment template cannot succeed on a first run (RBAC ordering deadlock) — **fixed**, commit `cff138f`, re-proven on a second real deployment 2026-08-22; committed on `perf/engine-efficiency`, **not pushed**; issue not yet closed |
| `SR-094` | [#62](https://github.com/adnan-azmat/speechrelay/issues/62) | `P1` | EPIC E | Nothing owns building the container image in Azure |

*Struck-through rows are closed issues — `DONE` at migration, or closed since
(SR-070, SR-020, SR-092). Rows added after the migration carry the issue they
were filed as.*

## Epics

| epic | label | theme |
|---|---|---|
| EPIC 0 | `epic-0` | Blockers that stop everything else |
| EPIC A | `epic-a` | Cloud-agnostic serving |
| EPIC B | `epic-b` | API product surface |
| EPIC C | `epic-c` | Metering, billing, subscriptions |
| EPIC D | `epic-d` | Web presence |
| EPIC E | `epic-e` | Operations |
| EPIC F | `epic-f` | Legal and compliance for voice data |
| EPIC G | `epic-g` | Model and accuracy debt |
| EPIC H | `epic-h` | Agentic development platform |
