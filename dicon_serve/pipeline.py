"""End-to-end CPU pipeline: streaming diarization -> STNO -> multi-talker ASR.

    cfg = PipelineConfig(nemo_path="se_dicon.nemo", threads=16, quantize_asr=True)
    pipe = Pipeline(cfg)
    out = pipe.transcribe(audio)          # audio: (Ns,) float32 @16 kHz

`out["speakers"]` holds one transcript plus a word list per detected speaker,
and `out["timing"]` breaks the wall time down by stage so a regression is
attributable.

**Every default in `PipelineConfig` was measured against an alternative and
won.** The comment above each one says what the alternative cost. Do not change
them casually — several look free and are not (see `docs/DECISIONS.md`).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

import numpy as np

from dicon_serve.model.fddt_fused import fuse_fddt, verify_fusion
from dicon_serve.runtime import (
    configure_threads,
    cpu_features,
    current_rss_gb,
    peak_rss_gb,
    quantize_dynamic_int8,
    release_free_heap,
)
from dicon_serve.streaming.alignment import StnoAligner
from dicon_serve.streaming.asr import BatchedDiCoNStreamer
from dicon_serve.streaming.diarizer import (
    SORTFORMER_FRAME_HZ,
    SortformerStreamingStno,
    stno_from_slot_activity,
)


@dataclass
class PipelineConfig:
    """Serving configuration. See `docs/CONFIGURATION.md` for the full guide."""

    # --- where the weights come from -------------------------------------- #
    nemo_path: Optional[str] = None
    #: Pre-built dynamic-int8 artifact. When set, the 3 GB `.nemo` restore and
    #: boot-time quantization are skipped: 32.3 s -> 18.7 s, 7.05 -> 3.80 GB peak.
    prequant_artifact: Optional[str] = None
    #: Torch quantized backend for the artifact. oneDNN loads 27.5% faster but
    #: runs 4.5% slower; FBGEMM (the default) is right because load happens once.
    prequant_engine: Optional[str] = None
    sortformer_nemo: Optional[str] = None

    # --- ASR --------------------------------------------------------------- #
    #: Encoder attention context [left, right]. Right context is lookahead:
    #: 13 frames = 1.12 s. Shortening it is worse on BOTH axes — 70,6 costs
    #: +0.58 pp cpWER and 70,1 costs +1.76 pp *and* raises RTF 4.7x, because
    #: shorter chunks mean more steps per second at nearly fixed cost per step.
    att_context: List[int] = field(default_factory=lambda: [70, 13])
    #: Dynamic per-channel int8 for the ASR encoder. Measured accuracy-neutral
    #: (+0.04 pp cpWER end to end over 25,736 reference words) for 1.37x speed.
    quantize_asr: bool = False
    #: Substrings of module names to hold at fp32 under quantization.
    quant_keep_fp32: tuple = ()
    #: All speakers of a session in one encoder pass. Bit-exact against the
    #: per-speaker path (WER 0.0000, identical word timings) and uses LESS
    #: memory, because it holds one cache set instead of N. Never turn this off
    #: except to A/B it.
    batched: bool = True
    #: Collapse FDDT's four masked diagonal branches into one per-frame affine.
    #: Algebraically exact; reassociation measured 2.29e-07 max relative error.
    #: 4.16x on the FDDT block itself, ~1-4% end to end.
    fuse_fddt_layers: bool = True

    # --- diarizer ---------------------------------------------------------- #
    #: fp32 ALWAYS. int8 on the diarizer buys no speed (0.243 -> 0.247 RTF) and
    #: costs +0.58 pp cpWER / +1.39 pp DER. It is 14x more expensive per point
    #: than quantizing the ASR. Exposed only so the measurement is reproducible.
    quantize_diar: bool = False
    #: Streaming cadence. A diarizer step costs ~135 ms of fixed overhead
    #: whatever it covers, so the shipped 6-frame chunk pays 2.1 steps per audio
    #: second. chunk 12 / right context 4 is 1.9x faster AND better DER than the
    #: shipped 6/7 preset, for +0.24 s latency.
    diar_chunk_len: int = 12
    diar_left_context: int = 1
    diar_right_context: int = 4
    #: PAST context, so shrinking it looks free — it is not. fifo_len=40 cut RTF
    #: 20% at 99.45% frame agreement, and cost +11.1 pp DER on AMI, almost
    #: entirely speaker CONFUSION (2.74 -> 13.07). Frame agreement is blind to
    #: identity swaps. Keep NVIDIA's 188.
    diar_fifo_len: int = 188
    diar_spkcache_len: int = 188
    diar_threshold: float = 0.5
    #: A slot must be active this long before it gets an ASR stream. Slots below
    #: the gate are pure wasted compute: in the baseline run one such slot burned
    #: 0.136 RTF to emit zero words.
    min_active_s: float = 1.0
    max_speakers: int = 4

    # --- process ----------------------------------------------------------- #
    #: 16 physical cores saturates this model; 32 threads measured no faster.
    threads: Optional[int] = None
    interop: int = 1
    device: str = "cpu"

    def __post_init__(self):
        if bool(self.nemo_path) == bool(self.prequant_artifact):
            raise ValueError("set exactly one of nemo_path or prequant_artifact")
        if self.prequant_artifact and self.quantize_asr:
            raise ValueError("prequant_artifact is already int8; do not set quantize_asr")
        if self.device != "cpu":
            raise ValueError("dicon_serve is a CPU serving build")


class Pipeline:
    """A loaded, ready-to-serve SE-DiCoN-en worker.

    Construction is expensive (18-32 s) and thread-unsafe; `transcribe` reuses
    the loaded weights. Pre-warm workers rather than autoscaling on demand.
    """

    def __init__(self, cfg: PipelineConfig):
        self.cfg = cfg
        self.threads = configure_threads(cfg.threads, cfg.interop)
        self.features = cpu_features()

        self.model = self._load_asr()
        self.quant_report = getattr(self.model, "_prequant_report", None)
        self.quantize_asr_s = 0.0
        if cfg.quantize_asr:
            t0 = time.perf_counter()
            self.quant_report = quantize_dynamic_int8(
                self.model, per_channel=True, keep_fp32_layers=cfg.quant_keep_fp32)
            self.quantize_asr_s = time.perf_counter() - t0

        self.fddt_fusion = None
        t0 = time.perf_counter()
        if cfg.fuse_fddt_layers:
            if cfg.prequant_artifact:
                self.fddt_fusion = self.model._prequant_report["fusion"]   # fused on load
            else:
                self.fddt_fusion = {**verify_fusion(self.model), **fuse_fddt(self.model)}
        self.fuse_fddt_s = time.perf_counter() - t0

        self.aligner = StnoAligner.from_model(self.model)
        self.diarizer = self._load_diarizer()
        self.streamer = BatchedDiCoNStreamer(
            self.model, att_context_size=cfg.att_context, device=cfg.device)

        # Loading and quantizing leave several GB of dead heap that glibc will
        # not return on its own. Measured: 2.74 GB after the ASR restore alone.
        t0 = time.perf_counter()
        self.heap_reclaimed_gb = release_free_heap()
        self.malloc_trim_s = time.perf_counter() - t0
        self.rss_after_load_gb = current_rss_gb()

    # ----------------------------------------------------------------- loading

    def _load_asr(self):
        cfg = self.cfg
        t0 = time.perf_counter()
        if cfg.prequant_artifact:
            # Keep the .nemo loader out of the prequantized import path: its
            # SaveRestoreConnector machinery is only needed by the legacy arm.
            from dicon_serve.prequant import load_prequant_artifact

            model = load_prequant_artifact(cfg.prequant_artifact, cfg.device,
                                           quantized_engine=cfg.prequant_engine,
                                           fuse_fddt_layers=cfg.fuse_fddt_layers)
        else:
            from dicon_serve.model.loading import load_dicon_model

            model = load_dicon_model(cfg.nemo_path, map_location=cfg.device)
        self.load_asr_s = time.perf_counter() - t0
        return model.eval()

    def _load_diarizer(self):
        cfg = self.cfg
        t0 = time.perf_counter()
        diarizer = SortformerStreamingStno(
            self.aligner, device=cfg.device, nemo_path=cfg.sortformer_nemo,
            threshold=cfg.diar_threshold,
            chunk_len=cfg.diar_chunk_len,
            chunk_left_context=cfg.diar_left_context,
            chunk_right_context=cfg.diar_right_context,
            fifo_len=cfg.diar_fifo_len,
            spkcache_len=cfg.diar_spkcache_len,
            # NeMo requires chunk_len <= update_period <= fifo_len + chunk_len.
            spkcache_update_period=max(
                cfg.diar_chunk_len, min(144, cfg.diar_fifo_len + cfg.diar_chunk_len)),
        )
        self.load_diar_s = time.perf_counter() - t0
        self.diar_quant_report = None
        if cfg.quantize_diar:
            self.diar_quant_report = quantize_dynamic_int8(
                diarizer.model, exclude=(), per_channel=True)
        return diarizer

    # ------------------------------------------------------------------ stages

    def diarize(self, audio: np.ndarray, sample_rate: int = 16000):
        """Streaming Sortformer over the utterance -> (activity, gated slots)."""
        probs = self.diarizer.slot_probs_for_audio(audio, sample_rate=sample_rate)
        activity = self.diarizer.slot_activity(probs)
        min_frames = self.cfg.min_active_s * SORTFORMER_FRAME_HZ
        active = [k for k in range(activity.shape[1])
                  if activity[:, k].sum() >= min_frames]
        return activity, active[: self.cfg.max_speakers]

    def build_stno(self, activity: np.ndarray, slots: Sequence[int],
                   n_samples: int) -> np.ndarray:
        """(N, 4, T_enc) STNO stack, one mask per gated slot."""
        masks = [stno_from_slot_activity(activity, k, n_samples, self.aligner,
                                         frame_hz=SORTFORMER_FRAME_HZ)
                 for k in slots]
        return np.stack(masks, axis=0).astype(np.float32)

    # -------------------------------------------------------------- entry point

    def transcribe(self, audio: np.ndarray, enrollments: Optional[Sequence] = None,
                   sample_rate: int = 16000) -> dict:
        """Diarize and transcribe one session.

        `enrollments` is an optional list of 16 kHz enrollment waveforms,
        assigned to the detected speakers in diarizer slot order. `None` in the
        list, or a short list, leaves those speakers un-enrolled.
        """
        if sample_rate != self.aligner.sample_rate:
            raise ValueError(
                f"audio must be {self.aligner.sample_rate} Hz; got {sample_rate}. Resample first."
            )
        audio = np.asarray(audio, dtype=np.float32)
        if audio.ndim != 1 or audio.size == 0:
            raise ValueError(f"audio must be a non-empty mono waveform, got shape {audio.shape}")
        if not np.isfinite(audio).all():
            raise ValueError("audio contains NaN or infinite samples")
        duration = len(audio) / sample_rate
        timing = {}

        t0 = time.perf_counter()
        activity, slots = self.diarize(audio, sample_rate)
        timing["diarize_s"] = round(time.perf_counter() - t0, 3)

        if not slots:
            # Do not retain a previous request's enrollment tensors indefinitely
            # just because this request produced no active diarizer slots.
            self.streamer.set_enrollments([])
            return {"audio_s": round(duration, 2), "speakers": [], "n_speakers": 0,
                    "timing": self._timing(timing, duration), "config": self.describe()}

        t0 = time.perf_counter()
        stno = self.build_stno(activity, slots, len(audio))
        timing["stno_s"] = round(time.perf_counter() - t0, 3)

        t0 = time.perf_counter()
        if self.cfg.batched:
            # Always install enrollment state, including the all-None case. The
            # streamer is reused across requests; skipping this call would leak
            # the previous request's speaker memories into this transcript.
            enroll = list(enrollments or ())[: len(slots)]
            enroll += [None] * (len(slots) - len(enroll))
            self.streamer.set_enrollments(enroll)
            results = self.streamer.stream_utterance(audio, stno)
        else:
            results = self._run_sequential(audio, stno, enrollments)
        timing["asr_s"] = round(time.perf_counter() - t0, 3)

        speakers = []
        for slot, result in zip(slots, results):
            latencies = [w.latency for w in result.words]
            speakers.append({
                "slot": int(slot),
                "text": result.text,
                "n_words": len(result.words),
                "speech_s": round(float(activity[:, slot].sum()) / SORTFORMER_FRAME_HZ, 2),
                "latency_mean_s": round(float(np.mean(latencies)), 3) if latencies else None,
                "latency_p90_s": round(float(np.percentile(latencies, 90)), 3) if latencies else None,
                "words": [{"w": w.word, "start": round(w.start, 2), "end": round(w.end, 2)}
                          for w in result.words],
            })

        return {
            "audio_s": round(duration, 2),
            "n_speakers": len(slots),
            "speakers": speakers,
            "timing": self._timing(timing, duration),
            "asr_breakdown": self.streamer.timing() if self.cfg.batched else None,
            "config": self.describe(),
        }

    def _run_sequential(self, audio: np.ndarray, stno: np.ndarray,
                        enrollments: Optional[Sequence]) -> list:
        """One independent streamer per speaker — the pre-batching path.

        Kept so A/B comparisons stay apples-to-apples: same gating, same masks,
        only the encoder batching differs.
        """
        results = []
        for i in range(stno.shape[0]):
            streamer = BatchedDiCoNStreamer(
                self.model, att_context_size=self.cfg.att_context, device=self.cfg.device)
            if enrollments is not None and i < len(enrollments):
                streamer.set_enrollments([enrollments[i]])
            results.append(streamer.stream_utterance(audio, stno[i:i + 1])[0])
        return results

    # ----------------------------------------------------------------- reporting

    @property
    def algorithmic_latency_s(self) -> float:
        """Diarizer lookahead + ASR lookahead. These ADD; they do not overlap.

        The ASR is not waiting for audio, it is waiting for the MASK: FDDT
        injects the mask at every encoder layer, so the mask is an input the
        encoder needs before it can compute anything for a frame. The ASR window
        slides over the mask timeline, which already lags audio by the diarizer's
        lookahead:

            newest mask frame = T - 1.28 ;  newest ASR frame = T - 1.28 - 1.12

        Getting max() instead of sum() would mean letting the mask lag — an
        architectural change with unknown accuracy cost, not a config flag.
        """
        return (self.diarizer.algorithmic_latency_s
                + (self.cfg.att_context[1] + 1) * self.aligner.frame_seconds)

    def _timing(self, timing: dict, duration: float) -> dict:
        total = sum(v for k, v in timing.items() if k.endswith("_s"))
        out = dict(timing)
        out["pipeline_s"] = round(total, 3)
        for k in list(timing):
            out[k.replace("_s", "_rtf")] = round(timing[k] / max(duration, 1e-9), 4)
        out["pipeline_rtf"] = round(total / max(duration, 1e-9), 4)
        out["realtime_capable"] = bool(out["pipeline_rtf"] < 1.0)
        out["peak_rss_gb"] = round(peak_rss_gb(), 2)
        out["rss_gb"] = round(current_rss_gb(), 2)
        return out

    def describe(self) -> dict:
        """Everything needed to reproduce this worker's numbers."""
        c = self.cfg
        return {
            "att_context": c.att_context,
            "threads": self.threads["threads"],
            "interop": self.threads["interop"],
            "diar_chunk": [c.diar_chunk_len, c.diar_right_context],
            "diar_fifo_len": c.diar_fifo_len,
            "quantize_asr": c.quantize_asr,
            "prequant_artifact": c.prequant_artifact,
            "prequant_engine": c.prequant_engine,
            "quantize_diar": c.quantize_diar,
            "min_active_s": c.min_active_s,
            "batched": c.batched,
            "algorithmic_latency_s": round(self.algorithmic_latency_s, 2),
            "load_asr_s": round(self.load_asr_s, 2),
            "quantize_asr_s": round(self.quantize_asr_s, 2),
            "fuse_fddt_s": round(self.fuse_fddt_s, 2),
            "load_diar_s": round(self.load_diar_s, 2),
            "malloc_trim_s": round(self.malloc_trim_s, 2),
            "rss_after_load_gb": round(self.rss_after_load_gb, 2),
            "heap_reclaimed_gb": round(self.heap_reclaimed_gb, 2),
            "fddt_fusion": self.fddt_fusion,
            "quant_asr": self.quant_report,
            "quant_diar": self.diar_quant_report,
            "cpu": {k: v for k, v in self.features.items()
                    if k in ("avx512_vnni", "avx512_bf16", "amx_int8", "n_cpus")},
        }
