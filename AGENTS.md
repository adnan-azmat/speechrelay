# SpeechRelay core working agreement

This repository is the core service. Read `docs/DECISIONS.md` before changing a default and use the central queue: <https://github.com/adnan-azmat/speechrelay/issues>, where this repository's work carries the `repo:speechrelay` label (`gh issue list -R adnan-azmat/speechrelay --label repo:speechrelay --label status:ready`). The five sibling repositories file their work in the same queue under their own `repo:*` labels. On another host, activate any README-supported Python >=3.10 environment instead of the cluster path below. Do not invent completed measurements. The issues and receipts carry machine-readable state — what landed and what was verified.

## Sessions

Sessions start from the workspace folder `/home3/adnan/repos/SpeechRelay`
(repository `adnan-azmat/speechrelay-workspace`) and follow the session cycle in
its `AGENTS.md`, including sessions whose work is entirely in this repository.
The handoff is `../docs/HANDOFF.md`; standing rules are `../docs/STANDING.md`;
delegation rules are `../docs/DELEGATION.md`. On GitHub:
<https://github.com/adnan-azmat/speechrelay-workspace>.

An agent given a single task in this repository without that cycle runs
`PATH=/home3/adnan/conda-envs/dicon-cpu/bin:$PATH python scripts/session_doctor.py --json --probe-github`
at start, announces the issue and its owned paths, and at the end updates the
issue and any check receipt it requires.

This repository keeps the one decisions record for all repositories:
`docs/DECISIONS.md`. Owner answers from any session are recorded there.

The owner has assigned the orchestrator local review, verification and commit
of completed scoped work, and (owner, 2026-09-15) pushing those reviewed commits
to `main` in the SpeechRelay repositories, then confirming CI; see
docs/DECISIONS.md. This does not grant deployment of cloud resources, public
exposure, legal publication or spending authority. Respect existing specific
approvals and platform permissions; report any persistence failure instead of
claiming the next session can see unavailable work.

## Non-negotiable evidence and safety rules

