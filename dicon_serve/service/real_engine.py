"""Incremental model engine with independent Sortformer and ASR clocks."""

from __future__ import annotations

import hashlib
import math
import time
from collections import OrderedDict, deque
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

import numpy as np
import torch

from dicon_serve.pipeline import Pipeline, PipelineConfig
from dicon_serve.service.engine import AudioWork, EngineEvent
from dicon_serve.service.protocol import Mode
from dicon_serve.service.session import Session
from dicon_serve.service.speaker import SpeakerCountSelector
from dicon_serve.service.target_evidence import (
    DEFAULT_MIN_EVIDENCE_SECONDS,
    THRESHOLD,
    required_frames,
    update_activity_window,
)
from dicon_serve.streaming.asr import _cfg_value
from dicon_serve.streaming.asr_batch import AsrBatchScheduler, AsrWork, RowRef
from dicon_serve.streaming.diarizer import (
    SORTFORMER_FRAME_HZ,
    derive_stno_from_activity,
    slot_conditioning_from_probs,
)
from dicon_serve.streaming.diarizer_batch import (
    BatchedSortformerStreamingStno,
    SortformerBatchScheduler,
)
from dicon_serve.streaming.timeline import FloatAudioRing, ProbabilityRing


@dataclass(frozen=True)
class RealEngineConfig:
    pipeline: PipelineConfig
    max_sortformer_sessions: int = 4
    max_asr_rows: int = 16
    max_asr_batch_rows: int = 2
    slot_min_evidence_frames: int = 13
    slot_preroll_frames: int = 25
    target_min_evidence_seconds: float = DEFAULT_MIN_EVIDENCE_SECONDS
    target_prefill_seconds: float = 12.0
    target_prefill_gap_seconds: float = 1.0
    # Clean, full-length enrollment is processed in one wide step. Live
    # mixture cadence remains 12; short enrollments retain that conservative
    # cadence because only the 12-second wide-state profile is accuracy gated.
    target_prefill_chunk_frames: int = 192
    target_replay_seconds: float = 10.0
    # Exact-PCM cache for deployments that repeatedly enroll the same known
    # speakers. Disabled by default because cached voice state is a deliberate
    # memory/privacy trade rather than a universally safe serving assumption.
    enrollment_cache_entries: int = 0

    def __post_init__(self) -> None:
        if self.enrollment_cache_entries < 0:
            raise ValueError("enrollment_cache_entries cannot be negative")
        if self.target_prefill_seconds <= 0 or self.target_prefill_gap_seconds < 0:
            raise ValueError("target prefill seconds must be positive and gap non-negative")
        if self.target_prefill_chunk_frames < 1:
            raise ValueError("target_prefill_chunk_frames must be positive")


@dataclass
class _Transcript:
    row: RowRef
    mel_index: int
    frame_cursor: int
    words: list = field(default_factory=list)
    started: bool = False
    revision: int = 0
    # Partials are append-only deltas. `published_words` is how many committed
    # words the client already holds, so a partial carries only what is new
    # rather than the whole transcript so far; `open_word` is the single
    # replaceable in-flight word.
    published_words: int = 0
    open_word: str = ""
    time_origin_seconds: float = 0.0

    def commit(self, words: Sequence, open_word: str) -> dict | None:
        """Append committed words; return the partial delta to publish.

        Returns ``None`` when the visible text did not change, so a step that
        decoded nothing costs no event. The returned payload is bounded by one
        step's output regardless of how long the session has been running.
        """
        self.words.extend(words)
        if not words and open_word == self.open_word:
            return None
        self.revision += 1
        delta = {
            "revision": self.revision,
            "stable_prefix_words": self.published_words,
            "appended": [word.word for word in words],
            "open_word": open_word,
        }
        self.published_words = len(self.words)
        self.open_word = open_word
        return delta


@dataclass
class _LiveState:
    session_id: str
    generation: int
    mode: Mode
    selector: SpeakerCountSelector
    audio: FloatAudioRing = field(default_factory=FloatAudioRing)
    probabilities: ProbabilityRing = field(default_factory=ProbabilityRing)
    diar_mel_offset: int = 0
    diar_next_mel: int = 0
    diar_pending_end: int | None = None
    diar_final: bool = False
    diar_done: bool = False
    # Samples the client sent. `audio.end` also counts the silence appended at
    # the end of the stream, which is never reported or billed as audio.
    received: int = 0
    rows: dict[int, _Transcript] = field(default_factory=dict)
    enrollment_audio: np.ndarray | None = None
    enrollment_state: tuple | None = None
    target_slot: int | None = None
    target_activity: deque[bool] = field(default_factory=deque)
    target_confirmed: bool = False


@dataclass(frozen=True)
class _CachedEnrollment:
    asr_state: tuple
    sortformer_state: dict[str, torch.Tensor | None]
    target_slot: int
    bytes: int


