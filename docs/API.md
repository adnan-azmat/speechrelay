# API protocol v1

The service exposes `/health`, `/ready`, `/metrics`, `/v1/metadata`, session
creation, a bidirectional WebSocket, and a whole-file compatibility endpoint.
Public TLS and user authentication normally terminate at a gateway. Setting
`DICON_AUTH_HEADER` enables the built-in integration check; no token or audio is
logged.
The example client reads its credential from `DICON_AUTHORIZATION` so a secret
does not appear in process arguments or shell history.
When configured, session, transcription, metadata, metrics, and remote-drain
HTTP calls require that exact `Authorization` value; health/readiness remain
unauthenticated for platform probes. Public gateways should normally block the
admin and metrics routes regardless.

`POST /v1/admin/drain` is the process-local shutdown hook. It immediately
removes the worker from readiness, rejects new sessions, waits up to
`DICON_DRAIN_TIMEOUT_SECONDS` for active sessions, and then cancels any that
remain. Loopback callers are trusted for the systemd/container stop hook;
remote callers must supply the configured `DICON_AUTH_HEADER`. Do not expose
this endpoint directly to the public Internet.

## Create and stream (production path)

Connect to `/v1/stream` with subprotocol `dicon.v1`, then make the first message:

```json
{"type":"session.create","protocol_version":"1.0","mode":"mt_asr","expected_num_speakers":"auto"}
```

The server replies with `session.accepted`, including stable session/request IDs
and the initial lifecycle state. Creation and all mutable streaming state now
share one connection, so a multi-worker load balancer needs no affinity between
an HTTP request and a later WebSocket handshake. This is the production and
example-client path.

## Two-request compatibility path

`POST /v1/sessions`:

```json
{
  "protocol_version": "1.0",
  "mode": "mt_asr",
  "audio_format": {"encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1},
  "expected_num_speakers": "auto",
  "client_request_id": "optional-id"
}
```

`mode` is `mt_asr` or `ts_asr`; the expected count is `auto` or an integer 1--4.
It caps downstream slot admission and ASR rows. Sortformer still evaluates all
four neural slots. TS-ASR always reserves one enrollment-prefilled target slot;
the expected count does not change that one-row target policy.

The response contains stable `session_id`, `request_id`, initial lifecycle state
and `websocket_url`. Admission may return a retryable 503 overload response.
Because the subsequent WebSocket must reach the same in-memory worker, this
legacy two-request form requires externally proven worker affinity. Do not use
it through a horizontally balanced fleet; use `/v1/stream` instead.

## Stream

After `session.accepted` on `/v1/stream` (or after connecting to the legacy
`/v1/sessions/{session_id}/stream` route), continue as follows.
For TS-ASR first send:

```json
{"type":"enrollment.submit","audio_b64":"... little-endian signed 16-bit mono PCM ..."}
```

Then send `{"type":"stream.start"}`. Efficient audio messages are binary
little-endian signed 16-bit mono PCM at 16 kHz. JSON `audio.chunk` with a base64
payload is available for compatibility. Arbitrary complete-sample chunk
boundaries are accepted; empty or odd-byte payloads are rejected. Finish with
`{"type":"stream.end"}` or cancel with `{"type":"session.cancel"}`.

Lifecycle is:

```text
MT: created -> ready -> streaming -> flushing -> completed
TS: created -> enrolling -> ready -> streaming -> flushing -> completed
any nonterminal -> cancelled | failed
```

Every server event has the session/request IDs and a monotonically increasing
session `seq`. Speaker discovery/update precedes that row's transcript. Events:

- `session.state`
- `speaker.update` (`candidate`, `admitted`, `suppressed`, `target_locked`,
  `target_not_found`)
- `transcript.partial`
- `transcript.final`
- `session.completed`
- `error`

Partials are **append-only deltas**, not the transcript so far, so their size
does not grow with session length:

```json
{"type":"transcript.partial","speaker":"speaker_0","revision":7,
 "stable_prefix_words":42,"appended":["quick","brown"],"open_word":"fo",
 "audio_end_s":12.4}
```

`stable_prefix_words` is how many committed words you should already hold.
Append `appended` to them; RNNT greedy output is monotonic so a committed word
never revises. `open_word` is the single in-flight word and replaces whatever
`open_word` you were last given (`""` means there is none). `revision`
increases per speaker.

If your committed word count does not equal `stable_prefix_words`, you missed a
partial under backpressure: render a gap and wait for `transcript.final`, which
always carries that speaker's complete text and is never dropped. The server
merges rather than discards partials wherever it can, so a gap means the
connection was already flagged as a slow consumer. Final text never revises.
There is exactly one terminal event. A disconnected session cannot be resumed;
create a new session.

TS-ASR pre-fills Sortformer's arrival-order cache with up to 12 seconds of the
enrollment and a one-second boundary gap. The reserved slot must contain 13
active frames (1.04 seconds) within a rolling 26-frame window; bounded preroll is then
replayed and exactly one enrolled ASR row is created. Before lock it emits no
transcript. If the target is absent or the reserved identity is not retained,
the slot stays below the gate and the service emits `target_not_found` followed
by an empty completion. `target_confidence` is null because this policy has no
calibrated probability. There is no speculative non-target decoding or oracle
activity. The prefilled identity is not rematched after lock; multi-hour slot
identity drift remains an explicitly unverified limit.

## Whole-file compatibility

`POST /v1/transcriptions?mode=mt_asr&expected_num_speakers=auto` accepts a WAV
body. It creates a normal MT session, feeds 320 ms chunks through the same
scheduler, flushes, and collects its events; it is not a second inference
implementation. TS whole-file compatibility is deliberately not exposed:
large enrollment headers are fragile and privacy-sensitive. Feed the file and
enrollment incrementally through `/v1/stream` instead.

## Ordering, bounds and errors

Audio is accepted atomically or rejected; it is never silently dropped.
Replaceable partials may coalesce for a slow reader. Discovery, final, error and
terminal events are retained; a persistently full essential-event mailbox
cancels the slow session. Cancellation uses a separate high-priority command
mailbox and is bounded by the model step already in flight.

Validation errors contain no filesystem/model internals. Overload and not-ready
errors are retryable; validation and internal failures are not. Configure
transport message size/ping bounds and service audio, enrollment, idle, queue,
session, Sortformer-session and ASR-row limits independently.
Prometheus output includes command queue delay, real-time partial lag,
time-to-first-partial, finalization/session lifetime, model RTF/worst steps,
batch fill, reserved row admission, actual engine rows, cancellations,
rejections, failures, readiness, CPU time and current/peak RAM.
ASR RTF is split into encoder and RNNT decoder gauges, and
`engine_non_model_rtf` reports the residual preprocessing, mask/cache packing,
and scheduler work around the timed model calls. Enrollment
setup is reported both whole (`enrollment_setup_seconds`) and as its two
serialized halves (`enrollment_asr_memory_seconds`,
`enrollment_sortformer_prefill_seconds`, each also `_worst_`), because only
the Sortformer half has an independent fast prefill cadence. Cache deployments
also expose `enrollment_cache_entries`, `_bytes`, `_hits`, and `_misses`.
The Sortformer and ASR batch-fill ratios are lifetime averages across model
forwards since warmup, including separate shape groups within one scheduler
tick. `asr_batch_fill_ratio` is measured against the per-forward ceiling
(`max_asr_batch_rows`), not the admission budget; explicit `*_last_batch`
gauges retain the most recent forward width. Metrics never use session or
request IDs as labels.
