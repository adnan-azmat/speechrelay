# SPDX-FileCopyrightText: Copyright (c) 2020, NVIDIA CORPORATION & AFFILIATES.  All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations
import torch
import torch.nn as nn
from torch.nn import Module
from .packed_sequence import PackedEncoderActivations, _new_packed_encoder_activations

class FeatureStacking(nn.Module):
    """Stacks consecutive input frames and projects to model dimension.

    Reduces the temporal resolution by ``subsampling_factor`` while increasing
    the feature dimension proportionally, then linearly projects back to
    ``feat_out``.

    Args:
        subsampling_factor: Number of consecutive frames to stack.
        feat_in: Input feature dimension.
        feat_out: Output feature dimension.
    """

    def __init__(self, subsampling_factor: int, feat_in: int, feat_out: int):
        super().__init__()
        self.subsampling_factor = subsampling_factor
        self.proj = nn.Linear(subsampling_factor * feat_in, feat_out, bias=False)

    def compute_num_out_frames(self, in_frames):
        return (in_frames + self.subsampling_factor - 1) // self.subsampling_factor

    def get_sampling_frames(self):
        """Input frames consumed per output frame — probed by the cache-aware streaming utils."""
        return self.subsampling_factor

    def get_streaming_cache_size(self):
        """Input-frame look-back needed to reproduce the offline output. Stacking is
        non-overlapping, so a chunk aligned to ``subsampling_factor`` needs none."""
        return 0

    def forward(self, x, lengths=None):
        """
        Args:
            x: (B, C, T) input features.
            lengths: (B,) valid lengths per sample.
        Returns:
            x: (B, T', feat_out) stacked and projected features.
            lengths: (B,) updated lengths after subsampling.
        """
        if isinstance(x, PackedEncoderActivations):
            if lengths is not None:
                raise ValueError("lengths must be omitted when x is PackedEncoderActivations.")
            return self.forward_packed(x)
        if lengths is None:
            raise ValueError("lengths are required for padded FeatureStacking input.")
        x = x.transpose(1, 2)  # (B, C, T) -> (B, T, C)
        b, t, c = x.size()
        pad_size = (self.subsampling_factor - (t % self.subsampling_factor)) % self.subsampling_factor
        if pad_size > 0:
            x = nn.functional.pad(x, (0, 0, 0, pad_size))
        t_new = (t + pad_size) // self.subsampling_factor
        x = x.reshape(b, t_new, c * self.subsampling_factor)
        x = self.proj(x)
        lengths = self.compute_num_out_frames(lengths)
        return x, lengths

    def forward_packed(self, packed: PackedEncoderActivations) -> PackedEncoderActivations:
        """Stack and project token-flat feature sequences without batch padding."""
        stacked = self.stack_packed(packed)
        return stacked.with_data(self.proj(stacked.data))

    def stack_packed(self, packed: PackedEncoderActivations) -> PackedEncoderActivations:
        """Stack token-flat frames, retaining packed metadata for grouped projection."""
        if packed.data.shape[1] * self.subsampling_factor != self.proj.in_features:
            raise ValueError(
                f"Expected packed feature width {self.proj.in_features // self.subsampling_factor}, "
                f"got {packed.data.shape[1]}."
            )
        output_lengths = self.compute_num_out_frames(packed.lengths)
        output_cu_seqlens = torch.cat(
            [output_lengths.new_zeros(1, dtype=torch.int32), output_lengths.cumsum(0, dtype=torch.int32)]
        )
        slot_count = int(output_cu_seqlens[-1].item()) * self.subsampling_factor
        slot_indices = torch.arange(slot_count, device=packed.data.device)
        slot_boundaries = output_cu_seqlens[1:].to(torch.int64) * self.subsampling_factor
        slot_sequence_ids = torch.bucketize(slot_indices, slot_boundaries, right=True)
        if isinstance(packed.padding_value, torch.Tensor):
            slots = packed.padding_value.to(packed.data)[slot_sequence_ids].clone()
        else:
            slots = packed.data.new_full((slot_count, packed.data.shape[1]), packed.padding_value)
        if packed.padded_length is not None and slot_count:
            slot_starts = output_cu_seqlens[slot_sequence_ids].to(torch.int64) * self.subsampling_factor
            local_slots = slot_indices - slot_starts
            slots.masked_fill_(local_slots.unsqueeze(1) >= packed.padded_length, 0.0)
        if packed.total_tokens:
            token_indices = torch.arange(packed.total_tokens, device=packed.data.device)
            sequence_ids = torch.bucketize(token_indices, packed.cu_seqlens[1:], right=True)
            local_positions = token_indices - packed.cu_seqlens[sequence_ids]
            slot_positions = output_cu_seqlens[sequence_ids].to(torch.int64) * self.subsampling_factor
            slots[slot_positions + local_positions] = packed.data
        stacked = slots.reshape(-1, self.proj.in_features)
        max_seqlen = self.compute_num_out_frames(packed.max_seqlen)
        return _new_packed_encoder_activations(stacked, output_lengths, output_cu_seqlens, max_seqlen)


