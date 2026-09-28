"""Exact CPU savings for the HEAT4 ASR at inference (2026-09-28).

Both keep the model's outputs unchanged; on 24 held-out windows the served
HEAT4 pipeline produced the same words with them (workspace
docs/planning/2026-09-28/n3-efficiency/).

- Every relative-position attention layer projects the same positional
  embedding on every step (``linear_pos(pos_emb)``). The projection depends
  only on its input, dynamic int8 included, so a layer reuses its last result
  while the input is equal.
- Greedy RNNT decoding takes an argmax over the joint's outputs, and a
  log-softmax does not change an argmax. NeMo applies one on the CPU when
  ``joint.log_softmax`` is ``None``; nothing here reads the scores it would
  normalise (confidence is always ``None``), so the joint returns logits.
"""

from __future__ import annotations

import torch


class CachedProjection(torch.nn.Module):
    """``inner(x)``, reused while ``x`` is equal to the last input of that shape."""

    def __init__(self, inner: torch.nn.Module, limit: int = 8):
        super().__init__()
        self.inner = inner
        self.limit = limit
        self._cache: dict[tuple, tuple[torch.Tensor, torch.Tensor]] = {}

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if self.training or torch.is_grad_enabled():
            return self.inner(x)
        key = (tuple(x.shape), x.dtype, x.device)
        found = self._cache.get(key)
        # Equality, not identity: a reallocated positional buffer can reuse an
        # address with different values.
        if found is not None and torch.equal(found[0], x):
            return found[1]
        out = self.inner(x)
        if key not in self._cache and len(self._cache) >= self.limit:
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = (x.clone(), out)
        return out


def install(model: torch.nn.Module) -> None:
    layers = [m for m in model.modules() if hasattr(m, "linear_pos") and hasattr(m, "pos_bias_u")]
    if not layers:
        raise ValueError("no relative-position attention layer found")
    for layer in layers:
        if not isinstance(layer.linear_pos, CachedProjection):
            layer.linear_pos = CachedProjection(layer.linear_pos)
    if model.joint.log_softmax is None:
        model.joint.log_softmax = False
