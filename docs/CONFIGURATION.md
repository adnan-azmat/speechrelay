# Configuration

Model settings live in `PipelineConfig`; operational limits live in the typed
`ServiceConfig`. The CLI is a compatibility wrapper. The production entrypoint
maps validated environment values into both configurations.

The owner-requested defaults (2026-10-07, #337) use released
Nemotron-3-Diarization at its very-low-latency cadence, 640 ms nominal input
buffering, and ASR attention `[70, 6]`, 560 ms. This is not a measured
end-to-end latency or a new capacity claim. ASR weights, precision and decoding
are unchanged. See [`DECISIONS.md`](DECISIONS.md).

```python
from dicon_serve import Pipeline, PipelineConfig

pipe = Pipeline(PipelineConfig(
    prequant_artifact="/srv/models/se_dicon_int8",
    threads=16,
))
```

---

## 1. Where the weights come from

Exactly one of these two, or the constructor raises.

| setting | CLI | what it does |
|---|---|---|
| `nemo_path` | `--nemo-path` | restore `se_dicon.nemo` directly. 32 s cold start, 7.05 GB peak RSS |
| `prequant_artifact` | `--prequant-artifact` | load a pre-quantized artifact. **18.7 s, 3.80 GB peak.** Use this in production |
| `prequant_engine` | `--prequant-engine` | torch quantized backend. `onednn` loads 27.5% faster but runs 4.5% slower. Default (FBGEMM) is right: load happens once |
| `sortformer_nemo` | `--sortformer-nemo` | override the diarizer checkpoint. Default: found in the HF hub cache |

Building the artifact:

```bash
python scripts/build_prequant_artifact.py \
    --nemo /srv/models/se_dicon.nemo --out /srv/models/se_dicon_int8
```

> **The artifact is torch-version-locked.** The manifest also records its build
> backend. Loading under another backend requires an explicit
> `prequant_engine` override, which repacks the backend-neutral quantized tensors;
> an implicit mismatch is refused. Newly built manifests contain per-file
> SHA-256 and size records that are verified before loading. The network
> service requires a hash-complete manifest. The library compatibility API can
> still reproduce the historical size-only `prequant_current` artifact, but it
> must not be mounted by the production service. Rebuild after any torch
> upgrade.

The ASR checkpoint is also found via `$DICON_NEMO_PATH` if no path is given.

## 2. ASR

| setting | default | notes |
|---|---|---|
| `att_context` | `[70, 6]` | seven encoder frames per chunk: **560 ms nominal buffering**. With N3 `6:2` it matched `[70, 9]`/`8:2` within noise on 24 held-out windows; `[70, 1]` could not keep real time on an 8-core worker (#337) |
| `quantize_asr` | `False` | dynamic per-channel int8. **Turn this on** (`--quantize`): 1.37x faster, measured accuracy-neutral (+0.04 pp cpWER end to end). Implied by `prequant_artifact` |
| `quant_keep_fp32` | `()` | dotted-name substrings to hold at fp32. Nothing needs it on this checkpoint |
| `batched` | `True` | all ready rows in one encoder pass. fp32 is bit-equivalent to separate rows; dynamic-int8 activation scaling is cohort-dependent and needs corpus WER equivalence |
| `fuse_fddt_layers` | `True` | collapse FDDT's four branches into one affine. Algebraically exact; measured max relative fp32 error 2.29e-07 after reassociation |
| `blank_bias` | `0.0` | subtract this value from the RNNT blank logit. `0.5` reduces deletion-heavy errors and is part of the target-speaker accuracy profile; zero exactly preserves checkpoint decoding |

## 3. Diarizer

| setting | default | notes |
|---|---|---|
| `diar_chunk_len` | `6` | N3 chunk frames at 80 ms each (model-card very low latency, 640 ms with lookahead) |
| `diar_right_context` | `2` | N3 lookahead frames |
| `diar_left_context` | `0` | N3 feature stacking needs no extra convolution history |
| `diar_fifo_len` | `264` | past context; does not add lookahead |
| `diar_spkcache_len` | `264` | past speaker cache |
| `diar_spkcache_update_period` | `222` | frames transferred from FIFO during cache update |
| `diar_threshold` | `0.5` | slot activity threshold |
| `diar_mask_mode` | `hard` | values sent to FDDT: thresholded `hard`, raw posterior `soft`, or symmetric power transform `sharp`. This does **not** change slot selection, which remains hard at `diar_threshold` |
| `diar_soft_gamma` | `1.0` | exponent for `sharp`: `<1` flattens confidence toward 0.5, `>1` sharpens it. Historical gamma `0.7` gains at cadence `6:7` did not transfer to the historical SF `12:4` pipeline; ignored by `hard` and `soft` |
| `quantize_diar` | `False` | **leave off.** Historical SF v2.1 int8 gave no speedup and cost +0.58 pp cpWER / +1.39 pp DER; N3 is unmeasured |
| `min_active_s` | `1.0` | a slot must speak this long to earn an ASR stream. A spurious slot burned 0.136 RTF to emit zero words |
| `max_speakers` | `4` | served speaker limit; N3 retains eight internal slots |

Diarizer latency is `(chunk_len + right_context) / 12.5` = **0.80 s** at the
defaults.

## 4. Process

| setting | default | notes |
|---|---|---|
| `threads` | in the service, the whole physical cores the entrypoint pinned; elsewhere the node's `OMP_NUM_THREADS` | **physical** cores. 16 saturates this model; 32 measured no faster. A cloud "16 vCPU" with SMT is 8 physical cores. `service/server.py`'s own fallback is 16, which is reached only when `server:main` is called directly or `DICON_CPU_PIN=off` |
| `interop` | `1` | we never run independent graph branches; torch's default just adds scheduling overhead |
| `device` | `"cpu"` | this is a CPU build; anything else raises |

## 5. Environment variables

`scripts/env.sh` sets these; the container bakes them in. If you launch the
process yourself, set them — they are worth several percent of RTF.

| variable | value | why |
|---|---|---|
| `OMP_NUM_THREADS`, `MKL_NUM_THREADS` | same as `--threads` | otherwise the OpenMP pool and torch disagree about how many workers exist. **In the service these are outputs, not inputs**: `dicon_serve.service.entrypoint` overwrites both (and `DICON_THREADS`) with the number of whole cores it pinned, before torch is imported. Whatever you set is a fallback for the unpinned paths |
| `OMP_PROC_BIND` | `close` | pin workers to cores. **Warning:** under this setting `import torch` collapses the *process* affinity mask to a single CPU, unrecoverably — measured, `DECISIONS.md` "Pin whole cores in the process". Anything that reads `sched_getaffinity` must do so before the first torch import; anything that *reports* core count must not read process-level affinity after it |
| `OMP_PLACES` | `cores` | same collapse applies; the two are set together |
| `KMP_BLOCKTIME` | `1` | keep workers spinning. Streaming is a long chain of small ops, so thread wake-up latency lands directly in RTF |
| `HF_HOME` | your hub cache | where the diarizer checkpoint is found |
| `HF_HUB_OFFLINE` | `1` | a serving host should never phone home |
| `TOKENIZERS_PARALLELISM` | `false` | silences a warning; the tokenizer is not a bottleneck |
| `DICON_NEMO_PATH` | path to `se_dicon.nemo` | fallback when no `--nemo-path` is given |
| `DICON_THREADS` | worker width in **whole physical cores** | read by `scripts/env.sh`. For the service it is the single width knob: the entrypoint pins exactly this many whole cores out of its cgroup/`taskset` allowance and then sets `threads`, `OMP_NUM_THREADS` and `MKL_NUM_THREADS` to it. Unset → derived from the allowance and logged. Asking for more whole cores than the allowance holds **aborts**, as does anything below 2 (a 1-core worker measured 28.36 s lag p99 with dropped connections) |
| `DICON_CPU_PIN` | `auto` (default) or `off` | `auto` selects and pins whole cores before torch loads. `off` skips pinning entirely and reproduces the pre-SR-014 behaviour exactly — the documented, non-silent bypass for a host whose `/sys/devices/system/cpu/*/topology/` is unreadable. Any other value is rejected |

Service variables:

| variable | default | meaning |
|---|---:|---|
| `DICON_ASR_ENGINE` | `heat4` | the served engine (owner, 2026-09-27): HEAT4 with N3, MT only. `dicon` is the rollback and the only TS engine |
| `DICON_HEAT4_ARTIFACT` | required with `heat4` | the pre-quantized HEAT4 int8 directory (`scripts/build_prequant_artifact.py --heat4`); a `.nemo` export is restored and quantized at load instead |
| `DICON_PREQUANT_ARTIFACT` | required with `dicon` | mounted SE-DiCoN ASR artifact |
| `DICON_SORTFORMER_NEMO` | cached lookup | explicit local fp32 diarizer checkpoint; the released N3 for both engines |
| `DICON_MAX_SESSIONS` | 1 on `heat4`, the only value it accepts; on `dicon` resolved by worker width + speaker cap | active-session ceiling per worker. On `dicon` the worker resolves its speaker cap first, then uses the measured `(threads, speaker cap)` capacity point; an unmeasured pair falls back to 4 and logs a warning. |
| `DICON_MAX_SPEAKERS_PER_SESSION` | 8 on `heat4`; on `dicon` resolved by worker width | per-session declared-speaker cap. Measured widths resolve to 2 on 2 cores and 4 on 4 or 8 cores; unmeasured widths retain the permissive cap of 4 and log a warning. Sortformer has exactly 4 speaker slots. |
| `DICON_MAX_SORTFORMER_SESSIONS` | 4 | maximum sessions in a Sortformer tick |
| `DICON_MAX_ASR_ROWS` | 4 per session on `heat4`; 16 on `dicon` | aggregate admitted MT speaker-row budget |
| `DICON_MAX_ASR_BATCH_ROWS` | 2 | maximum rows in one int8 forward; the largest ceiling passing the full paired accuracy gate |
| `DICON_MAX_ENROLLED_ASR_ROWS` | 1 | aggregate admitted TS row budget; measured safe 16-core default |
| `DICON_MAX_SESSIONS_WITH_ENROLLMENT` | 1 | total sessions allowed while any TS session is active; job `617864` measured 1 TS + 2 MT at 81.2% CPU/2.35 s lag with no MT-specific penalty, but one campaign does not raise a shipped limit; see OPEN_ITEMS |
| `DICON_MAX_SESSIONS_PER_KEY` | unset (no cap) | per-worker ceiling on concurrent sessions holding one issued key (#29); refused with the same retryable `overload` as every other admission ceiling. A worker cannot see other workers' sessions, so this is not a fleet-wide cap. Static fleet credentials and anonymous callers are never capped. Separately, and with no setting, a key that carries a quota always has one live session per worker (#246). |
| `DICON_HOST_SLOT_DIR` | unset (feature OFF) | directory shared by every co-tenant worker process on one host, used to enforce a PER-HOST session budget (#58). Each slot is a file the worker locks with `flock(LOCK_EX\|LOCK_NB)` and holds open for the session's lifetime; the kernel releases the lock when the process dies, so a crashed worker frees its slots with no reaper. The same directory holds a `keys/` lock per live quota-bearing key, so both containers refuse a second concurrent session on one key (#246); each lock file is removed when its session ends. This is the master switch: with no directory there is nothing to share and behaviour is unchanged. Must be on a filesystem both containers bind-mount from the same host path, and should be tmpfs so a reboot leaves no stale slot file. |
| `DICON_AUTH_THROTTLE_DIR` | unset | directory shared by every co-tenant worker process on one host for failed-auth token buckets (120-token burst, refilling at 1 token/second). It must be a path both containers bind-mount from the same host path; tmpfs is recommended. Unset means one bucket per worker process, set means one bucket per host, and neither setting creates a fleet-wide bucket. |
| `DICON_HOST_MAX_SESSIONS` | derived from the measured host table | the per-host budget. Left unset, the worker resolves it from `MEASURED_HOST_MAX_SESSIONS[(workers_per_vm, threads, speaker cap)]` in `config.py`, using `DICON_WORKERS_PER_VM`; an unmeasured layout leaves the budget OFF rather than guessing a number. Deliberately NOT derived from `DICON_MAX_SESSIONS`: that one is per worker PROCESS and this one is per HOST, and collapsing them is the defect #58 exists to fix. |
| `DICON_WORKERS_PER_VM` | unset | how many worker containers share this host. A layout fact the worker cannot otherwise learn, not a measurement. Only used to resolve `DICON_HOST_MAX_SESSIONS`. |
| `DICON_MAX_PENDING_SESSIONS` | 8 | pending command/admission queue sizing |
| `DICON_QUOTA_GRACE_MULTIPLIER` | 1.25 | chosen policy value, not a measurement: a key is warned after its quota is crossed and its running session is cancelled at quota × this multiplier |
| `DICON_MAX_AUDIO_SECONDS` | 3600 | hard per-session duration limit |
| `DICON_MAX_ENROLLMENT_SECONDS` | 12 | hard enrollment limit |
| `DICON_TARGET_PREFILL_SECONDS` | 12 | clean enrollment prefix used to seed the target's Sortformer arrival-order slot |
| `DICON_TARGET_PREFILL_GAP_SECONDS` | 1 | silence appended while finalizing the prefill state; the accuracy-qualified profile uses one second |
| `DICON_TARGET_PREFILL_CHUNK_FRAMES` | 192 | one-step cadence for a full 12-second enrollment; short enrollments automatically retain the live 12-frame cadence |
| `DICON_ENROLLMENT_CACHE_ENTRIES` | 0 | exact-PCM LRU entries; opt in only when retaining derived voice state is acceptable (~10.2 MiB/entry in the measured profile) |
| `DICON_MAX_CHUNK_SECONDS` | 2 | maximum single audio message |
| `DICON_MAX_QUEUED_AUDIO_SECONDS` | 8 | per-session inbound backpressure bound |
| `DICON_IDLE_TIMEOUT_SECONDS` | 30 | cancellation timeout without activity |
| `DICON_DRAIN_TIMEOUT_SECONDS` | 45 | graceful shutdown allowance |
| `DICON_WS_PING_TIMEOUT_SECONDS` | 60 | WebSocket keepalive timeout. This is a chosen policy value, not a measurement; it avoids uvicorn's unchosen 20-second default closing blocked workers with hard `1011` before admission can return retryable `overload`. |
| `DICON_SESSION_RESUME` | off | SR-098 same-instance session resume (reattach to `/v1/sessions/{id}/stream?last_seq=N` and receive the missed events). **Default OFF deliberately**: a detached session keeps holding its worker slot for the grace window, the capacity model is one session per two physical cores, and nothing in the fast tier can measure that cost — enable only after a slow-tier or real-host run. Cross-instance resume does not exist |
| `DICON_RESUME_BUFFER_EVENTS` | 256 | per-session ring of recently emitted events retained for replay, bounded by count; a `last_seq` older than what this still holds is refused explicitly (close 4410), never partially replayed |
| `DICON_RESUME_GRACE_SECONDS` | 10 | how long a session whose transport died survives for a same-instance reattach before it is cancelled exactly as today; in practice capped by `DICON_IDLE_TIMEOUT_SECONDS` |
| `DICON_AUTH_HEADER` | unset | the one shared credential, compared in constant time against the whole `Authorization` header value. Required for every route except `/health` and `/ready` once set. It is a **no-op while unset**, which is why the bind default is loopback and a reachable bind without it aborts startup. **Validated at startup:** the secret — the value minus an optional scheme word such as `Bearer ` — must be at least **16 characters**, because nothing rate-limits a failed authorization; and the value must be ASCII, free of control characters, and without leading or trailing whitespace, because anything else can never be presented (request headers arrive latin-1-decoded) and the worker would reject 100% of callers while looking correctly configured. A blank value counts as unset. This is a length floor, not an entropy check. Issued-key auth is optional and additive; for the fleet credential use `DICON_AUTH_HEADER_FILE` instead — setting both is refused |
| `DICON_AUTH_HEADER_FILE` | unset | path to a file holding the accepted credentials, **one per line**. This is the deployed form (SR-092): the value reaches the host from Key Vault, fetched by the VMSS managed identity, and never appears in the unit file, in ARM `customData`, in `docker inspect` or in `/proc/<pid>/environ`. **Every** line is accepted, which is what makes rotation cost zero 401s — add the new value as a second line, roll the fleet, move clients over, remove the old line, roll again (procedure in `DEPLOYMENT.md`). Each entry is validated exactly as `DICON_AUTH_HEADER` is. **Blank lines are ignored and there are no comments** — every non-blank line is a credential, so nothing can be silently discarded by a stray leading character. **Exactly one trailing newline is stripped per line and nothing else**, so `echo value > file` works while a stray leading space still fails loudly; a CRLF file leaves a `\r` on each value and is rejected as a control character. An **empty or all-blank file is no credential at all**, not an empty one, so the startup fence below still refuses a routable bind. A missing or unreadable file aborts startup naming the path, never the contents. Setting this *and* `DICON_AUTH_HEADER` is refused: precedence is what an operator gets wrong mid-rotation |
| `DICON_KEYSTORE` | unset | optional issued-key store: `file` for local JSON storage or `table` for Azure Table Storage. It is additive to static fleet credentials and cannot satisfy the routable-bind startup fence |
| `DICON_KEYSTORE_PATH` | required for `file` | local JSON key-store path; atomically written `0600` |
| `DICON_KEYSTORE_TABLE_ENDPOINT` | required for `table` | Azure Table endpoint, authenticated only with managed identity; no connection strings or account keys |
| `DICON_KEYSTORE_TABLE_NAME` | `apikeys` | Azure Table name |
| `DICON_KEYSTORE_CACHE_SECONDS` | `5` | per-worker positive and negative verification-cache TTL; revocation takes effect within this TTL plus storage propagation |
| `DICON_KEYSTORE_LOOKUP_RATE` | `100` | sustained storage-hitting verification lookups per second; set `0` to disable the lookup throttle |
| `DICON_KEYSTORE_LOOKUP_BURST` | `200` | maximum initial storage-hitting verification lookup burst; set `0` to disable the lookup throttle |
| `DICON_KEYSTORE_LAST_USED_SECONDS` | `60` | coalesced last-used write interval; timestamps are roughly minute-granularity, never real time |
| `DICON_KEYSTORE_TRACK_LAST_USED` | `1` | set `0` to disable last-used writes entirely, allowing a read-only worker identity |
| `DICON_HOST` | `127.0.0.1` | bind address. Anything that is not a loopback address (`0.0.0.0`, `::`, a routable IP, a hostname, empty) **refuses to start** unless a credential is configured (`DICON_AUTH_HEADER_FILE` or `DICON_AUTH_HEADER`) or `DICON_AUTH_DISABLED=1`. Was `0.0.0.0` before SR-020; a container run that wants host-reachable ingress must now set it *and* carry a credential |
| `DICON_AUTH_DISABLED` | unset | `1`/`true`/`yes`/`on` opts out of the startup refusal above, deliberately and per process. For local development only. It disables the *startup check* only; it does not disable `DICON_AUTH_HEADER` when one is set. **A worker started under it logs an `error`-level `auth.disabled_on_routable_bind` event on every start, reports `auth_configured: false` on `/v1/metadata`, and exports `dicon_auth_configured 0.0` on `/metrics`** — the condition is recorded in three places precisely because it is invisible otherwise. The startup refusal deliberately does **not** name this variable: an error message that teaches its own bypass is the shortest path from "connection refused" to an open service |
| `DICON_FORWARDED_ALLOW_IPS` | unset | when set, enables uvicorn's proxy-header handling and trusts `X-Forwarded-For` only from these peers. Unset means proxy headers are ignored entirely, so `request.client.host` is the real TCP peer and a same-host proxy cannot forge the loopback exemption on `/v1/admin/drain`. uvicorn's own default (`proxy_headers=True`, trusting `127.0.0.1`) is deliberately not used |
| `DICON_THROTTLE_TRUSTED_PEERS` | unset | comma-separated IP addresses and/or CIDRs eligible to supply the failed-auth throttle key through `DICON_THROTTLE_CLIENT_HEADER`; both variables must be set. This affects that throttle key alone, deliberately not uvicorn's proxy-header path, which would rewrite `request.client.host` globally and expose `/v1/admin/drain`'s loopback exemption |
| `DICON_THROTTLE_CLIENT_HEADER` | unset | case-insensitive header name carrying the client IP for the failed-auth throttle key, accepted only from `DICON_THROTTLE_TRUSTED_PEERS`; both variables must be set |
| `DICON_USAGE_JOURNAL` | unset (disabled) | path to an append-only JSONL usage-metering file (`ServiceConfig.usage_journal_path`); nothing is written while unset. Created `0600`, with the mode re-applied on every write; records contain `key_id`s only, never a token, secret, or transcript. Audio amounts are CUMULATIVE per `session_id`, never deltas, which is what makes downstream aggregation (max-per-session) idempotent across replay and reconnect. The billable field is `cumulative_audio_seconds` — audio *processed*; `cumulative_submitted_audio_seconds` rides alongside, matches the client-facing `session.completed` event's `audio_seconds`, and can legitimately be larger. Writes go through a dedicated writer thread behind a bounded queue, so a stalled filesystem drops records rather than blocking inference — durability is at-most-once from the queue and fsynced once written; a queued record is lost if the process dies. A write error and a full queue both bump the `usage_records_dropped` metric but are distinguishable in logs (`usage.journal_write_failed` vs `usage.journal_queue_full`); a successful write bumps `usage_records_written`. Rotation is performed only by a separately scheduled `dicon-serve usage ship`; without that schedule the file remains unbounded. **This path has never been exercised on a real host** |
| `DICON_USAGE_BLOB_ACCOUNT` | unset | Azure storage account for `dicon-serve usage ship`; leaving it unset disables shipping |
| `DICON_USAGE_BLOB_CONTAINER` | `usage` | private Azure Blob container for shipped usage batches |
| `DICON_USAGE_BLOB_PREFIX` | `usage/v1` | blob-name prefix for shipped usage batches |
| `DICON_USAGE_CHECKPOINT_SECONDS` | `60.0` | `ServiceConfig.usage_checkpoint_seconds`: a non-terminal usage record is written every this-many seconds of audio *processed*, not wall clock, so a hard kill loses at most one interval |
| `DICON_QUOTA_WRITEBACK_SECONDS` | `60.0` | Durable quota consumption is written back every this-many seconds of audio *processed*; `0` writes back only at session completion, as the service did before. This is a chosen operational value, not a measurement. |

`expected_num_speakers=auto|1|2|3|4` is per session. Sortformer always emits
four neural slots; the setting limits downstream stable slot admission and ASR
rows. Evidence and hysteresis prevent immediate deletion/replacement when the
supplied count is wrong.

Wiring note (SR-098): the three resume variables are parsed by
`dicon_serve.service.config.resume_config_from_env`, but
`server.build_app_from_env` does not read them yet — that file is owned by
another lane and was deliberately not touched — so until that one-line hookup
lands, resume is enabled programmatically via
`ServiceConfig(resume_enabled=True)`. With it off, behaviour is byte-for-byte
what it was before SR-098.

### Issued-key administration

Issued keys are administered from the CLI only, never over HTTP — issuance runs
a few times a month and was not worth new privileged surface on every instance.
`DICON_KEYSTORE` must be configured for any of these to work.

```bash
dicon-serve key issue <label> [--ttl-seconds N] [--scope NAME ...]
dicon-serve key revoke <key_id>
dicon-serve key list
```

`issue` prints the token **once**; it cannot be recovered afterwards. `list`
prints key id, label, created, revoked, last used, expiry, scopes, and marks an
expired key.

| flag | default | meaning |
|---|---|---|
| `--ttl-seconds` | unset | lifetime in seconds. Unset means the key never expires, which is what a durable API key wants. A zero or negative value is refused. Expiry is evaluated on **every** verification against a fresh clock, never at cache-entry time, so the verification cache cannot outlive it |
| `--scope` | none (unrestricted) | repeatable capability name. `asr` permits session creation, streaming and transcription; `admin` permits `/v1/metadata`, `/metrics` and `/v1/admin/drain`. Names outside `[a-z0-9_]+` are refused |

**An empty scope set means UNRESTRICTED, not "no access."** Every key issued
before scopes existed decodes with an empty set, and treating that as no access
would refuse every one of them on upgrade. The cost of that choice is that a bug
which *drops* the field silently widens a token instead of narrowing it, which
is why the field has its own round-trip test on both sides of the vendored
control-plane seam.

An **expired** token fails authentication and receives `401`. A **valid** token
missing a route's required scope receives `403`. The distinction is deliberate:
one is not authenticated, the other is authenticated but not permitted.

Scopes and expiry are per key and additive to the shared fleet credential
(`DICON_AUTH_HEADER_FILE`), which is unscoped and never expires. They do not
satisfy the routable-bind startup fence.

### Presenting a credential on a WebSocket

A browser cannot set an `Authorization` header on `new WebSocket()`, so both
WebSocket routes also accept the credential as a `bearer.<token>` entry in the
`Sec-WebSocket-Protocol` list, alongside the required `dicon.v1`:

```js
new WebSocket(url, ["dicon.v1", `bearer.${token}`]);
```

The `Authorization` header takes precedence when both are present, and remains
the preferred form for every non-browser client. The server still selects
`dicon.v1` and never echoes the credential back.

The honest cost: this places the credential in a **request header of the
handshake**. That is materially better than a URL query string, which reaches
access logs and referrers — but any intermediary that logs full request headers
still captures it. It is one reason browser-facing tokens are issued
short-lived and scope-limited rather than as durable API keys. This has never
been observed through a real proxy.

### The per-host session budget (#58)

`DICON_MAX_SESSIONS` is a **per worker process** ceiling. A production host runs
two 8-thread worker containers, and each one independently believes it may take
its own full allowance, so nothing stopped the pair from admitting more sessions
than the HOST can serve.

The budget is enforced with one advisory lock per slot on a shared directory.
Slot `i` is the file `<DICON_HOST_SLOT_DIR>/<i>`; a worker claims it with
`open()` + `flock(LOCK_EX | LOCK_NB)` and holds the file descriptor for the
session's lifetime. Releasing is closing the fd.

Three properties made this the chosen mechanism:

* **The kernel is the reaper.** An flock is released when the holding process
  dies, so a crashed or OOM-killed worker frees its slots with no reaper
  process, no timeout and no liveness check.
* **It works across containers.** The lock lives on the inode, so two containers
  bind-mounting the same host path contend correctly.
* **Reaping by pid liveness would NOT work here.** The two workers are separate
  containers with separate PID namespaces, so a pid recorded by one worker means
  nothing to the other. A shared counter file would leak a slot on every
  mid-session crash.

The claim is taken **after** every per-worker admission check, immediately before
the session is constructed, so a rejection on any cheaper axis never consumes a
host slot. A refusal raises the same retryable `overload` as every other
admission ceiling — HTTP 503, or WebSocket close 1013 — and does not disturb
sessions already established.

Both settings default to OFF. A worker with no `DICON_HOST_SLOT_DIR` behaves
exactly as it did before.

Two metrics expose the state on `/metrics`: `dicon_host_slot_budget` (0 when the
feature is off) and `dicon_host_slots_held`, plus the
`dicon_host_slot_rejections_total` counter, which is a subset of
`dicon_session_rejections_total`.

**Where the number four comes from.** `MEASURED_HOST_MAX_SESSIONS[(2, 8, 2)] = 4`
was measured on 2026-09-05 on one `F16als_v6` (`instanceCount=1`) through the
production path — Cloudflare edge, cloudflared, nginx `least_conn`, two 8-thread
workers — on 321.055 s of concatenated Libri2Mix 2-speaker audio. Four concurrent
sessions were FLAT at 300 s (slope -2.598e-04) and FLAT again on a 600 s repeat
(slope -2.084e-04). Five was marginal (+1.401e-03); six was below realtime
(+1.103e-02), with per-session p50 reaching 4.35 s.

The budget is per HOST and not per worker because on that 600 s repeat nginx
distributed the four sessions **3+1**, and the worker carrying three was still
FLAT. Three sessions on one worker is fine; a host total above four is not.

**Proven on the fleet, 2026-09-05.** Six were requested and exactly four were
served. Each worker created 2 and refused 1 with
`dicon_host_slot_rejections_total 1.0`, while its own cap was 3 and it held only
2, so the per-worker cap cannot explain the refusals. The four served sessions
closed 1000 with 0 gaps and a combined slope of -6.0526e-04 (FLAT); the refused
two closed 1013 with `overload` / `retryable: true`.

## 6. Choosing a configuration

### General / compatibility default

Use this when the traffic mix is broad or when reproducibility against the
current `12:4` serving evaluation matters:

```bash
python -m dicon_serve --wav in.wav \
    --prequant-artifact /srv/models/se_dicon_int8 --threads 16
```

This means fp32 diarizer, per-channel int8 ASR, hard FDDT masks and no blank
bias. The fp32 diarizer + int8 ASR precision choice is the default recommendation
for every profile. Do not enable `--quantize-diar`.

### Reproduce the fp32 baseline

```bash
python -m dicon_serve --wav in.wav --nemo-path se_dicon.nemo --threads 16
```

### Target-speaker / overlap-heavy accuracy profile

Use one enrollment wav for the target, containing 0.5--12 s of clean speech.
It pre-fills a reserved Sortformer slot before the mixture begins. Retaining
Sortformer confidence for that target row and lowering the RNNT emission
threshold were complementary in the held-out profile campaign:

```bash
python -m dicon_serve --wav in.wav \
    --prequant-artifact /srv/models/se_dicon_int8 \
    --diar-mask-mode soft --blank-bias 0.5 \
    --enroll alice=alice.wav
```

The isolated mask/profile choice was confirmed on 150 enrolled Libri2Mix
mixtures using the current fp32 `12:4` Sortformer and per-channel int8 ASR:
**17.953% → 14.681% cpWER**, −3.272 pp with paired 95% CI
[−5.291, −1.410]. Baseline/profile decode time was 234.4/233.8 s, so the change
has no measurable compute cost. Production arrival-order target locking is a
separate non-oracle measurement reported in `ACCURACY.md`; the profile result
must not be read as target-slot identification accuracy.

### Meetings

Keep hard masks. For the accuracy-oriented meeting profile, use blank bias
`0.5`:

```bash
python -m dicon_serve --wav meeting.wav \
    --prequant-artifact /srv/models/se_dicon_int8 \
    --diar-mask-mode hard --blank-bias 0.5
```

The paired current-pipeline sweep used two AMI and four NOTSOFAR sessions at
`12:4` with int8 ASR. Relative to hard masks and bias 0:

| candidate | tcpWER | delta | 95% CI | cpWER delta |
|---|---:|---:|---:|---:|
| raw `soft`, bias 0 | 28.665% | −0.152 pp | [−0.971, +0.293] | −0.121 pp |
| `hard`, bias 0.5 | **28.341%** | **−0.476 pp** | [−1.203, +0.195] | **−0.355 pp** |
| raw `soft`, bias 0.5 | 28.608% | −0.209 pp | [−0.618, +0.262] | −0.127 pp |
| `sharp`, gamma 0.7, bias 0 | 29.084% | +0.267 pp | [−0.937, +1.218] | +0.317 pp |

Hard + bias 0.5 was best and improved both metrics on both corpora, with
unchanged decode time. Its aggregate interval still crosses zero because this
current-cadence subset has only six sessions. It is therefore the recommended
meeting accuracy profile, not a claim of a statistically established meeting
gain. Raw soft masks were neutral-to-slightly favorable, not harmful. The
historical gamma `0.7` profile was wrong-signed and is retained only for
reproducibility.

| workload | mask mode | gamma | blank bias | precision |
|---|---:|---:|---:|---|
| unknown domain / exact checkpoint baseline | `hard` | — | `0.0` | fp32 diarizer + int8 ASR |
| enrolled target speaker / heavy overlap | `soft` | — | `0.5` | fp32 diarizer + int8 ASR |
| meetings, no enrollment | `hard` | — | `0.5` | fp32 diarizer + int8 ASR |

These modes change only the values passed into FDDT. Speaker-slot eligibility
and `min_active_s` gating always use the hard `0.5` activity mask, preventing a
small posterior on every slot from creating extra ASR streams.

### Enrollment precision result

Enrollment does not require fp32 ASR. On a paired 150-mixture Libri2Mix shard
(5,531 reference words, oracle VAD and independent enrollment utterances), full
per-channel int8 measured **12.692% cpWER** versus **12.385% fp32**, a +0.307 pp
difference with a wide paired-bootstrap 95% CI [−1.177, +1.779]. It was 1.43x
faster and reduced model tensors from 3,051 MB to 517 MB. Keeping only the
enrollment FFNs in fp32 measured 12.566%, but the uncertainty overlaps both and
the hybrid costs complexity and speed. Therefore the default remains full int8
ASR, including enrollment; keep only the diarizer fp32.

**A machine with AMX or AVX512-BF16** (Sapphire Rapids or newer) — the int8 path
gets *faster* for free, since VNNI/AMX-INT8 both accelerate it. bf16 becomes
viable on such a chip but is not implemented here; see
[`DECISIONS.md`](DECISIONS.md#precision). Check what you have:

```python
from dicon_serve.runtime import cpu_features, bf16_is_native
print(cpu_features(), bf16_is_native())
```

## 7. Output format

`transcribe()` returns, and `--json` writes:

```jsonc
{
  "audio_s": 33.0,
  "n_speakers": 2,
  "speakers": [
    {
      "slot": 0,                       // diarizer slot, stable within a session
      "text": "a humble hobbit ...",
      "n_words": 61,
      "speech_s": 18.4,                // diarized speech for this slot
      "latency_mean_s": 1.9,           // EMPIRICAL word latency, includes RNNT
      "latency_p90_s": 2.6,            //   emission lag; not the algorithmic 2.40 s
      "words": [{"w": "a", "start": 0.24, "end": 0.40}, ...]
    }
  ],
  "timing":  { "diarize_rtf": ..., "asr_rtf": ..., "pipeline_rtf": ...,
               "realtime_capable": true, "rss_gb": ..., "peak_rss_gb": ... },
  "asr_breakdown": { "encoder_s": ..., "decoder_s": ..., "encoder_frac": ... },
  "config": { /* every setting that ran, plus load timings and CPU features */ }
}
```

`config` is deliberately verbose: a result JSON is self-describing, so a
regression can be attributed without guessing what was running.
