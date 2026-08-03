# Configuration

Every setting lives in one place: `PipelineConfig` in
[`dicon_serve/pipeline.py`](../dicon_serve/pipeline.py). The CLI is a thin
wrapper over it, and the container passes CLI flags through.

**The defaults are the recommendation.** Each one was measured against an
alternative and won. Before changing one, check
[`DECISIONS.md`](DECISIONS.md) — several look free and are not.

```python
from dicon_serve import Pipeline, PipelineConfig

pipe = Pipeline(PipelineConfig(
    prequant_artifact="/srv/models/se_dicon_int8",
    threads=16,
))
```

---

## 1. Where the weights come from

Exactly one of these two, or the constructor raises.

| setting | CLI | what it does |
|---|---|---|
| `nemo_path` | `--nemo-path` | restore `se_dicon.nemo` directly. 32 s cold start, 7.05 GB peak RSS |
| `prequant_artifact` | `--prequant-artifact` | load a pre-quantized artifact. **18.7 s, 3.80 GB peak.** Use this in production |
| `prequant_engine` | `--prequant-engine` | torch quantized backend. `onednn` loads 27.5% faster but runs 4.5% slower. Default (FBGEMM) is right: load happens once |
| `sortformer_nemo` | `--sortformer-nemo` | override the diarizer checkpoint. Default: found in the HF hub cache |

Building the artifact:

```bash
python scripts/build_prequant_artifact.py \
    --nemo /srv/models/se_dicon.nemo --out /srv/models/se_dicon_int8
```

> **The artifact is torch-version-locked.** The manifest also records its build
> backend. Loading under another backend requires an explicit
> `prequant_engine` override, which repacks the backend-neutral quantized tensors;
> an implicit mismatch is refused. Rebuild after any torch upgrade.

The ASR checkpoint is also found via `$DICON_NEMO_PATH` if no path is given.

## 2. ASR

| setting | default | notes |
|---|---|---|
| `att_context` | `[70, 13]` | left/right attention context in encoder frames. Right context is lookahead: 13 frames × 80 ms = **1.12 s**. **Do not shorten it** — `70,6` costs +0.58 pp cpWER *and* `70,1` costs +1.76 pp **and** raises RTF 4.7x |
| `quantize_asr` | `False` | dynamic per-channel int8. **Turn this on** (`--quantize`): 1.37x faster, measured accuracy-neutral (+0.04 pp cpWER end to end). Implied by `prequant_artifact` |
| `quant_keep_fp32` | `()` | dotted-name substrings to hold at fp32. Nothing needs it on this checkpoint |
| `batched` | `True` | all speakers in one encoder pass. Bit-exact against per-speaker, and uses less memory. Only turn off to A/B |
| `fuse_fddt_layers` | `True` | collapse FDDT's four branches into one affine. Algebraically exact; measured max relative fp32 error 2.29e-07 after reassociation |

## 3. Diarizer

| setting | default | notes |
|---|---|---|
| `diar_chunk_len` | `12` | frames per streaming step. NVIDIA ships 6; 12 halves the step rate for nearly the same per-step cost |
| `diar_right_context` | `4` | lookahead frames. `12:4` gives **better** DER than the shipped `6:7` *and* 1.9x the speed. Cutting to `12:1` costs +10.1 pp DER |
| `diar_left_context` | `1` | |
| `diar_fifo_len` | `188` | **do not shrink.** `40` cut RTF 20% at 99.45% frame agreement and cost **+11.1 pp DER**, almost all speaker confusion |
| `diar_spkcache_len` | `188` | NVIDIA's default |
| `diar_threshold` | `0.5` | slot activity threshold |
| `quantize_diar` | `False` | **leave off.** int8 gives *no* speedup and costs +0.58 pp cpWER / +1.39 pp DER |
| `min_active_s` | `1.0` | a slot must speak this long to earn an ASR stream. A spurious slot burned 0.136 RTF to emit zero words |
| `max_speakers` | `4` | the diarizer's hard slot limit |

Diarizer latency is `(chunk_len + right_context) / 12.5` = **1.28 s** at the
defaults.

## 4. Process

