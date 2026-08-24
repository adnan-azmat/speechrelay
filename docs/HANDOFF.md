# SpeechRelay — current-state handoff

Current state, for a session starting with no prior context. **Not a diary** —
chronology is in [`JOURNAL.md`](JOURNAL.md), settled reasoning in
[`DECISIONS.md`](DECISIONS.md). The ticket queue is **GitHub Issues**
(<https://github.com/adnan-azmat/speechrelay/issues> — `gh issue list --label P0
--state open`); [`BACKLOG.md`](BACKLOG.md) is now only an SR-number-to-issue
index. Read the queue first, then this, then say which issue you are taking and
why before writing anything.

---

## The queue now

**Open `P0`, verified with `gh issue list --label P0 --state open` on
2026-08-22:**

| issue | ticket | what |
|---|---|---|
| #12 | SR-004 | remnants — **hash pinning DONE, byte reproducibility of the OCI archive ACHIEVED 2026-08-23** (jobs `3025`/`3026` node08 + `3028` node02, identical `614b973d…`, verified by `cmp`). What is left is a CRITERION question, not engineering: the recorded criterion names `image_digest`, which structurally cannot match — see below. The **RBAC ordering deadlock** (SR-093, #61) that blocked a first-run deploy is now **fixed** (commit `cff138f`, not pushed) and re-proven on a second real deployment. CI, the registry push, the digest-pinned pull, the `--group-add` proof under a real host UID mapping, and the RBAC fix are all DONE |
| #46 | SR-060 | privacy policy, ToS, DPA |
| #47 | SR-061 | data retention and deletion |
| #10 | SR-003 | raise regional vCPU quota — **deferred by owner** |
| #9 | SR-002 | move off VS Enterprise — **deferred by owner** (owner said 2026-08-24 he is handling #9 and #10 himself) |
| #59 | SR-091 | **PROMOTED to `P0` 2026-08-24. MT accuracy on AMD FAILED its non-inferiority gate** — see below |

Notable `P1`s: **#58** (SR-090, no graceful degradation at the overload
boundary), **#64** (SR-096, the short-tail crash — fixed, ticket open for the
service-level test), **#63** (SR-095, design-partner proposal awaiting an owner
decision), **#30** (SR-033, pricing — **unblocked** 2026-08-24, SR-008 landed).

## The live ticket is #59, and it FAILED (2026-08-24)

**MT accuracy on AMD is not gated and no MT claim may be published for AMD
hosts — which is every target host.** Full account in `docs/ACCURACY.md` §9b
and `docs/DECISIONS.md`; ticket comments on #59 carry the same.

* Harness: `scripts/evaluate_mt_accuracy.py` + `slurm/mt_accuracy.sbatch`. It
  drives `Pipeline.transcribe()` so ASR is conditioned on **live** Sortformer
  STNO. The old `scripts/diagnose_asr_batch.py` pins a constant all-target mask
  and rejects multi-speaker cuts, which is why none of this was ever covered.
* Corpus: full LibriSpeechMix `test-clean-2mix`, **2620 cuts / 523.2 min**.
* Verdict: **Δ +0.173 pp cpWER**, 95% CI **[−0.019, +0.378] pp** against the
  **+0.10 pp** rule → `failed_noninferiority`. Intel 9.1865% vs AMD 9.3597%,
  861 of 2620 sessions differing in text.
* **Attribution is RESOLVED: the AMD host.** Torch build, lhotse, node and
  artifact-rebuild were all excluded by re-running Intel fully matched — the
  two Intel runs are **bit-identical**, 0 of 2620 sessions differ.
* **DER is bit-identical across all 2620 sessions**, so the fp32 diarizer is
  deterministic across both hosts and the divergence is entirely **int8 ASR**.
* Honest N for the difference distribution is **596 discordant sessions**, not
  2620, and the CI lower bound is slightly negative — direction is solid
  (p≈0.96), magnitude is not tightly pinned.

**Next, in priority order — none started:**

1. **Chase the int8 divergence on AMD** (FBGEMM kernel selection vs the
   AMD-built artifact's packing). This is the actual fix for #59 and the search
   space is now small: diarizer, fp32 path, torch version, lhotse, node and
   artifact rebuild are all excluded.
2. **The TS arm.** #59 covers MT *and* TS; only MT was measured. TS needs
   enrollment, target-lock, false-accept/false-reject — a second harness.
3. **An oracle-STNO arm** on the same 2620 cuts, to quantify what the real
   diarizer costs versus oracle masks. Without it, §9b's numbers cannot be
   compared to `ACCURACY.md` §4's 6.80%.

**Reusable assets built for this:** matched venv
`/home3/adnan/venvs/dicon-cpu-matched` (torch 2.6.0+cpu, lhotse 1.33.0,
meeteval 0.4.3 — this repo's pinned environment, which the Slurm conda env is
NOT), and an Intel int8 artifact built under `+cpu` at
`.../mt_accuracy/artifact-intel-cpu`. **Note `dicon_serve/prequant.py:322`:
FBGEMM-packed artifacts are torch-VERSION-specific, not just
architecture-specific — an artifact built under a different torch build will
refuse to load.**

**#12 (SR-004 remnants) is no longer the active ticket.**
The published image (`2733`) predated SR-020 and SR-092 entirely — job `2874`
measured its `/v1/metadata` returning 200 unauthenticated, no `auth_configured`
key at all. Build job `2892` and smoke job `2893` (2026-08-22, all 36 gates
true) rebuilt the image from current HEAD and, for the first time ever, read
SR-092's credential file inside a container as uid 1000 (mounted read-only,
`CapEff`/`CapPrm` both zero) and had a containerised service reject an
unauthenticated request with a real 401. `2892`/`2893` are now the
authoritative build/smoke and retire both the uid-1000-credential gap and the
security-stale-published-artifact gap; see `OPEN_ITEMS.md`. The registry now
exists and holds the image — `speechrelayacr.azurecr.io`, repository
`dicon-serve`, build 2892 pushed by digest
(`sha256:95cc213c9a429ca596da77182516aae733c37adce1ebe9566d2c89f3586f57a4`, see
`docs/DEPLOYMENT.md`) — and CI now runs the fast tier plus
`scripts/check_deploy_assets.py` on every push. **The first real deployment
then exercised the digest-pinned pull and the `--group-add` proof for the
first time — both now DONE.** RG `sr-deploy-proof` (2026-08-22, deployed and
deleted the same day) pulled this exact digest from the registry, ran
`cloud-init.yaml` end to end, and read the Key Vault credential as uid 1000
through supplementary group 2000 on a real host — the one property the Slurm
cluster's single UID mapping could never exercise. That same deployment found
an **RBAC ordering deadlock** (SR-093, #61) that meant the template could not
succeed on a first-run `az deployment group create`. **That deadlock is now
FIXED** — commit `cff138f`, committed on `perf/engine-efficiency`, **not
pushed** — and re-proven by a **second** real deployment, RG
`sr-deploy-proof2` (2026-08-22): a clean `az deployment group create`
succeeded end to end with no manual role assignment. **Still open on #12**:
nothing in engineering — hash pinning is done and byte reproducibility of the
OCI archive is achieved (2026-08-23). What remains is the owner re-wording the
closing criterion, which names `image_digest` (a local `--format docker` store
digest that can never match) instead of `oci_archive_sha256` /
`oci_manifest_digest` (which do). See `docs/OPEN_ITEMS.md` and
`docs/JOURNAL.md`'s 2026-08-22/23 entry. **#12 was closed twice on 2026-08-22
and reopened both times by the owner** (once against an explicit "do not
close it"); it is open now with byte reproducibility and hash pinning as its
only remaining scope — do not close it. #46/#47 are legal drafting and are
likely the owner's own work; #9/#10 are deferred.

**What closes Phase 1 (owner, 2026-08-22):** **#12** (now down to an owner
decision on the closing criterion; hash pinning and byte reproducibility are
both done — CI, the registry push, the
digest-pinned pull, the `--group-add` proof, and the RBAC-deadlock fix are all
done), **one real deployment** of the template to a throwaway VM (**DONE, and
then re-proven clean by a second deployment after the RBAC fix — see
below**), and **#4** (SR-084, done by the owner). #12 has substantial progress
but is not closed; do not close it and do not push.

## Security posture: the fence holds, the key is delivered, the lock is still one shared secret

**What holds (SR-020).** A non-loopback bind with no credential **refuses to
start** before the app is built — no model load, no socket. An adversarial
review could not bypass that fence with 41 hostile inputs, confirmed `main()` is
the only entry point, and confirmed the 401 reaches the wire.

**What is delivered (SR-092).** A credential can now reach a deployed host
without ever becoming an environment value: Key Vault secret →
`/etc/dicon/credential` (`0640 root:dicon`, GID 2000) →
`DICON_AUTH_HEADER_FILE`, read through a read-only mount of the **directory**.
`cloud-init.yaml` now sets `DICON_HOST=0.0.0.0` *and* delivers the credential in
the same change, so SR-020's rule is satisfied and the LB/health-extension split
brain is closed. **Whoever opens a port no longer has to hand-set anything** —
and this is no longer a claim resting only on reasoning: RG `sr-deploy-proof`
(2026-08-22, deployed and deleted the same day) ran the whole path on a real
host — `cloud-init.yaml` end to end, the credential delivered, uid 1000
reading it through supplementary group 2000, `/ready` up, 401/200 enforced.
That deployment also found an RBAC ordering deadlock that meant the template
could not reach that state **unaided** on a first run. **That is now fixed**
(commit `cff138f`, not pushed) and re-proven on a second real deployment, RG
`sr-deploy-proof2` (2026-08-22): a clean `az deployment group create`
succeeded end to end, exit 0, with no manual role assignment. See
`docs/OPEN_ITEMS.md` and `docs/DECISIONS.md`. **Caveat carried forward: ARM's
`Succeeded` on that second deployment came back in 62 seconds, before instance
health was waited on — `/ready` was confirmed separately, ~15 minutes later.**
A green `az deployment group create` is not by itself proof of a working
fleet.

**What still does not exist.** `_authorize()` accepts **one shared credential
set per fleet**. No issuance, per-project scoping, hashed storage, last-used or
revocation-within-seconds (**SR-021**, #21). **No TLS** — the load balancer
fronts plain TCP/8000 (`main.bicep:166-167`); that is **SR-040**, #31.

**Nothing is exposed. `TCP/8000` is unblocked but still closed.** No NSG rule
was opened by SR-092 or by anything else; `main.bicep`'s TCP/8000 NSG rule
(`:112-115`) is still restricted to `ingressSourcePrefix` (`:49`, default
`10.42.2.0/24`, private). The template **has now been deployed once**, to the
throwaway RG `sr-deploy-proof` (2026-08-22, deleted the same day) — but that
proof changed nothing about the NSG, and nothing was ever reachable from the
internet. Opening a port to the internet remains a deliberate, owner-approved
act, not a side effect.

## Quoting rule: the freeze is PARTIAL

Publishable: the 8-session MT/TS figures at `8x2`, **$0.078/MT-session-hour**,
the one-session-per-two-physical-cores rule, and the **single-speaker ASR**
accuracy result on the AMD bytes with its diarizer-bypass caveat attached.
**Still frozen:** `AZURE_VALIDATION.md` §7/§13 entirely, anything beyond 120 s,
any **4-speaker** figure, any **MT/TS** accuracy claim on AMD, reserved pricing,
any other SKU/region/fleet number. `DECISIONS.md` states the split precisely —
read it before quoting anything.

## Owner directions — do not re-litigate

**These are decisions, not a todo list — most of the block below is still
unbuilt, and each entry says which.** Full reasoning and the rejected
alternatives are in `DECISIONS.md`.

- **2026-08-22:** **CI covers the fast tier only** — the 304-test fast tier plus
  `scripts/check_deploy_assets.py` on every push, on GitHub Actions. The **image
  build is not attempted in CI**; a self-hosted runner on the Slurm cluster was
  rejected. Owner: *"slurm is only for this gpu cluster here"* — **Slurm is
  local convenience, not part of the production story**, so the production image
  build path is currently **unowned**. **ACR Tasks is the intended direction**,
  as a direction only — **not in #12's scope**. Ticketed 2026-08-22 as
  **SR-094, [#62](https://github.com/adnan-azmat/speechrelay/issues/62)** (`P1`).
- **2026-08-22:** **Registry is Azure Container Registry, Basic (~$5/mo), spend
  approved — and CREATED the same day.** `speechrelayacr.azurecr.io`,
  `centralindia`, RG `speechrelay-artifacts`, admin user and anonymous pull
  both disabled. Matches `main.bicep:74` (`existing` ACR) and `:261` (VMSS
  identity AcrPull), and keeps the no-credentials-on-host story SR-092
  established. GHCR rejected: free, but it would need `main.bicep` rework and a
  **stored pull secret** instead of a managed identity. Repository
  `dicon-serve` now holds build 2892 pushed by digest
  (`sha256:95cc213c…`, see `docs/DEPLOYMENT.md`); `main.bicep`'s
  `containerRegistryName`/`containerImage` default to it. **The digest-pinned
  pull is now exercised** — see the deployment bullet below.
- **2026-08-22:** **Phase 1 includes one real deployment** — deploy the actual
  template to one small VM, confirm cloud-init runs end to end, the credential
  arrives from Key Vault, **uid 1000 can read it**, `/ready` comes up, then
  delete. ~$1–3. Offline proofs alone, and reusing hand-configured `sr-mt-01`,
  were both rejected. **DONE 2026-08-22, across TWO deployments — RG
  `sr-deploy-proof`, then RG `sr-deploy-proof2`, each deployed and deleted the
  same day, ≈$0.20 each.** The first ran `cloud-init.yaml` end to end, the
  credential arrived, uid 1000 read it through group 2000, `/ready` came up,
  and auth was enforced (401/200) — **but never succeeded as a single `az
  deployment group create`**: an RBAC ordering deadlock (role assignments
  deploy after the VMSS, but the VMSS health probe needs the credential the
  roles unlock) forced creating the roles by hand before the same instance
  recovered unaided. Ticketed **SR-093, [#61](https://github.com/adnan-azmat/speechrelay/issues/61)** (`P0`).
  **That deadlock is now FIXED** — commit `cff138f` (a user-assigned managed
  identity deploys before the VMSS and seeds the role assignments, with an
  explicit `dependsOn` forcing that order), committed on
  `perf/engine-efficiency`, **not pushed**. The second deployment,
  `sr-deploy-proof2` (2026-08-22 17:54 UTC), re-proved everything the first
  did AND, for the first time, **`az deployment group create` succeeded end
  to end into a clean RG with no manual role assignment**
  (`provisioningState: Succeeded`, `PT1M1.936451S`). **Caveat: that success
  came back in 62 seconds, before instance health was waited on — `/ready` was
  confirmed separately, ~15 minutes later, via `az vmss run-command`** (workers
  have no inbound public IP, so this is the access method, not SSH). See
  `docs/OPEN_ITEMS.md`, `docs/DECISIONS.md` and `docs/JOURNAL.md`.
- **2026-08-22:** **SR-084 (#4) — do it.** Attribute NOTSOFAR-1 on the
  `Adnan256/SE-DiCoN-en` model card. An action, not an investigation, so it does
  not reopen the closed licensing question. **The owner is doing this himself —
  do not attempt it and do not mark it done.**
- **2026-08-22:** **SR-091 (#59) stays `P1`**, not `P0`. MT/TS accuracy on AMD
  being ungated blocks *quoting* an MT/TS number, which the freeze already
  forbids — it does not block serving.
- **2026-08-22:** **SR-020 closed as scoped** (in-process enforcement) rather
  than staying open pending credential delivery; that gap became #60 and is now
  closed too.
- **2026-08-21:** stay on **VS Enterprise** for now (SR-002 deferred); **no
  regional vCPU quota raise** (SR-003 deferred); autoscaling and fleet work come
  **last**; licensing is closed and corpus/model licence questions are **not to
  be investigated further**.

## The product

A **CPU-only streaming speech-AI API**, becoming a commercial service at
`speechrelay.online`. It does two things off-the-shelf ASR APIs mostly don't:
**MT (multi-talker)** — separating simultaneous speakers out of one mixed stream
— and **TS (target-speaker)** — transcribing only an enrolled voice and ignoring
everyone else. Pipeline: streaming Sortformer diarizer (fp32, **4 speaker slots,
hard**) → STNO masks → DiCoN encoder + RNNT ASR (dynamic per-channel int8) →
FastAPI/WebSocket, 320 ms chunks. English only. Checkpoint `Adnan256/SE-DiCoN-en`
on Hugging Face (gated; token at `~/.cache/huggingface/token` — use it, **never
print it**).

**Honest state: a working, heavily measured engine with no product around it.**
No customers, no traffic, no public endpoint. CI and the registry both exist
now (the registry is the project's first recurring bill, ~$5/month); nothing
has ever pulled from the registry and nothing has been deployed through
either. **Current phase: Phase 1 — foundation and reproducibility** — make it buildable,
publishable and provable from a clean host. Not scaling, not selling: the
product surface (EPIC B), metering (EPIC C) and web presence (EPIC D) all wait.

## Repository state

- `/home3/adnan/repos/SpeechRelay/dicon_serve`, branch
  **`perf/engine-efficiency`**. Latest commit is `cff138f`, "Deploy the worker
  identity before the VMSS that needs it (#61)" — the SR-093 RBAC-deadlock
  fix, re-proven on RG `sr-deploy-proof2`. **Not yet pushed — push was
  deliberately withheld pending owner review; do not push without asking.**
  Verify HEAD and push status with `git status` and `git log --oneline -5`
  rather than trusting any hash recorded here.
- **Remote: `origin` → `https://github.com/adnan-azmat/speechrelay`** (private,
  default branch `perf/engine-efficiency`). Only that branch is pushed;
  `se_dicon_en`, `spike/cow-lanes` and `spike/per-token-quant` are still
  local-only. **Keep it private** and keep secrets out of history — the HF token,
  any Azure subscription/tenant ID, and any credential value.
