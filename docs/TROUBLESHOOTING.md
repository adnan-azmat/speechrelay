# Troubleshooting

## Rootless container builds fail before the first `RUN`

Podman needs subordinate UID/GID mappings for a normal rootless build. This
HPC account has none and Slurm also denies `setgroups`; job-local VFS and crun
cannot repair a missing site policy. Build in CI or ask the cluster operator to
configure `/etc/subuid` and `/etc/subgid`. Do not weaken the runtime container
or run a model build on the login node as a workaround.

## The worker dies at startup on an artifact

Two independent checks reject an artifact, and on this cluster they used to
rule out *every* available one. The worker logs a traceback naming which:

**"quantized packed parameters are torch-version-specific."** The artifact
records the exact `torch.__version__` that packed it, because quantized packed
parameters are not portable across builds. `+cpu` and `+cu124` are different
builds even at the same version number. The cluster's `conda-envs/dicon-cpu`
is a **CUDA** build, so it cannot load an artifact built by the production
`+cpu` wheels the Dockerfile pins — and therefore cannot run the production
service at all. Use the `+cpu` virtualenv that
`slurm/build_cpu_artifact.sbatch` creates, which is what the service sbatch
files now default to.

**"production loading requires a hash-complete artifact manifest."**
`server.py` sets `require_artifact_hashes=True`. The historical
`prequant_current` manifest predates per-file hashing and has no `files`
block, so production loading refuses it. It remains only for reproducing
earlier measurements; use the hash-complete artifact.

## The process is healthy but not ready

`/health` proves only that the ASGI process is alive. `/ready` stays at HTTP 503
until the prequantized ASR, fp32 Sortformer, enrollment path, and deterministic
warm-up have completed. Check structured logs for `worker.ready` or
`worker.failed`; exception type is logged, but filesystem paths and audio are
not returned to clients. Artifact restore took 18.7 seconds and full production
readiness including warm-up took 30.4 seconds on the measured host. Remote model filesystems can take much longer, which is why production
copies an immutable artifact to local disk before starting the container.
Model loading runs in the worker's sole owner thread, which Python cannot
safely terminate. The service therefore does not pretend to enforce an
in-process startup timeout: the platform startup/readiness deadline must kill
and replace the entire worker process if readiness never arrives. Azure uses a
900-second VMSS health grace; configure an equivalent process-level deadline
in other supervisors.

## A session is rejected with `overload`

Admission is bounded by active sessions, total reserved ASR rows, enrolled rows,
and the command queues. The defaults are four MT sessions, 16 total rows, and
one TS row/session per worker on 16 physical cores. This is intentional backpressure. Route a
new session to another ready worker or retry with jitter; never retry audio
chunks inside an existing rejected session.

Inspect `dicon_active_sessions`, `dicon_reserved_asr_rows`,
`dicon_command_queue_depth`, `dicon_control_queue_depth`, and the rejection
counters on `/metrics`. Do not
raise a limit from average RTF alone: rerun the real-time network benchmark and
retain p99/worst-step margin on the exact CPU and workload.

## WebSocket closes with 4401 or 4409

- `4401` means the configured authorization header did not match.
- `4409` means the session ID is unknown, expired, terminal, or already owned by
  another WebSocket. A session has exactly one transport owner and cannot be
  resumed after connection loss; create a new session.

Binary frames must be little-endian signed 16-bit mono PCM at 16 kHz. JSON audio
must fit the same configured chunk limit after base64 decoding. Odd byte counts,
oversized chunks, and audio before `stream.start` produce a safe protocol error
and terminal cleanup.

## Partials lag farther behind on every tick

The worker is saturated even if mean compute RTF looks acceptable. Reduce
admission, confirm one logical CPU per physical core is pinned, and verify
`OMP_NUM_THREADS`, `MKL_NUM_THREADS`, and `DICON_THREADS` agree. Check
Sortformer/ASR worst-step gauges and batch fill. On the measured 16-core host,
eight real-time sessions were the overload edge; 12 and 16 accumulated 8--13
seconds of tail delay.

## Memory grows during a stream

Inbound audio, diarization probabilities, events, and model caches are bounded.
The five-minute real-checkpoint check peaked at 3.97 GB with a 3.32-second audio
ring and 162 probability frames. If RSS keeps growing, capture `/metrics`, the
configured limits, session duration/counts, image digest, and a heap profile—do
not capture or attach user audio. Remember that `ru_maxrss` is a high-water
mark and does not fall after memory is released.

## Slurm rejects a job requesting memory

