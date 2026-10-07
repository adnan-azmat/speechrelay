"""Cross-session cache-aware ASR batching with explicit row ownership."""

from __future__ import annotations

import copy
import time
from collections import OrderedDict, deque
from collections.abc import Hashable, Sequence
from dataclasses import dataclass

import torch

from dicon_serve.streaming.asr import _as_list, _configure_streaming, _timestamps
from dicon_serve.streaming.events import WordAssembler, WordEvent


@dataclass(frozen=True, order=True)
class RowRef:
    session_id: str
    generation: int
    slot: int


@dataclass(frozen=True)
class AsrWork:
    row: RowRef
    mel: torch.Tensor  # (features, mel_frames)
    mel_length: int
    stno: torch.Tensor  # (4, encoder frames for the physical window)
    audio_time: float
    final: bool = False


@dataclass(frozen=True)
class AsrEmission:
    row: RowRef
    words: tuple[WordEvent, ...]
    partial_tokens: tuple[str, ...]
    emitted_frames: int
    final: bool
    error: str | None = None


@dataclass
class _RowState:
    cache_channel: torch.Tensor
    cache_time: torch.Tensor
    cache_length: torch.Tensor
    assembler: WordAssembler
    enrollment: tuple | None = None
    hypothesis: object | None = None
    emitted_frames: int = 0
    consumed_seconds: float = 0.0


