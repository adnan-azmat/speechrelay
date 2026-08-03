# Open items, known limits, and what to do next

Nothing here is a blocker for the shipped configuration. These are the honest
edges of what has been measured, ordered roughly by value.

---

## Known limits

**Four speakers per session, hard.** Sortformer v2.1 has four slots. On NOTSOFAR
that is the difference between 48.0% tcpWER overall and 31.4% on ≤4-speaker
sessions — most of the gap is speakers the diarizer simply cannot represent.
There is no larger checkpoint.

**English only.** A multilingual backbone (`nemotron-3.5-asr-streaming-0.6b`)
and a matching model line exist in the research repo. `load_dicon_model` rejects
a prompt-conditioned checkpoint rather than silently loading it into the English
class.

**Enrollment under int8 is not scored.** Every accuracy number was produced
mask-only, so the enrollment cross-attention was quantized but never executed
during scoring. Score it before deploying enrollment + int8 where accuracy
matters, or run enrollment at fp32. Details in
[`ACCURACY.md §6`](ACCURACY.md#6-caveats--read-these-before-quoting-a-number).

**On the hardest meeting condition, the ceiling is diarization.** At 44.5%
baseline tcpWER on NOTSOFAR-online the error budget is dominated by missed
speakers, slot confusion and the 4-slot cap. No ASR-side calibration reaches
those; several were tried and all came out within noise. AMI-sdm at 30.3% still
has recoverable error in it. That boundary is real and is where future effort
belongs.

**`Pipeline` is not thread-safe.** It holds mask and enrollment state on the
model. One pipeline per process.

**NUMA is not controlled.** On a 2-socket box, pinning a worker to one socket
would plausibly help. Untested.

**`torch.compile` was never attempted.** FDDT and enrollment are applied through
the encoder's explicit conditioning callback, which `torch.compile` would have
to trace through. Now that they are real forward arguments rather than hooks
this is more tractable than it was, but nobody has tried it.

**Long-session drift is unverified beyond 16 minutes.** RTF and memory are flat
to 16 min. Sortformer carries a speaker cache and FIFO; nothing here runs long
enough to show identity drift on a multi-hour session.

---

## Worth doing next

### 1. A multi-session scheduler (with cross-session diarizer batching)

Today `Pipeline` serves one session at a time. The 24-stream capacity figure is
an **ASR encoder batch-width** measurement, not a measured multi-session
throughput; turning it into one needs a scheduler that aligns sessions' chunk
boundaries and gives the diarizer its own budget. That is the single largest
piece of missing serving infrastructure.

Part of it already exists:
`streaming/diarizer_batch.py` has the primitive and it is tested to 1e-6 against
the per-session path: diarizer capacity **8 → 16 sessions per worker**. It is
not wired into `Pipeline`, because a real scheduler must own its own mel framing
and must keep the diarizer's 0.96 s tick separate from the ASR's 1.12 s tick.
Expect ~1.93x, not N-x: 16 sessions cost 8.27x a batch-1 step.

### 2. Score enrollment + int8
The one measurement gap in an otherwise complete accuracy picture. Run the
existing evaluation with `--enroll` at fp32 and int8 and compare. `nn.Multi
headAttention`'s packed `in_proj_weight` is unreachable by dynamic quantization,
so 25.19M of that path is fp32 regardless — only the enrollment FFN Linears are
at risk.

### 3. Try a Sapphire Rapids or newer CPU
AMX-INT8 should accelerate the shipped int8 path with no code change, and would
make bf16 a real option for the first time. `cpu_features()` reports what a host
has. Ice Lake was already 1.8x Cascade Lake at identical precision; the
generation gap has been worth more than any precision choice so far.

### 4. Static (QDQ) quantization
Only *dynamic* int8 was tried. Static quantization with a calibration set could
plausibly do better, at the cost of curating calibration audio that matches
deployment audio. Untried.

### 5. NUMA pinning, and a socket-per-worker layout
Cheap to test, plausibly several percent on a 2-socket host.

---

## Deliberately closed — do not revisit without a new mechanism

Each of these was measured, not guessed. The evidence is in
[`DECISIONS.md`](DECISIONS.md).

* Quantizing the diarizer (no speedup, real accuracy cost)
* `fifo_len < 188` (+11.1 pp DER, all speaker confusion)
* Shorter ASR lookahead or diarizer right context (worse on both axes)
* bf16 / fp16 on pre-Sapphire-Rapids CPUs (kernel dispatch, not cast overhead)
* fp8 anywhere (no CPU silicon until 2027)
* ONNX Runtime as the backend (+14 to +20 pp cpWER)
* CRIU checkpointing (no capability under Slurm; warm-fork works instead)
* Lazy Linear packing (wrong trade for a pre-warmed worker)
* Diarizer flicker smoothing (non-significant, mostly wrong-signed)
* Low-rank FDDT (+12.18 cpWER against a matched control)
* RNNT beam search (non-functional on this checkpoint)

---

## Method notes worth keeping

The corrections in this project were more expensive than the successes, and all
of them share a shape.

**A proxy metric can be blind to the failure you care about.** `fifo_len=40`
looked free at 99.45% *frame agreement*. It cost +11.1 pp DER, almost entirely
speaker **confusion** — which frame agreement cannot see, because the frames are
right and the identities are swapped.

**Short-clip checks hide long-session failures.** "Identical 20 token IDs on one
10 s wav" was true of the ORT port, which then scored +20 pp cpWER end to end.
That was the third time in the project a short-clip proxy passed and the real
protocol failed.

**Divergence from another system is not accuracy.** int8 differs from fp32
transcripts by ~12% and is *more* correct against ground truth. Score against
references, never against another system's output.

**Weight aggregates by reference words.** Averaging over datasets let a 145-word
set count as much as an 8,948-word meeting and inflated one cost figure 6x.
Aggregate only over datasets every arm completed, too.

**Do not extrapolate a scaling curve past where you measured it.** Capacity
extrapolated from batch ≤ 8 predicted ~45 streams; measured, it is ~24, because
the cheap-batching regime ends when the weights leave L3.

**Cheap in compute is not cheap in accuracy.** Both the `fifo_len` and the
`right_context` mistakes had *correct* RTF reasoning and wrong conclusions.