This cluster advertises `RealMemory=1` even though nodes have much more RAM, so
normal `--mem=64G` requests are rejected. Repository jobs use `--mem=0` and
explicit physical-core requests. This is cluster-specific; use a real memory
request on correctly configured clusters. A submitted job is not evidence:
verify `sacct` state/exit code and the result JSON's `complete` field.
Also verify the recorded physical-core count. `OMP_PROC_BIND=close` does not
merely pin the main thread: `import torch` under it **collapses the whole
process's affinity mask to one CPU, unrecoverably** (measured; see
`DECISIONS.md`, "Pin whole cores in the process"). So a reporter that inspects
process-level `sched_getaffinity` after torch is loaded reads `1` no matter how
wide the allocation is. Union every native worker thread's affinity instead
(`scripts/diagnose_asr_batch.py:422` does), or read the number the worker
itself reports at `/v1/metadata` → `model.config.threads`.

The same fact is why the service pins **before** torch loads, in
`dicon_serve.service.entrypoint`, and why the union trick must NOT be used as a
gate: an idle process has one thread, so the union reads one CPU and the check
false-fails.

## A worker is draining

Readiness turns false first, so the load balancer must stop new handshakes.
Existing sessions may finish for `DICON_DRAIN_TIMEOUT_SECONDS`; remaining
sessions are then cancelled and model state is released. The outer orchestrator
termination grace period must exceed this timeout. Live state is never migrated
between workers. Local service managers trigger this with
`POST /v1/admin/drain`.

**Who must present a credential:** everyone, once one is configured —
loopback included, because a same-host reverse proxy makes every peer address
look like `127.0.0.1`. The unauthenticated loopback path exists only while no
credential is configured. A local stop hook that omits the header therefore
starts returning `401` the moment a credential is set, and if it swallows the
error the worker loses its readiness-drops-first drain and gets only a hard
container stop. `deploy/azure/cloud-init.yaml`'s `/usr/local/sbin/drain-dicon`
is the worked example: it reads the first non-blank line of
`/etc/dicon/credential` (bare values, one per line — **not** the
`Authorization: <value>` header form), builds the header itself and pipes it to
`curl -H @-` so the value never enters argv, and logs loudly to the journal when
the drain call fails.

## The credential file (`DICON_AUTH_HEADER_FILE`)

| symptom | cause |
|---|---|
| startup: `refusing to serve unauthenticated on DICON_HOST=...` | the file is missing, empty, or all blank. An empty file is **no credential**, deliberately, so it cannot silently open the service |
| startup: `DICON_AUTH_HEADER and DICON_AUTH_HEADER_FILE are both set` | pick one. The file is the deployed form; the variable is for local development |
| startup: `... line N: auth_header must not begin or end with whitespace` | that line has a leading or trailing space. Exactly one trailing newline is stripped per line and nothing else, on purpose — HTTP strips the whitespace around a field value, so such a credential could never be presented |
| startup: `... line N: auth_header must not contain control characters` | the file has **CRLF** line endings; each value keeps a trailing `\r`. Rewrite it with Unix endings |
| startup: `... could not be read` / `is not valid UTF-8` | permissions or a binary file. The message names the path and never the contents |
| every client 401s after a rotation | the new value was *replaced* rather than *appended*. Both old and new must be present as separate lines until every client has moved |

**Instances reimaging in a loop.** A permanently failing credential fetch —
vault in access-policy mode rather than RBAC, missing role assignment, renamed
secret — exhausts `start-dicon`'s 60 × 10 s retry loop, and `Restart=always`
repeats it forever. After the `ApplicationHealthLinux` 15-minute grace,
`automaticRepairsPolicy` **deletes and recreates the instance, destroying the
journal**. SSH a freshly created instance *within* that grace period and
`journalctl -u dicon-serve | grep -e dicon.provisioning_failed -e
auth.credential_fetch_failed`; those lines name the vault and secret and never
the value.

**The container starts but cannot read the file.** The image runs as uid 1000
and reads `/etc/dicon/credential` (`0640 root:dicon`) purely through
`--group-add 2000`. That specific supplementary-group read path has still
never been exercised — smoke jobs `2876`/`2893` (2026-08-22) read a credential
file as uid 1000, but only under this cluster's rootless single mapping, where
the read succeeds through OWNER bits and never reaches group 2000 at all; the
real `--group-add` path needs a host with more than one mapped id. Check with
`docker exec` as the service user before assuming the value is wrong. Never
`chown` the file to uid 1000 — the Azure admin account is very likely uid 1000
too.

## Privacy and incident handling

The service does not log PCM, enrollment audio, transcripts, authorization
headers, or arbitrary cancellation text. Session/request IDs and bounded
operational metadata are logged. Audio and enrollment reside only in process
memory until completion/cancellation; the service has no persistence layer.
Terminate TLS and enforce identity/rate policy at the gateway, restrict
`/metrics` to the operations network, and treat crash dumps as sensitive because
they can contain transient audio buffers.
