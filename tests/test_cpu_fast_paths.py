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


@pytest.mark.parametrize("lengths", [[23, 23], [23, 9], [1, 17], [0, 9], [0, 0]])
def test_dense_cpu_attention_matches_flex_attention(lengths):
    encoder = _encoder()
    x = torch.randn(len(lengths), max(lengths), 64)
    length = torch.tensor(lengths)
    with torch.inference_mode():
        dense, _ = encoder(audio_signal=x, length=length, bypass_pre_encode=True)
        encoder.dense_cpu_attention = False
        flex, _ = encoder(audio_signal=x, length=length, bypass_pre_encode=True)
    # Every frame, padding included: N3 upsamples by convolution before it
    # masks, so padded frames reach valid outputs. Empty rows must not be NaN.
    assert not dense.isnan().any()
    torch.testing.assert_close(dense, flex, rtol=0, atol=1e-5)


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
            _encoder(self_attention_model="abs_pos")(
                audio_signal=x, length=length, bypass_pre_encode=True
            )
            _encoder().bfloat16()(audio_signal=x.bfloat16(), length=length, bypass_pre_encode=True)
        _encoder().train()(audio_signal=x, length=length, bypass_pre_encode=True)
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
    assert not cached._cache  # and train() drops what was cached
    cached.eval()
    with torch.inference_mode(), torch.autocast("cpu", dtype=torch.bfloat16):
        cached(a)
        cached(a)
    assert len(calls) == 6  # autocast bypasses it too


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


def test_logits_argmax_can_differ_from_log_softmax_only_within_rounding():
    # The contract of decoding on raw logits: the same argmax in exact
    # arithmetic, but two outputs within float rounding may resolve the other
    # way after log-softmax (REVIEW-3's counterexample, 2**-26 apart).
    logits = torch.zeros(1025)
    logits[1] = 2.0**-26
    assert int(logits.argmax()) == 1
    assert int(logits.log_softmax(-1).argmax()) == 0
    logits[1] = 1e-3
    assert int(logits.log_softmax(-1).argmax()) == int(logits.argmax()) == 1


def test_label_loop_cpu_exit_installs_once_over_the_pinned_source():
    from nemo.collections.asr.parts.submodules.transducer_decoding.rnnt_label_looping import (
        GreedyBatchedRNNTLabelLoopingComputer as Computer,
    )

    from dicon_serve.model.asr_fast_paths import _install_label_loop_cpu_exit

    _install_label_loop_cpu_exit()
    patched = Computer.torch_impl
    _install_label_loop_cpu_exit()
    assert Computer.torch_impl is patched
    assert patched._speechrelay_cpu_exit
    assert not getattr(patched._speechrelay_original, "_speechrelay_cpu_exit", False)
