# CLAUDE.md — working agreement for agents in this repo

## What this is

SpeechRelay (`dicon_serve`) is a **CPU-only streaming speech-AI service** being
turned into a commercial API at `speechrelay.online`. It does two things
off-the-shelf ASR APIs mostly don't: **multi-talker (MT)** transcription —
separating simultaneous speakers out of one mixed stream — and **target-speaker
(TS)** transcription — transcribing only an enrolled voice and ignoring everyone
else. The pipeline is a streaming Sortformer diarizer (fp32, 4 speaker slots) →
STNO masks → DiCoN encoder + RNNT ASR (dynamic per-channel int8), fed in 320 ms
chunks behind a FastAPI/WebSocket service. The fine-tuned checkpoint is
`Adnan256/SE-DiCoN-en` on Hugging Face (gated).

## Repo layout

| path | what lives there |
|---|---|
| `dicon_serve/` | the package. `model/` (DiCoN encoder, FDDT, enrollment, loading), `streaming/` (diarizer, batched ASR, alignment, events, timeline), `service/` (FastAPI app, scheduler, session, engine, metrics, protocol), `pipeline.py` whole-file wrapper, `prequant.py` int8 artifact, `cli.py` |
| `dicon_serve/service/` | the network service: `app.py` routes/auth, `scheduler.py` owner loop and admission, `real_engine.py` model ownership, `session.py`, `protocol.py` versioned event schema |
| `scripts/` | benchmarks, evaluations, artifact builder, `env.sh` (threads/OMP/HF env), client |
| `slurm/` | `sbatch` wrappers that run the heavy scripts on the HPC cluster; never run these on a login node |
| `tests/` | the fast tier plus a `slow` tier that restores the real 3 GB checkpoint |
| `docs/` | the authoritative record — see below |
| `deploy/` | `azure/` Bicep + cloud-init for the dev VM |
| `docker/` | `Dockerfile` for the serving image. **It builds** — authoritative Slurm build job `2892`, 2026-08-22 (source commit `6f75873`): amd64, uncompressed image 2,357,802,300 B / 2.196 GiB, 13 layers (OCI archive `dicon-serve-2892.oci.tar`, 718,847,488 B — do not quote the archive size as the image size or vice versa), 204 s, 188/188 constraint pins matched, 288 passed / 16 skipped in-image, all five gates true. It supersedes job `2733` (2026-08-21), which stays named as the previous authoritative build — 2733's own image predated SR-020 and SR-092 and shipped with **no auth fence at all**: job `2874` measured its `/v1/metadata` returning 200 unauthenticated, with no `auth_configured` key, so deploying those bytes under SR-092's `DICON_HOST=0.0.0.0` cloud-init change would have started an unauthenticated service on a routable address. See `docs/OPEN_ITEMS.md`. **It also runs** — smoke job `2893`, 2026-08-22, **all 36 gates true**: three arms — bare, production's `--read-only` hardening, and uid 1000 with a mounted credential file — start the service from the archive, load both models, serve `/ready` and `/v1/metadata`, return a real MT transcript over a WebSocket and shut down clean, with byte-identical transcripts across all three. Three gates armed for the first time against this rebuild (unarmed against 2733's image): SR-092's credential file was read inside a container for the first time ever — mounted read-only, read by uid 1000 with `CapEff`/`CapPrm` both zero — an unauthenticated request got a real 401, and the file's second line rotated cleanly. Read that narrowly: 32.79 s clip, so **no** capacity or accuracy claim; the uid-1000 arm is a rootless-single-mapping `--uidmap` workaround, so on this cluster alone it does **not** prove production's `--group-add 2000` read of a `0640 root:dicon` file (that read succeeds through owner bits under single mapping, never through the group), and it proves the run command's FLAGS, not `cloud-init.yaml` end to end. **Both of those gaps are now closed, on a real host, not on this cluster.** RG `sr-deploy-proof` (2026-08-22, `centralindia`, deployed and deleted the same day) ran `cloud-init.yaml` end to end (43.91 s, 0 module failures) and read the credential as uid 1000 through supplementary group 2000 for real — `uid=1000(serve) gid=1000(serve) groups=1000(serve),2000` against the `0640 root:dicon` file — the one property this Slurm cluster is structurally incapable of proving. CI now runs the fast tier plus `scripts/check_deploy_assets.py` on every push, and the registry now exists and holds these bytes by digest — `speechrelayacr.azurecr.io/dicon-serve@sha256:95cc213c9a429ca596da77182516aae733c37adce1ebe9566d2c89f3586f57a4` (`docs/DEPLOYMENT.md`) — and `sr-deploy-proof` pulled exactly that digest, the first pull ever from this registry. That deployment also found an RBAC ordering deadlock — the role assignments deployed after the VMSS, but the VMSS health probe needs the credential they unlock, so the template could not succeed on a first-run `az deployment group create` (the roles had to be created by hand before the same instance recovered unaided). **That is now FIXED** (SR-093/#61, commit `cff138f`, pushed): the identity is user-assigned, so the roles no longer depend on VMSS output, and the VMSS explicitly depends on them. Re-proved on RG `sr-deploy-proof2` (2026-08-22, `centralindia`, deployed and deleted the same day) — one clean `az deployment group create` into an empty RG, exit 0, **no manual role assignment**, roles at 17:54:26–30 and the VMSS at 17:54:46, then `/ready` 200, unauthenticated `/v1/metadata` 401, authenticated 200, uid 1000 reading the credential through group 2000, image pulled by digest. Read it narrowly: ARM returned `Succeeded` in **62 s, before instance health was waited on** — a green deployment is *not* evidence of a working fleet, and `/ready` was confirmed separately ~15 min later; **no capacity, RTF or accuracy number came from it** (nothing benchmarked, no audio sent, `instanceCount=1`). **Hash pinning is DONE** (196/196 pins, nemo-toolkit via its direct-URL `#sha256=` fragment in both `docker/Dockerfile` and `requirements.txt`), and **byte reproducibility of the OCI archive is ACHIEVED** (2026-08-23): three cold builds at `HEAD 93f1177` — `3025`/`3026` on node08 and `3028` on node02, all `subid_mode single`, all six gates true — produced the identical archive `614b973dbdf1f168d1a8e5936be12d2ffc5de0ddfd31e9f245d1ad103d8072f1` (710,799,360 B, `oci_manifest_digest sha256:2545f8f6…`), verified with `cmp` over the full bytes rather than by comparing recorded hashes. Read it narrowly: same podman 4.9.4, same distro, rootless single mapping, and **cross-builder-type identity is still deferred to #62**. **Compare `oci_archive_sha256` and `oci_manifest_digest`, never `image_digest`** — that field reads podman's LOCAL `--format docker` store, whose config carries build-container-specific fields that never reach the published artifact, so it differs between identical builds by design. Two reversible judgement calls were made to get there — `--omit-history` (costs `podman history` on the shipped image) and ASLR off for the build (a build-process personality, never recorded in the image). **No capacity, RTF or accuracy number came from any of these builds.** See `docs/DECISIONS.md`, `docs/JOURNAL.md` and `docs/OPEN_ITEMS.md` |

## Tests

The fast tier is pure unit/integration, no model, no audio — **551 passed, 13
skipped**, measured 2026-08-30 after that day's seven landed lanes (`776ecd7`),
in 21 s on the login node. It was **530 passed** at the start of that session,
and **427 passed, 13 skipped** on 2026-08-29; the clean-checkout baseline at
`8a55368` was **386 passed, 13 skipped**.
Earlier the same day it was 391 collected (378 passed, 13 skipped) after #33's
scoped short-lived tokens and the WebSocket subprotocol credential, and 376
collected (363 passed) before that work.
On 2026-08-28: 361 collected (348 passed) after the metering emit path,
and 354 collected (341 passed) after the #58 admission-width tests; the
2026-08-25 figure was 350 collected (337 passed, 13 skipped). CI hosts skip two
more (`test_cpuset.py`, one whole core), so **15 skipped there is normal** and
is not a regression.
Login-node wall time was 246 s on that run, but most of that is not test cost:
the first NeMo import paging off NFS measured ~141 s on 2026-08-22, and this
run shared the node with a `pnpm install`, so **no new test-cost figure was
isolated** — do not quote one from it. The earlier "304 collected", "290 tests
/ 113 s" and "~12 s on an unloaded host" figures all predate the tier's growth. This is the one check that is safe to run
on a login node; everything heavier goes through `slurm/`:

```bash
/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q
```

(Use that interpreter, or any env installed per `README.md#install`; the base
conda python is 3.9 and cannot import the stack.)

**SR-081: the fast tier must pass on every commit.** No exceptions, no "it was
already failing". Keep it fast and deterministic — do not add model loads,
network calls, or sleeps to it.

The slow tier proves the serving path actually works and needs the checkpoint:

```bash
DICON_RUN_SLOW=1 DICON_NEMO_PATH=... pytest tests -q     # or: sbatch slurm/real_tests.sbatch
```

## Hard invariants — do not violate these

Every one of these was measured. Breaking one is a regression, not a tradeoff.

1. **Sortformer has exactly 4 speaker slots. Full stop.** There is no larger
   checkpoint. Do not write code, config, or docs that imply 5+.
2. **`max_asr_batch_rows = 2`.** Dynamic int8 picks activation scales over the
   *batched* tensor, so a row's output depends on its co-tenants. Paired
   2,620-cut gates passed only at ceiling 2; 4/8/16 all failed the +0.10 pp
   non-inferiority rule. Do not widen it from a throughput benchmark.
3. **Keep int8 (per-channel, ASR only).** fp16 is 3–4.5x *slower* on CPU (kernel
   dispatch, not memory) and bf16 is 4x slower pre-Sapphire-Rapids. The RNNT
   decoder/joint stay fp32. **Never quantize the diarizer** — no speedup at all,
   +0.58 pp cpWER.
4. **Isolated microbenchmarks lie.** An `nn.Linear` probe said int8 bought
   nothing on AMD; end-to-end it is 1.68x faster than fp32. Judge with
   end-to-end, long-session measurements.
5. **`att_context` default `[70, 13]` is optimal.** Lower lookahead is worse on
   *both* axes: `[70,6]` costs +0.58 pp cpWER, `[70,1]` costs +1.76 pp **and**
   raises RTF 4.7x. There is no "faster tier" to ship.
6. **TS enrollment must be the full 12 s.** Shorter silently misses the
   192-frame Sortformer prefill gate and costs 3x on setup (0.251 s → 0.750 s).
7. **The int8 artifact is build-architecture-specific.** Two AMD builds agree
   byte-for-byte; the Intel build differs. Build once, publish once with
   `SHA256SUMS`. Rebuild-verification only works on matching silicon.
8. **arm64 is ruled out.** The artifact is FBGEMM-packed x86.
9. Other pinned defaults with evidence behind them: diarizer cadence `12:4`,
   `fifo_len=188` (40 costs +11.1 pp DER in speaker confusion), right context 4
   (rc 1 costs +10.1 pp DER), `min_active_s=1.0`, FDDT fusion on.

### The rule

**Read `docs/DECISIONS.md` before changing any configuration default.** It
records what was tried, what it measured, and the verdict — including a long
list of obvious ideas that were measured and rejected (ONNX Runtime, torchao
per-token quant, `torch.compile`, GGUF/ggml, flicker smoothing, low-rank FDDT,
STNO substitution). If you are about to change a knob, the measurement is
probably already there. If you change one anyway, say what evidence overrides
the recorded evidence.

## Measurement discipline

Capacity and accuracy claims in this project carry evidence, or they are not
made.

- **Sessions must be ≥ 120 s** to support any capacity claim. Lag accumulates
  whenever a worker is below realtime, so short clips hide the deficit — the
  same host read 3.13 s lag at 12 s of audio and 11.02 s at 30 s under identical
  load.
- **Lag must be FLAT, not merely small.** A rising lag curve means the worker is
  below realtime and the number only gets worse from there.
- **Never extrapolate capacity, and always measure the worker layout too.**
  Scaling a 16-core profile down predicted 3 MT sessions on 4 cores; one 4-core
  worker actually does 1, and two 2-core workers do 2.
- **Never quote a number from a 12-second benchmark arm.** The §7/§13 figures in
  `docs/AZURE_VALIDATION.md` (12 MT / 4 TS per 16-core host) are exactly this and
  are not trustworthy — that is what SR-008 exists to fix.
- Say where a number came from and what it does *not* cover. Proxy metrics
  (frame agreement, diarization F1, token-ID equality on a 10 s wav) have each
  hidden a real long-session failure in this project at least once.

## Docs are authoritative — update them as part of the work, not after

| doc | role |
|---|---|
| **GitHub Issues** | **the ticket queue and single source of truth for what to work on** — <https://github.com/adnan-azmat/speechrelay/issues>. `gh issue list --label P0 --state open`. Work top-down within priority, one ticket at a time. Say which issue you are taking before writing code, and close it as part of the work. |
| `docs/BACKLOG.md` | **no longer the queue** — an SR-number-to-issue index, kept so existing `BACKLOG.md SR-xxx` references still resolve. Migrated 2026-08-21 (SR-083). |
| `docs/DECISIONS.md` | what was tried and rejected, with evidence. Read before changing a default; add an entry when you settle one. |
| `docs/HANDOFF.md` | compact CURRENT-state snapshot for a new session. Keep it current, not chronological. |
| `docs/OPEN_ITEMS.md` | known limits and honest edges |
| `docs/AZURE_VALIDATION.md` | the complete cloud/AMD benchmark record, including the mistakes. Read before choosing an Azure SKU. |
| `docs/LICENSING.md` | what the model and code licences permit (commercial serving: permitted; attribution owed) |
| `docs/DEPLOYMENT.md` | production config, capacity, VM sizing, operational rules |
| `docs/GO_LIVE.md` | the ordered runbook for putting the playground in front of real users: what blocks it, which steps are the owner's, and what has and has not been proven |

Supporting reference: `docs/DELEGATION.md` (other CLI models, and what
they get wrong), `docs/CONFIGURATION.md` (every knob), `docs/API.md`
(protocol), `docs/DESIGN.md` (code arrangement), `docs/PERFORMANCE.md`,
`docs/ACCURACY.md`, `docs/TROUBLESHOOTING.md`, `docs/HISTORY.md`.

Never invent completed work in a doc. If something was not measured, say it was
not measured.

## Security and cost rules

- **Never print the HF token** (`~/.cache/huggingface/token`) or any Azure
  subscription/tenant ID — not in logs, output, commits, or docs. Use the token;
  never echo it.
- **`_authorize()` in `dicon_serve/service/app.py` is still a complete no-op
  when `DICON_AUTH_HEADER` is unset.** Since SR-020 that hazard is *fenced*, not
  removed. `server.py`'s `resolve_bind_host()` defaults `DICON_HOST` to
  `127.0.0.1` and **refuses to start** on any non-loopback address while
  `DICON_AUTH_HEADER` is unset, so an unauthenticated worker can no longer end
  up on a routable address by omission. `DICON_AUTH_DISABLED=1` is the
  deliberate per-process escape hatch; it logs an `error`-level
  `auth.disabled_on_routable_bind` event on every start, and the posture is
  readable as `auth_configured` in `/v1/metadata` and as the
  `dicon_auth_configured` gauge on `/metrics`. Two layers therefore stand
  between the service and the internet — the bind default and the NSG, which
  opens nothing but SSH — where before there was only the NSG. Neither is a
  substitute for a credential: opening a port still requires configuring one in
  the same change, ticket **SR-020**. **SR-092 built the delivery path**
  (`DICON_AUTH_HEADER_FILE`, a Key Vault secret fetched at boot into
  `/etc/dicon/credential`, one accepted credential per line so rotation costs no
  401s), which is why `cloud-init.yaml` may now set `DICON_HOST=0.0.0.0` — it
  ran end to end on real host `sr-deploy-proof` on 2026-08-22 (deployed and
  deleted that day), proving uid 1000 reads through supplementary group 2000
  (the Slurm cluster cannot prove that). The first-run deadlock it also found is
  **fixed** (`cff138f`, pushed) and re-proved on RG
  `sr-deploy-proof2`; what remains is that it is one credential per FLEET. Issuance,
  per-project scoping and revocation are still SR-021. See
  `docs/OPEN_ITEMS.md`. Never a side effect of other work.
- `TableKeyStore` consumption accounting is ETag-conditional and verified
  against real Azure Table Storage; a missing ETag or exhausted bounded retry
  raises rather than issuing an unconditional write.
- **Ask the owner before creating billable cloud resources or exposing anything
  publicly.** The go-live worker SKU is `Standard_F16als_v6` (16 vCPU,
  `centralindia`) and its measured hourly price is **$0.6260/hr** — verified
  2026-08-30. It was an `F4als_v6` at $0.157/hr when that figure was first
  written and has since been resized; $0.157 survives elsewhere in the docs as
  the per-session-hour price at the 4x4 MT layout, which is what made the stale
  VM number invisible. `az vm deallocate` stops billing, `az vm stop` does
  **not**. A deallocated VM still holds quota. After `sr-mt-01` and its OS disk
  were deleted, `centralindia` reads 0/20 Total Regional vCPUs, so all 20 are
  free.
- Do not run checkpoint tests or benchmarks on a shared login node — submit them
  through `slurm/`.

## Delegating to other CLI models

`codex` (`gpt-5.6-terra`) and `opencode` (`opencode-go/qwen3.8-max` and
`opencode/muse-spark-1.3-contributor-free`) are installed on the login node
and verified working, alongside `.claude/agents/` subagents on **Sonnet**.
**Capability order for delegated work is `terra` ≈ `qwen3.8-max` > `sonnet` >
`muse-spark`** — match the model to the DIFFICULTY of the task:

| work | who |
|---|---|
| Investigation, judging evidence, deciding, reviewing, verifying, committing, merging | the orchestrator (Opus) — never delegated |
| Difficult or long work: multi-file implementation from a spec, security-critical or vendored files, anything where a wrong answer is expensive | `codex -m gpt-5.6-terra`, or `opencode -m opencode-go/qwen3.8-max --variant medium` |
| Medium or easy work: new files against a precise spec, applying exact text, bounded single-file edits, config, boilerplate | `opencode -m opencode/muse-spark-1.3-contributor-free --variant high` |
| Cluster/Slurm work | a Claude `general-purpose` subagent — codex cannot submit Slurm jobs (`workspace-write` blocks the controller) |

**The expensive model does the thinking and the reviewing; the cheap models do
the typing** — hand them the answer to type, not the problem to solve.
`muse-spark` gets medium/easy work only: if a task needs judgment about this
repo's invariants, it is a Sonnet, terra or qwen task. Naming the tier is not enough —
**name the specific files or edits that go to the cheap model**, because a brief
that delegates in the abstract does not get followed (measured 2026-08-23: a
whole session ran without invoking either CLI once).

**Parallelize independent work on DISJOINT file sets.** A running build, a docs
write-up and an unrelated fix are three concurrent jobs, not three turns. The
constraint is correctness, not politeness: two agents in one file corrupts it,
and only one agent commits at a time — explicit paths, never `git add -A`. When
work is genuinely serial (build → compare → diagnose → rebuild), say so rather
than pretending to parallelize.

**Give these CLIs generous timeouts (hours) and run them in the background.** A
run that is working may legitimately exceed 30 minutes; that is fine, do not
kill it. Kill on **stall** — output that has stopped growing AND a clean `git
status` — never on elapsed time alone. Always check the exit status: `124` (or
`143` through a pipe) means it produced nothing, which looks identical to
success if you only read the tail of its output.

Invocations, measured failure modes, and the facts you must paste in (these
models cannot know this repo's invariants) are in
[`docs/DELEGATION.md`](docs/DELEGATION.md). Two rules from it are load-bearing:
**verify every `file:line` you hand them** — they copy bad citations straight
through — and **read the final file, never the model's summary of it.**

## How to work here

- **Measure, don't assume.** If you state a number, say where it came from.
- **Correct the owner when he is wrong, with the evidence.** Two significant
  errors (inverted latency tiers, "TS max 2 sessions") were caught exactly that
  way. Equally, when he overrules a caution of yours and is right, say so.
- Smallest complete change that satisfies the stated acceptance criteria. No
  drive-by refactors.
- **Commit at meaningful boundaries.** A finished ticket, a reviewed lane, a
  defect fixed with its regression test — anything coherent enough to describe in
  one line and worth finding again in the history. Run the verification first and
  quote its real numbers in the message. Never commit broken or half-finished
  work, and never batch unrelated changes into one commit.
- **Delegated lanes never commit.** A lane hands back a working tree; the
  orchestrator reviews it, re-runs the verification itself, and commits. Only one
  agent commits at a time.