class RealStreamingEngine:
    """Sole mutable model owner, called only by ``service.Scheduler``."""

    def __init__(
        self, config: RealEngineConfig, *, pipeline: Pipeline | None = None, diarizer=None
    ):
        self.config = config
        self.pipeline = pipeline or Pipeline(config.pipeline)
        self._final_padding_samples = math.ceil(self.pipeline.algorithmic_latency_s * 16_000)
        if diarizer is None:
            batched = BatchedSortformerStreamingStno.from_loaded(
                self.pipeline.diarizer.model, self.pipeline.aligner, config.pipeline.device
            )
            diarizer = SortformerBatchScheduler(
                batched, max_batch_sessions=config.max_sortformer_sessions
            )
        self.diarizer = diarizer
        self.asr = AsrBatchScheduler(
            self.pipeline.model,
            att_context_size=config.pipeline.att_context,
            device=config.pipeline.device,
            max_batch_rows=config.max_asr_batch_rows,
        )
        self.sessions: dict[str, _LiveState] = {}
        self._generation = 0
        self._process_wall_s = 0.0
        self._audio_s = 0.0
        self._max_audio_buffer_samples = 0
        self._max_probability_buffer_frames = 0
        # Enrollment setup blocks this sole model owner, so it is reported as
        # its two independently sliceable halves rather than one opaque number.
        self._enroll_phase_s = {"asr_memory": 0.0, "sortformer_prefill": 0.0}
        self._enroll_worst_s = {"asr_memory": 0.0, "sortformer_prefill": 0.0}
        self._enrollment_cache: OrderedDict[bytes, _CachedEnrollment] = OrderedDict()
        self._enrollment_cache_hits = 0
        self._enrollment_cache_misses = 0

    def metadata(self) -> dict:
        runtime = _public_metadata(self.pipeline.describe())
        return {
            "backend": "pytorch",
            "asr": "SE-DiCoN-en",
            "diarizer": "diar_streaming_sortformer_4spk-v2.1",
            "speaker_matching": "Sortformer arrival-order cache prefilled by enrollment",
            "precision": "fp32 Sortformer; per-channel dynamic int8 ASR/enrollment",
            "algorithmic_latency_seconds": self.pipeline.algorithmic_latency_s,
            "max_asr_batch_rows": self.config.max_asr_batch_rows,
            "enrollment_cache_entries": self.config.enrollment_cache_entries,
            "target_prefill_seconds": self.config.target_prefill_seconds,
            "target_prefill_gap_seconds": self.config.target_prefill_gap_seconds,
            "target_prefill_chunk_frames": self.config.target_prefill_chunk_frames,
            "config": runtime,
        }

    @torch.inference_mode()
    def warmup(self) -> None:
        # Exercise both model families before readiness. The deterministic
        # probe is never attached to a user session and timings are cleared so
        # runtime RTF starts at the first real sample.
        samples = 2 * 16_000
        phase = np.arange(samples, dtype=np.float32) / 16_000
        probe = (0.01 * np.sin(2 * np.pi * 220 * phase)).astype(np.float32)
        self.diarizer.diarizer.slot_probs_for_audios([probe])
        self.diarizer.add_session("__warmup_prefill__")
        self.diarizer.prime_session_audio(
            "__warmup_prefill__",
            np.concatenate((probe, np.zeros(16_000, np.float32))),
            chunk_len=self.config.target_prefill_chunk_frames,
        )
        self.diarizer.remove_session("__warmup_prefill__")

        self.pipeline.streamer.set_enrollments([probe])
        enrollment = self.pipeline.streamer._enroll_state
        self.pipeline.streamer._enroll_state = None
        self.pipeline.model.clear_enrollment_memory()
        signal = torch.from_numpy(probe).unsqueeze(0).to(self.pipeline.cfg.device)
        length = torch.tensor([samples], device=self.pipeline.cfg.device)
        mel, mel_len = self.pipeline.model.preprocessor(input_signal=signal, length=length)
        pre = _cfg_value(self.asr.model.encoder.streaming_cfg.pre_encode_cache_size)
        value = torch.cat([mel.new_zeros(1, mel.shape[1], pre), mel], dim=-1)[0]
        valid = int(mel_len[0]) + pre
        width = math.ceil(valid / self.pipeline.aligner.subsampling_factor) + 4
        stno = torch.zeros(4, width)
        stno[0] = 1.0
        row = RowRef("__warmup__", 0, 0)
        self.asr.add_row(row, enrollment=enrollment)
        self.asr.submit_owned(AsrWork(row, value, valid, stno, 2.0, final=True))
        self.asr.tick()
        self.diarizer.reset_timing()
        self.diarizer.diarizer.step_times.clear()
        self.asr.reset_timing()

    @torch.inference_mode()
    def open(self, session: Session) -> None:
        self._generation += 1
        state = _LiveState(
            session.session_id,
            self._generation,
            session.mode,
            SpeakerCountSelector(
                session.expected_num_speakers,
                min_evidence_frames=self.config.slot_min_evidence_frames,
            ),
        )
        self.sessions[session.session_id] = state
        session.backend_state = state.generation
        self.diarizer.add_session(session.session_id)

    @torch.inference_mode()
    def enroll(self, session: Session, audio: np.ndarray) -> None:
        state = self._state(session.session_id)
        state.enrollment_audio = np.ascontiguousarray(audio, dtype=np.float32)
        cache_key = None
        if self.config.enrollment_cache_entries:
            cache_key = hashlib.sha256(state.enrollment_audio.view(np.uint8)).digest()
            cached = self._enrollment_cache.get(cache_key)
            if cached is not None:
                self._enrollment_cache.move_to_end(cache_key)
                self._enrollment_cache_hits += 1
                self._enroll_phase_s["asr_memory"] = 0.0
                self._enroll_phase_s["sortformer_prefill"] = 0.0
                state.enrollment_state = cached.asr_state
                self.diarizer.restore_session_state(state.session_id, cached.sortformer_state)
                state.target_slot = cached.target_slot
                state.enrollment_audio = None
                return
            self._enrollment_cache_misses += 1
        with self._enroll_phase("asr_memory"):
            self.pipeline.streamer.set_enrollments([state.enrollment_audio])
            state.enrollment_state = self.pipeline.streamer._enroll_state
            self.pipeline.streamer._enroll_state = None
            self.pipeline.model.clear_enrollment_memory()
        samples = int(self.config.target_prefill_seconds * 16_000)
        enrollment = state.enrollment_audio[:samples]
        prefill_chunk_len = (
            self.config.target_prefill_chunk_frames if len(enrollment) >= samples else None
        )
        gap = np.zeros(int(self.config.target_prefill_gap_seconds * 16_000), dtype=np.float32)
        with self._enroll_phase("sortformer_prefill"):
            state.target_slot = self.diarizer.prime_session_audio(
                state.session_id, np.concatenate((enrollment, gap)), chunk_len=prefill_chunk_len
            )
        if cache_key is not None:
            snapshot = self.diarizer.snapshot_session_state(state.session_id)
            self._enrollment_cache[cache_key] = _CachedEnrollment(
                state.enrollment_state,
                snapshot,
                state.target_slot,
                _state_nbytes(state.enrollment_state) + _state_nbytes(snapshot),
            )
            self._enrollment_cache.move_to_end(cache_key)
            while len(self._enrollment_cache) > self.config.enrollment_cache_entries:
                self._enrollment_cache.popitem(last=False)
        state.enrollment_audio = None

    @contextmanager
    def _enroll_phase(self, name: str):
        started = time.perf_counter()
        try:
            yield
        finally:
            elapsed = time.perf_counter() - started
            self._enroll_phase_s[name] = elapsed
            self._enroll_worst_s[name] = max(self._enroll_worst_s[name], elapsed)

    @torch.inference_mode()
    def process(self, work: Sequence[AudioWork]) -> dict[str, list[EngineEvent]]:
        started = time.perf_counter()
        # Audio and trim offsets stay fixed until the catch-up loop finishes.
        # Reuse each model's preprocessing within this owner call; the two
        # models intentionally retain separate caches because their feature
        # configurations are unrelated.
        diar_features: dict[str, tuple[torch.Tensor, int]] = {}
        # A prior bounded catch-up may leave ready work for a session that has
        # no new transport chunk in this cohort. Model clocks may advance that
        # session too, so every live owner needs an event bucket.
        events = {session_id: [] for session_id in self.sessions}
        for item in work:
            state = self._state(item.session_id)
            if state.diar_final:
                # Nothing follows the end of the stream but its padding.
                continue
            state.audio.append(item.audio)
            state.received = state.audio.end
            if item.final and state.audio.end:
                # #233: without this, the last chunk is decoded with no right
                # context, and a stream that ends mid-speech loses its last one
                # or two words (measured in Slurm job 13970). Silence as long
                # as both models' lookahead gives the tail the context every
                # earlier word had.
                state.audio.append(np.zeros(self._final_padding_samples, dtype=np.float32))
            self._max_audio_buffer_samples = max(
                self._max_audio_buffer_samples, state.audio.end - state.audio.start
            )
            state.diar_final |= item.final

        # A bounded number of catch-up rounds prevents a burst/file session
        # from monopolizing the owner. Final flushes are allowed to complete.
        final_sessions = {item.session_id for item in work if item.final}
        limit = 10_000 if final_sessions else 4
        exhausted = True
        for _ in range(limit):
            diar_progress = self._diarizer_round(events, diar_features)
            # Aligned speaker rows reuse a window within this ASR round. Rows
            # advance after tick(), so retaining old windows across a long
            # final flush would only grow memory without producing cache hits.
            asr_progress = self._asr_round(events, {})
            if not diar_progress and not asr_progress:
                exhausted = False
                break
        incomplete = [
            session_id
            for session_id in final_sessions
            if not self._state(session_id).diar_done or self._state(session_id).rows
        ]
        cause = "exceeded the safety limit" if exhausted else "stalled without progress"
        for session_id in incomplete:
            # No progress while incomplete violates the final-state machine:
            # diarization must consume a window or mark done, then each ASR row
            # must consume audio or take the exact-boundary finalizer. The
            # shared safety limit is different: valid backlog and row fairness
            # can exhaust it, so neither condition proves the owner is corrupt.
            state = self._state(session_id)
            events[session_id].extend(
                (
                    EngineEvent(
                        "error",
                        {
                            "code": "internal",
                            "message": f"final flush {cause}",
                            "retryable": False,
                        },
                    ),
                    EngineEvent(
                        "completed",
                        {
                            "audio_seconds": state.received / 16_000,
                            "reason": "failed",
                        },
                    ),
                )
            )
            self.diarizer.remove_session(session_id)
            self.asr.remove_session(session_id, state.generation)
            state.enrollment_audio = None
            state.enrollment_state = None
        for state in list(self.sessions.values()):
            if any(event.kind == "completed" for event in events[state.session_id]):
                self.sessions.pop(state.session_id, None)
                continue
            self._finish_if_ready(state, events[state.session_id])
            self._trim(state)
            if any(event.kind == "completed" for event in events[state.session_id]):
                self.sessions.pop(state.session_id, None)
        self._process_wall_s += time.perf_counter() - started
        self._audio_s += sum(len(item.audio) / 16_000 for item in work)
        return events

    def metrics(self) -> dict[str, float]:
        diar_wall = self.diarizer.wall_s
        asr_encoder = self.asr.encoder_wall_s
        asr_decoder = self.asr.decoder_wall_s
        model_wall = diar_wall + asr_encoder + asr_decoder
        audio = max(self._audio_s, 1e-9)
        return {
            "engine_sessions": float(len(self.sessions)),
            "engine_asr_rows": float(len(self.asr._rows)),
            "sortformer_last_batch": float(self.diarizer.last_batch_sessions),
            "asr_last_batch_rows": float(self.asr.last_batch_rows),
            "sortformer_batch_fill_ratio": float(self.diarizer.batch_fill_ratio),
            # Fill is measured against the per-forward ceiling, not the
            # admission budget: `max_asr_rows` rows may be resident while only
            # `max_asr_batch_rows` of them can share one encoder pass.
            "asr_batch_fill_ratio": float(self.asr.batch_fill_ratio),
            "sortformer_compute_rtf": diar_wall / audio,
            "asr_encoder_compute_rtf": asr_encoder / audio,
            "asr_decoder_compute_rtf": asr_decoder / audio,
            "asr_compute_rtf": (asr_encoder + asr_decoder) / audio,
            "engine_compute_rtf": self._process_wall_s / audio,
            # Preprocessors, feature/mask construction, cache packing and
            # scheduler bookkeeping execute serially around the timed model
            # calls. Exposing the residual prevents that work from being
            # incorrectly attributed to either network during profiling.
            "engine_non_model_rtf": max(0.0, self._process_wall_s - model_wall) / audio,
            "sortformer_worst_step_seconds": self.diarizer.worst_step_s,
            "asr_worst_step_seconds": (
                self.asr.encoder_worst_step_s + self.asr.decoder_worst_step_s
            ),
            "engine_peak_audio_buffer_seconds": (self._max_audio_buffer_samples / 16_000),
            "engine_peak_probability_buffer_frames": float(self._max_probability_buffer_frames),
            "enrollment_asr_memory_seconds": self._enroll_phase_s["asr_memory"],
            "enrollment_sortformer_prefill_seconds": (self._enroll_phase_s["sortformer_prefill"]),
            "enrollment_asr_memory_worst_seconds": self._enroll_worst_s["asr_memory"],
            "enrollment_sortformer_prefill_worst_seconds": (
                self._enroll_worst_s["sortformer_prefill"]
            ),
            "enrollment_cache_entries": float(len(self._enrollment_cache)),
            "enrollment_cache_bytes": float(
                sum(entry.bytes for entry in self._enrollment_cache.values())
            ),
            "enrollment_cache_hits": float(self._enrollment_cache_hits),
            "enrollment_cache_misses": float(self._enrollment_cache_misses),
        }

    def cancel(self, session_id: str) -> None:
        state = self.sessions.pop(session_id, None)
        if state is None:
            return
        self.diarizer.remove_session(session_id)
        self.asr.remove_session(session_id, state.generation)
        state.enrollment_audio = None
        state.enrollment_state = None

    def close(self) -> None:
        for session_id in list(self.sessions):
            self.cancel(session_id)
        self.pipeline.model.clear_stno()
        self.pipeline.model.clear_enrollment_memory()
        self._enrollment_cache.clear()

    # --------------------------------------------------------------- diarizer

    def _diarizer_round(
        self,
        events: dict[str, list[EngineEvent]],
        feature_cache: dict[str, tuple[torch.Tensor, int]] | None = None,
    ) -> bool:
        for state in self.sessions.values():
            if state.diar_final and state.audio.end == 0:
                state.diar_done = True
        candidates = [
            state
            for state in self.sessions.values()
            if not state.diar_done and state.diar_pending_end is None
        ]
        if not candidates and not self.diarizer.ready_sessions:
            return False
        features = self._diar_features(candidates, feature_cache) if candidates else []
        modules = self.diarizer.model.sortformer_modules
        sub = self.diarizer.diarizer.subsampling
        chunk_mel = modules.chunk_len * sub
        right_mel = modules.chunk_right_context * sub
        left_mel = modules.chunk_left_context * sub
        for index, state in enumerate(candidates):
            feat, local_length = features[index]
            feat_end = state.diar_mel_offset + local_length
            start = state.diar_next_mel
            end = min(start + chunk_mel, feat_end)
            if end <= start:
                if state.diar_final:
                    state.diar_done = True
                continue
            if not state.diar_final and start + chunk_mel + right_mel > feat_end - 4:
                continue
            left = min(left_mel, start)
            right = min(right_mel, feat_end - end)
            lo = start - left - state.diar_mel_offset
            hi = end + right - state.diar_mel_offset
            if lo < 0:
                raise RuntimeError("diarizer audio ring was trimmed before a required frame")
            window = feat[:, lo:hi].transpose(0, 1).contiguous()
            output_frames = math.ceil((end - start) / sub)
            self.diarizer.submit_owned_features(
                state.session_id,
                window,
                window.shape[0],
                output_frames,
                left_offset=left,
                right_offset=right,
            )
            state.diar_pending_end = end
        emitted = self.diarizer.tick()
        for session_id, probabilities in emitted.items():
            state = self._state(session_id)
            if state.diar_pending_end is None:
                raise RuntimeError("Sortformer emitted without a pending window")
            state.diar_next_mel = state.diar_pending_end
            state.diar_pending_end = None
            begin, _ = state.probabilities.append(probabilities)
            self._max_probability_buffer_frames = max(
                self._max_probability_buffer_frames,
                state.probabilities.end - state.probabilities.start,
            )
            self._on_probabilities(state, begin, probabilities, events[session_id])
        return bool(emitted)

    def _diar_features(
        self,
        states: list[_LiveState],
        cache: dict[str, tuple[torch.Tensor, int]] | None = None,
    ) -> list[tuple[torch.Tensor, int]]:
        missing = (
            states
            if cache is None
            else [state for state in states if state.session_id not in cache]
        )
        if not missing:
            return [cache[state.session_id] for state in states]
        arrays = [
            state.audio.slice(
                state.diar_mel_offset * self.pipeline.aligner.hop_samples, state.audio.end
            )
            for state in missing
        ]
        lengths = torch.tensor(
            [len(audio) for audio in arrays], dtype=torch.long, device=self.pipeline.cfg.device
        )
        width = int(lengths.max())
        signal = torch.zeros(
            len(arrays), width, dtype=torch.float32, device=self.pipeline.cfg.device
        )
        for index, audio in enumerate(arrays):
            signal[index, : len(audio)] = torch.from_numpy(audio).to(self.pipeline.cfg.device)
        feats, feat_lens = self.diarizer.model.process_signal(
            audio_signal=signal, audio_signal_length=lengths
        )
        prepared = [
            (feats[index, :, : int(feat_lens[index])], int(feat_lens[index]))
            for index in range(len(missing))
        ]
        if cache is None:
            return prepared
        cache.update(
            (state.session_id, value) for state, value in zip(missing, prepared, strict=False)
        )
        return [cache[state.session_id] for state in states]

    def _on_probabilities(
        self, state: _LiveState, begin: int, probabilities: np.ndarray, events: list[EngineEvent]
    ) -> None:
        selected = set(state.selector.update(probabilities))
        if state.mode is Mode.MT:
            self._sync_mt_rows(state, selected, events)
        else:
            self._update_prefilled_target(state, probabilities, events)

    # ------------------------------------------------------------- row policy

    def _sync_mt_rows(
        self, state: _LiveState, selected: set[int], events: list[EngineEvent]
    ) -> None:
        for slot in set(state.rows) - selected:
            transcript = state.rows[slot]
            # Selection may replace a quiet early slot. Finalize its published
            # text before releasing the row so the replacement can use the
            # fixed-count budget without revising committed words.
            if transcript.words:
                committed = " ".join(word.word for word in transcript.words)
                events.append(
                    EngineEvent(
                        "final",
                        {
                            "speaker": f"speaker_{slot}",
                            "text": committed,
                            "start_s": 0.0,
                            "end_s": state.received / 16_000,
                            "target_confidence": None,
                            "_words": list(transcript.words),
                        },
                    )
                )
            self.asr.remove_row(transcript.row)
            del state.rows[slot]
            events.append(
                EngineEvent(
                    "speaker", {"slot": slot, "speaker": f"speaker_{slot}", "status": "suppressed"}
                )
            )
        limit = 4 if state.selector.expected == "auto" else int(state.selector.expected)
        for slot in sorted(selected):
            if slot not in state.rows and len(state.rows) < limit:
                start = max(
                    state.probabilities.start,
                    state.probabilities.end - self.config.slot_preroll_frames,
                )
                self._add_row(state, slot, start, enrollment=None)
                events.append(
                    EngineEvent(
                        "speaker",
                        {"slot": slot, "speaker": f"speaker_{slot}", "status": "admitted"},
                    )
                )

    def _update_prefilled_target(
        self, state: _LiveState, probabilities: np.ndarray, events: list[EngineEvent]
    ) -> None:
        if state.target_slot is None or state.target_confirmed:
            return
        minimum = required_frames(self.config.target_min_evidence_seconds)
        # Require evidence within a bounded two-second window. This retains
        # ordinary short pauses but cannot accumulate sparse leakage forever in
        # a long target-absent stream.
        if not update_activity_window(
            state.target_activity, probabilities[:, state.target_slot] >= THRESHOLD, minimum
        ):
            return
        state.target_confirmed = True
        replay = int(self.config.target_replay_seconds * SORTFORMER_FRAME_HZ)
        start = max(state.probabilities.start, state.probabilities.end - replay)
        self._add_row(state, state.target_slot, start, enrollment=state.enrollment_state)
        state.enrollment_state = None  # the ASR row now owns these tensors
        events.append(
            EngineEvent(
                "speaker",
                {
                    "slot": state.target_slot,
                    "speaker": "target",
                    "status": "target_locked",
                    "confidence": None,
                },
            )
        )

    def _add_row(
        self, state: _LiveState, slot: int, start_frame: int, enrollment: tuple | None
    ) -> None:
        row = RowRef(state.session_id, state.generation, slot)
        self.asr.add_row(row, enrollment=enrollment)
        state.rows[slot] = _Transcript(
            row=row,
            mel_index=start_frame * self.diarizer.diarizer.subsampling,
            frame_cursor=start_frame,
            time_origin_seconds=start_frame / SORTFORMER_FRAME_HZ,
        )

    # -------------------------------------------------------------------- ASR

    def _asr_round(
        self,
        events: dict[str, list[EngineEvent]],
        feature_cache: dict[tuple[str, int, int], tuple[torch.Tensor, int]] | None = None,
    ) -> bool:
        ownership = {
            transcript.row: (state, transcript)
            for state in self.sessions.values()
            for transcript in state.rows.values()
        }
        queued = set(self.asr.ready_rows)
        forced: list[tuple[_Transcript, float]] = []
        for row, (state, transcript) in ownership.items():
            if row in queued:
                continue
            prepared = self._prepare_asr_work(state, transcript, feature_cache)
            if prepared is not None:
                self.asr.submit_owned(prepared)
            elif (
                state.diar_final
                and state.diar_done
                and self._tail_below_one_encoder_frame(state, transcript)
            ):
                forced.append((transcript, state.received / 16_000))
        # A decoder failure must leave even no-audio finalizations untouched.
        # They are committed only after the queued batched decode succeeds.
        emitted = self.asr.tick()
        emitted.extend(
            self.asr.finalize_without_audio(transcript.row, audio_time)
            for transcript, audio_time in forced
        )
        for emission in emitted:
            item = ownership.get(emission.row)
            if item is None:
                continue
            state, transcript = item
            transcript.mel_index += _cfg_value(self.asr.model.encoder.streaming_cfg.shift_size)
            transcript.frame_cursor += emission.emitted_frames
            transcript.started = True
            self._publish_emission(state, transcript, emission, events[state.session_id])
        return bool(emitted)

    def _publish_emission(self, state, transcript, emission, events):
        emission = replace(
            emission,
            words=tuple(
                replace(
                    word,
                    start=word.start + transcript.time_origin_seconds,
                    end=word.end + transcript.time_origin_seconds,
                )
                for word in emission.words
            ),
        )
        # RNNT greedy output is monotonic, so a closed word never changes.
        # The only revisable text is the word still being spelled.
        open_word = "".join(emission.partial_tokens).replace("▁", "").strip()
        speaker = "target" if state.mode is Mode.TS else f"speaker_{emission.row.slot}"
        if emission.final:
            transcript.words.extend(emission.words)
            events.append(
                EngineEvent(
                    "final",
                    {
                        "speaker": speaker,
                        "text": " ".join(word.word for word in transcript.words),
                        "start_s": 0.0,
                        "end_s": state.received / 16_000,
                        "target_confidence": None,
                        "_words": list(transcript.words),
                    },
                )
            )
            state.rows.pop(emission.row.slot, None)
            return
        delta = transcript.commit(emission.words, open_word)
        if delta is not None:
            events.append(
                EngineEvent(
                    "partial",
                    {
                        "speaker": speaker,
                        **delta,
                        "audio_end_s": transcript.frame_cursor / SORTFORMER_FRAME_HZ,
                    },
                )
            )

    def _tail_below_one_encoder_frame(
        self,
        state: _LiveState,
        transcript: _Transcript,
    ) -> bool:
        """True when the audio left for this row cannot yield ONE encoder frame.

        Conv subsampling consumes ``subsampling_factor`` mel frames per output
        frame, so a final flush holding fewer than that produces an encoder
        output of length ZERO, and the Conformer's relative-attention
        ``rel_shift`` then reshapes an empty tensor and raises:

            cannot reshape tensor of 0 elements into shape [1, 8, -1, 0]

        Measured 2026-08-23 on LibriSpeechMix test-clean-2mix cut 93
        (``test-clean-2mix-1681``, 179264 samples = 35.0125 chunks of 320 ms, so
        a 64-sample tail): the flush carried ``mel_length=9`` with
        ``pre_cache=8``, i.e. ONE effective frame, and crashed the whole
        session. 75 of that set's 2620 cuts (2.9%) end with a tail under one mel
        hop, so this is an ordinary input, not a pathological one.

        This subsumes the older ``mel_index * hop >= audio.end`` test (a tail of
        zero is below any positive threshold), and it MUST be used by both the
        submit guard and the forced-finalisation branch that pairs with it --
        declining the work without also forcing finalisation would leave the row
        open forever, turning a crash into a hang.

        The cost is that up to ``subsampling_factor * hop - 1`` samples (~80 ms)
        of trailing audio go untranscribed on the final flush. The encoder
        cannot represent them at all, and ``dicon_serve/streaming/asr.py``'s
        single-session drain loop already breaks out in the same situation.
        """
        hop = self.pipeline.aligner.hop_samples
        remaining = state.audio.end - transcript.mel_index * hop
        return remaining < self.pipeline.aligner.subsampling_factor * hop

    def _prepare_asr_work(
        self,
        state: _LiveState,
        transcript: _Transcript,
        feature_cache: dict[tuple[str, int, int], tuple[torch.Tensor, int]] | None = None,
    ) -> AsrWork | None:
        cfg = self.asr.model.encoder.streaming_cfg
        hop = self.pipeline.aligner.hop_samples
        chunk_size = _cfg_value(cfg.chunk_size)
        pre_cache = _cfg_value(cfg.pre_encode_cache_size)
        start_mel = (
            transcript.mel_index
            if not transcript.started
            else max(0, transcript.mel_index - pre_cache)
        )
        end_mel = transcript.mel_index + chunk_size
        need_samples = end_mel * hop + self.pipeline.aligner.n_fft
        final = state.diar_done and state.diar_final
        if need_samples > state.audio.end and not final:
            return None
        if self._tail_below_one_encoder_frame(state, transcript):
            return None
        lo, hi = start_mel * hop, min(end_mel * hop, state.audio.end)
        if lo < state.audio.start:
            raise RuntimeError("ASR preroll exceeded the retained audio lookback")
        cache_key = (state.session_id, lo, hi)
        cached = None if feature_cache is None else feature_cache.get(cache_key)
        if cached is None:
            segment = state.audio.slice(lo, hi)
            signal = torch.from_numpy(segment).to(self.pipeline.cfg.device).unsqueeze(0)
            length = torch.tensor([len(segment)], device=self.pipeline.cfg.device)
            batched_mel, mel_len = self.pipeline.model.preprocessor(
                input_signal=signal, length=length
            )
            valid = int(mel_len[0])
            mel = batched_mel[0, :, :valid]
            if feature_cache is not None:
                feature_cache[cache_key] = (mel, valid)
        else:
            mel, valid = cached
        if not transcript.started:
            mel = torch.cat([mel.new_zeros(mel.shape[0], pre_cache), mel], dim=-1)
            valid += pre_cache
        available = state.probabilities.end - transcript.frame_cursor
        # Conv subsampling can expose one padding frame; keep two frames of
        # conditioning headroom, exactly as the single-session path does.
        effective_mel = max(1, valid - pre_cache)
        required = math.ceil(effective_mel / self.pipeline.aligner.subsampling_factor) + 2
        if available < required and not final:
            return None
        end_frame = min(state.probabilities.end, transcript.frame_cursor + required)
        probs = state.probabilities.slice(transcript.frame_cursor, end_frame)
        stno = self._conditioning(state, transcript, probs)
        if stno.shape[1] < required:
            padding = np.zeros((4, required - stno.shape[1]), dtype=np.float32)
            padding[0] = 1.0
            stno = np.concatenate([stno, padding], axis=1)
        is_last = final and end_mel * hop >= state.audio.end
        return AsrWork(
            transcript.row,
            mel,
            valid,
            torch.from_numpy(stno),
            min(end_mel * hop, state.audio.end) / 16_000,
            is_last,
        )

    def _conditioning(self, state, transcript, probs):
        mode = "soft" if state.mode is Mode.TS else self.pipeline.cfg.diar_mask_mode
        conditioned = slot_conditioning_from_probs(probs, mask_mode=mode)
        target = conditioned[:, transcript.row.slot]
        others = np.delete(conditioned, transcript.row.slot, axis=1)
        other = others.max(axis=1)
        return derive_stno_from_activity(target, other)

    # -------------------------------------------------------------- lifecycle

    def _finish_if_ready(self, state: _LiveState, events: list[EngineEvent]) -> None:
        if not state.diar_final or not state.diar_done or state.rows:
            return
        if any(event.kind == "completed" for event in events):
            return
        if state.mode is Mode.TS and not state.target_confirmed:
            events.append(
                EngineEvent(
                    "speaker",
                    {
                        "slot": None,
                        "speaker": "target",
                        "status": "target_not_found",
                        "confidence": None,
                    },
                )
            )
        events.append(
            EngineEvent(
                "completed",
                {
                    "audio_seconds": state.received / 16_000,
                    "reason": "end_of_stream",
                    "_speech_frames": {
                        slot: evidence.speech_frames
                        for slot, evidence in enumerate(state.selector.slots)
                    },
                    "_target_slot": state.target_slot,
                },
            )
        )
        self.diarizer.remove_session(state.session_id)
        state.enrollment_audio = None
        state.enrollment_state = None

    def _trim(self, state: _LiveState) -> None:
        aligner = self.pipeline.aligner
        modules = self.diarizer.model.sortformer_modules
        diar_keep_mel = max(
            0,
            state.diar_next_mel
            - modules.chunk_left_context * self.diarizer.diarizer.subsampling
            - 2 * aligner.n_fft // aligner.hop_samples
            - 4,
        )
        state.diar_mel_offset = max(state.diar_mel_offset, diar_keep_mel)
        lookback_s = max(self.config.target_replay_seconds, 3.0) if state.mode is Mode.TS else 3.0
        lookback = int(lookback_s * 16_000)
        row_need = min(
            (
                max(
                    0,
                    row.mel_index
                    - _cfg_value(self.asr.model.encoder.streaming_cfg.pre_encode_cache_size),
                )
                * aligner.hop_samples
                for row in state.rows.values()
            ),
            default=state.audio.end,
        )
        discard = min(
            state.diar_mel_offset * aligner.hop_samples,
            row_need,
            max(0, state.audio.end - lookback),
        )
        state.audio.discard_before(discard)
        frame_need = min(
            (row.frame_cursor for row in state.rows.values()), default=state.probabilities.end
        )
        state.probabilities.discard_before(min(frame_need, max(0, state.probabilities.end - 150)))

    def _state(self, session_id: str) -> _LiveState:
        try:
            return self.sessions[session_id]
        except KeyError as exc:
            raise KeyError(f"unknown engine session {session_id!r}") from exc


def _public_metadata(value):
    """Remove filesystem locations from otherwise useful model metadata."""
    private = {"artifact", "prequant_artifact", "source_nemo"}
    if isinstance(value, dict):
        return {key: _public_metadata(item) for key, item in value.items() if key not in private}
    if isinstance(value, list):
        return [_public_metadata(item) for item in value]
    return value


def _state_nbytes(value) -> int:
    """Count tensor/array storage in a nested immutable cache entry."""
    if isinstance(value, torch.Tensor):
        return value.numel() * value.element_size()
    if isinstance(value, np.ndarray):
        return value.nbytes
    if isinstance(value, dict):
        return sum(_state_nbytes(item) for item in value.values())
    if isinstance(value, (tuple, list)):
        return sum(_state_nbytes(item) for item in value)
    return 0
