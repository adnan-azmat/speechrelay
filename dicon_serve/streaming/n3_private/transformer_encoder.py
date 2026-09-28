# SPDX-FileCopyrightText: Copyright (c) 2025, NVIDIA CORPORATION & AFFILIATES.  All rights reserved.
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

import math
import random
from dataclasses import dataclass
from typing import Optional, Sequence

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.nn.attention.flex_attention import and_masks, create_block_mask

from nemo.collections.asr.models.configs import CacheAwareStreamingConfig
from . import transformer_encoder_utils as _transformer_utils
from nemo.collections.asr.parts.mixins.streaming import StreamingEncoder
from .packed_sequence import (
    PackedEncoderActivations,
    pack_encoder_output,
    packed_encoder_position_ids,
)
from nemo.collections.asr.parts.submodules.multi_head_attention import (
    PositionalEncoding,
    RelPositionalEncoding,
    RelPositionMultiHeadAttention,
)
from nemo.collections.asr.parts.submodules.subsampling import StackingSubsampling
from .components import FeatureStacking, RotaryPositionalEncoding
from .components import freeze, unfreeze
from nemo.utils import logging
from nemo.utils.decorators import experimental


@dataclass
class TransformerEncoderConfig:
    """Configuration for ``TransformerEncoder`` and its sub-blocks.

    Args:
        feat_in: Input feature dimension (e.g. number of mel bins).
        d_model: Transformer encoder state dimension, i.e. the size of the residual stream that flows
            through every block (token/frame embedding size, attention input/output size, and
            feed-forward input/output size). Also known as ``hidden_size`` in HuggingFace
            ``transformers`` configs and ``embed_dim``/``d_model`` in PyTorch's
            ``nn.TransformerEncoderLayer``.
        n_heads: Number of attention heads.
        n_layers: Number of Transformer blocks.
        drop_rate: Dropout probability applied inside attention and feed-forward sublayers.
        qkv_bias: If True, add a learnable bias to the fused Q/K/V projection. Many modern ASR/LM
            Transformers (e.g. HuggingFace Whisper) drop the bias on the K projection because a
            constant K bias adds the same scalar to every key and is wiped out by softmax's
            shift-invariance, making it a redundant parameter. Default ``False`` matches that style.
        qk_norm: If True, apply per-head ``LayerNorm`` to Q and K before the dot product. Stabilizes
            training by preventing exponential Q/K-norm growth and "attention entropy collapse"
            (Henry et al. 2020; used in OLMo 2, Gemma 3, Qwen 3). Cheap, ~no-op for inference.
        ff_expansion: Multiplier for the per-block FFN inner hidden size:
            ``ffn_hidden_size = int(ff_expansion * d_model)``. Only widens the intermediate FFN
            projection; FFN input/output stays at ``d_model``. Typical value ``4.0``; ``float``
            allows sub-1x experts for MoE. Equivalent to ``intermediate_size / hidden_size`` in
            HuggingFace and ``dim_feedforward / d_model`` in PyTorch's ``nn.TransformerEncoderLayer``.
        pre_block_norm: If True, apply ``LayerNorm`` to embeddings before the first Transformer block
            (BERT/ViT-style). Set False to match pre-norm Transformers such as Whisper or GPT-2.
        subsampling_factor: Frame-level subsampling factor performed by the pre-encoder.
        attn_mode: Attention pattern: ``"full"`` (bidirectional) or ``"causal"``.
            Future modes: ``"lookahead"``, ``"local"``, ``"sliding_window"``.
        self_attention_model: Positional encoding / attention scoring scheme.

            - ``"rel_pos"`` (default): Transformer-XL relative positional encoding
              (https://arxiv.org/abs/1901.02860). The (b)+(d) cross/positional bias is computed
              from the relative-position embedding and injected into FlexAttention via a
              ``score_mod`` closure; the (c) global-content bias is folded into the query as
              ``Q + pos_bias_u``.
            - ``"abs_pos"``: sinusoidal absolute positional encoding added to embeddings
              before the first block; standard scaled dot-product attention.
            - ``"no_pos"`` (or ``None``): no positional encoding at all. The pre-encoder output
              is consumed directly by the Transformer blocks. ``xscaling``, ``pos_emb_max_len``,
              ``dropout_pre_encoder`` and ``dropout_emb`` are unused in this mode.
            - ``"rope"``: rotary position embedding applied to Q and K inside attention. No
              additive positional embedding is added to the embeddings; the standard scaled
              dot-product attention runs through FlexAttention with ``score_mod=None``.
        rope_base: Theta base for the rotary position embedding. Only used when
            ``self_attention_model='rope'``.
        rotary_fraction: Fraction of the per-head dim to rotate. Only used when
            ``self_attention_model='rope'``.
    """

    feat_in: int = 128
    d_model: int = 512
    n_heads: int = 8
    n_layers: int = 17
    drop_rate: float = 0.1
    qkv_bias: bool = False
    qk_norm: bool = False
    ff_expansion: float = 4.0
    pre_block_norm: bool = True
    subsampling_factor: int = 4
    # Attention mode: "full" (bidirectional) or "causal" (each token only attends to itself and earlier tokens).
    # Future: "lookahead", "local", "sliding_window".
    attn_mode: str = "full"
    self_attention_model: str = "rel_pos"
    rope_base: float = 10000.0
    rotary_fraction: float = 1.0


def _dense_masked_attention(q, k, v, key_mask):
    """SpeechRelay CPU path: attention over valid keys, written out.

    Eager CPU FlexAttention spent most of N3's time on masks and dispatch;
    this computes the same scores and gave N3 probabilities identical to six
    decimals on 24 held-out windows while cutting N3's CPU time by 59%
    (workspace docs/planning/2026-09-28/n3-efficiency/). A row with no valid
    key attends to nothing and gives zeros, as FlexAttention's safe softmax
    does, instead of the NaN a plain softmax over only -inf would give.
    """
    scores = (q @ k.transpose(-2, -1)) * (q.size(-1) ** -0.5)
    scores = scores.masked_fill(~key_mask, float("-inf"))
    out = torch.softmax(scores, dim=-1) @ v
    return out.masked_fill(~key_mask.any(dim=-1, keepdim=True), 0.0)


def _make_padding_mod(lengths):
    """Mask out padding positions based on per-sample lengths."""

    def pad_mask(b, h, q_idx, kv_idx):
        return kv_idx < lengths[b]

    return pad_mask


def _make_causal_mod():
    """Strictly causal — each query only attends to its own and earlier kv positions."""

    def causal(b, h, q_idx, kv_idx):
        return q_idx >= kv_idx

    return causal


def _make_block_causal_tail_mod(tail_start, block_size):
    """Build a FlexAttention mask for a bidirectional prefix and block-causal tail.

    For each sample ``b``, positions before ``tail_start[b]`` form a bidirectional
    prefix visible to every query. The remaining positions are split into consecutive
    ``block_size`` chunks anchored at that sample's tail boundary. A tail query may
    attend to its complete block and all previous blocks, but not to later blocks.
    Prefix queries cannot attend to tail keys. Padding is handled separately by the
    caller.

    Args:
        tail_start (torch.Tensor): Per-sample tail boundaries in encoder frames, with
            shape ``(B,)``.
        block_size (int): Positive number of encoder frames in each tail block.

    Returns:
        mask_mod (Callable): FlexAttention mask function with signature
            ``(b, h, q_idx, kv_idx) -> bool``.
    """

    def block_causal_tail(b, h, q_idx, kv_idx):
        sample_tail_start = tail_start[b]
        key_in_prefix = kv_idx < sample_tail_start
        query_in_tail = q_idx >= sample_tail_start
        key_in_tail = kv_idx >= sample_tail_start
        query_block = (q_idx - sample_tail_start) // block_size
        key_block = (kv_idx - sample_tail_start) // block_size
        return key_in_prefix | (query_in_tail & key_in_tail & (key_block <= query_block))

    return block_causal_tail


