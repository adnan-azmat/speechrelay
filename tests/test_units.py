"""Fast unit tests: no model, no audio, no network.

These cover the pure-numpy layer between the diarizer and the encoder, plus
config validation. They are the tests that catch an off-by-one in mask
alignment before it becomes a mysterious accuracy regression.
"""
import numpy as np
import pytest

from dicon_serve.streaming.alignment import StnoAligner
from dicon_serve.streaming.diarizer import (
    derive_stno_from_activity,
    fill_short_negative_gaps,
    remove_short_positive_runs,
    resample_stno_to_encoder,
    stno_from_slot_activity,
)


def make_aligner() -> StnoAligner:
    """The constants SE-DiCoN-en's preprocessor and subsampler actually produce."""
    return StnoAligner(
        sample_rate=16000, hop_samples=160, n_fft=512, stft_pad_amount=512,
        subsampling_factor=8, conv_all_paddings=2, conv_kernel_size=3,
        conv_stride=2, conv_ceil_mode=False, conv_repeat_num=3,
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
    short = np.zeros((4, 10), dtype=np.float32)     # only 0.8 s of diarizer output
    short[1] = 1.0
    pooled = resample_stno_to_encoder(short, n_samples, a)
    assert pooled.shape == (4, a.enc_len(n_samples))
    np.testing.assert_allclose(pooled.sum(axis=0), 1.0, atol=1e-6)
    assert pooled[0, -1] == pytest.approx(1.0)      # tail is silence, not target


def test_slot_mask_treats_every_other_slot_as_other():
    a = make_aligner()
    n_samples = 16000 * 2
    t = int(np.ceil(n_samples / 16000 * 12.5))
    activity = np.zeros((t, 4), dtype=np.float32)
    activity[:, 0] = 1.0            # slot 0 speaks throughout
    activity[t // 2:, 2] = 1.0      # slot 2 joins halfway
    stno = stno_from_slot_activity(activity, 0, n_samples, a)
    assert stno.shape == (4, a.enc_len(n_samples))
    # First half: target only. Second half: overlap.
    assert stno[1, 2] == pytest.approx(1.0)
    assert stno[3, -3] == pytest.approx(1.0)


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
    mask[:, 1] = 1.0                       # all-target
    torch.testing.assert_close(fddt(x, mask), x, rtol=0, atol=0)


def test_fddt_rejects_unsupported_variants():
    from dicon_serve.model.fddt import require_supported

    require_supported({"is_diagonal": True})               # fine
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
    PipelineConfig(nemo_path="a.nemo")              # fine


def test_config_rejects_double_quantization_and_gpu():
    from dicon_serve.pipeline import PipelineConfig

    with pytest.raises(ValueError, match="already int8"):
        PipelineConfig(prequant_artifact="b/", quantize_asr=True)
    with pytest.raises(ValueError, match="CPU serving build"):
        PipelineConfig(nemo_path="a.nemo", device="cuda")


def test_defaults_are_the_measured_deployment_config():
    """The defaults ARE the recommendation. Changing one should be deliberate."""
    from dicon_serve.pipeline import PipelineConfig

    cfg = PipelineConfig(nemo_path="a.nemo")
    assert cfg.att_context == [70, 13]          # 1.12 s ASR lookahead
    assert (cfg.diar_chunk_len, cfg.diar_right_context) == (12, 4)   # 1.28 s
    assert cfg.diar_fifo_len == 188             # NVIDIA's; 40 costs +11.1 pp DER
    assert cfg.quantize_diar is False           # int8 diarizer: no speed, -accuracy
    assert cfg.batched is True
    assert cfg.fuse_fddt_layers is True
