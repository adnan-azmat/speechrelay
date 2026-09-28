"""The 2026-09-28 CPU fast paths change no output (workspace
docs/planning/2026-09-28/n3-efficiency/): N3's dense attention against eager
FlexAttention, and the ASR's cached positional projection and logits argmax."""

import pytest
import torch

pytest.importorskip("nemo")


def _encoder(**overrides):
    from dicon_serve.streaming.n3_private.transformer_encoder import TransformerEncoder

    torch.manual_seed(0)
    options = {
        "feat_in": 16,
        "d_model": 64,
        "n_heads": 4,
        "n_layers": 3,
        "self_attention_model": "rope",
        "drop_rate": 0.0,
        "dropout_pre_encoder": 0.0,
    }
    return TransformerEncoder(**{**options, **overrides}).eval()


@pytest.mark.parametrize("lengths", [[23, 23], [23, 9], [1, 17]])
def test_dense_cpu_attention_matches_flex_attention(lengths):
    encoder = _encoder()
    x = torch.randn(len(lengths), max(lengths), 64)
    length = torch.tensor(lengths)
    with torch.inference_mode():
        dense, _ = encoder(audio_signal=x, length=length, bypass_pre_encode=True)
        encoder.dense_cpu_attention = False
        flex, _ = encoder(audio_signal=x, length=length, bypass_pre_encode=True)
    for row, n in enumerate(lengths):
        # Padded frames are never read downstream; valid frames must agree.
        torch.testing.assert_close(dense[row, :, :n], flex[row, :, :n], rtol=0, atol=1e-5)


def test_dense_path_is_not_used_where_it_would_change_the_maths():
    from dicon_serve.streaming.n3_private import transformer_encoder as te

    calls = []
    original = te._dense_masked_attention
    te._dense_masked_attention = lambda *args: calls.append(1) or original(*args)
    try:
        x, length = torch.randn(1, 12, 64), torch.tensor([12])
        with torch.inference_mode():
            _encoder(causal_tail_len=4)(audio_signal=x, length=length, bypass_pre_encode=True)
            _encoder(attn_mode="causal")(audio_signal=x, length=length, bypass_pre_encode=True)
        assert calls == []
        with torch.inference_mode():
            _encoder()(audio_signal=x, length=length, bypass_pre_encode=True)
        assert len(calls) == 3  # one per layer
    finally:
        te._dense_masked_attention = original


def test_cached_projection_reuses_only_an_equal_input():
    from dicon_serve.model.asr_fast_paths import CachedProjection

    inner = torch.nn.Linear(8, 8)
    calls = []
    inner.register_forward_hook(lambda *_: calls.append(1))
    cached = CachedProjection(inner).eval()
    a = torch.randn(1, 5, 8)
    with torch.inference_mode():
        first = cached(a)
        again = cached(a.clone())
        other = cached(a + 1)
    assert len(calls) == 2
    torch.testing.assert_close(again, first, rtol=0, atol=0)
    torch.testing.assert_close(other, inner(a + 1), rtol=0, atol=0)
    with torch.enable_grad():
        cached.train()(a)
    assert len(calls) == 4  # training and grad bypass the cache


def test_install_caches_every_positional_projection_and_returns_logits():
    from types import SimpleNamespace

    from dicon_serve.model.asr_fast_paths import CachedProjection, install

    class Attention(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.linear_pos = torch.nn.Linear(4, 4)
            self.pos_bias_u = torch.nn.Parameter(torch.zeros(1))

    model = torch.nn.Sequential(Attention(), Attention())
    model.joint = SimpleNamespace(log_softmax=None)
    install(model)
    install(model)  # idempotent: no cache wrapped in a cache
    assert all(type(m.linear_pos) is CachedProjection for m in model if isinstance(m, Attention))
    assert all(
        type(m.linear_pos.inner) is torch.nn.Linear for m in model if isinstance(m, Attention)
    )
    assert model.joint.log_softmax is False
