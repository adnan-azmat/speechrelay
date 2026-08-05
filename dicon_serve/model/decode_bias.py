"""Inference-time calibration of the RNNT blank emission threshold."""

from __future__ import annotations

import math

import torch
from torch import nn


def blank_index(model) -> int:
    """Return NeMo RNNT's blank index, accounting for optional extra outputs."""
    joint = model.joint
    extra = int(getattr(joint, "num_extra_outputs", 0) or 0)
    return int(joint.num_classes_with_blank) - extra - 1


def apply_blank_bias(model, bias: float):
    """Subtract ``bias`` from the blank logit with no per-token overhead.

    The final joint Linear's bias is the additive output-logit bias, so changing
    its blank element is algebraically identical to the evaluated decode-time
    logit hook. Reapplying replaces the previous setting rather than compounding
    it. This checkpoint's decoder/joint is deliberately excluded from dynamic
    quantization.
    """
    bias = float(bias)
    if bias == 0.0:
        remove_blank_bias(model)
        return None
    if not math.isfinite(bias):
        raise ValueError(f"blank bias must be finite, got {bias!r}")

    joint = model.joint
    output = joint.joint_net[-1]
    if not isinstance(output, nn.Linear) or output.bias is None:
        raise TypeError("RNNT joint must end in a biased nn.Linear")
    idx = blank_index(model)
    if idx < 0 or idx >= output.bias.numel():
        raise IndexError(f"blank index {idx} is outside {output.bias.numel()} joint outputs")

    if getattr(joint, "_dicon_blank_bias_original", None) is None:
        joint._dicon_blank_bias_original = float(output.bias[idx].detach())
    original = joint._dicon_blank_bias_original
    with torch.no_grad():
        output.bias[idx] = original - bias
    joint._dicon_blank_bias = bias
    return idx


def remove_blank_bias(model):
    """Restore the checkpoint's original joint callable."""
    joint = model.joint
    original = getattr(joint, "_dicon_blank_bias_original", None)
    if original is not None:
        idx = blank_index(model)
        with torch.no_grad():
            joint.joint_net[-1].bias[idx] = original
        joint._dicon_blank_bias_original = None
        joint._dicon_blank_bias = 0.0