class RotaryPositionalEncoding(torch.nn.Module):
    """Rotary position embedding.

    Args:
        d_k (int): per-head feature dim
        rotary_fraction (float): fraction of d_k to rotate
        rope_base (float): theta base
        max_len (int): maximum input length
    """

    def __init__(self, d_k, rotary_fraction=1.0, rope_base=10000.0, max_len=5000):
        """Construct a RotaryPositionalEncoding object."""
        super(RotaryPositionalEncoding, self).__init__()
        if not 0 < rotary_fraction <= 1.0:
            raise ValueError(f"rotary_fraction must be in (0, 1], got {rotary_fraction}")
        d_k_rot = int(d_k * rotary_fraction)
        if d_k_rot < 2 or d_k_rot % 2 != 0:
            raise ValueError(
                f"Effective rotary dim (d_k * rotary_fraction) must be a positive even number, "
                f"got {d_k_rot} from d_k={d_k} and rotary_fraction={rotary_fraction}"
            )
        self.d_k = d_k
        self.d_k_rot = d_k_rot
        self.rope_base = rope_base
        self.max_len = max_len

        inv_freq = 1.0 / (rope_base ** (torch.arange(0, d_k_rot, 2, dtype=torch.float32, device="cpu") / d_k_rot))
        self.register_buffer('inv_freq', inv_freq, persistent=False)

    def _rotate_half(self, x):
        """Split the last dim of x in half and rotate: (x1, x2) -> (-x2, x1)."""
        half = x.shape[-1] // 2
        return torch.cat((-x[..., half:], x[..., :half]), dim=-1)

    def _apply_rotary(self, t, cos, sin):
        """Apply RoPE to the first d_k_rot dims of the last axis of t."""
        if self.d_k_rot == t.shape[-1]:
            return t * cos + self._rotate_half(t) * sin
        t_rot = t[..., : self.d_k_rot]
        t_pass = t[..., self.d_k_rot :]
        t_rot = t_rot * cos + self._rotate_half(t_rot) * sin
        return torch.cat((t_rot, t_pass), dim=-1)

    def create_pe(self, positions, dtype):
        """Build cos/sin buffers covering ``positions`` (1D fp32 tensor).

        Frequencies are computed in fp32 for numerical stability and cast to
        ``dtype`` for storage. The final cast to Q/K runtime dtype happens in
        ``forward``.
        """
        # Build this non-persistent cache with one device-independent fp32
        # reference. CPU and CUDA transcendental kernels can round differently
        # before the model-dtype cast, making identical weights produce different
        # rotations solely because the model was constructed on another device.
        target_device = positions.device
        positions_cpu = positions.detach().to(device="cpu", dtype=torch.float32)
        inv_freq_cpu = self.inv_freq.detach().to(device="cpu", dtype=torch.float32)
        freqs = torch.outer(positions_cpu, inv_freq_cpu)
        # Duplicate to align with `_rotate_half`: tail half mirrors the head half.
        emb = torch.cat((freqs, freqs), dim=-1)
        cos = emb.cos().to(device=target_device, dtype=dtype)
        sin = emb.sin().to(device=target_device, dtype=dtype)
        if hasattr(self, 'cos'):
            self.cos = cos
            self.sin = sin
        else:
            self.register_buffer('cos', cos, persistent=False)
            self.register_buffer('sin', sin, persistent=False)

    def extend_pe(self, length, device, dtype):
        """Reset and extend the cos/sin buffers if needed."""
        if hasattr(self, 'cos') and self.cos.size(0) >= length:
            return
        positions = torch.arange(0, length, dtype=torch.float32, device=device)
        self.create_pe(positions=positions, dtype=dtype)

    def forward(self, q, k):
        """Rotate Q and K.

        Args:
            q (torch.Tensor): (batch, head, time1, d_k)
            k (torch.Tensor): (batch, head, time2, d_k); time2 >= time1.

        When time2 > time1 (streaming with KV cache), Q is rotated starting at
        ``offset = time2 - time1`` and K from offset 0, so the position difference
        seen inside attention scores remains correct.
        """
        t_q = q.size(2)
        t_k = k.size(2)
        cache_len = t_k - t_q

        cos_k = self.cos[:t_k].view(1, 1, t_k, self.d_k_rot)
        sin_k = self.sin[:t_k].view(1, 1, t_k, self.d_k_rot)
        cos_q = self.cos[cache_len:t_k].view(1, 1, t_q, self.d_k_rot)
        sin_q = self.sin[cache_len:t_k].view(1, 1, t_q, self.d_k_rot)

        # Buffers are stored in model dtype; cast to Q/K runtime dtype (which may have
        # been upgraded to fp32 by autocast handling in MultiHeadAttention.forward).
        q = self._apply_rotary(q, cos_q.to(q.dtype), sin_q.to(q.dtype))
        k = self._apply_rotary(k, cos_k.to(k.dtype), sin_k.to(k.dtype))
        return q, k