class AsrBatchScheduler:
    """Batch ready speaker rows from independent sessions through one encoder.

    Caches are packed only for a forward and split immediately afterwards.
    Work is grouped by physical window width, final status, enrollment status,
    and whether a continuation hypothesis exists; those fields affect NeMo's
    cache/output or decoder semantics. Queue entries and row state are committed
    only after every encoder and decoder operation in the group succeeds.
    """

    def __init__(
        self,
        model,
        *,
        att_context_size: Sequence[int] = (70, 1),
        device: str = "cpu",
        max_batch_rows: int = 24,
        idle_close_frames: int | None = None,
    ):
        self.model = model.to(device).eval()
        self.device = device
        self.max_batch_rows = max_batch_rows
        # None keeps a word open until the next word starts (the dicon engine).
        self.idle_close_frames = idle_close_frames
        _configure_streaming(model, list(att_context_size))
        self._rows: OrderedDict[RowRef, _RowState] = OrderedDict()
        self._ready: dict[RowRef, deque[AsrWork]] = {}
        self._cursor = 0
        # Retain a bounded diagnostic tail; lifetime metrics are O(1) counters.
        self.step_times: deque[tuple[int, float]] = deque(maxlen=4096)
        self.decoder_step_times: deque[tuple[int, float]] = deque(maxlen=4096)
        self.encoder_wall_s = 0.0
        self.decoder_wall_s = 0.0
        self.encoder_worst_step_s = 0.0
        self.decoder_worst_step_s = 0.0
        self.last_batch_rows = 0
        self.batch_rows_total = 0
        self.forward_steps = 0

    def reset_timing(self) -> None:
        self.step_times.clear()
        self.decoder_step_times.clear()
        self.encoder_wall_s = 0.0
        self.decoder_wall_s = 0.0
        self.encoder_worst_step_s = 0.0
        self.decoder_worst_step_s = 0.0
        self.last_batch_rows = 0
        self.batch_rows_total = 0
        self.forward_steps = 0

    @property
    def batch_fill_ratio(self) -> float:
        capacity = self.forward_steps * self.max_batch_rows
        return self.batch_rows_total / capacity if capacity else 0.0

    def add_row(self, row: RowRef, enrollment: tuple | None = None) -> None:
        if row in self._rows:
            raise KeyError(f"duplicate ASR row {row!r}")
        cache_ch, cache_t, cache_len = self.model.encoder.get_initial_cache_state(batch_size=1)
        self._rows[row] = _RowState(
            cache_ch,
            cache_t,
            cache_len,
            WordAssembler(self.model.aligner.frame_seconds),
            enrollment=enrollment,
        )
        self._ready[row] = deque()

    def remove_row(self, row: RowRef) -> None:
        self._rows.pop(row, None)
        self._ready.pop(row, None)

    def remove_session(self, session_id: str, generation: int | None = None) -> None:
        for row in list(self._rows):
            if row.session_id == session_id and (
                generation is None or row.generation == generation
            ):
                self.remove_row(row)

    def finalize_without_audio(self, row: RowRef, audio_time: float) -> AsrEmission:
        """Close a row whose last non-final step already consumed all audio.

        End-of-stream can arrive after a normal streaming step has advanced the
        row cursor to the exact audio boundary.  There is then no new mel frame
        to encode, but the word assembler still needs an explicit flush.  This
        path performs no model forward and preserves the existing hypothesis.
        """
        state = self._rows.get(row)
        if state is None:
            raise KeyError(f"unknown ASR row {row!r}")
        if self._ready[row]:
            raise RuntimeError("cannot finalize an ASR row with queued work")
        before = len(state.assembler.words)
        state.assembler.finish(float(audio_time))
        words = tuple(state.assembler.words[before:])
        self.remove_row(row)
        return AsrEmission(row=row, words=words, partial_tokens=(), emitted_frames=0, final=True)

    def submit(self, work: AsrWork) -> None:
        """Queue defensive copies of caller-owned work tensors."""
        copied = AsrWork(
            work.row,
            torch.as_tensor(work.mel, dtype=torch.float32, device=self.device).clone(),
            work.mel_length,
            torch.as_tensor(work.stno, dtype=torch.float32, device=self.device).clone(),
            work.audio_time,
            work.final,
        )
        if not bool(torch.isfinite(copied.mel).all()) or not bool(
            torch.isfinite(copied.stno).all()
        ):
            raise ValueError("ASR work must contain only finite values")
        self.submit_owned(copied)

    def submit_owned(self, work: AsrWork) -> None:
        """Queue work tensors whose ownership is transferred by the caller."""
        if work.row not in self._rows:
            raise KeyError(f"unknown ASR row {work.row!r}")
        mel, stno = work.mel, work.stno
        expected_device = torch.device(self.device)
        if not (
            isinstance(mel, torch.Tensor)
            and isinstance(stno, torch.Tensor)
            and mel.dtype == stno.dtype == torch.float32
            and mel.device == stno.device == expected_device
        ):
            raise ValueError("owned ASR tensors must already be float32 on the scheduler device")
        if mel.ndim != 2 or not 0 < work.mel_length <= mel.shape[-1]:
            raise ValueError(f"invalid ASR mel geometry {tuple(mel.shape)}, len={work.mel_length}")
        if stno.ndim != 2 or stno.shape[0] != 4 or stno.shape[1] == 0:
            raise ValueError(f"ASR STNO must be (4,T), got {tuple(stno.shape)}")
        if work.audio_time < self._rows[work.row].consumed_seconds:
            raise ValueError("ASR audio time cannot move backwards")
        self._ready[work.row].append(
            AsrWork(
                work.row, mel, int(work.mel_length), stno, float(work.audio_time), bool(work.final)
            )
        )

    @property
    def ready_rows(self) -> tuple[RowRef, ...]:
        return tuple(row for row in self._rows if self._ready[row])

    @torch.inference_mode()
    def tick(self) -> list[AsrEmission]:
        selected = self._select_fair()
        if not selected:
            return []
        groups: OrderedDict[tuple, list[AsrWork]] = OrderedDict()
        for work in selected:
            state = self._rows[work.row]
            key = (
                work.mel.shape,
                work.stno.shape[-1],
                work.final,
                state.enrollment is not None,
                state.hypothesis is not None,
            )
            groups.setdefault(key, []).append(work)

        emitted: list[AsrEmission] = []
        for items in groups.values():
            try:
                emitted.extend(self._run_group(items))
            except Exception:
                # Nothing was popped and no row state was committed. A caller
                # may bisect/retry this group or mark the worker unhealthy.
                raise
            for work in items:
                popped = self._ready[work.row].popleft()
                if popped is not work:
                    raise RuntimeError("ASR ready queue changed during a model forward")
                if work.final:
                    self.remove_row(work.row)
        return emitted

    def _select_fair(self) -> list[AsrWork]:
        rows = list(self._rows)
        if not rows:
            return []
        selected: list[AsrWork] = []
        start = self._cursor % len(rows)
        last_selected = start - 1
        for offset in range(len(rows)):
            index = (start + offset) % len(rows)
            row = rows[index]
            if self._ready[row]:
                selected.append(self._ready[row][0])
                last_selected = index
                if len(selected) >= self.max_batch_rows:
                    break
        self._cursor = ((last_selected + 1) if selected else (start + 1)) % len(rows)
        return selected

    def _run_group(self, items: list[AsrWork]) -> list[AsrEmission]:
        rows = [work.row for work in items]
        states = [self._rows[row] for row in rows]
        mel = torch.stack([work.mel for work in items])
        mel_lens = torch.tensor(
            [work.mel_length for work in items], dtype=torch.long, device=self.device
        )
        stno = torch.stack([work.stno for work in items])
        cache_ch = torch.cat([state.cache_channel for state in states], dim=1)
        cache_t = torch.cat([state.cache_time for state in states], dim=1)
        cache_len = torch.cat([state.cache_length for state in states], dim=0)
        enrollment = _pack_enrollment([state.enrollment for state in states], self.device)

        if any(
            value is not None
            for value in (self.model._stno, self.model._stno_buffer, self.model._enroll_memories)
        ):
            raise RuntimeError("model-global conditioning must be empty for cross-session ASR")
        t0 = time.perf_counter()
        encoded, encoded_lens, next_ch, next_t, next_len = (
            self.model.encoder.conditioned_stream_step(
                mel,
                mel_lens,
                cache_ch,
                cache_t,
                cache_len,
                keep_all_outputs=items[0].final,
                stno=stno,
                enrollment_memories=None if enrollment is None else enrollment[0],
                enrollment_mask=None if enrollment is None else enrollment[1],
                enrollment_active=None if enrollment is None else enrollment[2],
            )
        )
        encoder_s = time.perf_counter() - t0
        self.step_times.append((len(items), encoder_s))
        self.encoder_wall_s += encoder_s
        self.encoder_worst_step_s = max(self.encoder_worst_step_s, encoder_s)
        self.last_batch_rows = len(items)
        self.batch_rows_total += len(items)
        self.forward_steps += 1

        results: list[AsrEmission] = []
        staged: list[_RowState] = []
        decode_started = time.perf_counter()
        for index, (work, state) in enumerate(zip(items, states, strict=False)):
            # Decode into private state. A failure on row N must not commit
            # hypotheses/words for rows 0..N-1 while their work stays queued.
            trial = _RowState(
                state.cache_channel,
                state.cache_time,
                state.cache_length,
                state.assembler.fork_pending(),
                enrollment=state.enrollment,
                hypothesis=copy.deepcopy(state.hypothesis),
                emitted_frames=state.emitted_frames,
                consumed_seconds=state.consumed_seconds,
            )
            result = self._decode_row(
                encoded[index : index + 1], encoded_lens[index : index + 1], work, trial
            )
            # A row view pins one result bounded by max_batch_rows. Two paired
            # runs observed no RSS regression, but cannot resolve an effect
            # smaller than the between-run high-water variation.
            trial.cache_channel = next_ch[:, index : index + 1]
            trial.cache_time = next_t[:, index : index + 1]
            trial.cache_length = next_len[index : index + 1]
            trial.consumed_seconds = work.audio_time
            trial.emitted_frames += int(encoded_lens[index])
            staged.append(trial)
            results.append(result)
        for state, trial in zip(states, staged, strict=False):
            state.cache_channel = trial.cache_channel
            state.cache_time = trial.cache_time
            state.cache_length = trial.cache_length
            state.assembler.commit_pending(trial.assembler)
            state.hypothesis = trial.hypothesis
            state.consumed_seconds = trial.consumed_seconds
            state.emitted_frames = trial.emitted_frames
        decoder_s = time.perf_counter() - decode_started
        self.decoder_step_times.append((len(items), decoder_s))
        self.decoder_wall_s += decoder_s
        self.decoder_worst_step_s = max(self.decoder_worst_step_s, decoder_s)
        return results

    def _decode_row(
        self, encoded: torch.Tensor, encoded_len: torch.Tensor, work: AsrWork, state: _RowState
    ) -> AsrEmission:
        previous = state.hypothesis
        n_tokens = 0 if previous is None else len(_as_list(previous.y_sequence))
        n_timestamps = 0 if previous is None else len(_timestamps(previous))
        best = self.model.decoding.rnnt_decoder_predictions_tensor(
            encoder_output=encoded,
            encoded_lengths=encoded_len,
            return_hypotheses=True,
            partial_hypotheses=None if previous is None else [previous],
        )[0]
        tokens = _as_list(best.y_sequence)[n_tokens:]
        timestamps = _timestamps(best)[n_timestamps:]
        pieces = self.model.tokenizer.ids_to_tokens([int(token) for token in tokens])
        before = len(state.assembler.words)
        for piece, timestamp in zip(pieces, timestamps, strict=False):
            frame = int(timestamp)
            if frame < state.emitted_frames:
                frame += state.emitted_frames
            state.assembler.add(piece, frame, work.audio_time)
        if work.final:
            state.assembler.finish(work.audio_time)
        elif self.idle_close_frames is not None:
            state.assembler.close_if_idle(
                state.emitted_frames + int(encoded_len[0]), self.idle_close_frames, work.audio_time
            )
        state.hypothesis = best
        words = tuple(state.assembler.words[before:])
        return AsrEmission(
            row=work.row,
            words=words,
            partial_tokens=tuple(state.assembler.open_pieces),
            emitted_frames=int(encoded_len[0]),
            final=work.final,
        )


