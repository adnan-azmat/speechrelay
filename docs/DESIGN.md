# Design — how the code is arranged, and what was left out

This repo is a **serving extract**. The research project it comes from (DiCoNe)
carries training, data pipelines, an evaluation harness and ~500 files of
experiment history. Almost none of that belongs on a serving host, so this repo
contains the inference dependency closure and nothing else: **~3,300 lines
across 15 substantive modules.**

---

## 1. The pipeline

```
                    ┌─────────────────────────────────────────────────┐
 16 kHz mono ──────►│  SortformerStreamingStno       streaming/diarizer│
                    │  chunk 12 + right ctx 4 = 1.28 s lookahead       │
                    │  → (T, 4) slot activity probabilities @12.5 Hz   │
                    └────────────────────┬────────────────────────────┘
                                         │  threshold, gate short slots
                    ┌────────────────────▼────────────────────────────┐
                    │  stno_from_slot_activity      streaming/diarizer │
                    │  per slot: target = this slot, other = union of  │
                    │  the rest → (4, T_enc) [sil, tgt, non-tgt, ovl]  │
                    └────────────────────┬────────────────────────────┘
                                         │  (N speakers, 4, T_enc)
                    ┌────────────────────▼────────────────────────────┐
 same audio ───────►│  BatchedDiCoNStreamer              streaming/asr │
                    │  ONE encoder pass for all N speakers             │
                    │  ├─ FDDT injects the mask at all 24 layers       │
                    │  ├─ enrollment cross-attn at layers 0-7 (opt.)   │
                    │  └─ RNNT greedy, 1.12 s lookahead                │
                    └────────────────────┬────────────────────────────┘
                                         ▼
                            one transcript + word timings per speaker
```

Two facts shape everything:

1. **The ASR runs once per active speaker.** That fan-out, not model size, is
   what makes multi-talker CPU inference hard. Batching the speakers is what
   makes it tractable — the second speaker costs 10–20 ms per step, not another
   150 ms.
2. **The mask is an encoder *input*, at every layer.** So the ASR cannot start
   on a frame until the diarizer has emitted that frame's mask. The two
   lookaheads add: 1.28 + 1.12 = 2.40 s. There is no way to overlap them without
   changing the architecture.

The diagram describes the causal model protocol. The shipped `Pipeline` is a
whole-utterance wrapper: it completes diarization first, then simulated-streaming
ASR, and returns at the end of the file. `LiveDiCoNStreamer` and the live
Sortformer methods are lower-level primitives, not an integrated live service.

## 2. Module map

```
dicon_serve/
├── cli.py                   argument parsing, wav I/O, human-readable report
├── pipeline.py              PipelineConfig + Pipeline: the whole thing, wired
├── runtime.py               threads, int8 quantization, RSS/malloc_trim
├── prequant.py              build-once / load-fast int8 artifact
│
├── model/
│   ├── loading.py           restore se_dicon.nemo as a serving model
│   ├── dicon.py             DiCoNRNNTBPEModel: the conditioning state machine
│   ├── fddt.py              the four-branch diagonal affine
│   ├── fddt_fused.py        collapse it to one per-frame affine
│   ├── encoder.py           NeMo ConformerEncoder + a conditioning hook point
│   └── enrollment.py        gated cross-attention over enrollment memory
│
└── streaming/
    ├── alignment.py         StnoAligner: samples ↔ mel ↔ encoder frames
    ├── events.py            WordEvent, StreamResult, BPE → word assembly
    ├── diarizer.py          Sortformer + activity → STNO
    ├── diarizer_batch.py    multi-session diarizer batching (serving primitive)
    └── asr.py               BatchedDiCoNStreamer, LiveDiCoNStreamer
```

Import direction is strictly downward: `cli → pipeline → {model, streaming,
runtime}`. Nothing in `model/` imports `streaming/` except one lazy import of
`StnoAligner` behind a property.

## 3. The three ideas worth understanding

### STNO conditioning and where the mask lives

The mask enters at **layer 0 through 23**, not just at the input. `dicon.py`
holds it as state on the model and the encoder calls
`model._condition_layer_input(x, layer_idx, ...)` before each Conformer layer.

Streaming supplies it as a *buffer*: `set_stno_buffer(mask)` installs the whole
utterance and layer 0 slices off exactly as many frames as the current chunk
produced, advancing an offset. That indirection exists because a streaming step
does not know in advance how many encoder frames its mel chunk will yield.

**Cache safety:** conditioning transforms only the current chunk's `x`. The
per-layer attention and conv caches hold activations of past frames that were
FDDT-transformed when *their* chunk was current — exactly what an offline
forward would have computed.

### Why the encoder class is swapped rather than hooked

NeMo's `ConformerEncoder` has no extension point in its layer loop. DiCoN
originally used `forward_pre_hook`s; hooks are invisible to tracing, awkward to
reason about, and easy to leave installed. `install_explicit_conditioning`
instead rebinds the encoder's `__class__` in place — state dict keys are
untouched — and the subclass's layer loop calls the owner model directly.

