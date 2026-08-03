"""The prequant artifact loader, on a toy model.

The real artifact test is `test_serving_real.py::test_prequant_artifact_matches`;
these tests pin the two mechanisms that make the fast path fast, without paying
for a 3 GB restore.
"""
from __future__ import annotations

import copy

import torch
import torch.nn as nn

from dicon_serve.prequant import _load_packed_linears, _replace_meta_linears


class _Nested(nn.Module):
    def __init__(self):
        super().__init__()
        self.encoder = nn.Sequential(nn.Linear(7, 5))

    def forward(self, value):
        return self.encoder(value)


def test_placeholder_avoids_a_full_size_pack():
    """A correctly sized placeholder would pre-pack the real matrix and then
    throw it away — which is exactly the cost the artifact exists to avoid."""
    model = _Nested()
    assert _replace_meta_linears(model, exclude=()) == 1

    linear = model.encoder[0]
    placeholder, bias = linear._weight_bias()
    assert tuple(placeholder.shape) == (1, 1)
    assert bias is None
    # The real dimensions survive for introspection.
    assert (linear.in_features, linear.out_features) == (7, 5)


def test_loading_into_placeholders_is_bit_exact():
    torch.manual_seed(0)
    source = torch.ao.quantization.quantize_dynamic(
        _Nested().eval(), {nn.Linear}, dtype=torch.qint8, inplace=False)
    target = copy.deepcopy(_Nested().eval())
    assert _replace_meta_linears(target, exclude=()) == 1

    _load_packed_linears(target, source.state_dict())
    value = torch.randn(3, 7)
    torch.testing.assert_close(target(value), source(value), rtol=0, atol=0)


def test_meta_patch_is_restored_even_on_error():
    """The empty-init context patches a GLOBAL nn.Module method. If it ever
    leaked, every module built anywhere in the process would silently get meta
    parameters."""
    from dicon_serve.prequant import _init_empty_weights

    original = nn.Module.register_parameter
    try:
        with _init_empty_weights():
            assert nn.Module.register_parameter is not original
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert nn.Module.register_parameter is original
