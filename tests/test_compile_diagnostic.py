"""Unit checks for the standalone Sortformer compile diagnostic."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import torch

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts/diagnose_sortformer_compile.py"
_SCRIPT_SPEC = importlib.util.spec_from_file_location(
    "diagnose_sortformer_compile", _SCRIPT_PATH)
assert _SCRIPT_SPEC is not None and _SCRIPT_SPEC.loader is not None
_SCRIPT = importlib.util.module_from_spec(_SCRIPT_SPEC)
sys.modules[_SCRIPT_SPEC.name] = _SCRIPT
_SCRIPT_SPEC.loader.exec_module(_SCRIPT)
FixedInput = _SCRIPT.FixedInput
_agreement = _SCRIPT._agreement
_batch_sizes = _SCRIPT._batch_sizes
_counter_delta = _SCRIPT._counter_delta


class _FakeModules:
    @staticmethod
    def init_streaming_state(batch_size, async_streaming, device):
        assert async_streaming
        return SimpleNamespace(
            fifo=torch.zeros(batch_size, 1, device=device),
            fifo_preds=None, spk_perm=None)


class _FakeModel:
    sortformer_modules = _FakeModules()

    @staticmethod
    def forward_streaming_step(processed_signal, processed_signal_length,
                               streaming_state, total_preds,
                               left_offset, right_offset):
        del processed_signal_length, total_preds, left_offset, right_offset
        streaming_state.fifo = streaming_state.fifo + 1
        predictions = processed_signal.mean(dim=-1, keepdim=True).expand(-1, -1, 4)
        return streaming_state, predictions


def test_compile_diagnostic_agreement_checks_predictions_and_evolving_state():
    model = _FakeModel()
    fixed = FixedInput(
        "test", torch.arange(24, dtype=torch.float32).reshape(2, 4, 3),
        torch.tensor([4, 4]), 1, 2)

    result = _agreement(
        model, model.forward_streaming_step, fixed,
        n_slots=4, steps=3, atol=0, rtol=0)

    assert result == {
        "passed": True, "steps": 3, "tensors_checked": 6, "max_abs": 0.0}


def test_compile_diagnostic_counter_delta_and_batch_size_parser():
    assert _counter_delta(
        {"stats": {"unique_graphs": 2}},
        {"stats": {"unique_graphs": 3}, "frames": {"ok": 4}},
    ) == {"stats": {"unique_graphs": 1}, "frames": {"ok": 4}}
    assert _batch_sizes("1,2,4") == [1, 2, 4]
    with pytest.raises(Exception, match="positive"):
        _batch_sizes("1,0")
