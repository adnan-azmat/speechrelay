"""Multi-session diarizer batching — the primitive for a many-user server.

The live core, including `Pipeline.transcribe`, uses this module because the
diarizer is the part that does *not* batch for free: one session's ASR already
puts all its speakers in one encoder pass, but each session runs its own
diarizer step. Sortformer's asynchronous
streaming mode keeps each batch row's speaker cache, FIFO and valid length
separate while the encoder forward runs once for the whole batch.

Measured effect: diarizer capacity **8 -> 16 sessions per worker**, with
probabilities matching the per-session path to 1e-6. It is *not* free scaling —
16 sessions cost 8.27x a batch-1 step, i.e. only ~1.93x throughput — so treat it
as a 2x, not as an N-x.

Two levels:

    BatchedSortformerStreamingStno   diarize a list of whole sessions in one go
    SortformerBatchScheduler         incremental: submit ready chunks per
                                     session, tick() runs one batched step

The scheduler deliberately leaves mel framing to the caller, because production
audio ingress already owns the streaming STFT boundary.
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Hashable, Optional, Sequence

import numpy as np
import torch

from dicon_serve.streaming.alignment import StnoAligner
from dicon_serve.streaming.diarizer import SORTFORMER_FRAME_HZ, resolve_sortformer_nemo


@dataclass
class _ReadyChunk:
    features: torch.Tensor
    feature_length: int
    output_frames: int
    left_offset: int
    right_offset: int


class BatchedSortformerStreamingStno:
    """Run independent audio sessions in one streaming Sortformer batch.

    `slot_probs_for_audios` accepts different durations and returns one unpadded
    `float32 (T_i, n_slots)` array per input, so session positions and cache
    lengths are allowed to differ within the batch.

    Defaults mirror `SortformerStreamingStno`; keep them in sync or the two
    paths will disagree.
    """

    def __init__(
        self,
        aligner: StnoAligner,
        device: str = "cpu",
        nemo_path: Optional[Path] = None,
        chunk_len: int = 12,
        chunk_left_context: int = 1,
        chunk_right_context: int = 4,
        fifo_len: int = 188,
        spkcache_len: int = 188,
        spkcache_update_period: int = 144,
    ):
        from nemo.collections.asr.models import SortformerEncLabelModel

        path = Path(nemo_path) if nemo_path else resolve_sortformer_nemo()
        self.model = SortformerEncLabelModel.restore_from(str(path), map_location=device)
        self.model.eval()
        # The NeMo path intended for real streams whose cache, FIFO and chunk
        # lengths differ within a batch. A runtime inference choice, not a
        # checkpoint change.
        self.model.async_streaming = True

        m = self.model.sortformer_modules
        m.chunk_len = int(chunk_len)
        m.chunk_left_context = int(chunk_left_context)
        m.chunk_right_context = int(chunk_right_context)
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
        self.wall_s = 0.0
        self.audio_s = 0.0
        self.step_times: list[float] = []

    @classmethod
    def from_loaded(cls, model, aligner: StnoAligner, device: str = "cpu"):
        """Wrap an already loaded/configured Sortformer without duplicating weights."""
        self = cls.__new__(cls)
        self.model = model.eval()
        self.model.async_streaming = True
        self.aligner = aligner
        self.device = device
        modules = model.sortformer_modules
        self.n_slots = int(modules.n_spk)
        self.subsampling = int(modules.subsampling_factor)
        self.wall_s = 0.0
        self.audio_s = 0.0
        self.step_times = []
        return self

    @property
    def algorithmic_latency_s(self) -> float:
        m = self.model.sortformer_modules
        return (m.chunk_len + m.chunk_right_context) / SORTFORMER_FRAME_HZ

    @torch.inference_mode()
    def slot_probs_for_audios(
        self, audios: Sequence[np.ndarray], sample_rate: Optional[int] = None
    ) -> list[np.ndarray]:
        """Causally diarize independent, possibly unequal-length sessions.

        The returned frame count for session i is `ceil(mel_length_i /
        subsampling)`; batch padding is never exposed to callers.
        """
        if not audios:
            return []
        sr = sample_rate or self.aligner.sample_rate
        expected_sr = int(self.model.preprocessor._cfg.sample_rate)
        if sr != expected_sr:
            raise ValueError(f"Sortformer expects {expected_sr} Hz audio, got {sr}")
        arrays = [np.ascontiguousarray(a, dtype=np.float32).reshape(-1) for a in audios]
        if any(len(a) == 0 for a in arrays):
            raise ValueError("Sortformer sessions must contain at least one audio sample")

        t0 = time.perf_counter()
        lengths = torch.tensor([len(a) for a in arrays], dtype=torch.long, device=self.device)
        signal = torch.zeros(
            (len(arrays), int(lengths.max())), dtype=torch.float32, device=self.device
        )
        for i, audio in enumerate(arrays):
            signal[i, : len(audio)] = torch.from_numpy(audio).to(self.device)

        feats, feat_lens = self.model.process_signal(
            audio_signal=signal, audio_signal_length=lengths
        )
        feats = feats[:, :, : int(feat_lens.max())]
        total = self._stream_over_features(feats, feat_lens)
        frame_lens = torch.div(
            feat_lens + self.subsampling - 1, self.subsampling, rounding_mode="floor"
        )
        result = [
            total[i, : int(frame_lens[i])].cpu().numpy().astype(np.float32)
            for i in range(len(arrays))
        ]
        self.wall_s += time.perf_counter() - t0
        self.audio_s += sum(len(a) / sr for a in arrays)
        return result

    @torch.inference_mode()
    def slot_probabilities_and_profiles(
        self, audio: np.ndarray, sample_rate: Optional[int] = None
    ) -> tuple[np.ndarray, dict[int, np.ndarray]]:
        """Return causal posteriors and final speaker-cache acoustic profiles.

        Profiles live in Sortformer's own 512-dimensional pre-encoder space and
        are weighted by the cache's slot posteriors.  They are intended for
        enrollment matching experiments; callers must still calibrate a lock
        policy before using them for admission.
        """
        probabilities, history = self.slot_probabilities_and_profile_history(
            audio, sample_rate=sample_rate
        )
        return probabilities, (history[-1][1] if history else {})

    @torch.inference_mode()
    def slot_probabilities_and_profile_history(
        self, audio: np.ndarray, sample_rate: Optional[int] = None
    ) -> tuple[np.ndarray, list[tuple[int, dict[int, np.ndarray]]]]:
        """Return posteriors and cache profiles after every causal model step."""
        sr = sample_rate or self.aligner.sample_rate
        expected_sr = int(self.model.preprocessor._cfg.sample_rate)
        if sr != expected_sr:
            raise ValueError(f"Sortformer expects {expected_sr} Hz audio, got {sr}")
        array = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        signal = torch.from_numpy(array).to(self.device).unsqueeze(0)
        length = torch.tensor([len(array)], dtype=torch.long, device=self.device)
        features, feature_lengths = self.model.process_signal(
            audio_signal=signal, audio_signal_length=length
        )
        total, _, history = self._stream_over_features_with_state(
            features[:, :, : int(feature_lengths.max())], feature_lengths, keep_profile_history=True
        )
        frames = (int(feature_lengths[0]) + self.subsampling - 1) // self.subsampling
        probabilities = total[0, :frames].cpu().numpy().astype(np.float32)
        return probabilities, history

    @torch.inference_mode()
    def slot_probabilities_after_prefill(
        self,
        prefill: np.ndarray,
        audio: np.ndarray,
        sample_rate: Optional[int] = None,
        prefill_chunk_len: int | None = None,
    ) -> tuple[np.ndarray, list[tuple[int, dict[int, np.ndarray]]]]:
        """Diarize ``audio`` from cache state built only from ``prefill``."""
        state = self.streaming_state_for_audio(
            prefill, sample_rate=sample_rate, chunk_len=prefill_chunk_len
        )
        # Match scheduler pack/split semantics: these are per-step scratch,
        # whereas cache/FIFO tensors are persistent session state.
        state.spk_perm = None
        state.fifo_preds = None
        array = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        signal = torch.from_numpy(array).to(self.device).unsqueeze(0)
        length = torch.tensor([len(array)], dtype=torch.long, device=self.device)
        features, feature_lengths = self.model.process_signal(
            audio_signal=signal, audio_signal_length=length
        )
        total, _, history = self._stream_over_features_with_state(
            features[:, :, : int(feature_lengths.max())],
            feature_lengths,
            keep_profile_history=True,
            initial_state=state,
        )
        frames = (int(feature_lengths[0]) + self.subsampling - 1) // self.subsampling
        return total[0, :frames].cpu().numpy().astype(np.float32), history

    @torch.inference_mode()
    def streaming_state_for_audio(
        self, audio: np.ndarray, sample_rate: Optional[int] = None, chunk_len: int | None = None
    ):
        """Build a fresh streaming state from enrollment/prefill audio."""
        state, _ = self.streaming_state_and_probabilities_for_audio(
            audio, sample_rate=sample_rate, chunk_len=chunk_len
        )
        return state

    @torch.inference_mode()
    def streaming_state_and_probabilities_for_audio(
        self,
        audio: np.ndarray,
        sample_rate: Optional[int] = None,
        chunk_len: int | None = None,
    ):
        """Build state once and return its emitted slot probabilities."""
        sr = sample_rate or self.aligner.sample_rate
        expected_sr = int(self.model.preprocessor._cfg.sample_rate)
        if sr != expected_sr:
            raise ValueError(f"Sortformer expects {expected_sr} Hz audio, got {sr}")
        array = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        if not len(array):
            raise ValueError("Sortformer prefill must contain audio")
        signal = torch.from_numpy(array).to(self.device).unsqueeze(0)
        length = torch.tensor([len(array)], dtype=torch.long, device=self.device)
        features, feature_lengths = self.model.process_signal(
            audio_signal=signal, audio_signal_length=length
        )
        with self._temporary_chunk_len(chunk_len):
            total, state, _ = self._stream_over_features_with_state(
                features[:, :, : int(feature_lengths.max())], feature_lengths
            )
        frames = (int(feature_lengths[0]) + self.subsampling - 1) // self.subsampling
        probabilities = total[0, :frames].cpu().numpy().astype(np.float32)
        return state, probabilities

    @contextmanager
    def _temporary_chunk_len(self, chunk_len: int | None):
        """Use a different cadence while building prefill state, then restore it.

        Enrollment is clean offline audio, so it may use the accuracy-gated
        wide cadence independently of the live 12-frame cadence. Live mixture
        inference always sees the restored configuration.
        """
        if chunk_len is None:
            yield
            return
        value = int(chunk_len)
        if value < 1:
            raise ValueError("prefill chunk length must be positive")
        modules = self.model.sortformer_modules
        previous = int(modules.chunk_len)
        if value == previous:
            yield
            return
        modules.chunk_len = value
        try:
            modules._check_streaming_parameters()
            yield
        finally:
            modules.chunk_len = previous
            modules._check_streaming_parameters()

    def _stream_over_features(self, feats: torch.Tensor, feat_lens: torch.Tensor) -> torch.Tensor:
        total, _, _ = self._stream_over_features_with_state(feats, feat_lens)
        return total

    def _stream_over_features_with_state(
        self,
        feats: torch.Tensor,
        feat_lens: torch.Tensor,
        *,
        keep_profile_history: bool = False,
        initial_state=None,
    ):
        m = self.model.sortformer_modules
        batch = feats.shape[0]
        state = (
            initial_state
            if initial_state is not None
            else m.init_streaming_state(batch_size=batch, async_streaming=True, device=self.device)
        )
        total = torch.zeros((batch, 0, self.n_slots), device=self.device)
        offset = torch.zeros((batch,), dtype=torch.long, device=self.device)
        loader = m.streaming_feat_loader(
            feat_seq=feats, feat_seq_length=feat_lens, feat_seq_offset=offset
        )
        self.step_times = []
        profile_history: list[tuple[int, dict[int, np.ndarray]]] = []
        for _, chunk_feat, chunk_lens, left_offset, right_offset in loader:
            t0 = time.perf_counter()
            state, total = self.model.forward_streaming_step(
                processed_signal=chunk_feat,
                processed_signal_length=chunk_lens,
                streaming_state=state,
                total_preds=total,
                left_offset=left_offset,
                right_offset=right_offset,
            )
            self.step_times.append(time.perf_counter() - t0)
            if keep_profile_history:
                profile_history.append((int(total.shape[1]), speaker_cache_profiles(state)))
        return total, state, profile_history

    @property
    def rtf_total(self) -> float:
        """Compute seconds over aggregate audio seconds across all sessions."""
        return self.wall_s / max(self.audio_s, 1e-9)


class SortformerBatchScheduler:
    """Collect one ready feature chunk per session and run batched diarization.

    Submit tensors shaped `(mel_frames, mel_bins)` with the offsets NeMo's
    `streaming_feat_loader` would produce. `tick()` drains at most one chunk per
    session and returns only the newly committed slot probabilities.

    Sessions may start at different times and advance independently: their async
    cache/FIFO states are packed only for the forward call and split again
    immediately after, so an idle session costs nothing that tick.
    """

    #: Diarizer and ASR run on different clocks — 12 diarizer frames is 0.96 s,
    #: the ASR chunk is 1.12 s. Recorded here so accidental lockstep scheduling
    #: is visible in review.
    asr_tick_seconds = 1.12

    _STATE_FIELDS = (
        "spkcache",
        "spkcache_lengths",
        "spkcache_preds",
        "fifo",
        "fifo_lengths",
        "mean_sil_emb",
        "n_sil_frames",
    )

    def __init__(self, diarizer: BatchedSortformerStreamingStno, max_batch_sessions: int = 16):
        self.diarizer = diarizer
        self.model = diarizer.model
        self.device = diarizer.device
        self._states: OrderedDict[Hashable, object] = OrderedDict()
        self._ready: dict[Hashable, deque[_ReadyChunk]] = {}
        self.max_batch_sessions = int(max_batch_sessions)
        self._cursor = 0
        # Retain a bounded diagnostic tail; lifetime metrics are O(1) counters.
        self.step_times: deque[tuple[int, float]] = deque(maxlen=4096)
        self.wall_s = 0.0
        self.worst_step_s = 0.0
        self.last_batch_sessions = 0
        self.batch_sessions_total = 0
        self.forward_steps = 0

    def reset_timing(self) -> None:
        self.step_times.clear()
        self.wall_s = 0.0
        self.worst_step_s = 0.0
        self.last_batch_sessions = 0
        self.batch_sessions_total = 0
        self.forward_steps = 0

    @property
    def batch_fill_ratio(self) -> float:
        capacity = self.forward_steps * self.max_batch_sessions
        return self.batch_sessions_total / capacity if capacity else 0.0

    @property
    def tick_seconds(self) -> float:
        return self.model.sortformer_modules.chunk_len / SORTFORMER_FRAME_HZ

    def add_session(self, session_id: Hashable) -> None:
        if session_id in self._states:
            raise KeyError(f"duplicate Sortformer session {session_id!r}")
        m = self.model.sortformer_modules
        self._states[session_id] = m.init_streaming_state(
            batch_size=1, async_streaming=True, device=self.device
        )
        self._ready[session_id] = deque()

    def remove_session(self, session_id: Hashable) -> None:
        del self._states[session_id]
        del self._ready[session_id]

    def submit_features(
        self,
        session_id: Hashable,
        features: torch.Tensor,
        feature_length: int,
        output_frames: int,
        *,
        left_offset: int,
        right_offset: int,
    ) -> None:
        """Queue a defensive copy of one already-framed streaming window."""
        features = torch.as_tensor(features, dtype=torch.float32, device=self.device).clone()
        if not bool(torch.isfinite(features).all()):
            raise ValueError("features must contain only finite values")
        self.submit_owned_features(
            session_id,
            features,
            feature_length,
            output_frames,
            left_offset=left_offset,
            right_offset=right_offset,
        )

    def submit_owned_features(
        self,
        session_id: Hashable,
        features: torch.Tensor,
        feature_length: int,
        output_frames: int,
        *,
        left_offset: int,
        right_offset: int,
    ) -> None:
        """Queue a tensor whose ownership is transferred by the caller.

        The caller must neither mutate nor reuse ``features`` after this call.
        This is intended for the sole model owner, which creates a fresh
        streaming window and consumes it in the immediately following tick.
        """
        if session_id not in self._states:
            raise KeyError(f"unknown Sortformer session {session_id!r}")
        if not (
            isinstance(features, torch.Tensor)
            and features.dtype == torch.float32
            and features.device == torch.device(self.device)
        ):
            raise ValueError("owned features must already be float32 on the scheduler device")
        if features.ndim != 2:
            raise ValueError(f"features must be (mel_frames, mel_bins), got {features.shape}")
        if not 0 <= feature_length <= features.shape[0]:
            raise ValueError(f"invalid feature_length {feature_length} for {features.shape}")
        if output_frames < 0:
            raise ValueError("output_frames must be non-negative")
        max_output = (feature_length + self.diarizer.subsampling - 1) // self.diarizer.subsampling
        if output_frames > max_output:
            raise ValueError(
                f"output_frames {output_frames} exceeds the window maximum {max_output}"
            )
        self._ready[session_id].append(
            _ReadyChunk(
                features,
                int(feature_length),
                int(output_frames),
                int(left_offset),
                int(right_offset),
            )
        )

    @property
    def ready_sessions(self) -> tuple[Hashable, ...]:
        return tuple(sid for sid in self._states if self._ready[sid])

    @torch.inference_mode()
    def tick(self) -> dict[Hashable, np.ndarray]:
        """Drain at most one ready chunk from every active session."""
        groups: OrderedDict[tuple, list] = OrderedDict()
        session_ids = list(self._states)
        start = self._cursor % max(len(session_ids), 1)
        selected = 0
        last_selected = start - 1
        for offset in range(len(session_ids)):
            index = (start + offset) % len(session_ids)
            sid = session_ids[index]
            if self._ready[sid]:
                chunk = self._ready[sid][0]
                # Group by physical width as well as by offsets. NeMo's
                # streaming_update_async derives max_chunk_len from the BATCHED
                # tensor's width, not from each row's valid length, so padding a
                # narrow window up to a wider peer can make it pop more FIFO
                # history than it would alone. Same-width rows are unaffected.
                key = (chunk.left_offset, chunk.right_offset, chunk.features.shape[0])
                groups.setdefault(key, []).append((sid, chunk))
                selected += 1
                last_selected = index
                if selected >= self.max_batch_sessions:
                    break
        self._cursor = ((last_selected + 1) if selected else (start + 1)) % max(len(session_ids), 1)

        emitted: dict[Hashable, np.ndarray] = {}
        for (left_offset, right_offset, _width), items in groups.items():
            session_ids = [sid for sid, _ in items]
            chunks = [chunk for _, chunk in items]
            width = max(c.features.shape[0] for c in chunks)
            feat_dim = chunks[0].features.shape[1]
            batch = torch.zeros((len(chunks), width, feat_dim), device=self.device)
            for i, chunk in enumerate(chunks):
                if chunk.features.shape[1] != feat_dim:
                    raise ValueError("all ready chunks must use the same mel feature dimension")
                batch[i, : chunk.features.shape[0]] = chunk.features
            lengths = torch.tensor(
                [c.feature_length for c in chunks], dtype=torch.long, device=self.device
            )
            state = self._pack_states(session_ids)
            total = torch.zeros((len(chunks), 0, self.diarizer.n_slots), device=self.device)
            t0 = time.perf_counter()
            state, preds = self.model.forward_streaming_step(
                processed_signal=batch,
                processed_signal_length=lengths,
                streaming_state=state,
                total_preds=total,
                left_offset=left_offset,
                right_offset=right_offset,
            )
            step_s = time.perf_counter() - t0
            self.step_times.append((len(chunks), step_s))
            self.wall_s += step_s
            self.worst_step_s = max(self.worst_step_s, step_s)
            self.last_batch_sessions = len(chunks)
            self.batch_sessions_total += len(chunks)
            self.forward_steps += 1
            self._split_states(session_ids, state)
            for i, (sid, chunk) in enumerate(items):
                emitted[sid] = (
                    preds[i, : chunk.output_frames].cpu().numpy().astype(np.float32, copy=False)
                )
                popped = self._ready[sid].popleft()
                if popped is not chunk:
                    raise RuntimeError("Sortformer ready queue changed during a model forward")
        return emitted

    def _pack_states(self, session_ids: Sequence[Hashable]):
        m = self.model.sortformer_modules
        packed = m.init_streaming_state(
            batch_size=len(session_ids), async_streaming=True, device=self.device
        )
        states = [self._states[sid] for sid in session_ids]
        for field in self._STATE_FIELDS:
            values = [getattr(state, field, None) for state in states]
            if all(value is None for value in values):
                setattr(packed, field, None)
            elif any(value is None for value in values):
                raise RuntimeError(f"inconsistent per-session Sortformer state field {field}")
            else:
                setattr(packed, field, torch.cat(values, dim=0))
        packed.spk_perm = None  # async inference never speaker-permutes cache entries
        # NeMo recreates fifo_preds as per-step scratch. Persisting it makes a
        # new session (None) impossible to batch with an ongoing one (tensor).
        packed.fifo_preds = None
        return packed

    def _split_states(self, session_ids: Sequence[Hashable], packed) -> None:
        for i, sid in enumerate(session_ids):
            state = self._states[sid]
            for field in self._STATE_FIELDS:
                value = getattr(packed, field, None)
                setattr(state, field, None if value is None else value[i : i + 1])
            state.spk_perm = None
            state.fifo_preds = None

    def snapshot_session_state(self, session_id: Hashable) -> dict[str, torch.Tensor | None]:
        """Copy persistent prefill state for safe reuse by a future session."""
        if session_id not in self._states:
            raise KeyError(f"unknown Sortformer session {session_id!r}")
        if self._ready[session_id]:
            raise RuntimeError("cannot snapshot a session with queued diarizer work")
        state = self._states[session_id]
        return {
            field: (None if getattr(state, field, None) is None else getattr(state, field).clone())
            for field in self._STATE_FIELDS
        }

    def restore_session_state(
        self, session_id: Hashable, snapshot: dict[str, torch.Tensor | None]
    ) -> None:
        """Install a private copy of a previously snapshotted prefill state."""
        if session_id not in self._states:
            raise KeyError(f"unknown Sortformer session {session_id!r}")
        if self._ready[session_id]:
            raise RuntimeError("cannot restore a session with queued diarizer work")
        missing = set(self._STATE_FIELDS) - set(snapshot)
        extra = set(snapshot) - set(self._STATE_FIELDS)
        if missing or extra:
            raise ValueError(
                f"invalid Sortformer snapshot fields; missing={sorted(missing)}, "
                f"extra={sorted(extra)}"
            )
        state = self._states[session_id]
        for field in self._STATE_FIELDS:
            value = snapshot[field]
            setattr(state, field, None if value is None else value.clone())
        state.spk_perm = None
        state.fifo_preds = None

    def prime_session_audio(
        self, session_id: Hashable, audio: np.ndarray, *, chunk_len: int | None = None
    ) -> int:
        """Prefill an unused session and return its dominant arrival-order slot."""
        if session_id not in self._states:
            raise KeyError(f"unknown Sortformer session {session_id!r}")
        if self._ready[session_id]:
            raise RuntimeError("cannot prefill a session with queued diarizer work")
        packed, probabilities = self.diarizer.streaming_state_and_probabilities_for_audio(
            audio, chunk_len=chunk_len
        )
        self._split_states([session_id], packed)
        return int(np.argmax(probabilities.sum(axis=0)))


def speaker_cache_profiles(state, batch_index: int = 0) -> dict[int, np.ndarray]:
    """L2-normalized per-slot centroids from cache plus recent FIFO frames."""
    cache_length = int(state.spkcache_lengths[batch_index])
    fifo_length = int(state.fifo_lengths[batch_index])
    embeddings = []
    probabilities = []
    if cache_length > 0 and state.spkcache_preds is not None:
        embeddings.append(state.spkcache[batch_index, :cache_length].float())
        probabilities.append(state.spkcache_preds[batch_index, :cache_length].float())
    if fifo_length > 0 and state.fifo_preds is not None:
        embeddings.append(state.fifo[batch_index, :fifo_length].float())
        probabilities.append(state.fifo_preds[batch_index, :fifo_length].float())
    if not embeddings:
        return {}
    embeddings = torch.cat(embeddings)
    probabilities = torch.cat(probabilities).clamp(0, 1)
    if embeddings.ndim != 2 or probabilities.ndim != 2:
        return {}
    profiles: dict[int, np.ndarray] = {}
    for slot in range(probabilities.shape[1]):
        others = torch.cat((probabilities[:, :slot], probabilities[:, slot + 1 :]), dim=1)
        other = (
            others.max(dim=1).values
            if others.shape[1]
            else torch.zeros_like(probabilities[:, slot])
        )
        weights = probabilities[:, slot] * (1.0 - other)
        if float(weights.sum()) < 1.0:
            continue
        centroid = (embeddings * weights[:, None]).sum(dim=0) / weights.sum()
        norm = torch.linalg.vector_norm(centroid)
        if bool(torch.isfinite(centroid).all()) and float(norm) > 0:
            profiles[slot] = (centroid / norm).cpu().numpy().astype(np.float32)
    return profiles
