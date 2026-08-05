"""Enrollment cross-attention — the block that makes this *target-speaker* ASR.

A diarizer mask says *where* someone speaks; it cannot say *who*. On Libri2Mix
full overlap even a perfect frame-VAD oracle mask left 37.3% cpWER. SE-DiCoN
adds the missing identity signal: eight cross-attention blocks, one before each
of encoder layers 0-7, whose keys/values are the encoder's own states for the
speaker's enrollment audio, captured at the same depth.

Faithful port of SE-DiCoW's `CrossAttentionEnrollBlock` (TS-ASR-Whisper
`src/models/dicow/layers.py`): query = main stream, KV = enrollment stream, no
LayerNorm, concat-FFN, scalar tanh gate.

The enrollment memory is static for the whole session, so its attention keys
and values are projected **once** by `project_memory` and carried as the
session's enrollment state. `nn.MultiheadAttention` cannot take precomputed
K/V, and re-projecting a 12-second memory through eight blocks on every
streaming step was measured to be the dominant cost of an enrolled ASR row.
`project_memory` packs K and V exactly as `F.multi_head_attention_forward`
does, and `test_enrollment_kv_cache_matches_multihead_attention` pins the
result against `nn.MultiheadAttention` itself.

Enrollment is optional. Without it the pipeline is mask-only multi-talker ASR
and every block is inert (the `active_mask` zeroes its update).
"""

import torch
from torch import nn
from torch.nn import functional as F


class CrossAttentionEnrollBlock(nn.Module):
    """Identity-initialized gated cross-attention over enrollment memory."""

    def __init__(self, d_model: int, num_heads: int = 8, ffn_dim: int | None = None,
                 dropout: float = 0.1):
        super().__init__()
        ffn_dim = int(ffn_dim or 4 * d_model)
        if ffn_dim < d_model:
            raise ValueError(f"ffn_dim ({ffn_dim}) must be >= d_model ({d_model}) "
                             "for the identity FFN init")
        self.d_model = d_model
        self.attn = nn.MultiheadAttention(d_model, num_heads, dropout=dropout,
                                          batch_first=True)
        self.gate = nn.Parameter(torch.tensor(0.0))
        self.ffn1 = nn.Linear(2 * d_model, ffn_dim)
        self.act = nn.GELU()
        self.drop1 = nn.Dropout(dropout)
        self.ffn2 = nn.Linear(ffn_dim, d_model)
        self.drop2 = nn.Dropout(dropout)
        self.reset_identity()

    def reset_identity(self):
        """Zero-output init: `ffn2` is all zeros, so the update is 0 and the block
        is an EXACT identity for any gate value.

        Kept because construction happens before the checkpoint is loaded, and
        because it documents the design: a warm start from the unconditioned
        model must not be perturbed at step 0.
        """
        d = self.d_model
        with torch.no_grad():
            nn.init.xavier_uniform_(self.ffn1.weight, gain=0.1)
            self.ffn1.bias.zero_()
            self.ffn1.weight[:d, :d] += torch.eye(d, device=self.ffn1.weight.device,
                                                  dtype=self.ffn1.weight.dtype)
            self.ffn2.weight.zero_()
            self.ffn2.bias.zero_()
            self.gate.zero_()
            # Symmetric QK init: with W_q == W_k the attention score is a true
            # similarity in a shared subspace, so the block starts by attending
            # to enrollment frames acoustically similar to the current frame.
            ipw = self.attn.in_proj_weight
            ipw[d:2 * d] = ipw[:d]

    def project_memory(self, memory: torch.Tensor) -> torch.Tensor:
        """Project a static enrollment memory into packed attention keys/values.

        Returns `(batch, frames, 2 * d_model)` — K and V concatenated on the
        feature axis, which keeps the per-layer state one tensor of the same
        rank as the memory it replaces, so batch packing and time padding are
        unchanged. One `F.linear` over the packed `in_proj_weight[d:]` rows is
        exactly what `_in_projection_packed` computes for a cross-attention
        call, so caching cannot perturb the result.
        """
        bias = self.attn.in_proj_bias
        return F.linear(memory, self.attn.in_proj_weight[self.d_model:],
                        None if bias is None else bias[self.d_model:])

    def _attend(self, query: torch.Tensor, memory_kv: torch.Tensor,
                key_padding_mask: torch.Tensor | None) -> torch.Tensor:
        d, heads = self.d_model, self.attn.num_heads
        head_dim = d // heads
        batch, tgt, _ = query.shape
        bias = self.attn.in_proj_bias
        q = F.linear(query, self.attn.in_proj_weight[:d],
                     None if bias is None else bias[:d])
        key, value = memory_kv.chunk(2, dim=-1)
        src = key.shape[1]
        q = q.view(batch, tgt, heads, head_dim).transpose(1, 2)
        key = key.view(batch, src, heads, head_dim).transpose(1, 2)
        value = value.view(batch, src, heads, head_dim).transpose(1, 2)
        mask = None
        if key_padding_mask is not None:
            # Match nn.MultiheadAttention: a boolean "ignore" mask becomes an
            # additive -inf float mask broadcast over heads and queries.
            mask = torch.zeros(key_padding_mask.shape, dtype=q.dtype,
                               device=q.device)
            mask = mask.masked_fill(key_padding_mask, float("-inf"))
            mask = mask.view(batch, 1, 1, src)
        attended = F.scaled_dot_product_attention(
            q, key, value, mask, self.attn.dropout if self.training else 0.0)
        return self.attn.out_proj(attended.transpose(1, 2).reshape(batch, tgt, d))

    def forward(self, query: torch.Tensor, memory_kv: torch.Tensor,
                key_padding_mask: torch.Tensor | None = None,
                active_mask: torch.Tensor | None = None) -> torch.Tensor:
        """`memory_kv` is `project_memory` output, not raw enrollment states."""
        attn = self._attend(query, memory_kv, key_padding_mask)
        update = self.drop2(self.ffn2(self.drop1(self.act(
            self.ffn1(torch.cat([attn, query], dim=-1))))))
        if active_mask is not None:
            # Batch elements with no enrollment get a zero update, so one batched
            # encoder pass can mix enrolled and un-enrolled speakers.
            update = update * active_mask.to(update.dtype)
        return query + torch.tanh(self.gate).to(query.dtype) * update
