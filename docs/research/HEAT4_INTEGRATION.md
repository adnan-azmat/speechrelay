# HEAT4 serving integration

HEAT4 is the served default (owner, 2026-09-27, DECISIONS): N3 fp32 with the
HEAT4 ASR in int8, MT only, one session per worker. With no engine variables set
the server behaves as:

```text
DICON_ASR_ENGINE=heat4
DICON_HEAT4_ARTIFACT=/models/heat4/heat4.nemo   (required; no default path)
DICON_HEAT4_PRECISION=int8
DICON_MAX_SPEAKERS_PER_SESSION=8
DICON_MAX_SESSIONS=1
DICON_MAX_ASR_ROWS=4
```

`DICON_ASR_ENGINE=dicon` selects the previous engine with its prequantized
artifact (`DICON_PREQUANT_ARTIFACT`), 1..4 speakers and TS.

One session per worker is the measured choice: HEAT4 int8 with N3 fp32 kept
real time on 16 cores and lagged on 8 (Slurm 15856, 15855, Intel Xeon Gold
6238R; the fleet's AMD Standard_F16als_v6 is not yet measured). fp32 lagged on
both (15853, 15854). Accuracy on the 24 held-out windows: int8 30.86%, fp32
31.11% tcpWER, a difference within noise.

`DICON_HEAT4_PRECISION=int8` quantizes the ASR per channel; N3, the decoder
and joint remain fp32. `fp32` is available explicitly. HEAT4 requires the
released eight-slot N3.

The artifact's adjacent `manifest.json` must match its SHA256 and specify four
recognition streams, `least_recent` routing, `span` attribution and a 1.28-second
lookback. Restoration is strict, with the existing pinned ASR runtime. N3 runs
in the same process. No subprocess model bridge is used.

HEAT4 accepts 1..8 expected identities or `auto`; `auto` requires an eight-speaker
grant. The default engine still accepts 1..4 or `auto`, and refuses scopes above
`speakers_4`. Each HEAT4 MT session reserves four ASR rows even for a smaller
expected identity count: replacements can eventually use all four streams.
The forward batch ceiling remains two. TS on HEAT4 is refused at admission.

Partials contain committed words only, ordered per physical speaker. Pending
words delay publication only where needed to retain that order. Rows carry their
own session-time origin; attribution looks over the full word span and uses a
bounded past-only fallback. Ambiguous words are emitted under `unknown`.
Overflow activity stays in the interference mask and emits a `speaker.update`
with `speaker=unknown`, `slot=null`, `status=suppressed`; its speaker-frame count
is also available in engine metrics. No fifth ASR row is created.

The playground label fix supports N3 slots 0..7 independently of HEAT4. Its
configured request count comes from `NEXT_PUBLIC_PLAYGROUND_MAX_SPEAKERS` (1..8,
default 8); control's issued scope comes from `PLAYGROUND_SPEAKERS` with the same
range and default. These must be configured consistently with worker admission.
Invalid control values fall back to 2 and log a fixed message, never the value.
The playground currently has no presentation for `unknown` transcript words or
overflow updates. That presentation needs a separate copy/rendering decision;
the wire event alone must not be represented as a visible playground warning.

Still open: a matched quality gate against the previous engine, flat lag on
the fleet's own CPU, and recovery of all eight identities (the synthetic
eight-speaker run recovered seven). A worker still running the `dicon` engine
refuses a `speakers_8` grant, so control and play must not issue or request
more than four against it.