| setting | default | notes |
|---|---|---|
| `threads` | node's `OMP_NUM_THREADS` | **physical** cores. 16 saturates this model; 32 measured no faster. A cloud "16 vCPU" with SMT is 8 physical cores |
| `interop` | `1` | we never run independent graph branches; torch's default just adds scheduling overhead |
| `device` | `"cpu"` | this is a CPU build; anything else raises |

## 5. Environment variables

`scripts/env.sh` sets these; the container bakes them in. If you launch the
process yourself, set them — they are worth several percent of RTF.

| variable | value | why |
|---|---|---|
| `OMP_NUM_THREADS`, `MKL_NUM_THREADS` | same as `--threads` | otherwise the OpenMP pool and torch disagree about how many workers exist |
| `OMP_PROC_BIND` | `close` | pin workers to cores |
| `OMP_PLACES` | `cores` | |
| `KMP_BLOCKTIME` | `1` | keep workers spinning. Streaming is a long chain of small ops, so thread wake-up latency lands directly in RTF |
| `HF_HOME` | your hub cache | where the diarizer checkpoint is found |
| `HF_HUB_OFFLINE` | `1` | a serving host should never phone home |
| `TOKENIZERS_PARALLELISM` | `false` | silences a warning; the tokenizer is not a bottleneck |
| `DICON_NEMO_PATH` | path to `se_dicon.nemo` | fallback when no `--nemo-path` is given |
| `DICON_THREADS` | thread count | read by `scripts/env.sh` |

## 6. Choosing a configuration

**Serving production traffic** — the measured optimum, nothing left on the table:

```bash
python -m dicon_serve --wav in.wav \
    --prequant-artifact /srv/models/se_dicon_int8 --threads 16
```

**Reproducing published fp32 numbers exactly** — bit-exact, slower, more memory:

```bash
python -m dicon_serve --wav in.wav --nemo-path se_dicon.nemo --threads 16
```

**Target-speaker mode** — one enrollment wav per speaker, ≤12 s of clean speech,
assigned in diarizer slot order:

```bash
python -m dicon_serve --wav in.wav --nemo-path se_dicon.nemo --quantize \
    --enroll alice=alice.wav --enroll bob=bob.wav
```

Enrollment is optional and per speaker — a `None` in the list leaves that
speaker mask-only, in the same batched pass.

> **Enrollment under int8 is not separately validated.** Every accuracy number
> in [`ACCURACY.md`](ACCURACY.md) was produced mask-only, so the 134M-parameter
> enrollment path was quantized but never *executed* during scoring. Partly
> reassuring: `nn.MultiheadAttention` packs q/k/v into one Parameter that
> dynamic quantization cannot reach, so 25.19M of that path stays fp32 anyway.
> The enrollment FFN Linears are the untested part. If you deploy enrollment +
> int8 and accuracy matters, score it first — or run enrollment at fp32.

**A machine with AMX or AVX512-BF16** (Sapphire Rapids or newer) — the int8 path
gets *faster* for free, since VNNI/AMX-INT8 both accelerate it. bf16 becomes
viable on such a chip but is not implemented here; see
[`DECISIONS.md`](DECISIONS.md#precision). Check what you have:

```python
from dicon_serve.runtime import cpu_features, bf16_is_native
print(cpu_features(), bf16_is_native())
```

## 7. Output format

`transcribe()` returns, and `--json` writes:

```jsonc
{
  "audio_s": 33.0,
  "n_speakers": 2,
  "speakers": [
    {
      "slot": 0,                       // diarizer slot, stable within a session
      "text": "a humble hobbit ...",
      "n_words": 61,
      "speech_s": 18.4,                // diarized speech for this slot
      "latency_mean_s": 1.9,           // EMPIRICAL word latency, includes RNNT
      "latency_p90_s": 2.6,            //   emission lag; not the algorithmic 2.40 s
      "words": [{"w": "a", "start": 0.24, "end": 0.40}, ...]
    }
  ],
  "timing":  { "diarize_rtf": ..., "asr_rtf": ..., "pipeline_rtf": ...,
               "realtime_capable": true, "rss_gb": ..., "peak_rss_gb": ... },
  "asr_breakdown": { "encoder_s": ..., "decoder_s": ..., "encoder_frac": ... },
  "config": { /* every setting that ran, plus load timings and CPU features */ }
}
```

`config` is deliberately verbose: a result JSON is self-describing, so a
regression can be attributed without guessing what was running.
