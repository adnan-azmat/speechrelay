# API protocol v1

The service exposes `/health`, `/ready`, `/metrics`, `/v1/metadata`, session
creation, a bidirectional WebSocket, and a whole-file compatibility endpoint.
Public TLS and user identity normally terminate at a gateway. There is no
gateway today, so the worker is the edge and enforces the check in-process.

## Platform probes

`GET /health` remains `{"status":"ok"}`. `GET /ready` remains unauthenticated by
design and returns 200 when ready or 503 when not ready. Its JSON body retains
`ready` and `reason`, and additionally carries the exact key
`ApplicationHealthState`: `Healthy` when `ready` is true and `Unhealthy` when it
is false. This key exists for the platform probe: Azure ApplicationHealthLinux v2
with an HTTP probe reads it from the response body, and without it reports the
empty value (`Response body key 'ApplicationHealthState' has invalid value ''`).
No image carrying this change has been built or deployed yet.

## Authentication

`DICON_AUTH_HEADER_FILE` (deployed) or `DICON_AUTH_HEADER` (development)
configures the accepted credentials, compared in constant time against the whole
`Authorization` header value. Setting both is refused. The file holds **one
credential per line and every line is accepted**, so a credential can be rotated
with no 401s; each entry is validated exactly as the single value is, and every
entry is compared on every request without short-circuiting, so response time
does not reveal which one matched. An empty or all-blank file is *no credential*.
When a credential is configured, session,
transcription, metadata, metrics, drain and **both** WebSocket routes require
that exact value; `/health` and `/ready` stay unauthenticated so platform probes
keep working. No token or audio is logged. The example client reads its
credential from `DICON_AUTHORIZATION` so a secret does not appear in process
arguments or shell history.

The credential is validated at startup: at least 16 characters after an optional
scheme word such as `Bearer ` (nothing rate-limits a failed authorization), and
ASCII, without control characters or surrounding whitespace — a value outside
that set could never be presented, and the worker would reject every caller
while looking correctly configured. It is a length floor, not an entropy check.

The bind default is `127.0.0.1`, and a worker **refuses to start** when
`DICON_HOST` is not a loopback address while no credential is configured.
`DICON_AUTH_DISABLED=1` opts out of that check deliberately, for local
development; a worker started that way logs an `error`-level
`auth.disabled_on_routable_bind` event every start. This is one shared
credential **per fleet**: SR-092 delivers it (Key Vault → `/etc/dicon/credential`
→ `DICON_AUTH_HEADER_FILE`) and defines rotation. An SR-021 key-store token has the
form `srk_<16>_<32>`: a 16-character key id and a 32-character secret, both
drawn from `abcdefghijklmnopqrstuvwxyz234567` (`_ALPHABET`, `_KEY_ID_LENGTH`
and `_SECRET_LENGTH` in `dicon_serve/service/keystore.py`). It may
optionally carry a TTL and an explicit set of `asr` and/or `admin` scopes; both
are off unless the issuer asks for them, so a durable API key still never
expires. An empty scope set means unrestricted, for backward compatibility with
keys issued before scopes existed. Besides the route scopes `asr` and `admin`,
a token may carry entitlement scopes that narrow what sessions it may create:
`mode_mt` and `mode_ts`, `speakers_1` up to the engine's speaker limit
(`speakers_8` on HEAT4, the served engine; `speakers_4` on the `dicon`
engine), and `store_content`. The worker enforces them on all three creation transports —
`POST /v1/sessions`, `WS /v1/stream` and `POST /v1/transcriptions` — after the
`asr` scope check and before admission; they are not a client-side restriction.
A token carrying any `mode_*` scope may create sessions only in the modes it
names. `expected_num_speakers` is capped at the smallest `speakers_N` scope the
token carries, and `"auto"` counts as the engine's whole limit (eight speakers
on HEAT4, four on `dicon`), because an `auto` session may admit that many
identities; exempting it would leave a hole straight through the cap. A
`speakers_*` name above the engine's limit (`speakers_5` on a `dicon` worker,
`speakers_9` anywhere) is a malformed grant and fails closed: the request is refused rather than treated as
unrestricted, so an issuance typo narrows a grant instead of widening it.
`store_content: true` requires the `store_content` scope; a worker with no
content spool configured refuses `store_content: true` regardless. An empty
scope set remains unrestricted, exactly as it already does for route scopes. An
entitlement refusal is `403` on the HTTP creation paths. On `WS /v1/stream` it
arrives differently, because the mode and the speaker count are in the first
client message rather than the handshake: the worker accepts the socket, sends
one handshake `error` with `code: "forbidden"` and `retryable: false`, and then
closes with `4400`. `"forbidden"` is published in the cross-repo contract's
`public_error_codes` and is an allowed value of the handshake error model's
`code` field. The control plane also issues `surface_playground` on playground
tokens. It narrows nothing: the worker reads it from the verified key record,
and it makes any content recorded under that token owned by the playground key
rather than by a project. Nothing a client sends can select it. Playground tokens carry `asr`, `mode_mt`, `speakers_8` and
`surface_playground`, and `store_content` only while storage is live and the
account's retention setting is not Off. An expired token
fails authentication with 401; a valid token missing a route's required scope receives 403. Per-project
scoping and revocation-within-seconds under load remain open.

