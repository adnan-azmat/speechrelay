"""Exact alignment between audio samples, diarizer frames and encoder frames.

The STNO mask must have *exactly* as many frames as the encoder emits — one
frame off and conditioning silently drifts against the acoustics. Rather than
hardcoding a frame rate, `StnoAligner` reads every constant off the loaded model
once and then holds only plain ints (so it is picklable and cheap to copy).

The length formulas replicate NeMo's `FilterbankFeatures.get_seq_len`
(`features.py`) and `ConvSubsampling.calc_length` (`subsampling.py`) exactly.
`test_serving_real.py::test_stno_length_matches_the_real_encoder` asserts that
`enc_len(n)` equals the real encoder's frame count at awkward durations — an
earlier reimplementation that modelled the subsampler as ceil/ceil/floor instead
of three floor-mode stride-2 convs was off by one frame at 15 s.

For this checkpoint the numbers work out to: 10 ms mel hop x subsampling 8 =
**80 ms encoder frames = 12.5 Hz**, which is also the streaming Sortformer's
output rate. That coincidence is why diarizer frames map onto encoder frames
without resampling artifacts.
"""

import math
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class StnoAligner:
    """Maps sample-level speaker activity to exact encoder-output frame counts."""

    sample_rate: int
    hop_samples: int          # mel hop in samples (160)
    n_fft: int
    stft_pad_amount: int      # total STFT padding (2 * (n_fft // 2) when center=True)
    subsampling_factor: int   # encoder subsampling (8)
    # ConvSubsampling internals, for the exact output-length formula:
    conv_all_paddings: int
    conv_kernel_size: int
    conv_stride: int
    conv_ceil_mode: bool
    conv_repeat_num: int

    @classmethod
    def from_model(cls, model) -> "StnoAligner":
        featurizer = model.preprocessor.featurizer
        pre_encode = model.encoder.pre_encode
        pad_amount = featurizer.stft_pad_amount
        pad_amount = pad_amount * 2 if pad_amount is not None else (featurizer.n_fft // 2) * 2
        return cls(
            sample_rate=int(model.cfg.sample_rate),
            hop_samples=int(featurizer.hop_length),
            n_fft=int(featurizer.n_fft),
            stft_pad_amount=int(pad_amount),
            subsampling_factor=int(model.cfg.encoder.subsampling_factor),
            conv_all_paddings=int(pre_encode._left_padding) + int(pre_encode._right_padding),
            conv_kernel_size=int(pre_encode._kernel_size),
            conv_stride=int(pre_encode._stride),
            conv_ceil_mode=bool(pre_encode._ceil_mode),
            conv_repeat_num=int(pre_encode._sampling_num),
        )

    @property
    def samples_per_frame(self) -> int:
        return self.hop_samples * self.subsampling_factor

    @property
    def frame_seconds(self) -> float:
        return self.samples_per_frame / self.sample_rate

    def mel_len(self, n_samples: int) -> int:
        """FilterbankFeatures.get_seq_len: floor((n + pad_amount - n_fft) / hop)."""
        return (n_samples + self.stft_pad_amount - self.n_fft) // self.hop_samples

    def enc_len(self, n_samples: int) -> int:
        """Encoder output frames for `n_samples` of audio."""
        length = float(self.mel_len(n_samples))
        add_pad = self.conv_all_paddings - self.conv_kernel_size
        for _ in range(self.conv_repeat_num):
            length = (length + add_pad) / self.conv_stride + 1.0
            length = math.ceil(length) if self.conv_ceil_mode else math.floor(length)
        return int(length)

    def pool(self, activity: np.ndarray, n_samples: int | None = None) -> np.ndarray:
        """(S, n_samples) sample-level activity -> (S, enc_len), by mean pooling.

        Frame f nominally covers samples [f*spf, (f+1)*spf). The conv receptive
        fields differ by a frame or so at the edges; what matters — and is
        tested — is that the output length matches the encoder exactly and the
        mapping is monotone at `samples_per_frame` resolution.
        """
        if activity.ndim != 2:
            raise ValueError(f"activity must be two-dimensional, got {activity.shape}")
        n_samples = activity.shape[1] if n_samples is None else n_samples
        t_enc = self.enc_len(n_samples)
        spf = self.samples_per_frame
        n_need = t_enc * spf
        if n_need >= n_samples:
            padded = np.pad(activity[:, :n_samples], ((0, 0), (0, n_need - n_samples)))
        else:
            padded = activity[:, :n_need]
        return padded.reshape(activity.shape[0], t_enc, spf).mean(axis=-1)

    def seconds_to_frames(self, seconds: float) -> int:
        return int(round(seconds / self.frame_seconds))
