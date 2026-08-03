# Decisions — what was tried, and what it cost

Read this before changing a default. Several settings that look free are not,
and several obvious ideas were measured and rejected. Each entry says what was
tried, what it measured, and the verdict.

---

## Adopted

### Batch all speakers into one encoder pass
`batched=True`. A streaming step is dominated by fixed per-step cost, so the
first speaker costs ~152 ms and each additional one 10–20 ms. Sequential
per-speaker streamers pay the fixed cost N times.
**1.45x faster, bit-exact (WER 0.0000, identical word timings), and less
memory** — one cache set instead of N. Pure win.

### int8 dynamic quantization, per channel, on the ASR only
`quantize_asr=True`. 1.37x faster; **+0.04 pp cpWER** end to end over 25,736
reference words. Per-*tensor* int8 is slightly faster still and costs +0.37 pp —
the wrong trade, which is why `per_channel=True` is not configurable.
The RNNT decoder and joint stay fp32: they are tiny and sit inside the greedy
decode loop, so quantizing them saves nothing and puts error where it compounds.

### Diarizer cadence 12:4 instead of NVIDIA's 6:7
A diarizer step costs ~135 ms regardless of how much audio it covers, so the
shipped 6-frame chunk pays 2.1 steps per audio second.
**RTF 0.278 → 0.167 for +0.24 s latency — and better DER** (AMI 24.83% vs the
alternatives' 27.12% and 34.96%). Fastest *and* most accurate of the three
cadences tested.

### `malloc_trim(0)` after load
Restoring a `.nemo` deserializes the full fp32 state dict alongside the model;
glibc keeps the freed pages in its arenas forever. One call reclaims
**2.74 GB**. The largest memory win in the project, and it is three lines.

### FDDT fusion
The four FDDT branches are diagonal, so the mask distributes and the block folds
to one per-frame affine. **4.16x on the block**, ~1–4% end to end, max relative
max relative error 2.29e-07, transcripts byte-identical. The test checks a
numeric tolerance; it does not compute ULP distance.

### Pre-quantized load-fast artifact
Cold start **32.3 s → 18.7 s**, peak RSS **7.05 GB → 3.80 GB**. Loading
constructs the architecture on `meta` and materializes straight from the mmapped
checkpoint, so the trained fp32 Linear weights never exist in the serving
process.

### Gate short diarizer slots (`min_active_s = 1.0`)
In the baseline run, one spurious slot burned **0.136 RTF to emit zero words**.

---

## Rejected

### ❌ Quantizing the diarizer
**No speedup at all** (0.243 → 0.247 RTF) and **+0.58 pp cpWER / +1.39 pp DER**.
The diarizer is bound by per-step overhead, not weight bandwidth, so there is
nothing for quantization to buy. fp8 fake-quant is worse still: +2.41 pp cpWER,
+8.64 pp DER.

Independently confirmed by the wider ecosystem: two papers (arXiv 2606.14030,
2408.02341) measure 0% or negative speedup from int8 on streaming diarization,
and a published ONNX int8 Sortformer measured +8% speed for **+3.8 pp DER**,
with int4 *slower* than fp32. **Nobody ships a quantized Sortformer** — the fp32
choice here is universal practice, not a local quirk.

### ❌ `fifo_len = 40`
Cut diarizer RTF 20% at **99.45% frame agreement** on a 33 s clip, with no
latency cost at all (the FIFO is past context). It was adopted on that evidence
and then reverted:

```
AMI, 12:4, fifo=188   DER 24.83%   (miss 20.39  fa 1.70  conf  2.74)
AMI, 12:4, fifo= 40   DER 35.95%   (miss 21.04  fa 1.84  conf 13.07)
```

**+11.1 pp DER, essentially all speaker confusion (4.8x).** The FIFO is the
diarizer's short-term speaker memory; starving it makes the model lose track of
*who* spoke while still detecting *that* someone spoke. **Frame agreement is
blind to identity swaps and was the wrong gate.**

### ❌ Shorter ASR lookahead
`att_context [70, 6]` costs +0.58 pp cpWER, `[70, 1]` costs +1.76 pp — and both
are *slower*, because shorter chunks mean more steps per second at roughly fixed
cost per step (`[70,1]` raises RTF 4.7x). Worse on both axes. DiCoN genuinely
needs its lookahead, plausibly because FDDT conditions on a mask derived from
future frames.

### ❌ Shorter diarizer right context
`rc 4 → 1` costs **+10.1 pp DER** for an RTF change of 0.169 → 0.167. Right
context is genuine future evidence the diarizer uses to decide identity.
The RTF reasoning was right and the conclusion was still wrong: **cheap in
compute is not cheap in accuracy.**

### ❌ bf16 and fp16 on pre-Sapphire-Rapids CPUs
bf16 is 4.0x slower than fp32; fp16 is 1502x slower and cannot run in real time
at all. The cause is *which kernel torch dispatches*, not conversion overhead —
manually upconverting and calling the fp32 kernel costs only 1.1x. fp16
degrades with matrix size (709x → 2728x), the signature of an unblocked scalar
fallback. Confirmed externally: fp16 has no CPU compute path in ONNX Runtime,
OpenVINO, CTranslate2, ggml or vLLM either.

On a machine with AVX512-BF16 or AMX, bf16 becomes viable. It is still not
implemented here, because int8 is already accuracy-neutral and AMX accelerates
int8 too. `bf16_is_native()` exists so nobody enables it blindly.

### ❌ fp8
**No CPU silicon exists.** `AMX-FP8` is `diamondrapids`-only in GCC and LLVM —
Intel Diamond Rapids, 2027. The fp8 accuracy number in `ACCURACY.md` is
fake-quant (fp32 compute) and is an answer about *future* hardware.

### ❌ ONNX Runtime as the serving backend
A full ORT port was built — N speakers in one encoder call, per-stream RNNT
state, batched enrollment, ONNX Sortformer with its state machine outside the
graph — and then **rejected on accuracy**:

| protocol | PyTorch int8 | ORT | Δ |
|---|---|---|---|
| oracle STNO cpWER | 16.38% | 30.43% | **+14.05 pp** |
| joint cpWER | 23.03% | 43.29% | **+20.26 pp** |
| AMI DER | 24.83% | 38.51% | **+13.68 pp** |

An earlier "identical 20 token IDs on one 10 s wav" check had passed. It was
true and meaningless — the third short-clip proxy in this project to hide a
long-session failure.

The port was not wasted: it found three real bugs, including an
`encoder_length()` that modelled the subsampler as ceil/ceil/floor when it is
three floor-mode stride-2 convs (188 vs 189 STNO frames at 15 s), and that
importing `transformers` before ORT made a 3-stream encoder step go 0.2 s →
3.7 s. Both lessons are baked into this repo
(`tests/test_serving_real.py::test_stno_length_matches_the_real_encoder`).

Worth knowing if you revisit it: `sherpa-onnx` (13.9k stars) supports this exact
ASR backbone as a first-class target with published int8 models and a documented
RTF of 0.16 at one thread — but greedy search only, no hotwords, and no FDDT
conditioning, which is the whole point of this system.

### ❌ CRIU process checkpointing for fast start
Installed but unusable under Slurm — no `CAP_SYS_ADMIN` /
`CAP_CHECKPOINT_RESTORE`; the dump failed in 14 ms. **`fork()` from a warm
parent works instead**: each extra child is ready in 17.8–19.3 ms with exactly
matching transcripts. It gives density, not scale-from-zero — the parent still
pays the full load.

### ❌ Lazy Linear packing on artifact load
Deferring each Linear's backend pack to first use shortens *readiness* and
first-transcription time but makes the first real ASR pass slower. It adds
~45 lines of intricate monkeypatching around `_packed_params._weight_bias` for
a trade nobody wants in a pre-warmed worker, so it is not carried here.

### ❌ Diarizer flicker smoothing (`min_on_s`, `fill_gap_s`)
Swept on 48 NOTSOFAR meetings: every setting non-significant and mostly
wrong-signed (+0.27, +0.25, +0.29, −0.33 tcpWER). `min_on` deletes exactly the
short turns that carry words on meetings — backchannels and interjections are
what a 0.32 s filter destroys.

The knobs are still exposed and they now *work*: in the upstream repo both
helpers were **unconditional no-ops**, because `np.diff` on a boolean array is
XOR, so both edge tests matched every transition and the run length was always
zero. A second off-by-one sat underneath. Both are fixed here and pinned by
`tests/test_units.py`. Defaults stay 0.

### ❌ Low-rank FDDT
Adding a low-rank residual to FDDT's diagonal affine measured **+12.18 cpWER
against a matched control**. The parameters had previously been landing in the
wrong optimizer group at a lower learning rate; fixing that routing so the
configured LR applied is what revealed the idea to be actively harmful. The bug
had been protecting the model. `require_supported()` refuses to load such a
config.

---

## Not applicable to serving, recorded so nobody re-derives them

* **RNNT beam search is non-functional on this checkpoint** — 7.93 → 77.85
  cpWER. `_configure_streaming` rejects anything but greedy.
* **Checkpoint averaging** was measured worse (13.26 vs 13.13 cpWER).
* **`PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`** — the error message
  torch itself suggests — swept NaNs across every trainable parameter in the
  training project. Irrelevant here (CPU), but do not carry it over.
* **Diarizer and ASR latency add; they do not overlap.** The ASR is not waiting
  for audio, it is waiting for the *mask*. FDDT injects the mask at all 24
  encoder layers, so the mask is an input the encoder needs before computing
  anything for a frame:

  ```
  newest mask frame = T - 1.28 ;  newest ASR frame = T - 1.28 - 1.12
  ```

  Getting `max()` instead of `sum()` would mean letting the mask lag — condition
  frame *t* on the mask as of *t−k*. That is an architectural change with
  unknown accuracy cost, not a config flag.
