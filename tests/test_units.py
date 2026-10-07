"""Fast unit tests: no model, no audio, no network.

These cover the pure-numpy layer between the diarizer and the encoder, plus
config validation. They are the tests that catch an off-by-one in mask
alignment before it becomes a mysterious accuracy regression.
"""

import sys

import numpy as np
import pytest

from dicon_serve.streaming.alignment import StnoAligner
from dicon_serve.streaming.diarizer import (
    derive_stno_from_activity,
    fill_short_negative_gaps,
    remove_short_positive_runs,
    resample_stno_to_encoder,
    slot_conditioning_from_probs,
    stno_from_slot_activity,
)


def make_aligner() -> StnoAligner:
    """The constants SE-DiCoN-en's preprocessor and subsampler actually produce."""
    return StnoAligner(
        sample_rate=16000,
        hop_samples=160,
        n_fft=512,
        stft_pad_amount=512,
        subsampling_factor=8,
        conv_all_paddings=2,
        conv_kernel_size=3,
        conv_stride=2,
        conv_ceil_mode=False,
        conv_repeat_num=3,
    )


# --------------------------------------------------------------------- aligner


def test_frame_geometry():
    a = make_aligner()
    assert a.samples_per_frame == 1280
    assert a.frame_seconds == pytest.approx(0.08)
    assert a.seconds_to_frames(1.28) == 16


def test_enc_len_is_monotone_and_near_the_nominal_rate():
    a = make_aligner()
    lengths = [a.enc_len(n) for n in range(16000, 16000 * 30, 16000)]
    assert lengths == sorted(lengths)
    for seconds, t in enumerate(lengths, start=1):
        # 12.5 frames per second, give or take one frame of STFT/conv edge
        # effect. `enc_len(16000)` is 13, not 12 — center padding buys a frame.
        assert 12.5 * seconds - 1 <= t <= 12.5 * seconds + 1


def test_pool_matches_enc_len_and_preserves_mean():
    a = make_aligner()
    n = 16000 * 3 + 777
    activity = np.ones((2, n), dtype=np.float32)
    pooled = a.pool(activity)
    assert pooled.shape == (2, a.enc_len(n))
    # Interior frames are fully covered; only the padded tail frame can dip.
    assert pooled[:, :-1].min() == pytest.approx(1.0)


# ------------------------------------------------------------------- STNO math


def test_stno_channels_are_a_simplex():
    target = np.array([0, 1, 1, 0], dtype=np.float32)
    other = np.array([0, 0, 1, 1], dtype=np.float32)
    stno = derive_stno_from_activity(target, other)
    assert stno.shape == (4, 4)
    np.testing.assert_allclose(stno.sum(axis=0), 1.0)
    # frame 0 silence, 1 target-only, 2 overlap, 3 non-target
    np.testing.assert_allclose(stno[:, 0], [1, 0, 0, 0])
    np.testing.assert_allclose(stno[:, 1], [0, 1, 0, 0])
    np.testing.assert_allclose(stno[:, 2], [0, 0, 0, 1])
    np.testing.assert_allclose(stno[:, 3], [0, 0, 1, 0])


def test_resample_pads_short_diarizer_output_with_silence():
    a = make_aligner()
    n_samples = 16000 * 4
    short = np.zeros((4, 10), dtype=np.float32)  # only 0.8 s of diarizer output
    short[1] = 1.0
    pooled = resample_stno_to_encoder(short, n_samples, a)
    assert pooled.shape == (4, a.enc_len(n_samples))
    np.testing.assert_allclose(pooled.sum(axis=0), 1.0, atol=1e-6)
    assert pooled[0, -1] == pytest.approx(1.0)  # tail is silence, not target


