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

**Multi-hour identity drift remains unverified.** Historical RTF and memory are
flat to 16 minutes; the incremental service also has a dedicated bounded-memory
run. Sortformer still carries identity state, so multi-hour speaker stability
needs a suitable annotated corpus.

---

## Worth doing next

### 1. Broaden multi-session capacity coverage

The scheduler and versioned service are implemented, and the Sortformer join
test matches independent execution within `7.75e-7`. With the final two-row ASR
forward ceiling, jobs `617832` and `617833` measured paced loads plus burst,
mixed-duration, and cancellation arms through the real WebSocket service. Four
MT sessions and one TS session are the shipped safe points on 16 physical cores;
eight MT sessions and four TS sessions fell behind.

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

### 2. Land the enrollment key/value cache measurement

`project_memory` stopped the enrollment cross-attention from re-projecting a
constant memory on every streaming step (see
[`DECISIONS.md`](DECISIONS.md#cache-the-enrollment-attention-keys-and-values)).
It is bit-identical to the module it replaced, so there is no accuracy question
— only a capacity one. Job `617856` runs the paired arms. If the predicted
~23% CPU reduction per TS session holds, the one-TS-session limit should be
re-derived from the new worst-step behaviour rather than assumed to scale.

Two further TS costs remain, and both are now instrumented rather than guessed:

* **Enrollment setup blocks the sole model owner.** The 1.43 s p99 is reported
  as `enrollment_asr_memory_seconds` and
  `enrollment_sortformer_prefill_seconds`. Only the second is naturally
  chunkable — the ASR enrollment forward cannot be split without changing its
  attention context and therefore the memories themselves. Slice the Sortformer
  half across scheduler iterations **only if** the split says it dominates.
* **A lone TS session never batches.** With `max_asr_batch_rows=2` and one
  enrolled row, every forward pays the full fixed per-step cost. The model
  supports mixing enrolled and unenrolled rows in one pass (`active_mask`
  zeroes the update for rows with no enrollment), but `_pack_enrollment`
  currently forbids it, and mixing would make MT rows pay the enrollment FFN.
  Measure before relaxing.

### 3. Broaden the target profile to additional enrolled domains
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

### 4. Try a Sapphire Rapids or newer CPU
AMX-INT8 should accelerate the shipped int8 path with no code change, and would
make bf16 a real option for the first time. `cpu_features()` reports what a host
has. Ice Lake was already 1.8x Cascade Lake at identical precision; the
generation gap has been worth more than any precision choice so far.

### 5. Static (QDQ) quantization
Only *dynamic* int8 was tried. Static quantization with a calibration set could
plausibly do better, at the cost of curating calibration audio that matches
deployment audio. Untried.

### 6. NUMA pinning, and a socket-per-worker layout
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
