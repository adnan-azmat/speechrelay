"""Streaming speaker diarization: NVIDIA Sortformer -> per-speaker STNO masks.

`nvidia/diar_streaming_sortformer_4spk-v2.1` (117.7M params) runs in its native
cache-aware streaming mode — a compressed speaker cache, a FIFO of recent
frames, and the current chunk — and emits a sigmoid activity probability per
speaker *slot* at 12.5 Hz. Up to four slots; no enrollment, no speaker names.

Turning that into ASR conditioning has two steps:

1. threshold the slot probabilities into binary activity;
2. for each slot, build a 4-channel STNO mask where `target` is that slot and
   `other` is the union of the remaining slots, then pool it onto the encoder
   frame grid.

**Precision note: do not quantize this model.** Measured on the real evaluation
subset, int8 costs +0.58 pp cpWER end to end and +1.39 pp DER on AMI, for *no*
speedup at all (0.243 -> 0.247 RTF). The diarizer is bound by per-step overhead,
not by weight bandwidth. See `docs/DECISIONS.md`.
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Optional

import numpy as np
import torch

from dicon_serve.streaming.alignment import StnoAligner

#: Sortformer emits one frame per 80 ms — the same grid as the ASR encoder.
SORTFORMER_FRAME_HZ = 12.5

DEFAULT_SORTFORMER_REPO = "nvidia/diar_streaming_sortformer_4spk-v2.1"


def resolve_sortformer_nemo(repo: str = DEFAULT_SORTFORMER_REPO,
                            hf_home: Optional[str] = None) -> Path:
    """Locate the cached diarizer `.nemo` in the HuggingFace hub cache."""
    import os

    hub = Path(hf_home or os.environ.get("HF_HOME", "~/.cache/huggingface")).expanduser() / "hub"
    pattern = f"models--{repo.replace('/', '--')}/snapshots/*/*.nemo"
    matches = sorted(hub.glob(pattern))
    if not matches:
        raise FileNotFoundError(
            f"no cached diarizer under {hub}/{pattern}. Run "
            f"`huggingface-cli download {repo}` or pass --sortformer-nemo."
        )
    return matches[-1]


# --------------------------------------------------------------------------- #
# activity -> STNO
# --------------------------------------------------------------------------- #

def derive_stno_from_activity(target: np.ndarray, other: np.ndarray) -> np.ndarray:
    """(T,) target and other activity -> (4, T) [silence, target, non_target, overlap]."""
    target = target.astype(np.float32)
    other = other.astype(np.float32)
    return np.stack([
        (1.0 - target) * (1.0 - other),      # silence
        target * (1.0 - other),              # target only
        (1.0 - target) * other,              # someone else only
        target * other,                      # overlap
    ], axis=0).astype(np.float32)


def resample_stno_to_encoder(stno: np.ndarray, n_samples: int, aligner: StnoAligner,
                             frame_hz: float = SORTFORMER_FRAME_HZ) -> np.ndarray:
    """(4, T@frame_hz) -> (4, T_enc), exact length via the aligner's pooling.

    Upsampling to per-sample resolution and then mean-pooling keeps the simplex
    intact and gives the exact frame count the encoder will produce, which a
    direct rate conversion would not.
    """
    samples_per_diar_frame = int(round(aligner.sample_rate / frame_hz))
    per_sample = np.repeat(stno, samples_per_diar_frame, axis=1)
    if per_sample.shape[1] < n_samples:      # diarizer ran short: pad with silence
        pad = np.zeros((4, n_samples - per_sample.shape[1]), dtype=np.float32)
        pad[0] = 1.0
        per_sample = np.concatenate([per_sample, pad], axis=1)
    pooled = aligner.pool(per_sample[:, :n_samples].astype(np.float32), n_samples)
    # pool() zero-pads the tail to a whole encoder frame; for an already-derived
    # STNO that missing mass is padding, i.e. silence — restore the simplex.
    pooled[0] += np.maximum(1.0 - pooled.sum(axis=0), 0.0)
    return pooled


def stno_from_slot_activity(activity: np.ndarray, slot_idx: int, n_samples: int,
                            aligner: StnoAligner,
                            frame_hz: float = SORTFORMER_FRAME_HZ) -> np.ndarray:
    """(T, n_slots) binary slot activity -> (4, T_enc) STNO for one target slot."""
    target = activity[:, slot_idx]
    others = np.delete(activity, slot_idx, axis=1)
    other = others.max(axis=1) if others.shape[1] else np.zeros_like(target)
    return resample_stno_to_encoder(
        derive_stno_from_activity(target, other), n_samples, aligner, frame_hz)


def slot_conditioning_from_probs(slot_probs: np.ndarray, *, mask_mode: str = "hard",
                                 threshold: float = 0.5,
                                 soft_gamma: float = 1.0,
                                 min_on_s: float = 0.0,
                                 fill_gap_s: float = 0.0,
                                 frame_hz: float = SORTFORMER_FRAME_HZ) -> np.ndarray:
    """Convert Sortformer posteriors into per-slot conditioning values.

    ``hard`` preserves the historical thresholded path. ``soft`` retains the
    calibrated posterior. ``sharp`` applies a symmetric power transform;
    gamma 1 is exactly ``soft``, gamma > 1 sharpens toward hard decisions, and
    gamma < 1 flattens confidence toward 0.5.
    """
    probs = np.asarray(slot_probs, dtype=np.float32)
    raw = (probs >= threshold).astype(np.float32)
    smoothed = raw
    if min_on_s > 0 or fill_gap_s > 0:
        smoothed = raw.copy()
        for k in range(smoothed.shape[1]):
            smoothed[:, k] = fill_short_negative_gaps(
                smoothed[:, k], int(round(fill_gap_s * frame_hz)))
            smoothed[:, k] = remove_short_positive_runs(
                smoothed[:, k], int(round(min_on_s * frame_hz)))
    if mask_mode == "hard":
        return smoothed
    if mask_mode not in ("soft", "sharp"):
        raise ValueError(f"unknown Sortformer mask mode {mask_mode!r}")
    probs = np.clip(probs, 0.0, 1.0)
    if mask_mode == "sharp":
        gamma = float(soft_gamma)
        if not np.isfinite(gamma) or gamma <= 0:
            raise ValueError(f"soft_gamma must be finite and positive, got {soft_gamma!r}")
        powered = probs ** gamma
        probs = powered / (powered + (1.0 - probs) ** gamma + 1e-8)
    if smoothed is not raw:
        # Preserve posterior confidence except exactly where smoothing changed
        # binary run structure.
        probs = np.where(raw - smoothed > 0, 0.0, probs)
        probs = np.where(smoothed - raw > 0, np.maximum(probs, threshold), probs)
    return probs.astype(np.float32)


def remove_short_positive_runs(mask: np.ndarray, min_frames: int) -> np.ndarray:
    """Drop activity runs shorter than `min_frames`.

    Note the `int8` cast: `np.diff` on a *boolean* array is XOR, not
    subtraction, so the obvious implementation marks rising and falling edges
    identically and is an unconditional no-op. `end` is the last active index
    and is therefore treated as inclusive. Both bugs shipped for months in the
    upstream repo before being found.
    """
    if min_frames <= 1:
        return mask.astype(np.float32)
    out = mask.astype(bool).copy()
    flags = out.astype(np.int8)
    starts = np.flatnonzero(np.diff(np.r_[0, flags]) == 1)
    ends = np.flatnonzero(np.diff(np.r_[flags, 0]) == -1)
    for start, end in zip(starts, ends):
        if end - start + 1 < min_frames:
            out[start:end + 1] = False
    return out.astype(np.float32)


def fill_short_negative_gaps(mask: np.ndarray, max_gap_frames: int) -> np.ndarray:
    """Bridge inactivity gaps of at most `max_gap_frames` between two runs."""
    if max_gap_frames <= 0:
        return mask.astype(np.float32)
    out = mask.astype(bool).copy()
    flags = (~out).astype(np.int8)
    starts = np.flatnonzero(np.diff(np.r_[0, flags]) == 1)
    ends = np.flatnonzero(np.diff(np.r_[flags, 0]) == -1)
    for start, end in zip(starts, ends):
        if 0 < start and end < len(out) - 1 and end - start + 1 <= max_gap_frames:
            out[start:end + 1] = True
    return out.astype(np.float32)


# --------------------------------------------------------------------------- #
# the diarizer
# --------------------------------------------------------------------------- #

class SortformerStreamingStno:
    """Online slot-based diarization, one session at a time.

    Cadence defaults are **not** NVIDIA's shipped voice-agent preset. A diarizer
    step costs ~135 ms of largely fixed overhead regardless of how much audio it
    covers, so the shipped 6-frame chunk pays 2.1 steps per second of audio.
    Doubling `chunk_len` to 12 halves the step rate (RTF 0.278 -> 0.145) and
    trimming right context from 7 to 4 gives most of the latency back: net
    +0.24 s latency for a 1.9x speedup, and **better** DER (see below).

    | chunk:right_ctx | latency | RTF   | AMI DER | NSF<=4spk DER |
    |-----------------|---------|-------|---------|---------------|
    | 6:1             | 0.56 s  | 0.291 | 27.12%  | 25.65%        |
    | 12:1            | 1.04 s  | 0.169 | 34.96%  | 23.03%        |
    | **12:4**        | 1.28 s  | 0.167 | **24.83%** | **19.73%**  |

    Two consumption modes:
      - `slot_probs_for_audio(audio)` — whole-utterance causal run. The internal
        chunking makes the outputs causally valid; this is the protocol used for
        every reported number.
      - `push_audio(chunk)` / `flush()` — incremental, for a live microphone.
    """

    def __init__(self, aligner: StnoAligner, device: str = "cpu",
                 nemo_path: Optional[Path] = None,
                 chunk_len: int = 12, chunk_left_context: int = 1,
                 chunk_right_context: int = 4,
                 fifo_len: int = 188, spkcache_len: int = 188,
                 spkcache_update_period: int = 144,
                 threshold: float = 0.5, min_on_s: float = 0.0, fill_gap_s: float = 0.0,
                 mask_mode: str = "hard", soft_gamma: float = 1.0):
        from nemo.collections.asr.models import SortformerEncLabelModel

        path = Path(nemo_path) if nemo_path else resolve_sortformer_nemo()
        self.model = SortformerEncLabelModel.restore_from(str(path), map_location=device)
        self.model.eval()

        m = self.model.sortformer_modules
        m.chunk_len = int(chunk_len)
        m.chunk_left_context = int(chunk_left_context)
        m.chunk_right_context = int(chunk_right_context)
        # fifo_len is PAST context, so shrinking it looks free — it is not. At
        # fifo_len=40 the AMI DER goes 24.83% -> 35.95%, essentially all speaker
        # CONFUSION (2.74 -> 13.07). The FIFO is the model's short-term speaker
        # memory; starving it makes it lose track of WHO spoke while still
        # detecting THAT someone spoke. Keep NVIDIA's 188.
        m.fifo_len = int(fifo_len)
        m.spkcache_len = int(spkcache_len)
        m.spkcache_update_period = int(spkcache_update_period)
        m._check_streaming_parameters()
        if not getattr(self.model, "streaming_mode", False):
            raise ValueError("Sortformer checkpoint must have streaming_mode=true")

        self.aligner = aligner
        self.device = device
        self.n_slots = int(m.n_spk)
        self.subsampling = int(m.subsampling_factor)
        self.threshold = threshold
        self.min_on_s = min_on_s
        self.fill_gap_s = fill_gap_s
        if mask_mode not in ("hard", "soft", "sharp"):
            raise ValueError(f"unknown Sortformer mask mode {mask_mode!r}")
        if not np.isfinite(soft_gamma) or soft_gamma <= 0:
            raise ValueError("soft_gamma must be finite and positive")
        self.mask_mode = mask_mode
        self.soft_gamma = float(soft_gamma)
        self.wall_s = 0.0
        self.audio_s = 0.0
        self.reset_stream()

    @property
    def algorithmic_latency_s(self) -> float:
        """Worst-case buffering: a frame at a chunk's start waits for the rest of
        the chunk plus the right-context lookahead before it can be emitted."""
        m = self.model.sortformer_modules
        return (m.chunk_len + m.chunk_right_context) / SORTFORMER_FRAME_HZ

    # ------------------------------------------ whole-utterance causal run

    @torch.inference_mode()
    def slot_probs_for_audio(self, audio: np.ndarray,
                             sample_rate: Optional[int] = None) -> np.ndarray:
        """Causally diarize a whole utterance -> (T_diar, n_slots) probabilities."""
        sr = sample_rate or self.aligner.sample_rate
        expected_sr = int(self.model.preprocessor._cfg.sample_rate)
        if sr != expected_sr:
            raise ValueError(f"Sortformer expects {expected_sr} Hz audio, got {sr}")
        t0 = time.perf_counter()
        sig = torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32))
        sig = sig.unsqueeze(0).to(self.device)
        sig_len = torch.tensor([sig.shape[1]], device=self.device)
        feats, feat_lens = self.model.process_signal(audio_signal=sig, audio_signal_length=sig_len)
        feats = feats[:, :, : feat_lens.max()]
        total = self._stream_over_features(feats, feat_lens)
        n_frames = math.ceil(int(feat_lens[0]) / self.subsampling)
        total = total[:, :n_frames, :]
        self.wall_s += time.perf_counter() - t0
        self.audio_s += len(audio) / sr
        return total[0].cpu().numpy().astype(np.float32)

    def _stream_over_features(self, feats: torch.Tensor, feat_lens: torch.Tensor) -> torch.Tensor:
        m = self.model.sortformer_modules
        state = m.init_streaming_state(batch_size=feats.shape[0],
                                       async_streaming=self.model.async_streaming,
                                       device=self.device)
        total = torch.zeros((feats.shape[0], 0, self.n_slots), device=self.device)
        offset = torch.zeros((feats.shape[0],), dtype=torch.long, device=self.device)
        loader = m.streaming_feat_loader(feat_seq=feats, feat_seq_length=feat_lens,
                                         feat_seq_offset=offset)
        for _, chunk_feat, chunk_lens, left_offset, right_offset in loader:
            state, total = self.model.forward_streaming_step(
                processed_signal=chunk_feat, processed_signal_length=chunk_lens,
                streaming_state=state, total_preds=total,
                left_offset=left_offset, right_offset=right_offset,
            )
        return total

    # ------------------------------------------------- incremental live mode

    def reset_stream(self):
        """Reset live-mode state (audio buffer, caches, emitted counter)."""
        self._audio_buf = np.zeros(0, dtype=np.float32)
        self._state = None
        self._total = None
        # Mel-frame indices are ABSOLUTE (counted from the start of the session).
        # `_mel_offset` is how many mel frames have been dropped off the front of
        # `_audio_buf`, so a buffer position is `absolute - _mel_offset`.
        self._stt_feat = 0      # absolute mel frame where the next chunk starts
        self._mel_offset = 0
        self._audio_seen = 0    # absolute samples ever pushed
        self._emitted = 0       # diar frames already returned to the caller

    @torch.inference_mode()
    def push_audio(self, chunk: np.ndarray) -> np.ndarray:
        """Feed a live audio chunk; return newly committed (k, n_slots) probs.

        Mel features are recomputed over the retained buffer on each push. That
        is exact for the frames we consume: interior mel frames of a segment
        equal those of the full signal, and frames near either STFT boundary are
        never consumed — the tail is held back until `flush()`, and the head is
        protected by `_mel_keep_margin`.
        """
        self._audio_buf = np.concatenate([self._audio_buf, chunk.astype(np.float32)])
        self._audio_seen += len(chunk)
        return self._advance(final=False)

    @torch.inference_mode()
    def flush(self) -> np.ndarray:
        """End of stream: process the tail with right context truncated."""
        return self._advance(final=True)

    @property
    def _mel_keep_margin(self) -> int:
        """Mel frames of history to retain beyond the earliest frame still needed.

        A mel frame's STFT window spans about `n_fft` samples around its centre,
        so the first few frames after a trim would be computed against the new
        buffer's zero padding rather than against real audio. Keeping this many
        extra frames means every frame we actually consume is uncontaminated.
        """
        return 2 * self.aligner.n_fft // self.aligner.hop_samples + 4

    def _advance(self, final: bool) -> np.ndarray:
        m = self.model.sortformer_modules
        sub = self.subsampling
        chunk_mel = m.chunk_len * sub
        rc_mel = m.chunk_right_context * sub
        left_ctx_mel = m.chunk_left_context * sub
        edge_margin = 0 if final else 4  # mel frames near the STFT pad: not exact yet

        t0 = time.perf_counter()
        sig = torch.from_numpy(self._audio_buf).unsqueeze(0).to(self.device)
        sig_len = torch.tensor([sig.shape[1]], device=self.device)
        feats, feat_lens = self.model.process_signal(audio_signal=sig, audio_signal_length=sig_len)
        feat_len = self._mel_offset + int(feat_lens[0])      # absolute

        if self._state is None:
            self._state = m.init_streaming_state(
                batch_size=1, async_streaming=self.model.async_streaming, device=self.device)
            self._total = torch.zeros((1, 0, self.n_slots), device=self.device)

        while True:
            stt = self._stt_feat
            end = min(stt + chunk_mel, feat_len)
            if end <= stt:
                break
            if not final and (stt + chunk_mel + rc_mel > feat_len - edge_margin):
                break  # wait for enough audio to give the chunk its right context
            left_offset = min(left_ctx_mel, stt)
            right_offset = min(rc_mel, feat_len - end)
            lo = stt - left_offset - self._mel_offset
            hi = end + right_offset - self._mel_offset
            if lo < 0:
                raise RuntimeError(
                    f"live diarizer buffer trimmed too aggressively: need mel frame "
                    f"{stt - left_offset} but the buffer starts at {self._mel_offset}")
            window = feats[:, :, lo:hi]
            window_len = torch.tensor([window.shape[2]], device=self.device)
            self._state, self._total = self.model.forward_streaming_step(
                processed_signal=window.transpose(1, 2), processed_signal_length=window_len,
                streaming_state=self._state, total_preds=self._total,
                left_offset=left_offset, right_offset=right_offset,
            )
            self._stt_feat = end
        self.wall_s += time.perf_counter() - t0

        # Release audio no future step can reach. Without this the buffer grows
        # at 230 MB/hour AND the STFT is recomputed over the whole session on
        # every push, which makes a live session quadratic in its own length.
        # .copy() matters: a bare slice is a view and keeps the original
        # full-length allocation alive, defeating the trim.
        keep_mel = max(0, self._stt_feat - left_ctx_mel - self._mel_keep_margin)
        if keep_mel > self._mel_offset:
            drop = (keep_mel - self._mel_offset) * self.aligner.hop_samples
            self._audio_buf = self._audio_buf[drop:].copy()
            self._mel_offset = keep_mel

        n_valid = self._total.shape[1]
        if final:
            n_valid = min(n_valid, math.ceil(feat_len / sub))
        new = self._total[0, self._emitted:n_valid].cpu().numpy().astype(np.float32)
        self._emitted = n_valid
        self.audio_s = self._audio_seen / self.aligner.sample_rate
        return new

    # ----------------------------------------------------- probabilities -> mask

    def slot_activity(self, slot_probs: np.ndarray) -> np.ndarray:
        """(T, n_slots) probabilities -> (T, n_slots) binary activity.

        `min_on_s` / `fill_gap_s` smoothing defaults to off. It was swept on 48
        NOTSOFAR meetings and every setting came out non-significant and mildly
        wrong-signed, so it is exposed but not recommended.
        """
        act = (slot_probs >= self.threshold).astype(np.float32)
        gap = int(round(self.fill_gap_s * SORTFORMER_FRAME_HZ))
        on = int(round(self.min_on_s * SORTFORMER_FRAME_HZ))
        if gap or on > 1:
            for k in range(act.shape[1]):
                act[:, k] = fill_short_negative_gaps(act[:, k], gap)
                act[:, k] = remove_short_positive_runs(act[:, k], on)
        return act

    def stno_for_slot(self, slot_probs: np.ndarray, slot_idx: int, n_samples: int) -> np.ndarray:
        """Per-target STNO (4, T_enc) for one Sortformer slot."""
        conditioning = slot_conditioning_from_probs(
            slot_probs, mask_mode=self.mask_mode, threshold=self.threshold,
            soft_gamma=self.soft_gamma, min_on_s=self.min_on_s,
            fill_gap_s=self.fill_gap_s)
        return stno_from_slot_activity(
            conditioning, slot_idx, n_samples, self.aligner)
