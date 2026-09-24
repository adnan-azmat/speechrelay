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
