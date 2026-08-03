"""FDDT — Frame-level Diarization Dependent Transformations.

FDDT is how the diarizer talks to the ASR encoder. Every encoder layer input is
rewritten as a per-frame convex blend of four class-specific affine transforms,
selected by the STNO mask:

    out[b, t] = sum_c  m[b, c, t] * (h[b, t] * w_c + b_c)

with the four STNO channels in the fixed order

    0 silence   1 target   2 non_target   3 overlap

Ported from DiCoW (TS-ASR-Whisper `src/models/dicow/FDDT.py`). SE-DiCoN-en uses
the **diagonal** form only: each `w_c` is a vector in R^d, not a matrix, so a
branch is an elementwise affine rather than a matmul. That is what makes the
fusion in `fddt_fused.py` possible.

Identity property, relied on by the streaming tests: with `fddt_init` set to
`suppressive` the target and overlap branches are exact identities, so an
all-target mask ([0, 1, 0, 0] on every frame) gives FDDT(x) == x.

Only the shapes SE-DiCoN-en actually ships are supported. Anything else raises
rather than silently taking an untested path — see `require_supported`.
"""

import torch
from torch import nn


class DiagonalAffine(nn.Module):
    """Elementwise affine: out = input * weight + bias, both in R^{d_model}."""

    def __init__(self, d_model: int, init_eye_val: float = 0.0,
                 fddt_init: str = "suppressive"):
        super().__init__()
        self.weight = nn.Parameter(torch.full((d_model,), float(init_eye_val)))
        self.bias = nn.Parameter(torch.zeros(d_model))
        if fddt_init == "non-disturbing":
            with torch.no_grad():
                self.weight.fill_(1.0)
        elif fddt_init != "suppressive":
            raise ValueError(
                f"fddt_init={fddt_init!r}: SE-DiCoN-en was trained with "
                "'suppressive'; other inits are not supported for serving"
            )

    def forward(self, x):
        return x * self.weight + self.bias


class FDDT(nn.Module):
    """Per-frame convex blend of four class-specific diagonal affines.

    forward(hidden_states (B, T, D), stno_mask (B, 4, T)) -> (B, T, D).
    Mask channels are soft probabilities that sum to ~1 per frame; the model was
    trained with Gaussian noise on them, so it consumes soft masks natively.
    """

    #: STNO channel order, and the attribute holding each channel's branch.
    BRANCHES = ("silence_linear", "target_linear", "non_target_linear", "overlap_linear")

    def __init__(self, d_model: int, non_target_rate: float = 1.0,
                 fddt_init: str = "suppressive"):
        super().__init__()
        # Silence and non-target start suppressed (scale = non_target_rate);
        # target and overlap start as exact identities.
        self.silence_linear = DiagonalAffine(d_model, non_target_rate, fddt_init)
        self.target_linear = DiagonalAffine(d_model, 1.0, fddt_init)
        self.non_target_linear = DiagonalAffine(d_model, non_target_rate, fddt_init)
        self.overlap_linear = DiagonalAffine(d_model, 1.0, fddt_init)

    def forward(self, hidden_states, stno_mask):
        m = stno_mask.to(device=hidden_states.device, dtype=hidden_states.dtype)[..., None]
        h = hidden_states
        return (self.silence_linear(h) * m[:, 0]
                + self.target_linear(h) * m[:, 1]
                + self.non_target_linear(h) * m[:, 2]
                + self.overlap_linear(h) * m[:, 3])


def require_supported(fddt_cfg: dict) -> None:
    """Reject checkpoint configs this serving build does not implement.

    The training repo carries several FDDT variants (full-matrix, bias-only,
    low-rank). None is in SE-DiCoN-en, and the low-rank variant was measured
    actively harmful (+12.18 cpWER against a matched control), so it is not
    reproduced here. Fail loudly rather than silently ignoring the setting.
    """
    if not fddt_cfg.get("is_diagonal", True):
        raise ValueError("fddt.is_diagonal=false (full-matrix FDDT) is not supported")
    if fddt_cfg.get("bias_only", False):
        raise ValueError("fddt.bias_only is not supported")
    disabled = [name for name in ("silence", "target", "non_target", "overlap")
                if fddt_cfg.get(f"use_{name}", True) is False]
    if disabled:
        raise ValueError(f"disabled FDDT branches are not supported: {disabled}")
    rank = int((fddt_cfg.get("low_rank") or {}).get("rank", 0) or 0)
    if rank:
        raise ValueError("low-rank FDDT is not supported (measured harmful; see docs/DECISIONS.md)")