def test_slot_mask_treats_every_other_slot_as_other():
    a = make_aligner()
    n_samples = 16000 * 2
    t = int(np.ceil(n_samples / 16000 * 12.5))
    activity = np.zeros((t, 4), dtype=np.float32)
    activity[:, 0] = 1.0  # slot 0 speaks throughout
    activity[t // 2 :, 2] = 1.0  # slot 2 joins halfway
    stno = stno_from_slot_activity(activity, 0, n_samples, a)
    assert stno.shape == (4, a.enc_len(n_samples))
    # First half: target only. Second half: overlap.
    assert stno[1, 2] == pytest.approx(1.0)
    assert stno[3, -3] == pytest.approx(1.0)


def test_sortformer_conditioning_modes_preserve_confidence_as_documented():
    probs = np.array([[0.1, 0.5, 0.9]], dtype=np.float32)
    np.testing.assert_array_equal(
        slot_conditioning_from_probs(probs, mask_mode="hard"), [[0, 1, 1]]
    )
    np.testing.assert_allclose(slot_conditioning_from_probs(probs, mask_mode="soft"), probs)
    flat = slot_conditioning_from_probs(probs, mask_mode="sharp", soft_gamma=0.7)
    assert probs[0, 0] < flat[0, 0] < 0.5
    assert flat[0, 1] == pytest.approx(0.5)
    assert 0.5 < flat[0, 2] < probs[0, 2]
    np.testing.assert_allclose(
        slot_conditioning_from_probs(probs, mask_mode="sharp", soft_gamma=1.0), probs, atol=2e-8
    )


def test_soft_slot_mask_is_still_a_simplex():
    a = make_aligner()
    probs = np.array([[0.2, 0.7], [0.8, 0.4], [0.6, 0.9]], dtype=np.float32)
    conditioning = slot_conditioning_from_probs(probs, mask_mode="soft")
    stno = stno_from_slot_activity(conditioning, 0, 3 * 1280, a)
    np.testing.assert_allclose(stno.sum(axis=0), 1.0, atol=1e-6)


def test_soft_conditioning_keeps_confidence_except_where_smoothing_changes_a_run():
    probs = np.array([[0.2], [0.8], [0.2], [0.8], [0.8], [0.2]], dtype=np.float32)
    got = slot_conditioning_from_probs(probs, mask_mode="soft", min_on_s=2.0, frame_hz=1.0)
    np.testing.assert_allclose(got[:, 0], [0.2, 0.0, 0.2, 0.8, 0.8, 0.2])


# ------------------------------------------------------------------- smoothing


def test_remove_short_runs_is_not_a_no_op():
    """np.diff on a BOOLEAN array is XOR, which makes the obvious version a
    silent no-op. That bug shipped upstream for months; this test pins the fix."""
    mask = np.array([0, 1, 0, 1, 1, 1, 0, 1, 1, 0], dtype=np.float32)
    got = remove_short_positive_runs(mask, min_frames=3)
    np.testing.assert_array_equal(got, [0, 0, 0, 1, 1, 1, 0, 0, 0, 0])


def test_remove_short_runs_is_identity_below_threshold():
    mask = np.array([0, 1, 1, 0], dtype=np.float32)
    np.testing.assert_array_equal(remove_short_positive_runs(mask, 1), mask)
    np.testing.assert_array_equal(remove_short_positive_runs(mask, 0), mask)


def test_fill_gaps_only_bridges_interior_gaps():
    mask = np.array([0, 0, 1, 0, 1, 0, 0, 0, 1], dtype=np.float32)
    got = fill_short_negative_gaps(mask, max_gap_frames=1)
    # The single interior gap at index 3 is bridged; the leading gap and the
    # 3-frame gap are not.
    np.testing.assert_array_equal(got, [0, 0, 1, 1, 1, 0, 0, 0, 1])


# ------------------------------------------------------------------------ FDDT


def test_fddt_is_an_identity_at_init_under_an_all_target_mask():
    """`fddt_init='suppressive'` makes the target and overlap branches exact
    identities, which is what lets a warm start from the unconditioned model
    begin unperturbed. It is a property of the INIT, not of trained weights."""
    import torch

    from dicon_serve.model.fddt import FDDT

    fddt = FDDT(d_model=8, non_target_rate=0.5, fddt_init="suppressive")
    x = torch.randn(2, 5, 8)
    mask = torch.zeros(2, 4, 5)
    mask[:, 1] = 1.0  # all-target
    torch.testing.assert_close(fddt(x, mask), x, rtol=0, atol=0)


def test_fddt_rejects_unsupported_variants():
    from dicon_serve.model.fddt import require_supported

    require_supported({"is_diagonal": True})  # fine
    with pytest.raises(ValueError, match="full-matrix"):
        require_supported({"is_diagonal": False})
    with pytest.raises(ValueError, match="bias_only"):
        require_supported({"bias_only": True})
    with pytest.raises(ValueError, match="low-rank"):
        require_supported({"low_rank": {"rank": 8}})


# ---------------------------------------------------------------------- config


def test_config_requires_exactly_one_weight_source():
    from dicon_serve.pipeline import PipelineConfig

    with pytest.raises(ValueError, match="exactly one"):
        PipelineConfig()
    with pytest.raises(ValueError, match="exactly one"):
        PipelineConfig(nemo_path="a.nemo", prequant_artifact="b/")
    PipelineConfig(nemo_path="a.nemo")  # fine


def test_config_rejects_double_quantization_and_gpu():
    from dicon_serve.pipeline import PipelineConfig

    with pytest.raises(ValueError, match="already int8"):
        PipelineConfig(prequant_artifact="b/", quantize_asr=True)
    with pytest.raises(ValueError, match="CPU serving build"):
        PipelineConfig(nemo_path="a.nemo", device="cuda")
    with pytest.raises(ValueError, match="diar_mask_mode"):
        PipelineConfig(nemo_path="a.nemo", diar_mask_mode="adaptive")
    with pytest.raises(ValueError, match="diar_soft_gamma"):
        PipelineConfig(nemo_path="a.nemo", diar_soft_gamma=0)


def test_blank_bias_only_shifts_the_blank_logit():
    import types

    import torch
    from torch import nn

    from dicon_serve.model.decode_bias import apply_blank_bias, remove_blank_bias

    output = nn.Linear(2, 4)
    with torch.no_grad():
        output.weight.zero_()
        output.bias.copy_(torch.tensor([1.0, 2.0, 3.0, 4.0]))
    joint = types.SimpleNamespace(
        num_classes_with_blank=4, num_extra_outputs=0, joint_net=nn.Sequential(nn.Tanh(), output)
    )
    model = types.SimpleNamespace(joint=joint)
    x = torch.zeros((1, 2))
    assert apply_blank_bias(model, 0.5) == 3
    torch.testing.assert_close(model.joint.joint_net(x), torch.tensor([[1.0, 2.0, 3.0, 3.5]]))
    apply_blank_bias(model, 0.25)
    torch.testing.assert_close(model.joint.joint_net(x), torch.tensor([[1.0, 2.0, 3.0, 3.75]]))
    remove_blank_bias(model)
    torch.testing.assert_close(model.joint.joint_net(x), torch.tensor([[1.0, 2.0, 3.0, 4.0]]))


def test_defaults_follow_owner_low_latency_profile():
    """The defaults ARE the recommendation. Changing one should be deliberate."""
    from dicon_serve.pipeline import PipelineConfig
    from dicon_serve.service.config import ServiceConfig

    cfg = PipelineConfig(nemo_path="a.nemo")
    assert cfg.att_context == [70, 1]  # 160 ms nominal ASR buffer
    assert (cfg.diar_chunk_len, cfg.diar_right_context) == (3, 1)  # 320 ms
    assert cfg.diar_fifo_len == cfg.diar_spkcache_len == 264
    assert cfg.diar_spkcache_update_period == 222
    assert cfg.quantize_diar is False  # int8 diarizer: no speed, -accuracy
    assert cfg.diar_mask_mode == "hard"  # preserve hard MT conditioning
    assert cfg.diar_soft_gamma == 1.0
    assert cfg.blank_bias == 0.0
    assert cfg.batched is True
    assert cfg.fuse_fddt_layers is True
    service = ServiceConfig()
    assert service.max_sessions == 4
    assert service.max_enrolled_asr_rows == 1
    assert service.max_sessions_with_enrollment == 1


def test_enrollment_kv_cache_matches_multihead_attention():
    """Caching K/V must be a pure speed change, not a numerical one.

    The block no longer calls `nn.MultiheadAttention.forward`; it projects the
    memory once and runs attention itself. This pins the new path against the
    module it replaced, including the key-padding mask and the inactive-row
    convention (all keys masked but position 0, which is what keeps softmax
    from producing NaN for a speaker with no enrollment).
    """
    import torch

    from dicon_serve.model.enrollment import CrossAttentionEnrollBlock

    torch.manual_seed(0)
    d_model, heads, batch, queries, memory_frames = 64, 8, 3, 5, 17
    block = CrossAttentionEnrollBlock(d_model, num_heads=heads, dropout=0.0).eval()
    # A zero-output block is an exact identity, which would hide any error in
    # the attention it wraps. Give ffn2 and the gate real values first.
    with torch.no_grad():
        block.ffn2.weight.normal_(0, 0.02)
        block.ffn2.bias.normal_(0, 0.02)
        block.gate.fill_(0.7)

    query = torch.randn(batch, queries, d_model)
    memory = torch.randn(batch, memory_frames, d_model)
    mask = torch.zeros(batch, memory_frames, dtype=torch.bool)
    mask[0, 12:] = True  # a short enrollment, zero-padded
    mask[2, :] = True  # no enrollment at all ...
    mask[2, 0] = False  # ... except the NaN guard key
    active = torch.tensor([True, True, False]).view(batch, 1, 1)

    with torch.inference_mode():
        reference, _ = block.attn(query, memory, memory, key_padding_mask=mask, need_weights=False)
        cached = block._attend(query, block.project_memory(memory), mask)
    torch.testing.assert_close(cached, reference, rtol=0, atol=0)
    assert not torch.isnan(cached).any()

    # And through the full block, including the active-row gating.
    with torch.inference_mode():
        out = block(query, block.project_memory(memory), key_padding_mask=mask, active_mask=active)
    assert not torch.allclose(out[0], query[0])  # enrolled rows are changed
    torch.testing.assert_close(out[2], query[2])  # inactive row is untouched


def test_projected_enrollment_memory_is_packed_key_then_value():
    """Layout matters: batch packing pads time and concatenates on batch."""
    import torch

    from dicon_serve.model.enrollment import CrossAttentionEnrollBlock

    torch.manual_seed(1)
    block = CrossAttentionEnrollBlock(32, num_heads=4, dropout=0.0).eval()
    memory = torch.randn(2, 7, 32)
    with torch.inference_mode():
        packed = block.project_memory(memory)
    assert packed.shape == (2, 7, 64)
    key, value = packed.chunk(2, dim=-1)
    weight, bias = block.attn.in_proj_weight, block.attn.in_proj_bias
    torch.testing.assert_close(key, memory @ weight[32:64].T + bias[32:64])
    torch.testing.assert_close(value, memory @ weight[64:].T + bias[64:])


def test_error_logs_carry_a_traceback_but_client_errors_do_not():
    """Operators need the cause; clients must not learn the filesystem.

    A worker that died on a bad artifact path used to log only
    `"exception":"RuntimeError"`, which is not enough to fix anything.
    """
    import json
    import logging

    from dicon_serve.service.errors import InvalidRequest
    from dicon_serve.service.logging import JsonFormatter
    from dicon_serve.service.scheduler import _safe_error

    try:
        raise FileNotFoundError("/srv/models/se_dicon_int8/manifest.json")
    except FileNotFoundError:
        record = logging.LogRecord(
            "dicon_serve", logging.ERROR, __file__, 0, "worker.failed", None, sys.exc_info()
        )
        payload = json.loads(JsonFormatter().format(record))
        assert payload["exception"] == "FileNotFoundError"
        assert "manifest.json" in payload["traceback"]
        # The same exception reaching a client is stripped to a generic one.
        safe = _safe_error(sys.exc_info()[1])
        assert type(safe) is RuntimeError
        assert "manifest.json" not in str(safe)
    # A validation error is deliberately passed through so callers can fix it.
    assert isinstance(_safe_error(InvalidRequest("chunk too large")), InvalidRequest)


def test_default_diarizer_resolution_does_not_select_another_snapshot(tmp_path):
    from dicon_serve.streaming.diarizer import DEFAULT_N3_REVISION, resolve_sortformer_nemo

    snapshots = tmp_path / "hub/models--nvidia--Nemotron-3-Diarization/snapshots"
    other = snapshots / "ffffffffffffffffffffffffffffffffffffffff"
    other.mkdir(parents=True)
    (other / "other.nemo").touch()
    with pytest.raises(FileNotFoundError, match=DEFAULT_N3_REVISION):
        resolve_sortformer_nemo(hf_home=str(tmp_path))
    released = snapshots / DEFAULT_N3_REVISION
    released.mkdir()
    checkpoint = released / "Nemotron-3-Diarization.nemo"
    checkpoint.touch()
    assert resolve_sortformer_nemo(hf_home=str(tmp_path)) == checkpoint
