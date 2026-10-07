"""State pack/split and join/leave tests with tiny model fakes."""

from types import SimpleNamespace

import numpy as np
import pytest
import torch

from dicon_serve.streaming.asr_batch import AsrBatchScheduler, AsrWork, RowRef
from dicon_serve.streaming.diarizer_batch import (
    BatchedSortformerStreamingStno,
    SortformerBatchScheduler,
)


class _FakeSortformerModules:
    chunk_len = 12

    def _check_streaming_parameters(self):
        if self.chunk_len < 1 or self.chunk_len == 13:
            raise ValueError("invalid chunk")

    @staticmethod
    def init_streaming_state(batch_size, async_streaming, device):
        fields = {
            name: torch.zeros(batch_size, 1)
            for name in (
                "spkcache",
                "spkcache_lengths",
                "spkcache_preds",
                "spkcache_compressed",
                "fifo",
                "fifo_lengths",
                "mean_sil_emb",
                "n_sil_frames",
            )
        }
        return SimpleNamespace(**fields, fifo_preds=None, spk_perm=None)


class _FakeSortformerModel:
    def __init__(self):
        self.sortformer_modules = _FakeSortformerModules()
        self.fail = False

    def forward_streaming_step(
        self,
        processed_signal,
        processed_signal_length,
        streaming_state,
        total_preds,
        left_offset,
        right_offset,
    ):
        if self.fail:
            raise RuntimeError("injected")
        for name in SortformerBatchScheduler._STATE_FIELDS:
            setattr(streaming_state, name, getattr(streaming_state, name) + 1)
        streaming_state.fifo_preds = torch.ones(processed_signal.shape[0], 2)
        frames = max(1, processed_signal.shape[1] // 8)
        preds = torch.arange(processed_signal.shape[0], dtype=torch.float32).view(-1, 1, 1)
        return streaming_state, preds.expand(-1, frames, 4).clone()


def _fake_diarizer():
    return SimpleNamespace(model=_FakeSortformerModel(), device="cpu", n_slots=4, subsampling=8)


def test_prefill_chunk_override_is_scoped_and_restored_on_failure():
    diarizer = BatchedSortformerStreamingStno.__new__(BatchedSortformerStreamingStno)
    diarizer.model = _FakeSortformerModel()
    with diarizer._temporary_chunk_len(48):
        assert diarizer.model.sortformer_modules.chunk_len == 48
    assert diarizer.model.sortformer_modules.chunk_len == 12

    with pytest.raises(RuntimeError, match="injected"), diarizer._temporary_chunk_len(24):
        assert diarizer.model.sortformer_modules.chunk_len == 24
        raise RuntimeError("injected")
    assert diarizer.model.sortformer_modules.chunk_len == 12

    with pytest.raises(ValueError, match="positive"), diarizer._temporary_chunk_len(0):
        pass

    with pytest.raises(ValueError, match="invalid chunk"), diarizer._temporary_chunk_len(13):
        pass
    assert diarizer.model.sortformer_modules.chunk_len == 12


def test_sortformer_new_session_can_join_after_fifo_scratch_exists():
    diarizer = _fake_diarizer()
    scheduler = SortformerBatchScheduler(diarizer)
    scheduler.add_session("old")
    scheduler.submit_features("old", torch.zeros(16, 3), 16, 2, left_offset=0, right_offset=0)
    assert set(scheduler.tick()) == {"old"}
    assert scheduler._states["old"].fifo_preds is None
    scheduler.add_session("new")
    for sid in ("old", "new"):
        scheduler.submit_features(sid, torch.zeros(16, 3), 16, 2, left_offset=0, right_offset=0)
    assert set(scheduler.tick()) == {"old", "new"}


def test_sortformer_failure_does_not_pop_ready_work_or_commit_state():
    diarizer = _fake_diarizer()
    scheduler = SortformerBatchScheduler(diarizer)
    scheduler.add_session("s")
    scheduler.submit_features("s", torch.zeros(16, 3), 16, 2, left_offset=0, right_offset=0)
    before = scheduler._states["s"].fifo.clone()
    diarizer.model.fail = True
    with pytest.raises(RuntimeError, match="injected"):
        scheduler.tick()
    assert scheduler.ready_sessions == ("s",)
    torch.testing.assert_close(scheduler._states["s"].fifo, before)


def test_sortformer_owned_submit_skips_copy_but_public_submit_is_private():
    scheduler = SortformerBatchScheduler(_fake_diarizer())
    scheduler.add_session("copied")
    scheduler.add_session("owned")
    copied = torch.ones(16, 3)
    owned = torch.ones(16, 3)
    scheduler.submit_features("copied", copied, 16, 2, left_offset=0, right_offset=0)
    scheduler.submit_owned_features("owned", owned, 16, 2, left_offset=0, right_offset=0)

    copied.fill_(2)
    assert scheduler._ready["copied"][0].features.data_ptr() != copied.data_ptr()
    assert torch.all(scheduler._ready["copied"][0].features == 1)
    assert scheduler._ready["owned"][0].features.data_ptr() == owned.data_ptr()

    scheduler.tick()

    public_scheduler = SortformerBatchScheduler(_fake_diarizer())
    owned_scheduler = SortformerBatchScheduler(_fake_diarizer())
    public_scheduler.add_session("s")
    owned_scheduler.add_session("s")
    public_scheduler.submit_features("s", torch.ones(16, 3), 16, 2, left_offset=0, right_offset=0)
    owned_scheduler.submit_owned_features(
        "s", torch.ones(16, 3), 16, 2, left_offset=0, right_offset=0
    )
    np.testing.assert_array_equal(public_scheduler.tick()["s"], owned_scheduler.tick()["s"])


def test_sortformer_only_defensive_submit_scans_for_nonfinite(monkeypatch):
    scheduler = SortformerBatchScheduler(_fake_diarizer())
    scheduler.add_session("public")
    scheduler.add_session("owned")
    invalid = torch.zeros(16, 3)
    invalid[0, 0] = torch.nan
    with pytest.raises(ValueError, match="finite"):
        scheduler.submit_features("public", invalid, 16, 2, left_offset=0, right_offset=0)

    monkeypatch.setattr(
        torch, "isfinite", lambda _value: pytest.fail("owned engine work must not be rescanned")
    )
    scheduler.submit_owned_features(
        "owned", torch.zeros(16, 3), 16, 2, left_offset=0, right_offset=0
    )


def test_sortformer_prefill_snapshot_restores_private_tensor_copies():
    scheduler = SortformerBatchScheduler(_fake_diarizer())
    scheduler.add_session("source")
    scheduler.add_session("target")
    scheduler._states["source"].fifo.fill_(7)
    snapshot = scheduler.snapshot_session_state("source")
    scheduler.restore_session_state("target", snapshot)
    torch.testing.assert_close(scheduler._states["target"].fifo, scheduler._states["source"].fifo)
    assert scheduler._states["target"].fifo.data_ptr() != snapshot["fifo"].data_ptr()
    scheduler._states["target"].fifo.add_(1)
    assert float(snapshot["fifo"].item()) == 7

    broken = dict(snapshot)
    broken.pop("fifo")
    with pytest.raises(ValueError, match="missing"):
        scheduler.restore_session_state("target", broken)


def test_sortformer_over_capacity_drains_each_queued_window_once():
    scheduler = SortformerBatchScheduler(_fake_diarizer(), max_batch_sessions=2)
    for sid in ("a", "b", "c"):
        scheduler.add_session(sid)
        scheduler.submit_features(sid, torch.zeros(16, 3), 16, 2, left_offset=0, right_offset=0)
    first = scheduler.tick()
    second = scheduler.tick()
    assert len(first) == 2 and len(second) == 1
    assert set(first) | set(second) == {"a", "b", "c"}
    assert not scheduler.ready_sessions
    assert scheduler.batch_fill_ratio == pytest.approx(0.75)
    assert scheduler.step_times.maxlen == 4096
    assert scheduler.wall_s > 0 and scheduler.worst_step_s > 0
    scheduler.reset_timing()
    assert not scheduler.step_times and scheduler.wall_s == 0
    assert scheduler.batch_fill_ratio == 0


def test_sortformer_fairness_skips_idle_without_starving_ready_sessions():
    scheduler = SortformerBatchScheduler(_fake_diarizer(), max_batch_sessions=1)
    for sid in ("idle", "b", "c"):
        scheduler.add_session(sid)
    for sid in ("b", "c"):
        scheduler.submit_features(sid, torch.zeros(16, 3), 16, 2, left_offset=0, right_offset=0)
    assert list(scheduler.tick()) == ["b"]
    assert list(scheduler.tick()) == ["c"]


def test_sortformer_fill_ratio_includes_every_shape_group_in_a_tick():
    scheduler = SortformerBatchScheduler(_fake_diarizer(), max_batch_sessions=3)
    for sid, width in (("a", 16), ("b", 16), ("narrow", 8)):
        scheduler.add_session(sid)
        scheduler.submit_features(
            sid, torch.zeros(width, 3), width, 1, left_offset=0, right_offset=0
        )
    scheduler.tick()

    assert scheduler.last_batch_sessions == 1
    assert scheduler.batch_fill_ratio == pytest.approx(0.5)


class _FakeEncoder:
    streaming_cfg = SimpleNamespace()

    def set_default_att_context_size(self, _value):
        pass

    def setup_streaming_params(self):
        pass

    def get_initial_cache_state(self, batch_size=1):
        return (
            torch.zeros(2, batch_size, 2, 3),
            torch.zeros(2, batch_size, 3, 1),
            torch.zeros(batch_size, dtype=torch.long),
        )

    def conditioned_stream_step(
        self, mel, mel_lens, cache_ch, cache_t, cache_len, *, keep_all_outputs, stno, **_kwargs
    ):
        batch = mel.shape[0]
        lengths = torch.where(mel_lens >= mel.shape[-1], 2, 1)
        encoded = torch.zeros(batch, 3, 2)
        return encoded, lengths, cache_ch + 1, cache_t + 1, cache_len + lengths


class _FakeHypothesis:
    def __init__(self, tokens=None, timestamps=None):
        self.y_sequence = list(tokens or [])
        self.timestamp = list(timestamps or [])


class _FakeDecoding:
    def __init__(self):
        self.calls = 0
        self.fail_on_call = None

    def rnnt_decoder_predictions_tensor(
        self, encoder_output, encoded_lengths, return_hypotheses, partial_hypotheses
    ):
        self.calls += 1
        if self.calls == self.fail_on_call:
            raise RuntimeError("decoder injected failure")
        previous = None if partial_hypotheses is None else partial_hypotheses[0]
        tokens = [] if previous is None else list(previous.y_sequence)
        timestamps = [] if previous is None else list(previous.timestamp)
        tokens.append(1)
        timestamps.append(0)
        return [_FakeHypothesis(tokens, timestamps)]


class _FakeAsrModel:
    def __init__(self):
        self.encoder = _FakeEncoder()
        self.decoding = _FakeDecoding()
        self.tokenizer = SimpleNamespace(ids_to_tokens=lambda ids: ["▁word" for _ in ids])
        self.cfg = SimpleNamespace(decoding=SimpleNamespace(strategy="greedy_batch"))
        self.aligner = SimpleNamespace(frame_seconds=0.08)
        self._stno = self._stno_buffer = self._enroll_memories = None
        self._dicon_streaming_att = [70, 1]

    def to(self, _device):
        return self

    def eval(self):
        return self


def _asr_work(row, mel_length=8, final=False):
    return AsrWork(
        row=row,
        mel=torch.zeros(3, 8),
        mel_length=mel_length,
        stno=torch.tensor([[1.0], [0], [0], [0]]).expand(4, 2).clone(),
        audio_time=1.0 if not final else 2.0,
        final=final,
    )


def test_asr_rows_from_sessions_batch_with_exact_per_row_timestamps():
    model = _FakeAsrModel()
    scheduler = AsrBatchScheduler(model)
    a, b = RowRef("a", 1, 0), RowRef("b", 1, 2)
    scheduler.add_row(a)
    scheduler.add_row(b)
    scheduler.submit(_asr_work(a, mel_length=8))
    scheduler.submit(_asr_work(b, mel_length=7))
    assert {event.row for event in scheduler.tick()} == {a, b}
    assert scheduler.step_times[-1][0] == 2
    scheduler.submit(_asr_work(a, mel_length=8, final=True))
    scheduler.submit(_asr_work(b, mel_length=7, final=True))
    final = {event.row: event for event in scheduler.tick()}
    assert final[a].words[-1].start == pytest.approx(0.16)
    assert final[b].words[-1].start == pytest.approx(0.08)
    assert not scheduler.ready_rows
    assert scheduler.step_times.maxlen == scheduler.decoder_step_times.maxlen == 4096
    assert scheduler.encoder_wall_s > 0 and scheduler.decoder_wall_s > 0
    assert scheduler.batch_fill_ratio == pytest.approx(2 / scheduler.max_batch_rows)
    scheduler.reset_timing()
    assert not scheduler.step_times and scheduler.encoder_wall_s == 0
    assert scheduler.batch_fill_ratio == 0


def test_asr_cancelled_row_leaves_neighbor_state_and_queue_intact():
    scheduler = AsrBatchScheduler(_FakeAsrModel())
    a, b = RowRef("a", 1, 0), RowRef("b", 1, 0)
    scheduler.add_row(a)
    scheduler.add_row(b)
    scheduler.submit(_asr_work(a))
    scheduler.submit(_asr_work(b))
    scheduler.remove_session("a")
    emitted = scheduler.tick()
    assert [event.row for event in emitted] == [b]


def test_asr_owned_submit_preserves_shared_inputs_and_outputs_match_public_submit():
    scheduler = AsrBatchScheduler(_FakeAsrModel())
    public_row = RowRef("public", 1, 0)
    owned_a, owned_b = RowRef("owned-a", 1, 0), RowRef("owned-b", 1, 0)
    for row in (public_row, owned_a, owned_b):
        scheduler.add_row(row)
    public = _asr_work(public_row)
    shared_mel = torch.arange(24, dtype=torch.float32).reshape(3, 8)
    shared_stno = torch.tensor([[1.0], [0], [0], [0]]).expand(4, 2).clone()
    mel_before = shared_mel.clone()
    stno_before = shared_stno.clone()
    scheduler.submit(public)
    for row in (owned_a, owned_b):
        scheduler.submit_owned(
            AsrWork(row=row, mel=shared_mel, mel_length=8, stno=shared_stno, audio_time=1.0)
        )

    assert scheduler._ready[public_row][0].mel.data_ptr() != public.mel.data_ptr()
    assert scheduler._ready[owned_a][0].mel is shared_mel
    assert scheduler._ready[owned_b][0].mel is shared_mel

    emissions = {item.row: item for item in scheduler.tick()}
    torch.testing.assert_close(shared_mel, mel_before)
    torch.testing.assert_close(shared_stno, stno_before)
    assert emissions[owned_a].words == emissions[owned_b].words
    assert emissions[owned_a].partial_tokens == emissions[owned_b].partial_tokens
    assert emissions[owned_a].row != emissions[owned_b].row
    # Returned cache rows are immutable views of one model result rather than
    # private clones; packing on the next tick is the isolation boundary.
    owned_a_state = scheduler._rows[owned_a]
    owned_b_state = scheduler._rows[owned_b]
    assert (
        owned_a_state.cache_channel.untyped_storage().data_ptr()
        == owned_b_state.cache_channel.untyped_storage().data_ptr()
    )


def test_asr_only_defensive_submit_scans_for_nonfinite(monkeypatch):
    scheduler = AsrBatchScheduler(_FakeAsrModel())
    public_row, owned_row = RowRef("public", 1, 0), RowRef("owned", 1, 0)
    scheduler.add_row(public_row)
    scheduler.add_row(owned_row)
    invalid = _asr_work(public_row)
    invalid.mel[0, 0] = torch.inf
    with pytest.raises(ValueError, match="finite"):
        scheduler.submit(invalid)

    monkeypatch.setattr(
        torch, "isfinite", lambda _value: pytest.fail("owned engine work must not be rescanned")
    )
    scheduler.submit_owned(_asr_work(owned_row))


def test_asr_row_can_flush_after_audio_was_consumed_before_end_signal():
    scheduler = AsrBatchScheduler(_FakeAsrModel())
    row = RowRef("s", 1, 0)
    scheduler.add_row(row)
    scheduler.submit(_asr_work(row))
    partial = scheduler.tick()[0]
    assert not partial.final

    final = scheduler.finalize_without_audio(row, 1.0)
    assert final.final
    assert [word.word for word in final.words] == ["word"]
    assert row not in scheduler._rows


def test_asr_decoder_failure_commits_no_rows_and_retry_is_clean():
    model = _FakeAsrModel()
    scheduler = AsrBatchScheduler(model)
    a, b = RowRef("a", 1, 0), RowRef("b", 1, 0)
    for row in (a, b):
        scheduler.add_row(row)
        scheduler.submit(_asr_work(row))
    model.decoding.fail_on_call = 2
    with pytest.raises(RuntimeError, match="injected"):
        scheduler.tick()
    assert scheduler.ready_rows == (a, b)
    assert all(
        state.hypothesis is None and not state.assembler.words and state.emitted_frames == 0
        for state in scheduler._rows.values()
    )
    model.decoding.fail_on_call = None
    model.decoding.calls = 0
    assert {event.row for event in scheduler.tick()} == {a, b}
    assert all(state.emitted_frames == 2 for state in scheduler._rows.values())


def test_asr_fairness_skips_idle_without_starving_ready_rows():
    scheduler = AsrBatchScheduler(_FakeAsrModel(), max_batch_rows=1)
    idle, b, c = (RowRef(name, 1, 0) for name in ("idle", "b", "c"))
    for row in (idle, b, c):
        scheduler.add_row(row)
    scheduler.submit(_asr_work(b))
    scheduler.submit(_asr_work(c))
    assert [event.row for event in scheduler.tick()] == [b]
    assert [event.row for event in scheduler.tick()] == [c]


def test_n3_compression_state_is_per_session_and_snapshots_are_private():
    scheduler = SortformerBatchScheduler(_fake_diarizer())
    scheduler.add_session("old")
    scheduler.add_session("new")
    scheduler._states["old"].spkcache_compressed = torch.tensor([True])
    scheduler._states["new"].spkcache_compressed = torch.tensor([False])
    packed = scheduler._pack_states(["new", "old"])
    assert packed.spkcache_compressed.tolist() == [False, True]
    scheduler._split_states(["new", "old"], packed)
    snapshot = scheduler.snapshot_session_state("old")
    scheduler.restore_session_state("new", snapshot)
    snapshot["spkcache_compressed"].fill_(False)
    assert scheduler._states["new"].spkcache_compressed.item() is True