def freeze(module: Module) -> None:
    """Freeze all parameters of ``module`` and snapshot their prior ``requires_grad`` state.

    The snapshot is stored on ``module._frozen_grad_map`` so a later call to ``unfreeze(..., partial=True)``
    can restore the pre-freeze state instead of unconditionally enabling gradients.
    """
    grad_map = {pname: param.requires_grad for pname, param in module.named_parameters()}
    for param in module.parameters():
        param.requires_grad = False
    if not hasattr(module, '_frozen_grad_map'):
        module._frozen_grad_map = grad_map
    else:
        module._frozen_grad_map.update(grad_map)
    module.eval()


def unfreeze(module: Module, partial: bool = False) -> None:
    """Unfreeze parameters of ``module``.

    If ``partial=True``, restore each parameter's ``requires_grad`` from the snapshot recorded by
    ``freeze(module)``; otherwise enable gradients on every parameter. The snapshot is cleared in
    both cases and ``module.train()`` is called.
    """
    if partial and not hasattr(module, '_frozen_grad_map'):
        raise ValueError("Cannot unfreeze partially without first freezing the module with `freeze()`")

    for pname, param in module.named_parameters():
        if not partial:
            param.requires_grad = True
        elif pname in module._frozen_grad_map:
            param.requires_grad = module._frozen_grad_map[pname]
        else:
            logging.warning(
                f"Parameter {pname} not found in list of previously frozen parameters. Unfreezing this parameter."
            )
            param.requires_grad = True

    if hasattr(module, '_frozen_grad_map'):
        delattr(module, '_frozen_grad_map')

    module.train()