That loop is a **deliberate copy of NeMo 2.8.0rc0's `forward_internal`**,
including branches inert for this checkpoint (stochastic depth, reduction).
`tests/test_nemo_api_pin.py` hashes the upstream source, so a NeMo upgrade fails
loudly instead of silently diverging. Only interCTC capture was dropped; it
requires an access context serving never enables — **NeMo's access/capture mode
is therefore unsupported here**, and code relying on it will not receive the
intermediates it expects.

One subtlety: the back-pointer is set with `object.__setattr__`, so it is *not*
a registered submodule — otherwise there would be a module cycle and duplicated
state keys. Both `__deepcopy__` overrides exist to handle that link.

### Exact frame alignment

`StnoAligner` computes how many encoder frames `n` audio samples produce, by
replicating NeMo's `FilterbankFeatures.get_seq_len` and
`ConvSubsampling.calc_length`. Nothing hardcodes a frame rate; the constants are
read off the loaded model.

This matters more than it looks. A reimplementation that modelled the subsampler
as ceil/ceil/floor instead of three floor-mode stride-2 convs was one frame out
at 15 s — enough to drift the mask against the acoustics on long sessions.
`test_serving_real.py::test_stno_length_matches_the_real_encoder` checks it
against real encoder forwards at awkward durations.

## 4. What was left out, and why

| left out | why |
|---|---|
| training (`train.py`, losses, optimizers, Lightning wiring) | not inference |
| datasets, lhotse, manifests, augmentation | not inference; also drops the lhotse dependency entirely |
| evaluation harness, cpWER/DER scoring, text normalization | belongs with the research repo; results are recorded in [`ACCURACY.md`](ACCURACY.md) |
| the auxiliary dominance head (`dom_head`) | training-only. It is in the checkpoint and is dropped on load (`strict=False`) |
| speaker-FiLM, mask-FiLM, low-rank FDDT | ablations not in this checkpoint; low-rank measured **actively harmful** |
| multilingual / prompt-conditioned backbone | a different model line; `load_dicon_model` rejects one loudly |
| ONNX export, ORT backend | built and rejected on accuracy — see [`DECISIONS.md`](DECISIONS.md) |
| fake-quant fp16/bf16/fp8 precision registry | an evaluation instrument, not a runtime path |
| beam search | non-functional on this checkpoint (7.93 → 77.85 cpWER); rejected explicitly |

`model/fddt.py::require_supported` and `load_dicon_model` **raise** on the
dropped variants rather than ignoring them, so a config asking for something
this build does not implement fails at load rather than serving wrong numbers.

## 5. Invariants the tests protect

Each of these is a claim some optimization depends on. If one breaks, the
corresponding optimization is unsound, not merely slower.

| invariant | test |
|---|---|
| `enc_len(n)` equals the real encoder's frame count | `test_stno_length_matches_the_real_encoder` |
| FDDT fusion reproduces the original forward on trained weights | `test_fused_and_unfused_agree_on_the_trained_weights`, `test_fddt_fusion_stays_within_fp32_tolerance` |
| batching N speakers is bit-identical to N separate passes | `test_batched_matches_per_speaker` |
| an un-enrolled row in a mixed batch decodes as if enrollment were off | `test_enrollment_is_optional_per_speaker` |
| int8 leaves the RNNT decode loop in fp32 | `test_int8_keeps_the_decode_loop_in_fp32` |
| the live audio buffer plateaus instead of growing | `test_live_buffer_stays_bounded` |
| live push mode still matches simulated streaming | `test_live_matches_simulated_streaming` |
| a mask of the wrong length fails loudly | `test_mask_length_mismatch_fails_loudly` |
| toy quantized state transfer is bit-exact and the global patch is restored | `test_prequant_units.py` |
| NeMo internals have not drifted | `test_nemo_api_pin.py` |
| the shipped defaults are the measured ones | `test_defaults_are_the_measured_deployment_config` |

## 6. Concurrency model

`Pipeline` is **not thread-safe.** It holds mask and enrollment state on the
model, and two threads sharing one model would interleave that state. The unit
of concurrency is a **process**:

* one `Pipeline` per worker process, pinned to its own core range;
* several speakers per session are already batched inside one encoder pass;
* multi-session scheduling is not implemented here; the measured 24-row ASR
  batch ceiling and the diarizer batching primitive are inputs to such a
  scheduler, not proof of end-to-end multi-session capacity;
* several *workers* per host, `fork()`ed from one warm parent for a 19 ms start.

`prequant.py` patches a global `nn.Module.register_parameter` while constructing
an empty model. That patch is serialized under a process-wide lock and restored
in a `finally`, because leaking it would silently give **every** module built
anywhere in the process meta parameters. `test_meta_patch_is_restored_even_on_error`
pins that.
