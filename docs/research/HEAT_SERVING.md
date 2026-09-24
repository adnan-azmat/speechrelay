# HEAT serving experiment — 24 September 2026

## Decided scope

Owner authorized isolated HEAT/shared encoder research and Slurm evaluation.
This branch implements HEAT first, following the completed DiCoN round two.
No GitHub issue is changed and no deployment or production default is changed.

Owned paths: experimental HEAT engine, local Nemotron worker, focused tests,
benchmark scripts and this record. Small shared engine hooks retain ordinary
MT/TS behavior. Eight physical speaker identities map to at most four ASR rows.

Acceptance: actual incremental audio, causal admission and ownership, correct
global timestamps for late rows, bounded ownership retention, visible overflow,
unchanged batch ceiling two, and completed flush/cancellation. Compare the same
released Nemotron diarizer and original int8 ASR weights with eight ordinary
speaker rows versus four HEAT rows. Include diarizer CPU, both processes' memory,
transcript quality and concurrent >=120-second streams with measured lag.

Falsification: quality loss, accumulating lag, missing/duplicated final words,
identity leakage between sessions, or cost regression prevents a capacity claim.
Two short/full-meeting offline ASR results do not establish server capacity.

Nemotron uses an isolated current NeMo runtime; the existing int8 artifact keeps
its original runtime. Local anonymous pipes carry only application-owned data.
No network listener, cloud resource or production configuration is involved.
Tests exercise real routing/admission, pending words after long silence, late
origins, overflow, cancellation and finalization. Model runs use Slurm only.

Shared encoder remains secondary: tested trained pilots lost substantial accuracy.

## Measured outcome

Actual incremental serving owner with live released Nemotron on CPU and original
int8 ASR is working. It is an experimental engine and local process adapter,
not wired to HTTP/public admission. Defaults and shared checkouts are unchanged.

Ten real sessions in jobs 14503/14504/14535 passed retained-event checks:
partials append monotonically, finals match all published words in order, each
speaker final occurs once and each session completes. Initial ordering defects
were corrected with per-speaker publication watermarks and pending-word ownership.
Unknown/late attribution is explicit. Reusable rows preserve physical speaker IDs.
Eight-slot routing and four-row limits have deterministic coverage; held-out real
meetings here contain six/seven speakers, not eight.

The full suite in 14460 passed 793 tests with 14 model tests skipped. After the
publication change, focused job 14502 passed eight tests. The final full suite
in job 14646 passed 794 tests, with 14 real-model tests skipped. All changed files pass
text hygiene. Final review still distinguishes model evidence from unit tests.

The two-worker experiment (14535, node02) used two synchronized four-core owners,
each with its own ASR/Nemotron pair, 240 seconds per meeting, distinct physical
cores and passive idle threads. Against ordinary speaker ASR:

- HEAT used four ASR rows per session versus six/seven.
- Total CPU: 1664.41 -> 1387.15 core-seconds (16.7% lower).
- ASR-process CPU: 612.32 -> 408.85 core-seconds (33.2% lower).
- Pooled tcpWER: 719/1954 (36.80%) -> 734/1954 (37.56%), +0.77 points.
- Processing wall time per worker: 312/317 -> 262/262 seconds for 240 seconds audio.
- Lag still accumulated: near 239 seconds, baseline 79/83 seconds; HEAT 32/31.

Thus this layout DOES NOT demonstrate two real-time sessions on eight cores.
HEAT improves cost and headroom; no increased admitted-session count is claimed.
Small samples and no eight-speaker held-out accuracy remain limitations.

Single eight-core owner and two-session cohort results are retained in
`reports/heat_serving/comparison.json`. They show resource variability; the
120-second two-session passive-thread run did not improve total CPU with HEAT.
Do not present only favorable numbers or extrapolate model-cache savings to RAM.
The two-process compatibility bridge itself adds interpreter/runtime memory.

Jobs 14459 failed on NumPy cross-version serialization (fixed using portable
array bytes); 14466 smoke passed. Jobs 14467–14470 predate ordered partials and
are exploratory only. Job 14533 was cancelled after a missing CLI patch was
caught; 14534 was cancelled while pending due to node availability; 14535 is the
completed replacement. All cancellations were this branch's own jobs.

## Remaining adoption work

Broader accuracy and eight-speaker held-out data, client-facing latency (committed
words are delayed by the ordering watermark), overflow policy beyond four active
speakers, worker fault timeouts/restart, full service admission and transport,
and a layout that demonstrates flat lag before changing capacity. TS remains
on the existing engine. GPU serving and reduced total VRAM are not demonstrated.
