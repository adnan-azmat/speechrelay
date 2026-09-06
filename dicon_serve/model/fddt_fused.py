"""Collapse FDDT's four masked diagonal branches into one per-frame affine.

FDDT computes a mask-weighted sum of four *diagonal* affines:

    out = sum_c  m_c * (h * w_c + b_c)

Because each branch is elementwise rather than a matmul, the mask distributes
and the whole block is a single affine with per-frame coefficients:

    out = h * (sum_c m_c * w_c) + (sum_c m_c * b_c)
           \\____ W_eff ____/      \\____ b_eff ____/

W_eff and b_eff depend only on the mask, so this replaces four elementwise
multiply-adds, four mask multiplies and three accumulations (~15 passes over a
(B, T, D) tensor) with two small einsums and one fused multiply-add.

**Algebraically exact, not bit-exact.** The summation is reassociated; measured
max relative error was 2.29e-07 across all 25 modules. (That measurement is not
a ULP-distance calculation.) Transcripts were byte-identical in every A/B run.

Measured in isolation over 24 layers: 5.476 ms -> 1.316 ms, **4.16x**; roughly
1-4% end to end, since FDDT is only ~5% of an encoder step.
"""

from __future__ import annotations

import torch

from dicon_serve.model.fddt import FDDT


def _branches(fddt):
    """Stack the four (weight, bias) pairs in STNO channel order.

    Returns None when the module is not the fusable diagonal form, so callers
    can skip it instead of producing wrong numbers.
    """
    weights, biases = [], []
    for name in FDDT.BRANCHES:
        linear = getattr(fddt, name, None)
        if linear is None or getattr(linear, "weight", None) is None:
            return None
        if linear.weight.dim() != 1 or getattr(linear, "bias", None) is None:
            return None
        weights.append(linear.weight.detach())
        biases.append(linear.bias.detach())
    return torch.stack(weights), torch.stack(biases)  # (4, D), (4, D)


def _fused_forward(self, hidden_states, stno_mask):
    m = stno_mask.to(device=hidden_states.device, dtype=hidden_states.dtype)
    w = self._fused_w.to(device=hidden_states.device, dtype=hidden_states.dtype)
    b = self._fused_b.to(device=hidden_states.device, dtype=hidden_states.dtype)
    w_eff = torch.einsum("bct,cd->btd", m, w)
    b_eff = torch.einsum("bct,cd->btd", m, b)
    return hidden_states * w_eff + b_eff


def _all_fddts(model):
    """(name, module) for the initial FDDT and every per-layer FDDT."""
    found = []
    if getattr(model, "initial_fddt", None) is not None:
        found.append(("initial_fddt", model.initial_fddt))
    for i, f in enumerate(getattr(model, "fddts", None) or []):
        found.append((f"fddts.{i}", f))
    return found


def fuse_fddt(model) -> dict:
    """Rewrite every fusable FDDT on `model` to the collapsed form, in place.

    **Fusion snapshots the weights.** `_fused_w` / `_fused_b` are copies taken at
    fuse time, so anything that mutates FDDT parameters afterwards — a second
    `load_state_dict`, an in-place edit — would be silently ignored by the fused
    forward. That is fine for serving, where the model is immutable once loaded,
    and it is why fusion is the last step of `Pipeline.__init__`. If you ever
    need to reload weights into a fused model, call `fuse_fddt` again.
    """
    fused, skipped = [], []
    for name, fddt in _all_fddts(model):
        packed = _branches(fddt)
        if packed is None:
            skipped.append(name)
            continue
        w, b = packed
        fddt.register_buffer("_fused_w", w, persistent=False)
        fddt.register_buffer("_fused_b", b, persistent=False)
        fddt.forward = _fused_forward.__get__(fddt, type(fddt))
        fused.append(name)
    return {
        "fused": len(fused),
        "skipped": skipped,
        "note": "algebraically exact; reassociation changes fp32 rounding",
    }


@torch.inference_mode()
def verify_fusion(model, batch: int = 2, frames: int = 14, tol: float = 1e-5) -> dict:
    """Check the collapsed form against the original on random simplex masks.

    Run this BEFORE `fuse_fddt`: it re-derives the reference from each module's
    own parameters rather than trusting an already-rewritten forward.
    """
    fddts = [f for _, f in _all_fddts(model)]
    if not fddts:
        return {"checked": 0}

    d = fddts[0].silence_linear.weight.numel()
    h = torch.randn(batch, frames, d)
    m = torch.rand(batch, 4, frames)
    m = m / m.sum(1, keepdim=True)  # a simplex, as real STNO is

    worst = 0.0
    for f in fddts:
        packed = _branches(f)
        if packed is None:
            continue
        w, b = packed
        ref = f(h, m)
        got = h * torch.einsum("bct,cd->btd", m, w) + torch.einsum("bct,cd->btd", m, b)
        worst = max(worst, ((got - ref).abs().max() / ref.abs().max().clamp(min=1e-12)).item())
    return {"checked": len(fddts), "max_rel_err": worst, "ok": worst < tol}
