"""CPU savings for the HEAT4 ASR at inference (2026-09-28, #258, #259).

On 24 held-out windows the served HEAT4 pipeline produced the same words with
all of these (workspace docs/planning/2026-09-28/n3-efficiency/); REVIEW-3
there records their exact contracts.

- Every relative-position attention layer projects the same positional
  embedding on every step (``linear_pos(pos_emb)``). The projection depends
  only on its input, dynamic int8 included, so a layer reuses its last result
  while the input is equal. Valid only while the weights never change after
  ``install`` and callers treat the returned tensor as read-only (NeMo views
  and reads it); autocast bypasses the cache, and ``train()`` or a device or
  dtype move clears it.
- Greedy RNNT decoding takes an argmax over the joint's outputs, and a
  log-softmax does not change an argmax in exact arithmetic. NeMo applies one
  on the CPU when ``joint.log_softmax`` is ``None``; nothing here reads the
  scores it would normalise (confidence is always ``None``), so the joint
  returns logits. Two outputs within float rounding of each other can resolve
  the other way, so this is "the same words on the tested data", not a proof.
- NeMo's label loop runs one prediction-network step per iteration even when
  every row has finished, to avoid a GPU-to-host sync. On the CPU there is no
  sync to avoid, so the loop leaves as soon as no row is active: 26.5% less
  label-loop time on 240 captured calls with identical tokens, timestamps,
  scores and recurrent state (REVIEW-3, Slurm 16219).
"""

from __future__ import annotations

import inspect
import textwrap

import torch


class CachedProjection(torch.nn.Module):
    """``inner(x)``, reused while ``x`` is equal to the last input of that shape."""

    def __init__(self, inner: torch.nn.Module, limit: int = 8):
        super().__init__()
        self.inner = inner
        self.limit = limit
        self._cache: dict[tuple, tuple[torch.Tensor, torch.Tensor]] = {}

    def train(self, mode: bool = True):
        self._cache.clear()
        return super().train(mode)

    def _apply(self, fn, *args, **kwargs):
        self._cache.clear()
        return super()._apply(fn, *args, **kwargs)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if self.training or torch.is_grad_enabled() or torch.is_autocast_enabled(x.device.type):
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


_LABEL_LOOP_ANCHOR = "        # stage 3: get decoder (prediction network) output with found labels"
_CPU_EXIT = (
    '        if active_mask.device.type == "cpu" and not bool(active_mask.any()):\n'
    "            break\n\n"
)


def _install_label_loop_cpu_exit() -> None:
    from nemo.collections.asr.parts.submodules.transducer_decoding.rnnt_label_looping import (
        GreedyBatchedRNNTLabelLoopingComputer as Computer,
    )

    if getattr(Computer.torch_impl, "_speechrelay_cpu_exit", False):
        return
    # tests/test_nemo_api_pin.py pins this method's source, so a NeMo upgrade
    # fails there before the rewrite below can silently miss.
    source = textwrap.dedent(inspect.getsource(Computer.torch_impl))
    if source.count(_LABEL_LOOP_ANCHOR) != 1:
        raise RuntimeError("NeMo label loop changed; the CPU exit cannot be placed")
    scope = dict(Computer.torch_impl.__globals__)
    exec(
        compile(
            source.replace(_LABEL_LOOP_ANCHOR, _CPU_EXIT + _LABEL_LOOP_ANCHOR),
            "<speechrelay label-loop cpu exit>",
            "exec",
        ),
        scope,
    )
    patched = scope["torch_impl"]
    patched._speechrelay_cpu_exit = True
    patched._speechrelay_original = Computer.torch_impl
    Computer.torch_impl = patched


def install(model: torch.nn.Module) -> None:
    layers = [m for m in model.modules() if hasattr(m, "linear_pos") and hasattr(m, "pos_bias_u")]
    if not layers:
        raise ValueError("no relative-position attention layer found")
    for layer in layers:
        if not isinstance(layer.linear_pos, CachedProjection):
            layer.linear_pos = CachedProjection(layer.linear_pos)
    if model.joint.log_softmax is None:
        model.joint.log_softmax = False
    _install_label_loop_cpu_exit()