A session recorded with `store_content` stores `transcript.jsonl`: every
`transcript.final` wire event, then, when the session ends, one
`transcript.turn` line per turn in spoken order (`speaker`, `text`, `start_s`,
`end_s`, with `session_id` and `request_id`; #268). Turns are built from the
partials the way the playground shows them: consecutive committed words of one
speaker form a turn, and `start_s` and `end_s` are the `audio_end_s` of the
partials that started and last extended it, so they are session time and
follow the speech by the partial latency. On HEAT4 a turn also carries
`speech_start_s` and `speech_end_s`, the session-time span of its own words
(#271); seek audio to `speech_start_s`. HEAT4 can hold a speaker's last word
until they speak again and publish it with their next turn; the span leaves out
such a word when it was published more than 3 s later than the turn's typical
word, so it covers the turn's own speech. They are absent when any word in the
turn has no time (words only a final added, a final that corrected committed
words, and every turn on the `dicon` engine, whose word times are relative to
the ASR row). The wire is unchanged. A cancelled session has no finals but
keeps its turns. Sessions stored before #268 have finals only.
`contracts/v1` `stored_transcript_source` and `stored_transcript_lines` pin one
example; the source is engine events, so its partials include the private
`_word_times` that never reach the wire.

Browsers cannot set an `Authorization` header on a WebSocket. For
`/v1/stream`, they may instead offer `bearer.<token>` in the
`Sec-WebSocket-Protocol` list alongside the required `dicon.v1`, for example
`new WebSocket(url, ["dicon.v1", `bearer.${token}`])`. The `Authorization`
header takes precedence and remains the preferred form for every non-browser
client. This puts the credential in a request header of the handshake, which is
materially better than a URL query string that reaches access logs and
referrers, but an intermediary that logs full request headers still captures it.
That is one reason playground tokens are short-lived and scope-limited rather
than durable API keys.

`/v1/metadata` reports the posture as a boolean `auth_configured`, and `/metrics`
exports the same fact as the `dicon_auth_configured` gauge (`1` configured, `0`
open). Both are protected by the credential when one is set, so the informative
case — `false`/`0`, meaning `_authorize()` is a no-op and every route is open —
is always readable by whoever can reach the worker at all.

An unauthorized HTTP request returns `401` with the usual error envelope. An
unauthorized **WebSocket handshake is refused at the HTTP level**: the server
answers the upgrade request with `401` and the same JSON envelope instead of
upgrading, so the connection never opens. That is a handshake response, not a
WebSocket close code — closing before `accept()` would be rewritten by the ASGI
server into a bare `403` with the code and reason discarded, which is what
earlier builds did. Treat a `401` (or a `403` from an older build) on the
upgrade as an auth failure.

`/docs`, `/redoc`, `/openapi.json` and `/docs/oauth2-redirect` are **not served**
(`404`). FastAPI serves them unauthenticated by construction and they publish the
whole route surface, the admin route included.

`POST /v1/admin/drain` is the process-local shutdown hook. It immediately
removes the worker from readiness, rejects new sessions, waits up to
`DICON_DRAIN_TIMEOUT_SECONDS` for active sessions, and then cancels any that
remain. When a credential is configured it is required from **every** origin,
loopback included; with none configured, only a genuine loopback peer may drain,
for the systemd/container stop hook. The server ignores `X-Forwarded-For` unless
`DICON_FORWARDED_ALLOW_IPS` names who may set it, so a proxy on the same host
cannot make a remote caller look local. Do not expose this endpoint directly to
the public Internet.

An intentional drain is announced: every live session receives one
**`drain.notice`** event when draining starts. The service then closes its
WebSocket with the following codes:

| when | code |
|---|---|
| normal completion (`session.completed` delivered) | `1000` |
| terminal event during an intentional drain | `1001`, reason `server draining` |
| protocol/validation failure on an established stream | `4400`, or `1013` when retryable |
| SIGKILL, host loss, network partition | abrupt, no close frame — the peer sees `1006` |

A client can therefore tell normal completion or "we are rolling" from "the
network broke". A SIGKILL, a host that disappears or a network partition can
never deliver a close frame; instance replacement is not transparent to clients.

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

What a session may ask for depends on the worker's engine, which
`/v1/metadata` reports as `limits.asr_engine` beside the accepted
`limits.expected_num_speakers`:

- **HEAT4** (the served default): `mode` must be `mt_asr`, and the expected
  count is `auto` or an integer 1--8. A session holds up to eight speaker
  identities and recognizes at most four at once (`recognition_stream_limit`);
  `auto` means up to eight identities. Every HEAT4 session reserves four
  recognition streams whatever count it declares, because a quiet speaker's
  stream can be handed to a new one.
- **`dicon`** (the rollback engine): `mode` is `mt_asr` or `ts_asr`, and the
  expected count is `auto` or an integer 1--4. It caps downstream slot
  admission and ASR rows. The diarizer still evaluates all four neural slots.
  TS-ASR always reserves one enrollment-prefilled target slot; the expected
  count does not change that one-row target policy.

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

For a quota-bearing issued key, once audio *processed* crosses its cumulative
quota, the server emits one `quota.warning` with `quota_audio_seconds`,
`consumed_audio_seconds`, and `grace_audio_seconds`; it continues until the
grace threshold, then cancels with reason `quota exhausted`. The 1.25 grace
multiplier is a chosen policy value, not a measurement.

A quota-bearing issued key has one live session at a time on a worker host.
Creating a second session while the first is live is refused with the
retryable `overload` error before any audio is accepted; once the first session
ends, the key can create another. The balance is checked when a session is
created and charged as audio is processed, so this stops concurrent sessions
from all spending the same balance. Keys without a quota, and the fleet
credential, are not limited this way.

Attaching to an already-created session on `/v1/sessions/{session_id}/stream`
is deliberately not quota-checked, unlike the three creation paths: the session
was already admitted under a quota, and refusing an established stream would
kill it mid-stream rather than degrade gracefully, so a caller who goes over
quota through other concurrent sessions can keep streaming on that session
until its own idle or duration bound ends it.

Every server event has the session/request IDs and a monotonically increasing
session `seq`. Speaker discovery/update precedes that row's transcript. Events:

- `session.state`
- `speaker.update` (`candidate`, `admitted`, `suppressed`, `target_locked`,
  `target_not_found`)
- `transcript.partial`
- `transcript.final`
- `session.completed`
- `error`
- `drain.notice` (once, when an intentional drain starts)
- `session.resumed` (after a successful same-instance resume replay)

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
`transcript.final` carries `speaker` (the speaker identifier used by partials)
and `text` (that speaker's complete transcript). Replace the displayed text for
that speaker with `text`, clearing any gap and in-flight word. These existing
wire fields are defined by `FinalTranscript` in
`dicon_serve/service/protocol.py` and forwarded by the scheduler event handler.

`session.completed` includes `reason`: `end_of_stream`, `cancelled`, `timeout`,
or `failed`, as defined by `Completed` in the same wire schema.
There is exactly one terminal event. By default a disconnected session cannot
be resumed; create a new session. When the operator enables same-instance
resume (below), reattach as described there.

## Session ownership

A session identifier is a correlation identifier, not a bearer token.
`/v1/sessions/{session_id}/stream` verifies that the caller is the principal
that created the session, on both the initial attach and the resume path.
Ownership is the pair `(principal kind, key id)`, recorded when the session is
created and checked under the same lock, so another valid key cannot claim
someone else's session.

On the attach path a refusal closes `4409` with the reason `unknown or already
connected session`. That single response covers three distinct situations — the
session does not exist, it exists but belongs to another principal, and it is
already attached — and the code and reason are byte-identical in all three.
This is deliberate: a more helpful message would turn the endpoint into an
oracle for enumerating live session ids.

On the resume path a non-owner receives the identical `unknown, completed or
cancelled` refusal that an unknown session receives: close `4404`, error code
`not_found`. The ownership check runs before the already-connected check, so a
non-owner cannot learn that a session is live.

Static fleet credentials and anonymous callers share a `None` key id, so a
customer key can never compare equal to an operational one; the fleet's own
health and drain calls are unaffected.

## Same-instance resume (optional, default OFF)

When the worker has resume enabled (`DICON_SESSION_RESUME`; **off by
default**), a client whose transport dropped may reattach to the SAME worker
instance and receive the events it missed:

1. Reconnect to `/v1/sessions/{session_id}/stream?last_seq=N` with subprotocol
   `dicon.v1`, where `N` is the last `seq` the client processed. The handshake
   requires the same `Authorization` header as any fresh connection — a
   session id is a public identifier, never a bearer token.
2. The server replays every retained event with `seq` strictly greater than
   `N`, in order, with no duplicates and no gaps, then sends one
   **`session.resumed`** event carrying `replayed_events`, then live events.
   `seq` remains monotonically increasing across the whole session.
3. Retention is a bounded ring: the last `DICON_RESUME_BUFFER_EVENTS` events
   per session. If an event after `N` is no longer retained, or `N` is beyond
   the newest event, the server **refuses explicitly**: it sends an `error`
   event saying so and closes with code **4410**. It never replays a partial
   history; the client must start a new session.

A detached session survives at most `DICON_RESUME_GRACE_SECONDS`
(`DICON_IDLE_TIMEOUT_SECONDS` may end it sooner) and is cancelled exactly as
today if nobody reattaches.

Resume refusals accept the socket first, deliver one `error` event, then close,
because a rejection before `accept()` collapses into a bare HTTP response that
discards codes and reasons:

| close | meaning |
|---|---|
| 4400 | resume is disabled on this worker |
| 4404 | unknown, completed or cancelled session, or not yours |
| 4409 | session already attached to another live connection |
| 4410 | events after `last_seq` are not retained; start a new session |

An old client that never presents `last_seq` is unaffected either way: plain
reconnects keep the existing claim-or-4409 behaviour, without replay, and that
attach `4409` also covers a session that is not the caller's.

**Cross-instance resume does not exist.** A reattach reaches only the worker
holding the session in memory. Instance replacement still drops every stream;
#66 stays open for that. While enabled, a detached session keeps holding its
worker slot for the grace window — this capacity cost is why the feature ships
disabled.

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

Default session bounds. Each is a `ServiceConfig` default in
`dicon_serve/service/config.py`, read from the named variable by
`dicon_serve/service/server.py`; a deployment may set different values.

| bound | default | variable |
| --- | --- | --- |
| audio per session | 3600 s | `DICON_MAX_AUDIO_SECONDS` |
| audio per message | 2 s | `DICON_MAX_CHUNK_SECONDS` |
| audio waiting on the server before it pushes back | 8 s | `DICON_MAX_QUEUED_AUDIO_SECONDS` |
| TS enrollment audio | 12 s | `DICON_MAX_ENROLLMENT_SECONDS` |
| time with no audio before the session is ended | 30 s | `DICON_IDLE_TIMEOUT_SECONDS` |
| undelivered events held per session | 128 | none (`max_pending_events`) |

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