def _pack_enrollment(states: Sequence[tuple | None], device: str):
    if all(state is None for state in states):
        return None
    if any(state is None for state in states):
        raise RuntimeError("enrolled and non-enrolled ASR rows must be separate groups")
    if len(states) == 1:
        # One enrolled row is the shipped configuration. Pad-and-concatenate
        # would copy the whole key/value memory on every step to produce a
        # tensor equal to the one the row already owns.
        memories, mask, active = states[0]
        return (
            {layer: value.to(device) for layer, value in memories.items()},
            mask.to(device),
            active.to(device),
        )
    memories = [state[0] for state in states]
    masks = [state[1] for state in states]
    active = [state[2] for state in states]
    packed: dict[Hashable, torch.Tensor] = {}
    for layer in memories[0]:
        widths = [memory[layer].shape[1] for memory in memories]
        width = max(widths)
        values = []
        for memory in memories:
            value = memory[layer].to(device)
            if value.shape[1] < width:
                value = torch.nn.functional.pad(value, (0, 0, 0, width - value.shape[1]))
            values.append(value)
        packed[layer] = torch.cat(values, dim=0)
    mask_width = max(mask.shape[1] for mask in masks)
    packed_masks = []
    for mask in masks:
        value = mask.to(device)
        if value.shape[1] < mask_width:
            value = torch.nn.functional.pad(value, (0, mask_width - value.shape[1]), value=True)
        packed_masks.append(value)
    return packed, torch.cat(packed_masks, dim=0), torch.cat([x.to(device) for x in active], dim=0)
