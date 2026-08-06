# Open items, known limits, and what to do next

These are the honest edges of what has been measured, ordered roughly by value.

---

## Known limits

**Four speakers per session, hard.** Sortformer v2.1 has four slots. On NOTSOFAR
that is the difference between 48.0% tcpWER overall and 31.4% on ≤4-speaker
sessions — most of the gap is speakers the diarizer simply cannot represent.
There is no larger checkpoint.

**Target matching is conservative, not perfect.** Enrollment now pre-fills the
Sortformer arrival-order cache, and only that reserved slot can earn a target
ASR row through a bounded rolling activity gate. On 32 present and eight absent
non-leaky Libri2Mix sessions (job `617791`) it produced
29 correct locks, three explicit false rejections, no misidentifications, and no
absent false accepts. The absent sample is small (zero of eight is not proof of
zero population FAR), and far-field external-enrollment validation remains.

**English only.** A multilingual backbone (`nemotron-3.5-asr-streaming-0.6b`)
and a matching model line exist in the research repo. `load_dicon_model` rejects
a prompt-conditioned checkpoint rather than silently loading it into the English
class.

**Inference profiles are resolved at `12:4`.** Soft masks plus blank bias `0.5`
improved enrolled target-speaker cpWER by 3.272 pp and are recommended there.
For meetings, raw soft was neutral-to-slightly favorable, hard + blank bias
`0.5` was the best arm (−0.476 pp tcpWER), and gamma `0.7` was wrong-signed.
The meeting sweep has only six sessions and its intervals cross zero. Details in
[`CONFIGURATION.md §6`](CONFIGURATION.md#6-choosing-a-configuration).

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

**The production image could not be built on this cluster account.** Slurm jobs
`617766`, `617768`, `617770`, `617771`, `617774`, and `617784` tried the normal
rootless store, job-local VFS, host user namespace, chroot, and crun
keep-original-groups paths. The compute nodes provide neither `/etc/subuid` nor
`/etc/subgid` mappings and deny `setgroups`; Podman exits before the first
Dockerfile `RUN`. This is an infrastructure validation gap, not a successful
image test. Build the pinned Dockerfile in CI or on a host with a supported
rootless/rootful container runtime before deployment.

**Redistribution is blocked until the repository licence is settled.** This
serving extract does not assert a code licence, and the NeMo/SE-DiCoN and
Sortformer checkpoints have separate model terms. Internal evaluation can
continue, but do not publish an image, source package, or bundled weights until
the DiCoNe-derived code licence and every checkpoint licence have been reviewed
and recorded.

**Promote the verified CPU artifact to deployment storage.** The historical
`prequant_current` artifact was built with PyTorch `2.6.0+cu124` and remains
only for reproducing earlier measurements. Slurm job `617810` built the
hash-complete `2.6.0+cpu` replacement and matched every speaker transcript and
word timestamp on the paired 32.8-second overlapped sample. Its state file is
1,116,878,104 bytes with SHA-256
`60b2ea76330598212b5f534674e1a866b56f5470eba4e1bdfb269ab8d0bafdc6`.
Copy the verified `run-617810/prequant_cpu` directory into an immutable,
versioned Blob
prefix and generate the deployment-level `SHA256SUMS` that also covers the
Sortformer checkpoint; do not overwrite the historical artifact in place. Job
`617815` also loaded this exact artifact through the actual network service and
completed paced, burst, mixed-duration, and cancellation sessions.

**The production service cannot run in this cluster's `dicon-cpu` env.** That
environment has torch `2.6.0+cu124`; the artifact records the build that packed
it, and quantized packed parameters are not portable across builds. So the
hash-complete `2.6.0+cpu` artifact will not load there, while the only artifact
that will load there (`prequant_current`) has no per-file hashes and is
refused by `require_artifact_hashes=True`. Every service job therefore runs in
the `+cpu` virtualenv from `slurm/build_cpu_artifact.sbatch`. Jobs `617857` and
`617860` failed on exactly this before the sbatch defaults were corrected — the
committed defaults had never been the configuration that was measured. A
long-lived `+cpu` environment, or a CI-built image, would remove the trap.

**`torch.compile` was never attempted.** FDDT and enrollment are applied through
the encoder's explicit conditioning callback, which `torch.compile` would have
to trace through. Now that they are real forward arguments rather than hooks
this is more tractable than it was, but nobody has tried it.

**Multi-hour identity drift remains unverified.** Job `617858` ran one full
3600-second session through the real scheduler: RSS flat at 4.12 GB and CPU per
audio second flat at 7.816 +/- 0.075 across a 10x growth in transcript length,
so neither memory nor per-step cost grows with session length. That is a
*resource* result. Sortformer still carries identity state, and whether the
same speaker keeps the same slot over hours needs a suitable annotated corpus;
this run had no reference to score against.

---

## Worth doing next

### 1. Broaden multi-session capacity coverage

The scheduler and versioned service are implemented, and the Sortformer join
test matches independent execution within `7.75e-7`. With the final two-row ASR
forward ceiling, jobs `617832` and `617833` measured paced loads plus burst,
mixed-duration, and cancellation arms through the real WebSocket service. Four
MT sessions and one TS session are the shipped safe points on 16 physical cores;
eight MT sessions and four TS sessions fell behind.

A same-node density follow-up (jobs `617876`, `617878`, `617879`) found that
the single 16-thread process is not the best host layout: two pinned eight-core
MT workers served eight total sessions at 6.59 audio-s/s and 2.61-second worst
p99 partial lag, while four pinned four-core TS workers served four total TS
sessions at 1.83-second worst p99 lag. The cost was 6.96 GB and 13.64 GB total
RSS respectively. Treat these as opt-in deployment profiles until they are
repeated across nodes and real three/four-speaker traffic; the conservative
per-worker defaults remain unchanged.

The paired ASR diagnostic found an important precision boundary: fp32 staggered
rows were transcript-identical, while dynamic-int8 rows changed with the batch
cohort because PyTorch chooses an activation scale over the current tensor.
Caches remain isolated, but int8 output is not bit-independent of co-tenants.
Job `617802` completed the 2,620-cut, 53,116-word paired gate at a 16-row
ceiling. Observed cpWER deltas were only +0.041 to +0.081 pp, but every 95%
upper bound exceeded the predeclared +0.10 pp non-inferiority margin (worst
upper bound +0.225 pp). Sixteen-row cross-session int8 batching therefore
failed the gate. Full batch-2/4/8 reruns were jobs `617823`, `617821`, and
`617822`. Batch 2 passed every schedule (worst 95% upper bound +0.059 pp);
ceilings 4 and 8 failed. The two-row forward ceiling is adopted separately from
the 16-row admission budget. The final capacity reruns retained the four-MT and
one-TS defaults. Remaining coverage gaps are simultaneous four-real-speaker MT
meetings, mixed MT+TS traffic, deployment-corpus variation, and repeated runs
for confidence intervals; do not raise admission from the single campaigns.

### 2. Sortformer enrollment prefill — resolved for full enrollments

Job `617862` measured the enrollment key/value cache (−6.8% session CPU, −27.4%
ASR worst step, bit-identical) and, more usefully, split enrollment setup into
its two serialized halves for the first time:

| phase | worst | sliceable? |
|---|---:|---|
| ASR enrollment memory | 0.440 s | no — chunking changes the attention context |
| **Sortformer prefill** | **1.458 s** | **yes — already a chunked streaming loop** |

Job `617906` resolved this without scheduler slicing. A full 12-second clean
enrollment now uses one 192-frame prefill step, while live audio restores the
accuracy-qualified 12-frame cadence. Sortformer prefill fell from 1.874 s to
0.181 s and total setup from 2.327 s to 0.636 s on four cores. A 40-session
end-to-end gate preserved 29 correct admissions, three false rejections, zero
wrong-speaker admissions, and zero absent-target accepts. Short enrollments
keep the original cadence.

An optional exact-PCM cache reduced a repeated enrollment setup to 0.043 s at
~10.2 MiB per cached entry. It remains opt-in because derived voice state is
retained in process memory.

Two further TS costs remain:

* **A lone TS session never batches.** With `max_asr_batch_rows=2` and one
  enrolled row, every forward pays the full fixed per-step cost. The model
  supports mixing enrolled and unenrolled rows in one pass (`active_mask`
  zeroes the update for rows with no enrollment), but `_pack_enrollment`
  forbids it, and mixing would make MT rows pay the enrollment FFN. Measure
  before relaxing.
* **A single paired run cannot resolve a 5% effect here.** In job `617862` the
  untouched Sortformer gauges moved −3.5% RTF and −21.4% worst step between
  arms. Any future change of this size needs repeated runs, not one campaign.

### 3. Decide the mixed MT+TS limit on a second campaign

Job `617864` ran the mixed arms and the specific fear behind
`max_sessions_with_enrollment=1` did not materialise: MT and TS partial lags
tracked each other within 0.3 s at every load, and enrollment setup stayed at
its solo ~1.5 s until a second TS session contended for the model owner.
**1 TS + 2 MT** measured 81.2% CPU at 2.35 s partial-lag p99 — comparable to
the shipped four-MT operating point. 1 TS + 3 MT (92.3%) has too little margin;
two enrolled sessions saturate.

The default is deliberately **not** raised on this evidence. It is one
campaign, one node, one corpus, 12-second sessions producing at most two real
speaker rows — and this project's own rule is not to raise admission from a
single campaign. To justify `max_sessions_with_enrollment=3`:

1. repeat `slurm/benchmark_service_mixed.sbatch` on at least two nodes for a
   confidence interval;
2. include sessions with three and four genuine speakers, which is the
   coverage gap that also blocks item 1;
3. re-run with the wide-prefill implementation above, since it changes the
   interaction being measured.

### 4. Broaden the target profile to additional enrolled domains
The current `12:4` result is decisive on 150 non-leaky enrolled Libri2Mix
mixtures. A real far-field corpus with clean external enrollment would establish
how much of the gain transfers beyond read-speech mixtures. This is validation
of scope, not a blocker: both the older 750-mixture campaign and the current int8
CPU run agree strongly.

Do not replace enrollment-prefilled Sortformer with ReDimNet2-B0/B1 based on
clean-speaker verification EER. The paired causal screen in jobs
`617848`--`617852` found no accuracy gain over TitaNet: both models identified
only 7/30 present targets at zero observed absent accepts. If speaker embeddings
are revisited, the next experiment is a new candidate-extraction mechanism—not
another encoder swap. Use fixed-duration causal buffers, separate calibration
and held-out speakers, far-field/noisy enrollment, and enough absent trials for
the desired FAR bound (about 299 zero-accept trials for a one-sided 95% upper
bound near 1%). Only then run an end-to-end live-engine comparison measuring
target WER, lock latency, worst-step CPU time, and genuine concurrent sessions.

Mixed MT+TS traffic is measured by job `617857`
(`slurm/benchmark_service_mixed.sbatch`), which runs paced 1+1, 1+2, 1+3 and
2+2 TS+MT arms and reports each mode's latency separately — the question is
whether MT sessions degrade while a TS session occupies the model owner with
enrollment, which an aggregate would hide. Do not relax
`max_sessions_with_enrollment=1` until those arms are read.

### 5. Try a Sapphire Rapids or newer CPU
AMX-INT8 should accelerate the shipped int8 path with no code change, and would
make bf16 a real option for the first time. `cpu_features()` reports what a host
has. Ice Lake was already 1.8x Cascade Lake at identical precision; the
generation gap has been worth more than any precision choice so far.

### 6. Static (QDQ) quantization
Only *dynamic* int8 was tried. Static quantization with a calibration set could
plausibly do better, at the cost of curating calibration audio that matches
deployment audio. Untried.

### 7. NUMA pinning, and a socket-per-worker layout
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