- `gh` is authenticated as `adnan-azmat`, scopes `gist, read:org, repo,
  workflow, write:packages`. `repo` covers the private repo and push;
  `write:packages` covers GHCR. No scope work is outstanding.

## Done, with evidence

- **Two real deployments — RG `sr-deploy-proof` then RG `sr-deploy-proof2`
  (both 2026-08-22, `centralindia`, `Standard_F4als_v6 x1`, `workerCores=4`),
  each deployed and DELETED the same day, ≈$0.20 each.** Together they
  **fully satisfy** the owner's 2026-08-22 "one real deployment, then a
  delete" decision — the first found a defect that blocked a clean
  `az deployment group create`; the second, after the fix, succeeded as
  exactly that.
  **Proven for the first time, ever, by `sr-deploy-proof`:** `cloud-init.yaml`
  ran end to end (43.91 s, 0 module failures); the Key Vault credential
  arrived at `/etc/dicon/credential` (`0640 root:dicon`, GID 2000); the image
  was pulled by digest from ACR (first pull ever,
  `speechrelayacr.azurecr.io/dicon-serve@sha256:95cc213c9a429ca5…`, running
  container image id `95cc213c9a42`); the model artifact downloaded and
  SHA256SUMS-verified; `/ready` returned 200; and auth was enforced
  (unauthenticated `/v1/metadata` → 401, authenticated → 200,
  `auth_configured: True`). **The headline result: uid 1000 read the
  credential through supplementary GROUP bits** —
  `uid=1000(serve) gid=1000(serve) groups=1000(serve),2000` against the
  `0640 root:dicon` file — the one property the Slurm cluster's rootless
  single UID mapping is structurally incapable of proving. SR-092's
  no-secret-logging discipline held under real failure too: the retry loop
  logged the secret URL and the literal text "(the value is never logged)",
  never a byte of content. **Four defects found, all invisible to every
  offline check** (`scripts/check_deploy_assets.py` all nine PASS, `az bicep
  build`/`lint` clean throughout): the RG split (already fixed in `d206420`);
  `typeHandlerVersion: '1.0'` with `gracePeriod: 900` (`gracePeriod` needs
  2.0 — fixed in the same change as the RG split); the quota trap (already
  documented); and an **RBAC ordering deadlock** — the three role assignments
  deployed after the VMSS, but the VMSS health probe needed the credential the
  roles unlock, so the template could not succeed on a first run. Roles were
  created by hand, after which the same instance recovered unaided. Ticketed
  **SR-093, [#61](https://github.com/adnan-azmat/speechrelay/issues/61)**
  (`P0`).
  **The RBAC deadlock is now FIXED** — commit `cff138f` (a user-assigned
  managed identity deploys before the VMSS and seeds the three role
  assignments, with an explicit `dependsOn` forcing that order), committed on
  `perf/engine-efficiency`, **not pushed** — **and re-proven by
  `sr-deploy-proof2`**: `az deployment group create` into a clean RG succeeded
  end to end, exit 0, with **no manual role assignment**
  (`provisioningState: Succeeded`, `PT1M1.936451S`; roles deployed
  17:54:26–30, the VMSS 17:54:46), and every check from the first deployment
  re-passed on the new host. **Caveat: that `Succeeded` came back in 62
  seconds, before instance health was waited on — `/ready` was confirmed
  separately, ~15 minutes later, via `az vmss run-command`** (workers have no
  inbound public IP; that is the access method here, not SSH). Teardown
  deleted the three role assignments (outside the RG's scope) before the RG
  itself, to avoid orphaning them. **Still not proven, by either
  deployment**: the rolling-upgrade path, capacity/RTF/accuracy (nothing
  benchmarked), TLS (none), multi-instance behaviour (`instanceCount` was 1
  both times), credential rotation at runtime. This is the strongest evidence
  yet for the owner's decision that offline proofs alone do not prove
  deployability — see `docs/DECISIONS.md`. Full account: `docs/JOURNAL.md`,
  2026-08-22/23.
- **SR-080 — repo conventions for agents.** `ca1382f`. `CLAUDE.md` at the root
  plus six subagent definitions under `.claude/agents/`.
- **SR-007 — LICENSE and NOTICE.** `721ed10`. Apache-2.0 `LICENSE` and a `NOTICE`
  naming TS-ASR-Whisper, NeMo and the NVIDIA Open Model License line. Shipped in
  the repo **and verified inside the image** (`dicon-serve-2733.oci.tar` licence
  layer `baee3af592f3…` holds `usr/share/doc/dicon-serve/LICENSE` and `NOTICE`,
  including the NOTSOFAR-1 §4 attribution). The licence precondition on
  publishing an image or source package is satisfied.
- **SR-004a — the container image builds, and runs as a service.** `7e3ad8a`,
  rebuilt 2026-08-22 for #12 (below). **Authoritative build is now Slurm job
  `2892`** (`node08`, 2026-08-22, source commit `6f75873`): amd64, uncompressed
  image **2,357,802,300 B / 2.196 GiB, 13 layers** (OCI archive
  `dicon-serve-2892.oci.tar`, 718,847,488 B — the two sizes are different
  numbers, do not conflate them), 204 s, digest
  `sha256:be5086fc57acfa0a43170777458385af21e927f75f24e90df6c9dad4c600fe36`,
  in-image fast tier 288 passed / 16 skipped, **188/188** constraint pins
  matched, **all five gates true**. It supersedes job `2733` (2026-08-21:
  2,357,747,514 B / 2.196 GiB, 13 layers, 221 s, 138 passed / 15 skipped
  in-image), which stays named the way `2733` itself kept `2457` named — and
  which turned out to be **security-stale**: it was built 2026-08-21 02:43,
  before both SR-020 (`6970560`, 2026-08-21 21:40) and SR-092 (`5acc778`,
  2026-08-22 11:35), so its `/v1/metadata` carried no `auth_configured` key and
  job `2874` measured it answering an unauthenticated request with **200**. See
  `OPEN_ITEMS.md` for the full account. **Authoritative smoke run is now Slurm
  job `2893`** (2026-08-22, **all 36 gates true**, `slurm/smoke_container.sbatch`,
  against the `2892` archive): three arms — bare, production's `--read-only`
  hardening plus its full `DICON_MAX_*` admission set, and uid 1000 with a
  mounted credential file — start the service from the archive, load both
  models, reach `/ready`, serve `/v1/metadata`, return a real MT transcript over
  a WebSocket and shut down clean, with **byte-identical transcripts** across
  all three arms. It supersedes job `2734` (2026-08-21, all 21 gates true, two
  arms only) and job `2876` (2026-08-22, all 33 gates true, added the uid-1000
  arm generically but against the pre-rebuild image, so its three credential
  gates stayed unarmed). This run is the first time the three credential gates
  **armed and passed**: `uid1000_credential_file_read`,
  `uid1000_unauthenticated_401`, `uid1000_second_credential_ok` — meaning
  SR-092's credential file was read inside a container for the first time ever
  (mounted read-only, read by uid 1000 with `CapEff`/`CapPrm` both zero), an
  unauthenticated request got a real 401, and the file's second line rotated
  cleanly. **Read it narrowly:** a 32.79 s clip, so **no capacity, RTF or
  accuracy claim**; the uid-1000 arm is a rootless-single-mapping `--uidmap`
  workaround, so it does **not** prove production's `--group-add 2000` read of a
  `0640 root:dicon` file through *supplementary* group bits (that read succeeds
  through owner bits under single mapping and never reaches the group check);
  and it proves the run command's FLAGS, not `cloud-init.yaml` end to end — no
  host has ever executed that file.
- **SR-005 — the model artifact is published.** 2026-08-19, to
  `speechrelayartifacts` / `models` / `dicon-serve/2026-08-19-amd64`
  (`centralindia`): 8 blobs, **1,588,535,117 B**, the **AMD** hash-complete
  `2.6.0+cpu` build (`model_int8.pt` SHA-256 `32e7ef59…`), reproduced
  byte-identically by two AMD builds. Private container, **RBAC only — no account
  keys, no SAS**; `sr-mt-01`'s system-assigned identity has Blob Data Reader
  scoped to the container, and a fresh-directory download using only that
  identity verified **all 7 `SHA256SUMS` entries, exit 0**. The Intel build
  (`60b2ea76…`) was deliberately **not** published — every target host is AMD
  EPYC. Record `DEPLOYMENT.md` §9, with the caveats: accuracy-gated on AMD for
  the **single-speaker ASR path only**; the prefix predates `fe5884c` so 2 of its
  7 `SHA256SUMS` lines can no longer be reproduced by rebuild; "immutable" is
  convention, not a storage policy.
- **SR-070 — the published AMD artifact is accuracy-gated, for the
  single-speaker ASR path.** Issue #50, closed 2026-08-21 (`8bad75a`, `217c2ce`,
  `e15dcce`, `ee18251`, `0aabcf6`). The founding premise was withdrawn first:
  `AZURE_VALIDATION.md` §5's "AMD is materially worse" had compared the AMD run
  against the README's *runtime `--quantize`* output, not an artifact run. Both
  arms then ran one protocol — full 2,620-cut LibriSpeechMix test-clean 1-mix,
  `batch_rows 2`, 16 threads, margin +0.10 pp. **Intel baseline** job `2794`,
  `60b2ea76…`, **2.6621% cpWER**; **AMD candidate**, the **published** bytes
  `32e7ef59…` on `sr-amd-01` (`F16als_v6`, EPYC 9V74), `SHA256SUMS` verified exit
  0 first, **2.6828%**. **Every arm passes:** independent **+0.0207 pp, 95% CI
  [−0.0449, +0.0823]**; aligned +0.0094; stagger-4/-8 +0.0113; the composed
  serving config +0.0075. The §5 divergence is real and **symmetric** — 160/2,620
  texts differ, 84 words worse and 73 better on AMD, worst session −9 *in AMD's
  favour*. Cost ≈$1.55; VM, RG and role assignment deleted and verified gone.
  Record `ACCURACY.md` §8. **Three load-bearing caveats:** (1) it **bypasses the
  diarizer** — all-target STNO, multi-speaker cuts rejected — so **MT and TS on
  AMD remain ungated (SR-091, #59)**, and MT/TS on Intel is unscored too; (2) it
  passes with **0.018 pp of margin** — never write "comfortably"; (3) the honest
  N is **120**, not 2,620, and threads were 16 while production serves 2, where
  cpWER is unmeasured.
- **SR-008 — capacity is measured, and density is not a lever.** Issue #5,
  2026-08-21. `sr-bench-16` (`Standard_F16als_v6`, centralindia, AMD EPYC 9V74,
  16 cores SMT off, **$0.6260/hr** confirmed against the retail price API), venv
  not container, 25 arms, **every one verified at 120.0 s**. VM created, used and
  **deleted the same day**; ~$1.10, quota released, `sr-mt-01` untouched.
  **8 MT sessions per 16-core host** as **eight 2-core workers** (2.34 s lag p99,
  81% CPU), and **8 TS** at the same layout on a flatter curve. **One session per
  two physical cores**, identical at 4 cores (2) and 16 (8) — scaling is linear.
  **$0.078/MT-session-hour** vs the 4-core host's $0.079, so a bigger host buys
  no discount. **§13's "12 MT per host" was wrong by 3x**, and **TS is not 3x
  MT** — same capacity, same price. Record `AZURE_VALIDATION.md` §16.
- **SR-020 — the fail-open default is closed.** Issue #20, closed 2026-08-21,
  commit `6970560`, recorded in `ac6b7ec`. **Enforcement is in-process, not a
  gateway** — with no proxy anywhere, uvicorn faces the NIC and the worker *is*
  the edge; the three rejected alternatives are in `DECISIONS.md`. `DICON_HOST`
  now defaults to **`127.0.0.1`**, and a non-loopback bind with no credential
  **raises before `build_app_from_env()`**. The escape hatch `DICON_AUTH_DISABLED` is
  deliberately **not named in the refusal text** and logs an `error`-level event
  on every start. `auth_configured` is in `/v1/metadata` and on `/metrics`, so an
  unauthenticated worker is externally readable. `/docs`, `/redoc`,
  `/openapi.json` and `/docs/oauth2-redirect` now **404** — they had been serving
  the whole route surface, `/v1/admin/drain` included, to anonymous callers.
  WebSocket rejection now sends a **real HTTP 401 handshake response**; the
  previous `close(4401)` was silently converted by uvicorn to a bare 403 while
  `TestClient` showed 4401, so a test could pass while every real client saw
  something else. Drain requires the credential from **every** origin once one is
  configured, and uvicorn's default trust of `127.0.0.1` for forwarded headers is
  **off** unless peers are named.
- **SR-092 — the credential can be delivered without becoming an environment
  value.** Issue #60, commit `5acc778`, closed 2026-08-22. **A code change was
  unavoidable:** `docker run` has no runtime secret mount (`--secret` is
  BuildKit/Swarm only) and `server.py` read the credential only from
  `os.environ`, so `-e` was the only path — the exact leak the ticket existed to
  close. New **`DICON_AUTH_HEADER_FILE`**; only the *path* is an env var, and
  setting both it and `DICON_AUTH_HEADER` is refused. The file holds **one
  accepted value per line and every line is accepted**, which is what makes
  rotation cost zero 401s: a single static secret behind an L4 LB cannot rotate
  without client-visible failures, because mid-roll half the fleet accepts only
  the old value and half only the new and the LB hashes each client arbitrarily.
  `_authorize` evaluates every entry **without short-circuiting**, so timing does
  not reveal which matched. **This is not SR-021** — no issuance, scoping, hashed
  storage or last-used. `main.bicep` gains `keyVaultName`/`authSecretName`
  (plain, deliberately **not** `@secure()` — no secret value enters the template,
  and blanking them out of deployment history would cost the two facts needed to
  diagnose a failing fetch) plus a Key Vault Secrets User assignment for the VMSS
  identity; it templates the secret **URL**, never a value. The directory, not
  the file, is mounted — a single-file bind mount is inode-bound and the atomic
  rename would strand the container on a stale inode. Access is
  **`--group-add 2000`, never `chown 1000`**, because the Azure admin account is
  very likely uid 1000 too. New **`scripts/check_deploy_assets.py`**, 9 offline
  checks — no test in this repo had ever read `main.bicep` or `cloud-init.yaml`,
  so the whole delivery path was unverified. Fast tier **304 collected — 291
  passed / 13 skipped**. Records: `DECISIONS.md` (design, six choices),
  `DEPLOYMENT.md` (rotation procedure, self-reimaging failure mode),
  `OPEN_ITEMS.md` (the three limits), `CONFIGURATION.md`, `API.md`,
  `TROUBLESHOOTING.md`.
  **A correction carried forward, not dropped:** issue #60's original body
  claimed `customData` is readable via IMDS and exposed in ARM deployment
  history. **Both were checked and are wrong** — `az vm show` returns `null` for
  it, and ARM stores request bodies only with `debugSetting` enabled (off by
  default). The real disqualifier is that `customData` is written once at
  instance creation and cannot change without recreating the instance, failing
  the rotation criterion outright. Corrected on the issue.

**Any doc claiming the Dockerfile "has never built" is stale and wrong.** The
failures were on *compute nodes*, not everywhere; the "cluster denied rootless
Podman six ways" framing was wrong; and the cause of jobs `617766`-`617784` is
**unverifiable** — the accounting records are purged. See `OPEN_ITEMS.md`.

## Explicitly UNPROVEN — do not report any of this as done

- **`deploy/azure/cloud-init.yaml` HAS now run end to end, on real hosts —
  RG `sr-deploy-proof` (2026-08-22, 43.91 s, 0 module failures) and again on RG
  `sr-deploy-proof2` (2026-08-22, after the RBAC fix), each deployed and
  deleted the same day.** SR-092's credential fetch, RBAC-dependent behaviour
  and the rename-under-a-directory-mount are no longer reasoned-only; they
  were observed twice. Still open on that file: **SR-087** (#38, two workers
  per VM cannot be expressed — one port, one health signal) and **SR-088**
  (#39, the 16-core admission set is applied at any width). The **RBAC
  ordering deadlock** that `sr-deploy-proof` found (role assignments deployed
  after the VMSS, but the VMSS health probe needs the credential they unlock,
  so the template could not succeed on a first-run `az deployment group
  create`) is **now FIXED** (commit `cff138f`, not pushed) — `sr-deploy-proof2`
  is a clean single `az deployment group create` succeeding with no manual
  role assignment. See `docs/OPEN_ITEMS.md`, `docs/DECISIONS.md` and
  `docs/JOURNAL.md`.
- **uid 1000's credential read IS now proven through supplementary GROUP
  bits, on a real host.** Smoke jobs `2876`/`2893` (2026-08-22, Slurm) had
  already exercised uid 1000 in the container via `crun` + a one-intermediate-id
  `--uidmap` (`--uidmap 1000:0:1 --gidmap 2000:0:1 --user 1000:2000`) and read
  a mounted credential file — `auth_configured: true`, a real 401, a 200 on the
  file's second line (rotation) — but only through OWNER bits: this cluster's
  rootless single mapping makes every host file appear owned by the
  container's own uid, so it could never reach the group check. **RG
  `sr-deploy-proof` (2026-08-22) closed exactly that gap**, on a real Azure
  host running rootful Docker: `uid=1000(serve) gid=1000(serve)
  groups=1000(serve),2000` against `/etc/dicon/credential` (`0640
  root:dicon`), and the read succeeded through group 2000, since the process
  is not the file's owner. This is the one property the Slurm cluster was
  structurally incapable of proving. Full account: `docs/JOURNAL.md`,
  2026-08-22.
- **A clean, unaided, single `az deployment group create` IS now proven —
  RG `sr-deploy-proof2` (2026-08-22).** This was the property `sr-deploy-proof`
  could not achieve (the RBAC ordering deadlock). Fixed by commit `cff138f`
  (**not pushed**): a user-assigned managed identity deploys before the VMSS
  and seeds all three role assignments, with an explicit `dependsOn` forcing
  that order. `provisioningState: Succeeded` in `PT1M1.936451S`, roles
  deployed 17:54:26–30, the VMSS at 17:54:46, no manual role assignment.
  **What this does NOT prove: ARM's `Succeeded` came back before instance
  health was ever waited on** — `/ready` was confirmed separately, ~15 minutes
  later, by `az vmss run-command` (the access method, since workers have no
  inbound public IP). Teardown deleted the three role assignments — on scopes
  outside the RG — before the RG itself, or they would have orphaned.
  Credential rotation at runtime, multi-instance behaviour and
  capacity/RTF/accuracy remain as unproven as after the first deployment. Full
  account: `docs/JOURNAL.md`, `docs/DECISIONS.md`, 2026-08-22/23.
- **The self-reimaging failure mode is real and erases its own evidence.** A
  permanently bad credential fetch crash-loops under `Restart=always`; after
  15 min `ApplicationHealthLinux` reports unhealthy and `automaticRepairsPolicy`
  deletes and recreates the instance, **destroying the journal holding the only
  explanation**. `start-dicon` emits one greppable
  `dicon.provisioning_failed … secret_url=…` line (vault and secret names, never
  the value). SSH a freshly created instance inside the grace period.
  `DEPLOYMENT.md` has the runbook.
- **There is no graceful degradation at the overload boundary — SR-090** (`P1`,
  #58, found by SR-008). Past capacity a worker drops **every** session it holds
  rather than slowing, and `rejected = 0` while it happens. This also makes
  rotation hazardous: draining one of two instances can push the survivor past
  the boundary. Do not assume the measured 8-session ceiling degrades gently.
- **Accuracy from the image is unmeasured.** The smoke jobs gate that a
  transcript comes back, not that it is right, and they served the **Intel**
  artifact.
- **Pinning's effect on latency is unmeasured.** A 32.79 s clip cannot show it.
- **The SMT branch of the core selector is exercised by unit tests only** — every
  `defq` node is SMT-off and `Fasv6`/`Fasv7` ship SMT-disabled — and
  **`docker --cpuset-cpus` on cgroup v2 is unproven**: rootless podman here
  cannot enforce it, so the smoke run narrowed the mask via the Slurm step's own
  cgroup cpuset instead. Same code path, different imposer.
- **CI and the registry both exist, and the digest-pinned deploy has now been
  exercised.** `speechrelayacr.azurecr.io` holds build 2892 pushed by digest;
  RG `sr-deploy-proof` (2026-08-22, deployed and deleted the same day) pulled
  that exact digest via the VMSS managed identity's `AcrPull` role — the first
  pull ever from this registry.
- **Byte-reproducible as of 2026-08-23**, and **hash-pinned**. Two claims that
  used to sit here as open defects are now closed: the OCI archive is
  byte-reproducible within a fixed builder type (jobs `3025`/`3026` on node08
  and `3028` on node02 all produced `614b973d…`, verified by `cmp`), and all
  188 pins carry `--hash=sha256` with nemo-toolkit hashed via its direct-URL
  `#sha256=` fragment. Two limits remain: a single-mapping build still diverges
  from a subuid-capable one in two ownership places (**deferred to #62**, not a
  #12 defect), and `image_digest` still differs between identical builds by
  design — compare `oci_archive_sha256` and `oci_manifest_digest` instead.

## Standing decisions (full text in `DECISIONS.md`)

- **Artifact storage: Azure Blob, `centralindia`** — same region as the dev VM,
  so intra-region egress is free. **Executed: SR-005 is DONE.** The prefix is
  write-once **by convention only** — no immutability policy, no legal hold;
  versioning plus 7-day soft delete give recovery, not prevention. Do not
  overwrite it.
- **Credential delivery is one Key Vault secret per fleet (SR-092).** The vault
  is referenced as `existing` and **never created by the template**, because
  soft-delete reserves a deleted vault's name for 90 days and a template that
  owns it cannot redeploy after a deletion — the failure would arrive during a
  recovery. Do not reopen this to argue for per-worker credentials: nothing needs
  them and an L4 LB would make them useless.
- **EPIC A (cloud-agnostic serving) is DEMOTED to `P3` (2026-08-20).** Helm,
  Terraform and multi-cloud abstraction are over-engineering for a product with
  no customers, one 4-core dev VM — SR-010 to SR-013 all drop
  to `P3`. (CI and the registry were both added 2026-08-22; neither changes
  this reasoning — there is still no customer and still one dev VM.) **Deferred, not rejected.** Re-entry trigger: a second host, a
  Kubernetes target, or a second cloud actually being adopted.
- **Staying on the Visual Studio Enterprise subscription — DEFERRED** (~$150/mo
  of credit), but **still a launch blocker (SR-002)**: VS Enterprise is
  dev/test-only under Microsoft's terms, so move off it before the first
  customer.
- **First market: self-serve developers, anywhere. No data-residency guarantee** —
  the public position is that we do not offer data residency (SR-062, SR-060).
- **NOTSOFAR-1 IS in the fine-tuning corpus — and it blocks nothing. SR-006 is
  CLOSED (2026-08-20).** The earlier position that it was absent was an owner
  assumption and was **refuted**: NOTSOFAR-1 sits at weight 6 in the fine-tuning
  manifest (`se_dicon_ml_v1.yaml:53-54`, in the DiCoNe training tree **outside
  this repo** — the owner's read, not an agent verification here). It is **CC BY
  4.0**, so commercial use is permitted and what is owed is **attribution**.
  `NOTICE` §4 ships it; the `Adnan256/SE-DiCoN-en` **model card does not yet —
  SR-084, the only residual licensing obligation**. **Owner direction: licensing
  is not a launch blocker and corpus/model licence questions are not to be
  investigated further — do not reopen this.** ([`LICENSING.md`](LICENSING.md) §6.)
- **Licensing otherwise resolved (SR-001).** Both NVIDIA checkpoints are under
  the NVIDIA Open Model License — royalty-free commercial use, sale and service
  hosting, no user or revenue cap, no ownership of outputs; FDDT/enrollment and
  NeMo are Apache-2.0. What is owed is **attribution, not permission**.

## Hard constraints — violating these is a regression, not a tradeoff

- **Read [`DECISIONS.md`](DECISIONS.md) before changing any configuration
  default.** If you change a knob anyway, say what evidence overrides the
  recorded evidence.
- **Measurement discipline.** Sessions **≥ 120 s** for any capacity claim; lag
  must be **flat**, not merely small; **never extrapolate**, and measure the
  worker layout too; **never quote a number from a 12-second arm**; always say
  where a number came from and what it does not cover.
- **Never expose the service publicly without a credential**, and do not treat
  SR-020 + SR-092 as permission to. `_authorize()` is **still a complete no-op
  when no credential is configured**; what changed is that the worker will not
  *bind a routable address* in that state, and that a credential can now reach a
  host. On `sr-mt-01` the service listens on `127.0.0.1:8000` — reach it with
  `ssh -L 8000:127.0.0.1:8000`. Opening a public port is still a deliberate,
  owner-approved act, and TLS (SR-040, #31) does not exist.
- **Never print the HF token, any Azure subscription/tenant ID, or any
  credential value.** Vault and secret *names* are fine. Ask before creating
  billable cloud resources or exposing anything publicly.
- **Podman's default NFS graphroot under `/home3` hangs** on compute nodes. Use a
  node-local `--root`/`--runroot` under `$TMPDIR`; `/run/user/$UID` does not
  exist there. Never run checkpoint tests or benchmarks on a login node — use
  `slurm/`.
- **Test tier:** `/home3/adnan/conda-envs/dicon-cpu/bin/python -m pytest tests -q`
  → **304 collected — 291 passed / 13 skipped** (recorded with `5acc778`;
  collection independently re-verified at 304 on 2026-08-22). Login-node runtime
  is variable — 113 s was measured on the 290-test tier, and 65 s and 169 s were
  both seen on a 153-test tier the same day. That interpreter, not the base conda
  python (3.9, cannot import the stack). It must pass on every commit (SR-081).
- Engine invariants, all measured, detail in `CLAUDE.md`: 4 speaker slots;
  `max_asr_batch_rows = 2`; int8 per-channel on the ASR only and **never quantize
  the diarizer**; `att_context [70, 13]`; TS enrollment the full 12 s; the int8
  artifact is build-architecture-specific; arm64 is ruled out.

## Infrastructure that exists

- **`sr-mt-01`** — Azure `Standard_F4als_v6`, `centralindia`, RG
  `speechrelay-dev`, 4 physical EPYC 9V74 cores, 8 GB, $0.157/hr. **Currently
  deallocated and untouched.** Two pinned 2-core systemd workers
  (`dicon@0`/`dicon@1`, ports 8001/8002) — not cloud-init; models and test audio
  in `~/models` and `~/audio`. SSH helper `~/speechrelay_dev/vm '<cmd>'` —
  `~/.ssh/config` forces `IdentityFile ~/.ssh/cluster`, so ssh needs
  `-i ~/.ssh/id_ed25519 -o IdentitiesOnly=yes`. **`az vm deallocate` stops
  billing; `az vm stop` does not.**
- **`speechrelayartifacts`** — storage account, RG `speechrelay-artifacts`,
  `centralindia`; private container `models` holding the published AMD artifact.
  RBAC only, no keys, no SAS.
- **`speechrelayacr`** (`speechrelayacr.azurecr.io`) — Container Registry, Basic
  tier, RG `speechrelay-artifacts`, `centralindia`. Created **2026-08-22, the
  first billable recurring resource in this project** (~$5/month). Admin user
  and anonymous pull both disabled — RBAC only; pull is by the VMSS managed
  identity's AcrPull role assignment (`main.bicep:261`), never a stored
  credential. Repository `dicon-serve` holds build 2892, tagged `1.1.0` and
  `build-2892`, pushed by digest — pin
  `sha256:95cc213c9a429ca596da77182516aae733c37adce1ebe9566d2c89f3586f57a4`
  (the REGISTRY digest; it differs from the local in-store manifest digest
  `sha256:be5086fc…` because push re-serializes the manifest). See
  `DEPLOYMENT.md` for the push commands. **First pulled 2026-08-22** by RG `sr-deploy-proof` (below), the first pull ever from this registry.
- **`kv-speechrelay-dev`** — Key Vault, RG `speechrelay-dev`, `centralindia`,
  **RBAC mode**, standard tier, soft-delete 90 days, purge protection off.
  Created **by hand** on 2026-08-22 and referenced by `main.bicep` as `existing`,
  never created by it. Holds secret **`worker-auth-header`** (48 characters —
  the value must never be printed or committed). Billing is operations-only,
  $0.03/10k operations; a boot-time fetch on 2 instances is well under a cent a
  month. **The only billable resource created in the SR-092 work.**
- **`speechrelay.online`** — registered at Spaceship, **nothing pointed at it**.
  DNS, TLS and subdomain plan are SR-040 (#31).

## Measured facts, and the traps that produced them

Full record — including the mistakes — in [`AZURE_VALIDATION.md`](AZURE_VALIDATION.md)
and [`DECISIONS.md`](DECISIONS.md). Observe the partial quote-freeze above before
publishing any of these.

- `sr-mt-01` sustains **2 concurrent MT sessions** over 120 s streams at 2.29 s
  lag p99, flat — and only as **two 2-core workers** (one 4-core worker does 1; a
  1-core worker fails outright at 28.36 s lag p99). **2 cores is the worker
  floor, cores bind, RAM never does.** Scaling the 16-core profile down predicted
  3 sessions on 4 cores — **never extrapolate capacity.**
- **Silence buys no capacity.** A 32-turn conversation with 38% near-silence cost
  the same as continuous full overlap, because Sortformer processes every frame.
  The **fp32 diarizer, not the ASR, is the dominant idle cost** (SR-009).
- **Lower latency is worse on every axis.** `att_context [70,6]` costs +0.58 pp
  cpWER, `[70,1]` costs +1.76 pp **and** raises RTF 4.7x; the diarizer floor is
  1.28 s. Ship one tier — there is no faster tier to sell (SR-024).
- **Proxy metrics lie.** `fifo_len=40` looked free at 99.45% frame agreement and
  cost +11.1 pp DER in speaker *confusion*; an ONNX Runtime port matched 20 token
  IDs on a 10 s wav then scored +20 pp cpWER end to end; an `nn.Linear` probe
  said int8 bought nothing, while end to end it is 1.68x faster than fp32. RSS
  once read 25.9 GB where true `Pss` was 16.22 GB, nearly overturning "cores
  bind, RAM never does".
- **Spot instances must never carry a live WebSocket** — model state is
  deliberately not migrated, so an eviction drops sessions. `centralindia` is
  ~35% below `eastus` on identical silicon; reservations are 38% / 62%.
- **A read-only `site-packages` breaks numba's in-tree cache**, which killed the
  worker during model load until SR-085 set `NUMBA_CACHE_DIR`/`MPLCONFIGDIR` and
  a 768 MB tmpfs. A build-time numba warm-up does **not** work — the cache
  locator is chosen before any read/write distinction exists.

## API design already settled

- Expose **`mode`**, **`language`**, **`max_speakers`** (1-4 or `auto`), and a
  latency tier only if one is ever justified. **Hide every internal** — diarizer,
  ASR, `att_context`, thread counts, batch rows, worker layout.
- **MT and TS price separately** — though SR-008 measured *identical* capacity and
  cost for both, so the old "TS costs ~3x MT" premise is dead (pricing itself is
  blocked, SR-033). Be honest publicly about the **4-speaker cap**, **English
  only**, and the ~2.4 s latency.

## How to work here

Measure, don't assume, and say where a number came from. Correct the owner when
he is wrong, with the evidence — two real errors (inverted latency tiers, "TS max
2 sessions") were caught that way. Smallest complete change that meets the
acceptance criteria; update the docs as part of the work. **Never invent
completed work** — if it was not measured, say it was not measured.
