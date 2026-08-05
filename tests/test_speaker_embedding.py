from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from dicon_serve.streaming.speaker_embedding import SpeakerEmbeddingAdapter

_EVAL_PATH = (
    Path(__file__).resolve().parents[1] / "scripts/evaluate_speaker_matching.py"
)
_EVAL_SPEC = importlib.util.spec_from_file_location(
    "evaluate_speaker_matching", _EVAL_PATH
)
assert _EVAL_SPEC is not None and _EVAL_SPEC.loader is not None
_EVAL = importlib.util.module_from_spec(_EVAL_SPEC)
sys.modules[_EVAL_SPEC.name] = _EVAL
_EVAL_SPEC.loader.exec_module(_EVAL)
MatchPolicy = _EVAL.MatchPolicy
match_session = _EVAL.match_session
summarize = _EVAL.summarize


class _FakeSpeakerModel(torch.nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.anchor = torch.nn.Parameter(torch.ones(1))
        self._cfg = SimpleNamespace(decoder=SimpleNamespace(emb_sizes=3))
        self.last_signal = None
        self.last_lengths = None

    def forward(self, input_signal, input_signal_length):
        self.last_signal = input_signal.clone()
        self.last_lengths = input_signal_length.clone()
        rows = []
        for signal, length in zip(input_signal, input_signal_length):
            valid = signal[: int(length)]
            rows.append(torch.stack((valid.sum(), valid.mean(), length.float())))
        embeddings = torch.stack(rows)
        return torch.zeros((len(rows), 2)), embeddings


def _adapter(model=None):
    return SpeakerEmbeddingAdapter.from_loaded(
        model or _FakeSpeakerModel(), min_audio_s=0.001, max_audio_s=0.01
    )


def test_embed_batch_pads_variable_lengths_and_normalizes():
    model = _FakeSpeakerModel()
    adapter = _adapter(model)
    audios = [np.ones(16, dtype=np.float32), np.full(80, 2.0, dtype=np.float32)]

    result = adapter.embed_batch(audios)

    assert result.shape == (2, 3)
    np.testing.assert_allclose(np.linalg.norm(result, axis=1), 1.0, atol=1e-6)
    assert model.last_signal.device.type == "cpu"
    assert model.last_signal.dtype == torch.float32
    assert model.last_signal.shape == (2, 80)
    assert torch.equal(model.last_lengths, torch.tensor([16, 80]))
    assert torch.count_nonzero(model.last_signal[0, 16:]) == 0
    assert model.training is False


def test_metadata_does_not_expose_a_host_path():
    adapter = SpeakerEmbeddingAdapter.from_loaded(
        _FakeSpeakerModel(),
        checkpoint_name="/secret/models/titanet-l.nemo",
        min_audio_s=0.25,
        max_audio_s=12.0,
    )

    assert adapter.metadata() == {
        "adapter": "nemo_titanet_speaker_embedding",
        "checkpoint": "titanet-l.nemo",
        "device": "cpu",
        "precision": "float32",
        "sample_rate_hz": 16000,
        "embedding_dim": 3,
        "l2_normalized": True,
        "min_audio_s": 0.25,
        "max_audio_s": 12.0,
    }


@pytest.mark.parametrize(
    ("audio", "error"),
    [
        (np.ones(16, dtype=np.float64), TypeError),
        (np.ones((16, 1), dtype=np.float32), ValueError),
        (np.ones(15, dtype=np.float32), ValueError),
        (np.ones(161, dtype=np.float32), ValueError),
        (np.r_[np.ones(15, dtype=np.float32), np.nan].astype(np.float32), ValueError),
    ],
)
def test_rejects_invalid_audio(audio, error):
    with pytest.raises(error):
        _adapter().embed_batch([audio])


def test_rejects_empty_batch_and_wrong_sample_rate():
    adapter = _adapter()
    with pytest.raises(ValueError, match="at least one"):
        adapter.embed_batch([])
    with pytest.raises(ValueError, match="16000 Hz"):
        adapter.embed_batch([np.ones(16, dtype=np.float32)], sample_rate=8000)


class _BadOutputModel(_FakeSpeakerModel):
    def forward(self, input_signal, input_signal_length):
        return torch.zeros((len(input_signal), 2)), torch.zeros((len(input_signal), 3))


def test_rejects_degenerate_model_output():
    with pytest.raises(RuntimeError, match="zero-norm"):
        _adapter(_BadOutputModel()).embed_batch([np.ones(16, dtype=np.float32)])


@pytest.mark.parametrize(
    ("minimum", "maximum"),
    [(0.0, 1.0), (float("nan"), 1.0), (2.0, 1.0), (1.0, float("inf"))],
)
def test_rejects_invalid_duration_bounds(minimum, maximum):
    with pytest.raises(ValueError):
        SpeakerEmbeddingAdapter.from_loaded(
            _FakeSpeakerModel(), min_audio_s=minimum, max_audio_s=maximum
        )


def test_matching_uses_accumulated_evidence_and_consecutive_decisions():
    evidence = [
        {
            "slot": 0,
            "end_s": 1.0,
            "duration_s": 1.0,
            "embedding": np.array([1.0, 0.0], dtype=np.float32),
        },
        {
            "slot": 1,
            "end_s": 1.0,
            "duration_s": 1.0,
            "embedding": np.array([0.0, 1.0], dtype=np.float32),
        },
        {
            "slot": 0,
            "end_s": 2.0,
            "duration_s": 1.0,
            "embedding": np.array([0.9, 0.1], dtype=np.float32),
        },
        {
            "slot": 1,
            "end_s": 2.0,
            "duration_s": 1.0,
            "embedding": np.array([0.1, 0.9], dtype=np.float32),
        },
    ]
    policy = MatchPolicy(
        threshold=0.8, margin=0.2, min_evidence_s=1.0, consecutive_windows=2
    )

    decision = match_session(np.array([1.0, 0.0], dtype=np.float32), evidence, policy)

    assert decision["locked_slot"] == 0
    assert decision["lock_end_s"] == 2.0
    assert len(decision["timeline"]) == 2


def test_matching_summary_keeps_absence_and_rejection_denominators_separate():
    rows = [
        {"target_present": True, "correct": True, "locked_slot": 0, "lock_end_s": 2.0},
        {
            "target_present": True,
            "correct": False,
            "locked_slot": None,
            "lock_end_s": None,
        },
        {
            "target_present": False,
            "correct": False,
            "locked_slot": 1,
            "lock_end_s": 1.0,
        },
        {
            "target_present": False,
            "correct": False,
            "locked_slot": None,
            "lock_end_s": None,
        },
    ]

    metrics = summarize(rows)

    assert metrics["identification_accuracy"] == 0.5
    assert metrics["false_rejection_rate"] == 0.5
    assert metrics["false_accept_rate"] == 0.5
    assert metrics["correct_lock_latency_s"]["p50"] == 2.0