def _make_sliding_window_mod(left, right):
    """Sliding-window (local) attention.

    Query ``q_idx`` may attend only to keys within ``[q_idx - left, q_idx + right]``.
    A negative bound removes the limit on that side (``left < 0`` -> unlimited left
    context; ``right < 0`` -> unlimited right context / look-ahead). Callers are expected
    to pass at least one non-negative bound — when both are negative the window is
    unbounded (full attention) and this mod should be skipped entirely.

    Args:
        left (int): Maximum number of positions available to the left of each query.
        right (int): Maximum number of positions available to the right of each query.

    Returns:
        mask_mod (Callable): FlexAttention mask function for the requested sliding window.
    """

    def sliding_window(b, h, q_idx, kv_idx):
        # ``left`` / ``right`` are Python ints known at trace time, so these branches are
        # resolved once when FlexAttention traces the mask, not per element.
        if left >= 0 and right >= 0:
            return (kv_idx >= q_idx - left) & (kv_idx <= q_idx + right)
        if left >= 0:
            return kv_idx >= q_idx - left
        return kv_idx <= q_idx + right

    return sliding_window


def _make_chunked_limited_mod(left, right):
    """Chunk-aligned (``chunked_limited``) attention, matching ``ConformerEncoder``.

    Frames are grouped into non-overlapping chunks of ``chunk_size = right + 1``. A query
    attends to every frame of its own chunk (including in-chunk look-ahead) plus the
    ``left // chunk_size`` preceding chunks — whole chunks only, never a partial one.
    ``left < 0`` removes the left bound.

    Unlike :func:`_make_sliding_window_mod`, the look-ahead does **not** compound across
    layers: every layer stops at the same chunk boundary, so an N-layer stack still looks
    ahead at most to the end of the current chunk. That is what makes it streamable — see
    :class:`StreamingTransformerEncoder`.

    Args:
        left (int): Maximum left context in encoder frames; negative means unlimited.
        right (int): In-chunk right context. The attention chunk size is ``right + 1``.

    Returns:
        mask_mod (Callable): FlexAttention mask function for chunk-aligned limited context.
    """
    chunk = right + 1
    # ``left_chunks`` is a Python int (or None) known at trace time, so the branch below is
    # resolved once when FlexAttention traces the mask, not per element.
    left_chunks = (left // chunk) if left >= 0 else None

    def chunked_limited(b, h, q_idx, kv_idx):
        diff = (q_idx // chunk) - (kv_idx // chunk)
        if left_chunks is None:
            return diff >= 0
        return (diff >= 0) & (diff <= left_chunks)

    return chunked_limited


_SUPPORTED_ATTENTION_MODES = ("full", "causal")
_SUPPORTED_SELF_ATTENTION_MODELS = ("abs_pos", "rel_pos", "no_pos", "rope")
_SUPPORTED_ATT_CONTEXT_STYLES = ("sliding_window", "chunked_limited")


class FeedForward(nn.Module):
    def __init__(self, cfg: TransformerEncoderConfig):
        super().__init__()
        ff_hidden = int(cfg.ff_expansion * cfg.d_model)
        self.net = nn.Sequential(
            nn.Linear(cfg.d_model, ff_hidden),
            nn.GELU(),
            nn.Dropout(cfg.drop_rate),
            nn.Linear(ff_hidden, cfg.d_model),
        )

    def forward(self, x):
        return self.net(x)


class MultiHeadAttention(nn.Module):
    def __init__(self, cfg: TransformerEncoderConfig, pos_enc=None):
        super().__init__()
        self.n_heads = cfg.n_heads
        self.head_dim = cfg.d_model // cfg.n_heads
        self.d_model = cfg.d_model
        self.self_attention_model = cfg.self_attention_model
        self._uses_rel_pos = self.self_attention_model == "rel_pos"
        self._uses_rope = self.self_attention_model == "rope"
        self._flash_attention_varlen_static_eligible = (
            not self._uses_rel_pos and self.head_dim <= 256 and self.head_dim % 8 == 0
        )
        if self.self_attention_model not in _SUPPORTED_SELF_ATTENTION_MODELS:
            raise ValueError(
                f"self_attention_model='{self.self_attention_model}' is not supported. "
                f"Supported modes: {_SUPPORTED_SELF_ATTENTION_MODELS}."
            )
        if self.head_dim < 16:
            raise ValueError(
                "PyTorch FlexAttention CUDA backend requires per-head embedding dimension >= 16, "
                f"but got head_dim={self.head_dim} from d_model={self.d_model}, n_heads={self.n_heads}."
            )

        # Rotary position embedding shared across layers; rotates Q/K before the attention
        # kernel. The shared module owns the cos/sin buffers (see ``TransformerEncoder``).
        if self._uses_rope:
            if pos_enc is None:
                raise ValueError("'rope' attention requires a RotaryPositionalEncoding via pos_enc.")
            self.rope = pos_enc
        else:
            self.rope = None

        self.w_qkv = nn.Linear(cfg.d_model, 3 * cfg.d_model, bias=cfg.qkv_bias)
        self.out_proj = nn.Linear(cfg.d_model, cfg.d_model)

        self.qk_norm = cfg.qk_norm
        if cfg.qk_norm:
            self.q_norm = nn.LayerNorm(self.head_dim)
            self.k_norm = nn.LayerNorm(self.head_dim)

        # Transformer-XL relative-position parameters (matrix b and matrix d from
        # https://arxiv.org/abs/1901.02860 Section 3.3). The "matrix c" term `u @ K^T` is
        # absorbed by passing `Q + pos_bias_u` as the query to FlexAttention.
        if self._uses_rel_pos:
            self.linear_pos = nn.Linear(cfg.d_model, cfg.d_model, bias=False)
            self.pos_bias_u = nn.Parameter(torch.zeros(self.n_heads, self.head_dim))
            self.pos_bias_v = nn.Parameter(torch.zeros(self.n_heads, self.head_dim))
        else:
            self.linear_pos = None
            self.pos_bias_u = None
            self.pos_bias_v = None

    def _rel_shift(self, x):
        """Transformer-XL relative-position shift.

        Delegates to ``RelPositionMultiHeadAttention.rel_shift`` (which does not reference
        ``self``) so the logic lives in a single place — NeMo's existing reference
        implementation in ``parts/submodules/multi_head_attention.py``.
        """
        return RelPositionMultiHeadAttention.rel_shift(None, x)

    def _build_rel_pos_score_mod(self, q, pos_emb):
        """Build the FlexAttention inputs that realize Transformer-XL relative attention.

        Implements the (b), (c), (d) terms of Transformer-XL Section 3.3
        (https://arxiv.org/abs/1901.02860) on top of FlexAttention:

        - Matrices (b) + (d) — the position-dependent score bias ``(Q + v) @ R^T`` rel-
          shifted into ``(q_idx, kv_idx)`` coordinates — are precomputed into a
          ``(B, H, T, T)`` tensor, scaled by ``1/sqrt(D)`` (to match FlexAttention's
          already-scaled ``QK^T`` scores), and captured by a local ``score_mod`` closure.
          FlexAttention's ``score_mod`` API fixes the callable signature, so the per-forward
          tensor is threaded in via closure capture rather than as an explicit argument.
          Keeping it local (instead of on ``self``) lets the ``(B, H, T, T)`` bias be freed
          as soon as the layer's attention call returns, so peak memory holds at most one
          layer's bias rather than all layers' biases at once.
        - Matrix (c) — the global-content bias ``u @ K^T`` — is folded into FlexAttention
          by rewriting the query as ``Q + pos_bias_u``, which is returned.

        Args:
            q: Query tensor with shape ``(B, H, T, D)``.
            pos_emb: Relative positional embedding ``(1, 2T - 1, d_model)`` produced by
                ``RelPositionalEncoding``.

        Returns:
            score_mod: Callable to pass as ``flex_attention(..., score_mod=...)``.
            q_with_bias_u: ``Q + pos_bias_u`` — the (c) "matrix c" query rewrite.
        """
        H, D = self.n_heads, self.head_dim
        T = q.size(-2)
        # pos_emb: (1, 2T - 1, d_model) -> p: (1, H, 2T - 1, D)
        p = self.linear_pos(pos_emb).view(pos_emb.size(0), -1, H, D).transpose(1, 2)
        # pos_bias_{u,v}: (H, D) -> (1, H, 1, D) so they broadcast over the (B, H, T, D)
        # Q tensor against the head/depth axes rather than (incorrectly) against time.
        bias_u = self.pos_bias_u.view(1, H, 1, D).to(q.dtype)
        bias_v = self.pos_bias_v.view(1, H, 1, D).to(q.dtype)
        # Matrix b + d: ((Q + v) @ R^T) shifted into (q_idx, kv_idx) space, then scaled
        # by 1/sqrt(D) so it can be added directly to FlexAttention's already-scaled scores.
        q_with_bias_v = q + bias_v
        matrix_bd = torch.matmul(q_with_bias_v, p.transpose(-2, -1))  # (B, H, T, 2T - 1)
        # rel_shift converts absolute-relative-position columns into (query, key) columns;
        # keep the first T to land in (B, H, T, T) bias space.
        rel_pos_bias = self._rel_shift(matrix_bd)[..., :T] * (D**-0.5)

        def score_mod(score, b, h, q_idx, kv_idx):
            return score + rel_pos_bias[b, h, q_idx, kv_idx]

        # The compact CPU-with-grad compatibility path consumes the same tensor
        # directly because older supported PyTorch releases cannot differentiate
        # FlexAttention on CPU.
        score_mod._relative_position_bias = rel_pos_bias

        # Matrix c: fold u @ K^T into FlexAttention by rewriting Q as (Q + u).
        return score_mod, q + bias_u

    def forward(self, x, block_mask=None, pos_emb=None):
        B, T, _ = x.shape
        H, D = self.n_heads, self.head_dim

        qkv = self.w_qkv(x).view(B, T, 3, H, D).permute(2, 0, 3, 1, 4)
        q, k, v = qkv.unbind(0)

        if self.qk_norm:
            q = self.q_norm(q).to(v.dtype)
            k = self.k_norm(k).to(v.dtype)

        if self._uses_rope:
            # RoPE rotates Q/K in place; it is orthogonal to FlexAttention's score_mod.
            q, k = self.rope(q, k)

        score_mod = None
        if self._uses_rel_pos:
            score_mod, q = self._build_rel_pos_score_mod(q, pos_emb)

        if isinstance(block_mask, torch.Tensor):
            # A boolean (B, 1, 1, T) key mask: the dense CPU path chosen by
            # TransformerEncoder.forward_internal, which never uses it with a score_mod.
            out = _dense_masked_attention(q, k, v, block_mask)
        else:
            attn_fn = _transformer_utils._get_flex_attention(q)
            out = attn_fn(q, k, v, block_mask=block_mask, score_mod=score_mod)
        out = out.transpose(1, 2).contiguous().view(B, T, self.d_model)
        return self.out_proj(out)

    def _apply_streaming_position(self, q, k, pos_emb, num_cur, num_kv):
        """Positional handling for the cache-aware streaming path — the single extension point.

        Given the current-frame queries ``q`` ``(B, H, num_cur, D)`` and the concatenated
        ``[cache | current]`` keys ``k`` ``(B, H, num_kv, D)``, apply this attention's
        positional scheme and return ``(q, k, score_mod)`` for ``flex_attention``.

        The cache stores raw (position-agnostic) layer inputs, so each scheme applies its own
        transform here over the concatenated span — keeping the cache format scheme-agnostic.
        ``rope`` rotates ``q``/``k`` in place (its rotation depends only on the query/key
        position *difference*, so streaming needs no explicit position offset) and returns
        ``score_mod=None``; ``rel_pos`` leaves ``q``/``k`` in place (folding ``pos_bias_u`` into
        ``q``) and returns a relative-position ``score_mod``.

        Args:
            q (torch.Tensor): Current-chunk queries of shape ``(B, H, num_cur, D)``.
            k (torch.Tensor): Cached and current keys of shape ``(B, H, num_kv, D)``.
            pos_emb (Optional[torch.Tensor]): Positional embeddings for relative attention.
            num_cur (int): Number of query positions in the current chunk.
            num_kv (int): Total number of cached and current key/value positions.

        Returns:
            q (torch.Tensor): Position-adjusted queries.
            k_mod (Optional[torch.Tensor]): Position-adjusted keys, or ``None`` when unchanged.
            score_mod (Optional[Callable]): FlexAttention score modifier, if required.
        """
        if self.self_attention_model == "rel_pos":
            return self._build_streaming_rel_pos_score_mod(q, pos_emb, num_cur, num_kv)
        if self._uses_rope:
            # RoPE.forward handles ``num_kv > num_cur`` directly: keys rotate from position 0,
            # queries from ``num_kv - num_cur`` (= cache length), so the query/key position
            # difference matches the full-sequence forward exactly — streaming is exact.
            q, k = self.rope(q, k)
            return q, k, None
        if self.self_attention_model == "no_pos":
            return q, k, None
        # abs_pos bakes absolute positions into the embeddings before the blocks, which does
        # not compose with a running KV cache without a position offset; deferred.
        raise NotImplementedError(
            f"Cache-aware streaming is not implemented for self_attention_model="
            f"'{self.self_attention_model}'. Supported streaming schemes: 'rel_pos', 'rope', 'no_pos'."
        )

    def _build_streaming_rel_pos_score_mod(self, q, pos_emb, num_cur, num_kv):
        """Transformer-XL relative-position ``score_mod`` for the streaming (cached) attention.

        Same (b)+(d) bias and (c) query-rewrite as :meth:`_build_rel_pos_score_mod`, but for a
        rectangular ``num_cur`` (queries) x ``num_kv`` (keys) block instead of a square one.
        The concatenated ``[cache | current]`` sequence is positionally contiguous, so key
        index ``k`` sits at position ``k`` and current-query ``j`` sits at position
        ``(num_kv - num_cur) + j``; their relative distance maps into the length-``num_kv``
        ``pos_emb`` (``2*num_kv - 1`` entries, index 0 = most-positive rel-pos) at
        ``i = num_cur - 1 - j + k``. The bias is gathered directly (no square ``rel_shift``),
        which keeps it correct for ``num_cur != num_kv`` and easy to generalize.

        Args:
            q (torch.Tensor): Current-chunk queries of shape ``(B, H, num_cur, D)``.
            pos_emb (torch.Tensor): Relative-position embeddings for the full KV span.
            num_cur (int): Number of query positions in the current chunk.
            num_kv (int): Total number of cached and current key/value positions.

        Returns:
            q_with_bias_u (torch.Tensor): Queries with the Transformer-XL content bias applied.
            k_mod (None): ``None`` because relative attention does not transform the keys.
            score_mod (Callable): FlexAttention score modifier containing the relative-position bias.
        """
        H, D = self.n_heads, self.head_dim
        device = q.device
        # pos_emb: (1, 2*num_kv - 1, d_model) -> p: (1, H, 2*num_kv - 1, D)
        p = self.linear_pos(pos_emb).view(pos_emb.size(0), -1, H, D).transpose(1, 2)
        bias_u = self.pos_bias_u.view(1, H, 1, D).to(dtype=q.dtype)
        bias_v = self.pos_bias_v.view(1, H, 1, D).to(dtype=q.dtype)
        # (b)+(d): (Q + v) @ R^T over all relative-position entries, then gather per (j, k).
        all_bd = torch.matmul(q + bias_v, p.transpose(-2, -1))  # (B, H, num_cur, 2*num_kv - 1)
        j = torch.arange(num_cur, device=device).view(num_cur, 1)
        k = torch.arange(num_kv, device=device).view(1, num_kv)
        rel_idx = num_cur - 1 - j + k  # (num_cur, num_kv), values in [0, num_cur + num_kv - 2]
        rows = torch.arange(num_cur, device=device).view(num_cur, 1).expand(num_cur, num_kv)
        rel_pos_bias = all_bd[:, :, rows, rel_idx] * (D**-0.5)  # (B, H, num_cur, num_kv)

        def score_mod(score, b, h, q_idx, kv_idx):
            return score + rel_pos_bias[b, h, q_idx, kv_idx]

        # Matrix c: fold u @ K^T into FlexAttention by rewriting Q as (Q + u).
        return q + bias_u, None, score_mod

    def forward_streaming(self, kv_normed, num_cur, block_mask, pos_emb):
        """Cache-aware attention: keys/values from the whole ``[cache | current]`` span,
        queries from the current frames only.

        Args:
            kv_normed: ``(B, num_kv, d_model)`` layer-normed ``[cache | current]`` inputs, with
                the current frames as the last ``num_cur`` positions.
            num_cur: number of current-chunk frames (the query count).
            block_mask: FlexAttention ``BlockMask`` over ``(num_cur, num_kv)``.
            pos_emb: relative-position embedding for length ``num_kv`` (``rel_pos`` only).

        Returns:
            ``(B, num_cur, d_model)`` attention output for the current frames.
        """
        B, num_kv, _ = kv_normed.shape
        H, D = self.n_heads, self.head_dim

        # One fused projection over the concatenated span; slice Q to the current frames.
        # ``w_qkv`` is linear, so ``q_all[:, :, -num_cur:]`` equals projecting only the current
        # frames, while K/V cover cache + current.
        qkv = self.w_qkv(kv_normed).view(B, num_kv, 3, H, D).permute(2, 0, 3, 1, 4)
        q_all, k, v = qkv.unbind(0)
        q = q_all[:, :, num_kv - num_cur :, :]

        if self.qk_norm:
            q = self.q_norm(q).to(v.dtype)
            k = self.k_norm(k).to(v.dtype)

        q, k_mod, score_mod = self._apply_streaming_position(q, k, pos_emb, num_cur, num_kv)
        if k_mod is not None:
            k = k_mod

        attn_fn = _transformer_utils._get_flex_attention(q)
        out = attn_fn(q, k, v, block_mask=block_mask, score_mod=score_mod)
        out = out.transpose(1, 2).contiguous().view(B, num_cur, self.d_model)
        return self.out_proj(out)

    def forward_sequence_packed(
        self,
        x: torch.Tensor,
        *,
        lengths: torch.Tensor,
        cu_seqlens: torch.Tensor,
        max_seqlen: int,
        position_ids: Optional[torch.Tensor] = None,
        pos_emb: Optional[torch.Tensor] = None,
        padded_length: Optional[int] = None,
        causal: bool = False,
        sequence_offsets: Optional[Sequence[int]] = None,
        fused_qkv: bool = False,
    ) -> torch.Tensor:
        """Run self-attention on token-flat encoder states.

        CUDA fp16/bf16 RoPE, absolute-position, and no-position inputs use
        FlashAttention's native variable-length THD kernel when available. Other
        inputs use a compact per-utterance FlexAttention reference without
        recreating a padded batch-wide activation.

        Args:
            x: Token-flat encoder states with shape ``(total_tokens, d_model)``.
            lengths: Number of tokens in each sequence.
            cu_seqlens: Exclusive cumulative sequence lengths with shape ``(batch_size + 1,)``.
            max_seqlen: Maximum sequence length in the packed batch.
            position_ids: Optional token-flat positions required by RoPE attention.
            pos_emb: Optional relative-position embeddings shared by the packed sequences.
            padded_length: Padded source width used to slice relative-position embeddings.
            causal: Whether to prevent queries from attending to future keys.
            sequence_offsets: Optional host-side sequence boundaries for the reference backend.
            fused_qkv: Whether to project Q/K/V with one fused linear operation.

        Returns:
            Token-flat attention output with shape ``(total_tokens, d_model)``.
        """
        return self._forward_sequence_packed(
            x,
            lengths=lengths,
            cu_seqlens=cu_seqlens,
            max_seqlen=max_seqlen,
            position_ids=position_ids,
            pos_emb=pos_emb,
            padded_length=padded_length,
            causal=causal,
            sequence_offsets=sequence_offsets,
            fused_qkv=fused_qkv,
        )

    def _forward_sequence_packed(
        self,
        x,
        *,
        lengths,
        cu_seqlens,
        max_seqlen,
        position_ids,
        pos_emb,
        padded_length,
        causal,
        sequence_offsets,
        fused_qkv,
    ):
        """Project and attend to one token-flat packed batch."""
        q, k, v = self._project_sequence_packed_qkv(x, position_ids=position_ids, fused_qkv=fused_qkv)
        out = self._compute_sequence_packed_attention(
            q,
            k,
            v,
            lengths=lengths,
            cu_seqlens=cu_seqlens,
            max_seqlen=max_seqlen,
            pos_emb=pos_emb,
            padded_length=padded_length,
            causal=causal,
            sequence_offsets=sequence_offsets,
        )
        return self.out_proj(out.reshape(x.shape[0], self.d_model))

    def _project_sequence_packed_qkv(self, x, *, position_ids, fused_qkv):
        """Project packed states to Q/K/V and apply any Q/K preparation."""
        total_tokens = x.shape[0]
        if fused_qkv:
            qkv = self.w_qkv(x).view(total_tokens, 3, self.n_heads, self.head_dim)
            q, k, v = (projection.contiguous() for projection in qkv.unbind(dim=1))
        else:
            weights = self.w_qkv.weight.view(3, self.d_model, self.d_model)
            biases = self.w_qkv.bias.view(3, self.d_model) if self.w_qkv.bias is not None else None
            q, k, v = (
                F.linear(x, weights[idx], None if biases is None else biases[idx]).view(
                    total_tokens, self.n_heads, self.head_dim
                )
                for idx in range(3)
            )
        return self._prepare_sequence_packed_qkv(q, k, v, position_ids=position_ids)

    def _prepare_sequence_packed_qkv(self, q, k, v, *, position_ids):
        """Apply Q/K normalization and rotary position embeddings when configured."""
        if self.qk_norm:
            q = self.q_norm(q).to(v.dtype)
            k = self.k_norm(k).to(v.dtype)

        if self._uses_rope:
            if position_ids is None:
                raise ValueError("Packed RoPE attention requires per-token position_ids.")
            q, k = _transformer_utils._apply_packed_rope(self.rope, q, k, position_ids)
        return q, k, v

    def _compute_sequence_packed_attention(
        self,
        q,
        k,
        v,
        *,
        lengths,
        cu_seqlens,
        max_seqlen,
        pos_emb,
        padded_length,
        causal,
        sequence_offsets,
    ):
        """Dispatch packed Q/K/V to the fastest compatible attention backend."""
        flash_attention = _transformer_utils._select_flash_attention_varlen(
            q, static_eligible=self._flash_attention_varlen_static_eligible
        )
        if flash_attention is not None:
            out = flash_attention(
                q,
                k,
                v,
                cu_seqlens,
                cu_seqlens,
                max_seqlen,
                max_seqlen,
                dropout_p=0.0,
                softmax_scale=None,
                causal=causal,
            )
            self._last_sequence_packed_backend = "flash_attention_varlen"
            self._last_sequence_packed_provider = getattr(flash_attention, "_sequence_packed_provider", "external")
        else:
            use_math_reference = (
                q.device.type == 'cpu'
                and torch.is_grad_enabled()
                and any(tensor.requires_grad for tensor in (q, k, v))
            )
            out = _transformer_utils._packed_flex_attention_reference(
                self,
                q,
                k,
                v,
                lengths=lengths,
                pos_emb=pos_emb,
                padded_length=padded_length,
                causal=causal,
                sequence_offsets=sequence_offsets,
                use_math_reference=use_math_reference,
            )
            self._last_sequence_packed_backend = (
                "math_attention_reference" if use_math_reference else "flex_attention_reference"
            )
            self._last_sequence_packed_provider = None
        return out


class TransformerBlock(nn.Module):
    def __init__(self, cfg: TransformerEncoderConfig, pos_enc=None):
        super().__init__()
        self.norm1 = nn.LayerNorm(cfg.d_model)
        self.attn = MultiHeadAttention(cfg, pos_enc=pos_enc)
        self.drop = nn.Dropout(cfg.drop_rate)
        self.norm2 = nn.LayerNorm(cfg.d_model)
        self.ffn = FeedForward(cfg)

    def forward(self, x, block_mask=None, pos_emb=None):
        x = x + self.drop(self.attn(self.norm1(x), block_mask=block_mask, pos_emb=pos_emb))
        x = x + self.drop(self.ffn(self.norm2(x)))
        return x

    def forward_streaming(self, x_cur, cache_in, block_mask, pos_emb, cache_size):
        """Cache-aware streaming forward for one chunk.

        Args:
            x_cur: ``(B, C, d_model)`` current-chunk layer input (pre-norm residual stream).
            cache_in: ``(B, L, d_model)`` cached layer inputs from previous chunks (padded to
                ``L``; validity is enforced by ``block_mask``).
            block_mask: FlexAttention ``BlockMask`` over ``(C, L + C)``.
            pos_emb: relative-position embedding for length ``L + C`` (``rel_pos`` only).
            cache_size: rolling-cache size in frames (``>= 0``), or ``< 0`` to grow the cache
                unbounded (full cache). Determines how many layer-input frames to retain.

        Returns:
            ``(x_out, new_cache)`` — the current-chunk output ``(B, C, d_model)`` and this
            layer's updated input cache.
        """
        C = x_cur.shape[1]
        # K/V source is the layer input over [cache | current]; Q is the current frames only.
        # LayerNorm is position-wise, so norm1([cache | cur]) == [norm1(cache) | norm1(cur)].
        kv_in = torch.cat([cache_in, x_cur], dim=1)
        attn_out = self.attn.forward_streaming(self.norm1(kv_in), C, block_mask, pos_emb)
        x = x_cur + self.drop(attn_out)
        x = x + self.drop(self.ffn(self.norm2(x)))
        # Update cache with this layer's *inputs* (kv_in), keeping the last ``cache_size`` frames
        # (rolling) or all of them (full cache when cache_size < 0). ``0`` keeps nothing.
        if cache_size < 0:
            new_cache = kv_in
        elif cache_size == 0:
            new_cache = kv_in[:, :0]
        else:
            new_cache = kv_in[:, -cache_size:]
        return x, new_cache

    def _forward_sequence_packed(
        self,
        x,
        *,
        lengths,
        cu_seqlens,
        max_seqlen,
        position_ids,
        pos_emb,
        padded_length,
        causal,
        sequence_offsets,
        fused_qkv,
    ):
        """Run one Transformer block without materializing batch padding."""
        attn_out = self.attn.forward_sequence_packed(
            self.norm1(x),
            lengths=lengths,
            cu_seqlens=cu_seqlens,
            max_seqlen=max_seqlen,
            position_ids=position_ids,
            pos_emb=pos_emb,
            padded_length=padded_length,
            causal=causal,
            sequence_offsets=sequence_offsets,
            fused_qkv=fused_qkv,
        )
        x = x + self.drop(attn_out)
        x = x + self.drop(self.ffn(self.norm2(x)))
        return x


@experimental
class TransformerEncoder(nn.Module):
    """Pre-norm Transformer encoder for ASR.

    Architecture: PreEncode -> PositionalEncoding -> LayerNorm -> N x TransformerBlock -> FinalNorm

    Uses PyTorch FlexAttention for attention computation. On CUDA, mask functions
    are compiled into fused Triton kernels with block-sparse optimization. On CPU,
    FlexAttention falls back to an unfused implementation automatically.

    Args:
        feat_in: Input feature dimension (number of mel bins).
        d_model: Transformer encoder state dimension, i.e. the size of the residual stream that flows
            through every block (token/frame embedding size, attention input/output size, and
            feed-forward input/output size). Also known as ``hidden_size`` in HuggingFace
            ``transformers`` configs and ``embed_dim``/``d_model`` in PyTorch's
            ``nn.TransformerEncoderLayer``.

        n_heads: Number of attention heads.
        n_layers: Number of Transformer blocks.
        feat_out: Output feature dimension. Defaults to ``d_model``.
        subsampling: Subsampling method. Supports ``feature_stacking`` for the
            Transformer-native ``FeatureStacking`` module, plus ``stacking`` and
            ``stacking_norm`` for linear frame stacking.
        subsampling_factor: Subsampling factor for the pre-encoder.
        drop_rate: Dropout probability.
        dropout_pre_encoder: Dropout probability after positional encoding. Defaults to ``drop_rate``.
        dropout_emb: Dropout probability for positional embeddings.
        qkv_bias: If True, add a learnable bias to the fused Q/K/V projection. Many modern ASR/LM
            Transformers (e.g. HuggingFace Whisper) drop the bias on the K projection because a
            constant K bias adds the same scalar to every key and is wiped out by softmax's
            shift-invariance, making it a redundant parameter. Default ``False`` matches that style.
        qk_norm: If True, apply per-head ``LayerNorm`` to Q and K before the dot product. Stabilizes
            training by preventing exponential Q/K-norm growth and "attention entropy collapse"
            (Henry et al. 2020; used in OLMo 2, Gemma 3, Qwen 3). Cheap, ~no-op for inference.
        ff_expansion: Multiplier for the per-block FFN inner hidden size:
            ``ffn_hidden_size = int(ff_expansion * d_model)``. Only widens the intermediate FFN
            projection; FFN input/output stays at ``d_model``. Typical value ``4.0``; ``float``
            allows sub-1x experts for MoE. Equivalent to ``intermediate_size / hidden_size`` in
            HuggingFace and ``dim_feedforward / d_model`` in PyTorch's ``nn.TransformerEncoderLayer``.
        pre_block_norm: If True (default), apply LayerNorm to embeddings before the first
            Transformer block (BERT/ViT-style). Set False to match pre-norm Transformers
            such as Whisper or GPT-2 — required when loading pretrained weights from those
            checkpoints.
        self_attention_model: Type of positional encoding and attention scoring scheme. Mirrors
            the Conformer encoder's ``self_attention_model`` choices, plus a ``"no_pos"`` option:

            - ``"rel_pos"`` (default): Transformer-XL relative positional encoding
              (https://arxiv.org/abs/1901.02860). The relative-position bias is computed in each
              layer and injected into FlexAttention via a ``score_mod`` closure (the (b)+(d)
              terms) plus a ``Q + pos_bias_u`` query rewrite (the (c) term), so the kernel stays
              FlexAttention.
            - ``"abs_pos"``: sinusoidal absolute positional encoding added to the embeddings
              before the first block; standard ``Q @ K^T`` attention via FlexAttention.
            - ``"no_pos"`` (or ``None``): no positional encoding at all — pre-encoder output
              flows straight into ``embed_norm`` and the Transformer blocks. ``xscaling``,
              ``pos_emb_max_len``, ``dropout_pre_encoder`` and ``dropout_emb`` have no effect
              in this mode. ``None`` is accepted as a YAML-friendly alias for ``"no_pos"``
              (an unset field in a config maps to ``None``).
            - ``"rope"``: rotary position embedding applied to Q/K inside attention. No additive
              positional embedding is added to the embeddings; ``dropout_pre_encoder`` (and
              ``xscaling`` if set) are still applied to the pre-encoder output, and ``dropout_emb``
              has no effect in this mode.

            ``"rel_pos_local_attn"`` is not implemented yet.
        rope_base: Theta base for the rotary position embedding. Only used when
            ``self_attention_model='rope'``. Defaults to 10000.0.
        rotary_fraction: Fraction of the per-head dim to rotate. Only used when
            ``self_attention_model='rope'``. Defaults to 1.0.
        pos_emb_max_len: Initial maximum length for sinusoidal positional embeddings.
        xscaling: If True, scale embeddings by ``sqrt(d_model)`` before adding positional encodings,
            following "Attention Is All You Need" article. Originally intended to balance the magnitude
            of small-variance token embeddings against unit-bounded sinusoidal positions and to keep
            tied input/pre-softmax logits well-scaled. With modern unit-variance ``nn.Linear``
            pre-encoders and the LayerNorm directly after the positional sum, this scaling is
            largely a no-op for activation magnitudes. Only meaningful when ``pre_block_norm=False``
            or when matching pretrained checkpoints that expect this scaling.
        attn_mode: Attention pattern — ``"full"`` (bidirectional) or ``"causal"``.
        sync_max_audio_length: When true, sync positional encoding allocation length across distributed ranks.
        causal_tail_len: Length of the transient causal tail in encoder frames after subsampling.
            With ``attn_mode="full"``, zero preserves full bidirectional attention. A positive value
            leaves a bidirectional prefix and makes the final frames block-causal.
        causal_tail_block_size: Size of each causal-tail block in encoder frames after subsampling.
            Attention is bidirectional within a block, while future blocks remain hidden. This value
            is ignored when ``causal_tail_len == 0``.
    """

    supports_sequence_packed_output = True
    supports_sequence_packed_fused_qkv = True

    def __init__(
        self,
        feat_in: int = 128,
        d_model: int = 512,
        n_heads: int = 8,
        n_layers: int = 17,
        feat_out: int = -1,
        subsampling: str = 'feature_stacking',
        subsampling_factor: int = 4,
        drop_rate: float = 0.1,
        dropout_pre_encoder: float = None,
        dropout_emb: float = 0.0,
        qkv_bias: bool = False,
        qk_norm: bool = False,
        ff_expansion: float = 4.0,
        pre_block_norm: bool = True,
        self_attention_model: Optional[str] = "rel_pos",
        rope_base: float = 10000.0,
        rotary_fraction: float = 1.0,
        pos_emb_max_len: int = 5000,
        xscaling: bool = False,
        attn_mode: str = "full",
        sync_max_audio_length: bool = True,
        causal_tail_len: int = 0,
        causal_tail_block_size: int = 1,
    ):
        super().__init__()
        if d_model % n_heads != 0:
            raise ValueError(f"d_model ({d_model}) must be divisible by n_heads ({n_heads}).")
        if attn_mode not in _SUPPORTED_ATTENTION_MODES:
            raise ValueError(
                f"attn_mode='{attn_mode}' is not yet supported. Supported modes: {_SUPPORTED_ATTENTION_MODES}."
            )
        if not isinstance(causal_tail_len, int) or isinstance(causal_tail_len, bool):
            raise TypeError(f"causal_tail_len must be a non-negative integer, got {type(causal_tail_len).__name__}.")
        if causal_tail_len < 0:
            raise ValueError(f"causal_tail_len must be non-negative, got {causal_tail_len}.")
        if causal_tail_len > 0 and attn_mode != "full":
            raise ValueError("A positive causal_tail_len is only compatible with attn_mode='full'.")
        if not isinstance(causal_tail_block_size, int) or isinstance(causal_tail_block_size, bool):
            raise TypeError(
                f"causal_tail_block_size must be a positive integer, got {type(causal_tail_block_size).__name__}."
            )
        if causal_tail_block_size < 1:
            raise ValueError(f"causal_tail_block_size must be at least 1, got {causal_tail_block_size}.")
        # ``None`` is accepted as a YAML-friendly alias for ``"no_pos"`` (an unset field in a
        # config simply maps to None) — normalize here so the rest of the module only deals with
        # the string form.
        if self_attention_model is None:
            self_attention_model = "no_pos"
        if self_attention_model not in _SUPPORTED_SELF_ATTENTION_MODELS:
            raise ValueError(
                f"self_attention_model='{self_attention_model}' is not supported. "
                "Currently only 'abs_pos', 'rel_pos', 'rope', and 'no_pos' (or None) are available."
            )
        if dropout_pre_encoder is None:
            dropout_pre_encoder = drop_rate

        cfg = TransformerEncoderConfig(
            feat_in=feat_in,
            d_model=d_model,
            n_heads=n_heads,
            n_layers=n_layers,
            drop_rate=drop_rate,
            qkv_bias=qkv_bias,
            qk_norm=qk_norm,
            ff_expansion=ff_expansion,
            pre_block_norm=pre_block_norm,
            subsampling_factor=subsampling_factor,
            attn_mode=attn_mode,
            self_attention_model=self_attention_model,
            rope_base=rope_base,
            rotary_fraction=rotary_fraction,
        )
        self.d_model = d_model
        self.n_heads = n_heads
        self.n_layers = n_layers
        self._feat_in = feat_in
        self.subsampling = subsampling
        self.subsampling_factor = subsampling_factor
        self.sync_max_audio_length = sync_max_audio_length
        self.self_attention_model = self_attention_model
        self.attn_mode = attn_mode
        self.causal_tail_len = causal_tail_len
        self.causal_tail_block_size = causal_tail_block_size
        # SpeechRelay: the dense CPU attention path in forward_internal; False
        # restores eager FlexAttention (the reference in the parity test).
        self.dense_cpu_attention = True

        if subsampling == 'feature_stacking':
            self.pre_encode = FeatureStacking(subsampling_factor, feat_in, d_model)
        elif subsampling and subsampling_factor > 1:
            if subsampling in ['stacking', 'stacking_norm']:
                self.pre_encode = StackingSubsampling(
                    subsampling_factor=subsampling_factor,
                    feat_in=feat_in,
                    feat_out=d_model,
                    norm=True if subsampling == 'stacking_norm' else False,
                )
            else:
                raise ValueError(
                    f"subsampling='{subsampling}' is not supported. "
                    "Currently only 'feature_stacking', 'stacking', and 'stacking_norm' are available."
                )
        else:
            self.pre_encode = nn.Linear(feat_in, d_model)

        self._feat_out = d_model
        if xscaling:
            self.xscale = math.sqrt(d_model)
        else:
            self.xscale = None
        self.pos_emb_max_len = pos_emb_max_len
        if self_attention_model == "rel_pos":
            self.pos_enc = RelPositionalEncoding(
                d_model=d_model,
                dropout_rate=dropout_pre_encoder,
                max_len=pos_emb_max_len,
                xscale=self.xscale,
                dropout_rate_emb=dropout_emb,
            )
        elif self_attention_model == "abs_pos":
            self.pos_enc = PositionalEncoding(
                d_model=d_model,
                dropout_rate=dropout_pre_encoder,
                max_len=pos_emb_max_len,
                xscale=self.xscale,
                dropout_rate_emb=dropout_emb,
            )
        elif self_attention_model == "rope":
            # RoPE has no additive pos-emb step to host dropout, so pre-encoder
            # dropout is applied separately in forward_internal.
            self.dropout_pre_encoder = nn.Dropout(dropout_pre_encoder)
            self.pos_enc = RotaryPositionalEncoding(
                d_k=d_model // n_heads,
                rotary_fraction=rotary_fraction,
                rope_base=rope_base,
                max_len=pos_emb_max_len,
            )
        else:  # "no_pos"
            self.pos_enc = None
        self.embed_norm = nn.LayerNorm(d_model) if pre_block_norm else nn.Identity()
        # For 'rope', the shared RotaryPositionalEncoding is passed into each block so the
        # cos/sin buffers are computed once and reused across all attention modules.
        layer_pos_enc = self.pos_enc if self_attention_model == "rope" else None
        self.layers = nn.ModuleList([TransformerBlock(cfg, pos_enc=layer_pos_enc) for _ in range(n_layers)])
        self.final_norm = nn.LayerNorm(d_model)
        if feat_out > 0 and feat_out != self._feat_out:
            self.out_proj = nn.Linear(self._feat_out, feat_out)
            self._feat_out = feat_out
        else:
            self.out_proj = None

        self.set_max_audio_length(self.pos_emb_max_len)

    def forward(self, audio_signal, length, bypass_pre_encode=False):
        """
        Args:
            audio_signal: ``(B, C, T)`` mel spectrogram when ``bypass_pre_encode=False``,
                or ``(B, T, D)`` pre-encoded embeddings when ``bypass_pre_encode=True``.
            length: (B,) — valid frame counts per sample.
            bypass_pre_encode: If true, skip the pre-encoder and consume frame-level embeddings.
                               This option is used when pre-encoded embeddings are used as speaker cache
                               such as speaker diarization models.

        Returns:
            x: (B, D, T') — encoded representation (channels-first).
            length: (B,) — output lengths after subsampling.
        """
        if not bypass_pre_encode and audio_signal.shape[-2] != self._feat_in:
            raise ValueError(
                f"If bypass_pre_encode is False, audio_signal should have shape "
                f"(batch, {self._feat_in}, n_frame) but got last dimension {audio_signal.shape[-2]}."
            )
        if bypass_pre_encode and audio_signal.shape[-1] != self.d_model:
            raise ValueError(
                f"If bypass_pre_encode is True, audio_signal should have shape "
                f"(batch, n_frame, {self.d_model}) but got last dimension {audio_signal.shape[-1]}."
            )

        if bypass_pre_encode:
            self.update_max_seq_length(seq_length=audio_signal.size(1), device=audio_signal.device)
        else:
            self.update_max_seq_length(seq_length=audio_signal.size(2), device=audio_signal.device)
        return self.forward_internal(audio_signal, length, bypass_pre_encode=bypass_pre_encode)

    def forward_internal(self, audio_signal, length, bypass_pre_encode=False):
        if length is None:
            length = audio_signal.new_full(
                (audio_signal.size(0),),
                audio_signal.size(1) if bypass_pre_encode else audio_signal.size(-1),
                dtype=torch.int64,
                device=audio_signal.device,
            )

        if not bypass_pre_encode:
            # Unwrap activation-checkpointing (CheckpointWrapper) and match by name: both
            # the wrapper and duplicate module copies defeat isinstance(FeatureStacking).
            pre_encode_module = getattr(self.pre_encode, "_checkpoint_wrapped_module", self.pre_encode)
            is_feature_stacking = type(pre_encode_module).__name__ == "FeatureStacking"
            if is_feature_stacking:
                # FeatureStacking takes raw (B, C, T) and transposes internally.
                x, length = self.pre_encode(audio_signal, length)
            else:
                x = torch.transpose(audio_signal, 1, 2)
            if isinstance(pre_encode_module, nn.Linear):
                x = self.pre_encode(x)
            elif not is_feature_stacking:
                x, length = self.pre_encode(x=x, lengths=length)
            length = length.to(torch.int64)
        else:
            x = audio_signal
            length = length.to(torch.int64)

        if self.self_attention_model == "rope":
            # RoPE: no pos emb added; just apply xscale (if set) + pre-encoder dropout here.
            if self.xscale:
                x = x * self.xscale
            x = self.dropout_pre_encoder(x)
            pos_emb = None
        elif self.pos_enc is not None:
            x, pos_emb = self.pos_enc(x=x)
        else:  # "no_pos": pre-encoder output flows in unchanged
            pos_emb = None
        x = self.embed_norm(x)

        B, T, _ = x.shape
        if (
            # Only the measured case: N3's RoPE full attention in fp32
            # inference on the CPU, with this class's padding-only mask.
            self.dense_cpu_attention
            and x.device.type == "cpu"
            and x.dtype == torch.float32
            and not self.training
            and self.attn_mode == "full"
            and self.causal_tail_len == 0
            and self.self_attention_model == "rope"
            and type(self)._build_mask_mod is TransformerEncoder._build_mask_mod
        ):
            # Padding is the only mask here, so a key mask replaces the block mask.
            block_mask = (torch.arange(T, device=x.device)[None, :] < length[:, None])[:, None, None, :]
        else:
            mask_mod = self._build_mask_mod(length)
            block_mask = create_block_mask(mask_mod, B=B, H=1, Q_LEN=T, KV_LEN=T, device=x.device)
        # For ``abs_pos`` the positional information is already baked into ``x``, so we don't
        # need to thread ``pos_emb`` through each layer; only ``rel_pos`` consumes it.
        layer_pos_emb = pos_emb if self.self_attention_model == "rel_pos" else None
        for layer in self.layers:
            x = layer(x, block_mask=block_mask, pos_emb=layer_pos_emb)

        x = self.final_norm(x)
        if self.out_proj is not None:
            x = self.out_proj(x)
        x = x.transpose(1, 2)  # (B, T, D) -> (B, D, T)
        length = length.to(dtype=torch.int64)
        return x, length

    def _build_mask_mod(self, length):
        """Build the FlexAttention ``mask_mod`` shared by every layer in this forward.

        Returns a callable ``(b, h, q_idx, kv_idx) -> bool`` that selects which keys each
        query may attend to. The base encoder supports padding-only masking (``attn_mode
        == "full"``), fully causal masking (``attn_mode == "causal"``), and a transient
        block-causal refinement of full attention controlled by ``causal_tail_len`` and
        ``causal_tail_block_size``. Subclasses (e.g. :class:`StreamingTransformerEncoder`)
        override this to inject other attention patterns such as a sliding window; the single
        overridable hook keeps ``forward_internal`` agnostic to the masking scheme.

        Args:
            length (torch.Tensor): Valid sequence length for each batch element.

        Returns:
            mask_mod (Callable): FlexAttention mask function combining attention and padding constraints.
        """
        pad_mod = _make_padding_mod(length)
        if not isinstance(self.causal_tail_block_size, int) or isinstance(self.causal_tail_block_size, bool):
            raise TypeError(
                "causal_tail_block_size must be a positive integer, "
                f"got {type(self.causal_tail_block_size).__name__}."
            )
        if self.causal_tail_block_size < 1:
            raise ValueError(f"causal_tail_block_size must be at least 1, got {self.causal_tail_block_size}.")
        if self.attn_mode == "causal":
            if self.causal_tail_len != 0:
                raise ValueError("causal_tail_len must be zero when attn_mode='causal'.")
            return and_masks(_make_causal_mod(), pad_mod)
        if self.causal_tail_len > 0:
            if self.attn_mode != "full":
                raise ValueError("A positive causal_tail_len is only compatible with attn_mode='full'.")
            tail_start = (length - self.causal_tail_len).clamp_min(0)
            return and_masks(
                _make_block_causal_tail_mod(tail_start, self.causal_tail_block_size),
                pad_mod,
            )
        return pad_mod

    def update_max_seq_length(self, seq_length: int, device):
        """
        Updates the maximum sequence length for positional encodings.

        Args:
            seq_length: New maximum sequence length.
            device: Device to use for computations.
        """
        if self.sync_max_audio_length and torch.distributed.is_initialized():
            global_max_len = torch.tensor([seq_length], dtype=torch.float32, device=device)
            torch.distributed.all_reduce(global_max_len, op=torch.distributed.ReduceOp.MAX)
            seq_length = global_max_len.int().item()

        if seq_length > self.max_audio_length:
            self.set_max_audio_length(seq_length)

    def set_max_audio_length(self, max_audio_length):
        """Sets maximum input length and extends positional encodings if needed."""
        self.max_audio_length = max_audio_length
        if self.pos_enc is None:  # "no_pos" mode has no buffer to extend
            return
        device = next(self.parameters()).device
        dtype = next(self.parameters()).dtype
        self.pos_enc.extend_pe(max_audio_length, device, dtype)

    def freeze(self) -> None:
        freeze(self)

    def unfreeze(self, partial: bool = False) -> None:
        unfreeze(self, partial=partial)

    def forward_sequence_packed(
        self, audio_signal, length, bypass_pre_encode=False, *, fused_qkv: bool = False
    ) -> PackedEncoderActivations:
        """Encode a batch while keeping all Transformer-layer states token-flat.

        This opt-in method leaves :meth:`forward` and its channels-first padded
        return contract unchanged, so existing configs, exports, and checkpoints
        retain their historical behavior.

        With nonzero training dropout, removing padding changes random-number
        indexing. Packed execution is reproducible within its own path, but it does
        not promise same-seed elementwise equality with padded execution.

        ``fused_qkv=True`` trades a small transient projection buffer for a larger,
        potentially more efficient projection GEMM. Splitting its interleaved result
        requires three compacting copies, so it is an explicit performance option,
        not a promise of fewer launches. The default remains the lower-peak
        independent projection path.

        Args:
            audio_signal: A packed feature batch, a padded mel batch with shape ``(B, C, T)``,
                or padded pre-encoded states with shape ``(B, T, D)``.
            length: Valid input length for each padded sample, or lengths matching packed input.
            bypass_pre_encode: Whether ``audio_signal`` already contains encoder-width states.
            fused_qkv: Whether each attention layer should use one fused Q/K/V projection.

        Returns:
            Token-flat encoded states and their validated packing metadata.
        """
        if self.self_attention_model == "rel_pos" and not getattr(self, "_packed_rel_pos_warned", False):
            logging.warning(
                "Sequence-packed rel_pos attention uses the compact per-utterance reference backend; "
                "use rope, abs_pos, or no_pos for the CUDA varlen fast path."
            )
            self._packed_rel_pos_warned = True
        if isinstance(audio_signal, PackedEncoderActivations):
            if (
                length is not None
                and length is not audio_signal.lengths
                and not torch.equal(length.to(audio_signal.lengths), audio_signal.lengths)
            ):
                raise ValueError("length must match audio_signal.lengths for packed input.")
            expected_width = self.d_model if bypass_pre_encode else self._feat_in
            if audio_signal.data.shape[-1] != expected_width:
                raise ValueError(
                    f"Packed audio_signal must have feature width {expected_width}, "
                    f"got {audio_signal.data.shape[-1]}."
                )
            self.update_max_seq_length(seq_length=audio_signal.max_seqlen, device=audio_signal.data.device)
            packed, pos_emb, padded_length = self._prepare_packed_input(audio_signal, bypass_pre_encode)
        else:
            if not bypass_pre_encode and audio_signal.shape[-2] != self._feat_in:
                raise ValueError(
                    f"If bypass_pre_encode is False, audio_signal should have shape "
                    f"(batch, {self._feat_in}, n_frame) but got last dimension {audio_signal.shape[-2]}."
                )
            if bypass_pre_encode and audio_signal.shape[-1] != self.d_model:
                raise ValueError(
                    f"If bypass_pre_encode is True, audio_signal should have shape "
                    f"(batch, n_frame, {self.d_model}) but got last dimension {audio_signal.shape[-1]}."
                )
            if bypass_pre_encode:
                self.update_max_seq_length(seq_length=audio_signal.size(1), device=audio_signal.device)
            else:
                self.update_max_seq_length(seq_length=audio_signal.size(2), device=audio_signal.device)
            x, length, pos_emb = self._prepare_sequence_packed_input(audio_signal, length, bypass_pre_encode)
            padded_length = x.shape[1]
            packed = pack_encoder_output(x, length)
        position_ids = packed_encoder_position_ids(packed) if self.self_attention_model == "rope" else None
        x = packed.data
        fast_path = (
            self.self_attention_model != "rel_pos"
            and _transformer_utils._can_use_flash_attention_varlen_layout(
                x,
                self.d_model // self.n_heads,
            )
        )
        sequence_offsets = None if fast_path else tuple(packed.cu_seqlens.tolist())
        for layer in self.layers:
            x = _transformer_utils._forward_sequence_packed_layer(
                layer,
                x,
                lengths=packed.lengths,
                cu_seqlens=packed.cu_seqlens,
                max_seqlen=packed.max_seqlen,
                position_ids=position_ids,
                pos_emb=pos_emb if self.self_attention_model == "rel_pos" else None,
                padded_length=padded_length,
                causal=self.attn_mode == "causal",
                sequence_offsets=sequence_offsets,
                fused_qkv=fused_qkv,
            )
        x = self.final_norm(x)
        if self.out_proj is not None:
            x = self.out_proj(x)
        return packed.with_data(x)

    def _prepare_sequence_packed_input(self, audio_signal, length, bypass_pre_encode):
        """Prepare padded input for packing while preserving the ordinary frontend path."""
        if length is None:
            length = audio_signal.new_full(
                (audio_signal.size(0),),
                audio_signal.size(1) if bypass_pre_encode else audio_signal.size(-1),
                dtype=torch.int64,
                device=audio_signal.device,
            )

        if not bypass_pre_encode:
            # Unwrap activation-checkpointing (CheckpointWrapper) and match by name: both
            # the wrapper and duplicate module copies defeat isinstance(FeatureStacking).
            pre_encode_module = getattr(self.pre_encode, "_checkpoint_wrapped_module", self.pre_encode)
            is_feature_stacking = type(pre_encode_module).__name__ == "FeatureStacking"
            if is_feature_stacking:
                x, length = self.pre_encode(audio_signal, length)
            else:
                x = torch.transpose(audio_signal, 1, 2)
            if isinstance(pre_encode_module, nn.Linear):
                x = self.pre_encode(x)
            elif not is_feature_stacking:
                x, length = self.pre_encode(x=x, lengths=length)
            length = length.to(torch.int64)
        else:
            x = audio_signal
            length = length.to(torch.int64)

        if self.self_attention_model == "rope":
            if self.xscale:
                x = x * self.xscale
            x = self.dropout_pre_encoder(x)
            pos_emb = None
        elif self.pos_enc is not None:
            x, pos_emb = self.pos_enc(x=x)
        else:
            pos_emb = None
        return self.embed_norm(x), length, pos_emb

    def _prepare_packed_input(self, audio_signal: PackedEncoderActivations, bypass_pre_encode: bool):
        """Apply supported pre-encoding and position handling to packed input."""
        if bypass_pre_encode:
            packed = audio_signal
        else:
            pre_encode_module = getattr(self.pre_encode, "_checkpoint_wrapped_module", self.pre_encode)
            if type(pre_encode_module).__name__ != "FeatureStacking":
                raise TypeError(
                    "Packed feature input currently requires subsampling='feature_stacking'; "
                    f"got {type(pre_encode_module).__name__}."
                )
            packed = self.pre_encode(audio_signal)
        return self._apply_packed_position(packed)

    def _apply_packed_position(self, packed: PackedEncoderActivations):
        """Apply the configured positional encoding directly to token-flat states."""
        x = packed.data
        if self.self_attention_model == "rope":
            if self.xscale:
                x = x * self.xscale
            x = self.dropout_pre_encoder(x)
            pos_emb = None
        elif self.self_attention_model == "abs_pos":
            position_ids = packed_encoder_position_ids(packed)
            if self.pos_enc.xscale:
                x = x * self.pos_enc.xscale
            pos_emb = self.pos_enc.pe[:, : packed.max_seqlen]
            token_pos_emb = pos_emb[0].index_select(0, position_ids)
            if self.pos_enc.dropout_emb:
                token_pos_emb = self.pos_enc.dropout_emb(token_pos_emb)
            x = self.pos_enc.dropout(x + token_pos_emb)
        elif self.self_attention_model == "rel_pos":
            if self.pos_enc.xscale:
                x = x * self.pos_enc.xscale
            x = self.pos_enc.dropout(x)
            center_pos = self.pos_enc.pe.size(1) // 2 + 1
            start_pos = center_pos - packed.max_seqlen
            end_pos = center_pos + packed.max_seqlen - 1
            pos_emb = self.pos_enc.pe[:, start_pos:end_pos]
            if self.pos_enc.dropout_emb:
                pos_emb = self.pos_enc.dropout_emb(pos_emb)
        else:
            pos_emb = None
        return packed.with_data(self.embed_norm(x)), pos_emb, packed.max_seqlen