- Preserve owner-approved serving defaults (DECISIONS 2026-09-27, #251). The default engine is HEAT4 with N3: up to eight speaker identities per session, at most four recognized at once, MT only, one session per worker with two 8-core workers per 16-core VM (#259, AZURE_VALIDATION §37; one 16-core worker is the alternative the worker also accepts), the HEAT4 ASR from the pre-quantized per-channel int8 artifact with pinned hashes. `DICON_ASR_ENGINE=dicon` is the rollback and the only TS engine, and serves at most four speakers. Both: `max_asr_batch_rows = 2`; int8 for ASR only, so N3, the RNNT decoder and joint stay fp32; `att_context=[70, 6]` (owner, 2026-10-07, #337); architecture-specific x86 FBGEMM artifacts, no arm64 artifact; released N3 cadence `6:2` (owner, 2026-10-07, #337), speaker cache 264, `min_active_s=1.0`, FIFO 192 with update period 198 (fifo + chunk) on HEAT4 (owner, 2026-09-28) and FIFO 264 with update period 222 on `dicon`; N3 on the CPU uses the dense attention path in `n3_private/transformer_encoder.py` (fp32 RoPE inference only; N3 probabilities identical to six decimals on 24 held-out windows, 59% less N3 time), and the HEAT4 ASR caches its positional projections, decodes on raw logits and leaves the label loop once no row is active (`model/asr_fast_paths.py`; the same words on the tested data, contracts in workspace `docs/planning/2026-09-28/n3-efficiency/review-3/REVIEW-3.md`); the scheduler stops collecting once every streaming session has supplied audio (#259); HEAT4 holds a word back only to the first speech, within the 2 s preroll, on a stream that has no row yet (`_replay_floor`, #337), which publishes the same words as the fixed 2 s hold; FDDT fusion on; full 12-second TS enrollment on `dicon`. Nothing may claim more than four speakers outside HEAT4 or more than eight anywhere (`tests/test_docs_capacity_consistency.py`), and no capacity figure is published.
- Capacity claims need >=120-second sessions, flat lag, and measured worker layout. Do not extrapolate or turn a short/proxy result into accuracy, capacity, RTF, or deployment evidence.
- No cloud resources, public exposure, network calls, sockets, credentials, or billable action without owner authorization. Never print tokens, credential contents, subscription IDs, tenant IDs, or environment values.
- Heavy checkpoint tests and benchmarks go through Slurm, never a shared login node. The fast tier remains deterministic and model/network/sleep-free.
- Never `git add -A`: a live `.env` sits untracked. Stage explicit paths.

## Roles and the review standard

The orchestrator investigates, judges evidence, decides, reviews, verifies, commits, and integrates. Implementation may be delegated; delegated implementers do not commit. In a single-agent session the orchestrator may implement, then perform a separate review and verification pass before committing. One agent commits at a time, and nobody commits or pushes unless the owner assigned that role.

- Before typing, write the decided-spec checklist (issue/acceptance and falsification, owned paths, invariants, interfaces, tests, evidence required, owner action). Resolve routine implementation choices within the accepted scope yourself. If a material product decision or required authority is missing, stop only the dependent work, prepare a recommendation and continue independent work. Make the smallest complete change; no drive-by formatting or refactors.
- Review asks: in owned paths, every invariant preserved, no cloud/network/secret behavior, acceptance and falsification met, focused negative test where relevant, exactly what was run stated. Review reads the final file, never a summary, and reruns the verification itself. Reject mutable HEAD/test-count/deployment-status prose and claims without dated evidence.

## Delegating to other CLI models

Routing, launch commands, worktree isolation, and the wait/kill and review rules for codex and opencode lanes live in one place for all six repositories: `../docs/DELEGATION.md` in the workspace from a standard checkout, or <https://github.com/adnan-azmat/speechrelay-workspace/blob/main/docs/DELEGATION.md>. Read it before launching a lane. It adds lane mechanics on top of this file and never relaxes a rule above.

## Commands

| command | proves |
|---|---|
| `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q` | the fast tier (deterministic, model-free) |
| `ruff check .` and `ruff format --check .` | lint and formatting (two named exclusions in `pyproject.toml`) |
| `python scripts/check_text_hygiene.py --base <sha> --head HEAD` | changed-file hygiene: final newline, trailing whitespace, tab indentation, Ruff on changed Python; never rewrites |
| `python -m pytest tests/test_session_doctor.py tests/test_check_text_hygiene.py -q` | the governance tests CI runs in its own job |
| `node --test deploy/monitor/monitor.test.mjs` | the external monitor's logic (#41; `deploy/monitor/README.md`) |
| `python scripts/check_deploy_assets.py` | offline deploy-asset checks (needs `az` with Bicep, and `cloudflared`) |
| `python scripts/session_doctor.py --json --probe-github` | read-only readiness report; anything it cannot verify is unknown or stale, never success |

`.speechrelay/repo.json` is the tracked manifest the doctor validates. `python scripts/session_doctor.py --write-evidence` records a check receipt in the gitignored `.speechrelay/check-evidence.json`; it refuses a dirty tree. The five JavaScript repositories use a different manifest and receipt layout on purpose; the workspace's `docs/DELEGATION.md` has the mapping.

## Claude Code

`CLAUDE.md` is a symlink to this file, so there is one agreement. Claude Code additionally reads `.claude/agents/` (subagents: `implementer`, `investigator`, `reviewer`, `security-reviewer`, `benchmark-reviewer`; reviews are read-only) and `.claude/skills/` (`azure-proof-deploy`, and the vendored Neon skills). The handoff agent `docs-handoff` and the `delegating-lanes` skill live in the workspace repository. Other agents can read those files as plain Markdown.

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

## Traps

**The TS evidence gate has one definition; never write a local one.**
`dicon_serve/service/target_evidence.py` (`required_frames`, `first_active_frame`, `update_activity_window`); seconds to frames is `ceil` (12.5 frames/s → 13), not `int` or `round`.
Streaming must evaluate after every frame, not per chunk; batch and streaming must agree on a whole trace (#111).

**Changing the gate changes the meaning of every recorded result.**
Re-sweep admission from `slot-activity-*.jsonl`, but cpWER needs a new decode; compare runs only under the same gate. `ACCURACY.md` §9f tables are regenerated from `sweep-11247.json`, all three.

**The slot-activity dump has no `target_speaker`.**
It holds five sweep keys; attribute by joining `result-*.json` `trials[i]` to dump line `i` per shard (the `-all.jsonl` cannot be joined), using the manifest whose `manifest_sha256` the run recorded.

**A score that needs the whole recording is not a gate.**
§9j's cosine separated over whole meetings; at lock time (~1–2 s) it is flat (§9k). Libri2Mix curves (§9f) do not govern meetings (§9g); tightening the gate is already refuted there.

**A run on a dirty tree cannot be cited.**
Harnesses record `git_dirty` at model load; 2026-09-16 an uncommitted docs edit invalidated 11 of 15 shards. Commit first, smoke with `--limit 8`, submit with `sbatch`.

**The meeting harness starts `status: "failed"` and writes `"passed"` only at the end.**
`scripts/evaluate_ts_admission_meetings.py`: a `"failed"` checkpoint with no `traceback` is still running.

**Meeting evaluation data has traps.**
Eval speakers are absent from `enroll_solo_spans_*`; build solo spans from eval cuts excluding the meeting under test. `nsf_eval_small_gt` has 5- and 7-speaker cuts: filter ≤4. Shard long AMI meetings by session.

**Tests that read the checkout must not read at import time.**
Pytest collects before deselecting `-m "not requires_repo_checkout"`, and the image copies only `dicon_serve/`, `scripts/`, `tests/`. Read in fixtures, mark new repo-reading tests, and simulate that filter locally.

**Creating a GitHub-OIDC Azure identity by hand fails twice.**
The subject is immutable (`repo:<owner>@<id>/<repo>@<id>:ref:...`; name-only gives `AADSTS700213`), and AcrPush cannot schedule `az acr run`: add Container Registry Tasks Contributor. `scripts/create_publish_identity.sh` does both.

**The `azure/login` step prints client, tenant and subscription IDs in the Actions log.**
Read them to diagnose; never copy them into an issue, commit or handoff.

**There is no workflow linter here.**
`yaml.safe_load` proves a workflow parses, nothing about action semantics; say so.

**Raising the ingress tier is public exposure; the worker tier is not.**
`api.speechrelay.online` resolves to the Cloudflare tunnel; only capacity 0 keeps it unreachable. Every test deploy passes `ingressInstanceCount=0`.

**nginx counts upstream connections per process unless the upstream has a `zone`.**
Without `zone`, simultaneous WebSocket connects handled by different nginx processes each saw both workers idle and picked the same one; locally 8 of 40 two-client bursts lost a session (#82). Keep the zone, and keep `max_fails=0`: a full worker answers the ingress's marked upgrade with 503, which would otherwise mark it down and turn `/ready` into 502 while both are full.

**`az vmss run-command` returns only about the last 4 KB of a script's output.**
A long output loses its start silently: one run-command for both containers saved only `dicon-serve-1` in both #261 runs. `capture_worker_logs.sh` now runs one per container, fetches the compressed log in 3000-byte pieces and fails when the line count that arrived differs from the VM's (#266). Do the same for any new capture: small outputs, pieces, totals first.

**`check_deploy_assets.py` guards the template's default image digest, not what a deployment passes.**
Adding a digest to `KEYSTORE_CAPABLE_IMAGE_DIGESTS` claims its build passed the pins; check image build dates against the commit before spending compute.

**Filter a pinned tool's upgrade notice by its exact text.**
#110: `az` prints "A new Bicep release is available"; the checker removes that line only. Never ignore all WARNING lines.

**Ruff: `# noqa: E402` fails `RUF100` because E402 is ignored in `pyproject.toml`.**
E501 also skips lines long only because of a trailing `# noqa` (unverified 2026-09-17); check `awk 'length > 100'`.

**The doctor caps each check at 10 s (`_COMMAND_TIMEOUT_SECONDS`).**
Under load `governance_tests` records `unknown`; run the governance test files directly for a real count.

**Regenerate contract fixtures through `tests/test_contract_fixtures.py`, then copy two files.**
Consumers track `metadata.json` and `speechrelay-contracts.json` only; copying the schema leaves an untracked file.

**A second request on an open `TestClient` gets 503.** (unverified 2026-09-17)
Test configs admit one session; use a fresh `create_app` per asserted request. A session closed through `TestClient` is released asynchronously, so a connect straight after it on a one-session config can still be refused `overload` (#82, 2026-09-28).

**The service refuses an artifact without file hashes; the old benchmark artifact is gone.**
`server.py` loads with `require_artifact_hashes=True`, and `prequant_current` has none, while the `dicon_serve_prod_20260805/.../run-617810` path the benchmark sbatch files name no longer exists. Build one with `slurm/build_cpu_artifact.sbatch` (about 3 min; 2026-09-23: `session_tail/artifact/run-13969`) and run its venv's Python.

**The thread count changes every HEAT4 window's words.**
The same arm at 8 and at 16 threads produced different hypotheses in all 24 held-out windows and moved tcpWER by 0.78 pp (#255, Slurm 15934–15941). Compare arms at one thread count, both in one job, and read a difference under about a point across layouts as noise.

**The serving code assumes the CPU in places a GPU run finds one at a time.**
#256 (workspace `docs/planning/2026-09-27/gpu-heat4/`): `PipelineConfig` refuses another device; FDDT's fusion check and `_prepare_asr_work`'s STNO build CPU tensors; the schedulers compare `torch.device` values, so `"cuda"` fails against `cuda:0`; N3's compiled `flex_attention` does not lower for a batch of two on CUDA with torch 2.6, and on Turing (RTX 8000, T4) it needs more shared memory than the card has. Fix these in research code first; the service stays CPU-only.

**Compare a cut stream with the same cut followed by silence, not with the uncut decode.**
A word cut in half is rightly heard differently from the whole word, so an uncut reference fails even a correct engine (#233, Slurm 13979).

**An image rollout redeploys the whole template, so diff it against the last deployment first.**
`main.bicep` on `main` can carry resources never deployed (2026-09-24: the account-wide lifecycle policy from `ef80747`). Reuse the last deployment's parameters, run `az deployment group what-if`, and deploy the template as last deployed if anything else would change (#234).

**A website run cannot say where in the recording it ended.**
The page drops audio played before its socket opens and sends frames slightly faster than wall time, so a cut estimated from the page trace lands late. Decode `audio_seconds` of the recording over a grid of start offsets and keep the best match (workspace `docs/planning/2026-09-24/rollout/`).

**Engine word timestamps are relative to the ASR row, not the session.**
A row admitted late (a replaced slot) reports words from its own start, so bucketing finals by `word.start` put 123 late-row words in minute 0 (#245). Count by the partials' `audio_end_s`, which is session time. HEAT4's `_publish_emission` adds the row's `time_origin_seconds`, so its word times (finals' private `_words`) are session time; the `dicon` engine's are not. Stored turns (#268) are placed by `audio_end_s`, which follows the speech by the partial latency; on HEAT4 they also carry their words' span (`speech_start_s`/`speech_end_s`, #271) through the partial's private `_word_times`, which `_engine_event` hands to the turn log and strips from the wire. HEAT4 used to hold a speaker's last word until they spoke again (#274; 5–36 s), because a word closes only when the next word starts; since `c3244ca` HEAT4 closes an open word after 13 idle frames (pieces of one word were up to 8 frames apart; 6 split a word). A piece of that word arriving after the close is dropped until the next word starts (#279, `72ca03a`): published alone it read as a word (`ing`, `ly`; four in an hour of audio, 15–239 frames late), and the protocol cannot extend a published word. The span still leaves out words that lag the turn's typical word by more than 3 s, which now guards only stored sessions from before `cux`. Slot selection can be replayed from a decode's saved per-frame probabilities without the models (workspace `docs/planning/2026-09-25/long-session-245/replay_selection.py`); it matched the engine's swaps to one frame.

**A scale-in deletes the VM's disk, so the spool ships once more at shutdown.**
The timers upload every 5 minutes; a scale-in drains and then deletes the VM, which lost a drained session (2026-09-30, #275). `dicon-spool-flush.service` ships on the stop path after both workers stop (`dicon-serve@` is `After=` it; stop order is the reverse) and needs an image with `ship --wait` (`cux` or later). Keep that ordering, and never deploy an older image with this template without waiting for recordings to reach history before a close. Measured live: both sessions stored about a second after the drain (AZURE_VALIDATION §43).

**Processed audio is its own counter, and an expired spool recording is deleted, not shipped.**
`Session.processed_audio_samples` advances only in `release_audio`. Deriving it as accepted minus queued charged dropped audio whenever a cancel, shutdown or failed batch zeroed the queue (#281). Since #282 `ship_once` and `expire_spool` delete a completed recording once its manifest's `ended_utc + retention_seconds` has passed, so a shipping fixture's `now` must fall inside its retention or the test sees a deletion where it expected an upload.

**A `--read-only` container needs a writable `/tmp` to import torch.**
dill calls `tempfile.gettempdir()` at import. With no `/tmp`, every `dicon-content-ship` run exited 1 and recorded sessions never left the spool (#107, 2026-09-24). `check_deploy_assets.py` now guards the upload units; a new one-shot container needs the same `--tmpfs /tmp:`.
The serving container's `/tmp` is a 768 MB tmpfs, and restoring a `.nemo` unpacks it there: the 2.47 GB HEAT4 export failed at start with `OSError`, and the container's auto-remove took the log with it (2026-09-27, #251). Size `/tmp` for any `.nemo` restore or ship a pre-extracted artifact, and debug a crashing start with auto-remove off.
