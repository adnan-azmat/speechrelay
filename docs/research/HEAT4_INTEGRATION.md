# HEAT4 serving integration

HEAT4 is the served default (owner, 2026-09-27, DECISIONS): N3 fp32 with the
HEAT4 ASR in int8, MT only, one session per worker; since #259 two 8-core
workers per VM (AZURE_VALIDATION §37). With no engine variables
set the server behaves as:

```text
DICON_ASR_ENGINE=heat4
DICON_HEAT4_ARTIFACT=/models/heat4_int8   (required; no default path)
DICON_HEAT4_PRECISION=int8
DICON_MAX_SPEAKERS_PER_SESSION=8
DICON_MAX_SESSIONS=1
DICON_MAX_ASR_ROWS=4
```

`DICON_ASR_ENGINE=dicon` selects the previous engine with its prequantized
artifact (`DICON_PREQUANT_ARTIFACT`), 1..4 speakers and TS.

One session per VM is the measured choice. On Slurm (Intel Xeon Gold 6238R,
one session), int8 on 16 cores had engine RTF 0.941 with near-flat simulated
lag but an instrumented wall RTF of 1.013 (15856; an earlier repetition 0.948);
8 cores lagged (15855), and fp32 lagged on both (15853, 15854). These are
one-session cluster experiments, not capacity. The separate fleet receipt
(worker 26, Standard_F16als_v6, one 16-core container, 2026-09-27) kept one
eight-speaker session at lag p50 0.49 s, max 1.43 s over 120 s, recovering
seven of eight identities; two concurrent sessions lagged to 21.5 s. The server
refuses `DICON_MAX_SESSIONS` above one or more than one worker per VM, and
holds a one-session budget on the shared host slot directory. Accuracy on the
24 held-out windows: load-time int8 30.86%, fp32 31.11% tcpWER, a difference
within noise.

The ASR is int8 per channel; N3, the decoder and joint remain fp32. HEAT4
requires the released eight-slot N3.

The served artifact is a pre-quantized directory built once by
`scripts/build_prequant_artifact.py --heat4` (like `se_dicon_int8/`): the build
checks the export's adjacent `manifest.json` (its SHA256 and the policy of four
recognition streams, `least_recent` routing, `span` attribution and a
1.28-second lookback), restores it strictly, quantizes and records that policy.
The server loads it with every file hash checked and no `.nemo` restore, which
needed more `/tmp` than the serving container has. A `DICON_HEAT4_ARTIFACT`
ending in `.nemo` still restores the export and quantizes at load, and is the
only way to run `DICON_HEAT4_PRECISION=fp32`. N3 runs in the same process. No
subprocess model bridge is used.

HEAT4 accepts 1..8 expected identities or `auto`; `auto` requires an eight-speaker
grant. The `dicon` engine accepts 1..4 or `auto`, and refuses scopes above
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
Invalid control values fall back to 8 and log a fixed message, never the value.
The playground shows `unknown` words as an unattributed turn, never as another
speaker, and keeps them in its copy and download. The overflow `speaker.update`
has no visible presentation.

Still open: a matched quality gate against the previous engine, flat lag on
the fleet's own CPU, and recovery of all eight identities (the synthetic
eight-speaker run recovered seven). A worker still running the `dicon` engine
refuses a `speakers_8` grant, so control and play must not issue or request
more than four against it.
