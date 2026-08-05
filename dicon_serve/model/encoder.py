"""Conformer encoder whose conditioning is a real forward argument.

NeMo's :class:`ConformerEncoder` has no extension point in its layer loop. DiCoN
originally injected FDDT and enrollment through `forward_pre_hook` callbacks;
hooks are invisible to tracing, awkward to reason about, and easy to leave
installed by accident. This module instead swaps the encoder's class in place
(`install_explicit_conditioning`) so the layer loop calls the owner model's
`_condition_layer_input` directly.

`forward_internal_explicit` deliberately tracks the NeMo 2.8.0rc0 implementation
of `ConformerEncoder.forward_internal`, pinned by `tests/test_nemo_api_pin.py`.
Apart from the one conditioning call it is upstream code kept verbatim —
*including* branches that are inert for this checkpoint (stochastic depth,
reduction) — so the loop stays auditably equal to upstream when NeMo is
upgraded. The single upstream block dropped is interCTC tensor capture, which
requires an access context this serving path never enables.
"""

from __future__ import annotations

import copy
import random
from typing import Optional

import torch
from torch import nn

from nemo.collections.asr.modules.conformer_encoder import ConformerEncoder


class ExplicitConditionedConformerEncoder(ConformerEncoder):
    """ConformerEncoder that takes STNO and enrollment as forward arguments.

    When the explicit arguments are omitted the owner model falls back to its
    side-channel state (`set_stno_buffer` / `set_enrollment_memories`), which is
    what the streaming path uses: the mask arrives chunk by chunk.
    """

    def forward(
        self,
        audio_signal,
        length,
        cache_last_channel=None,
        cache_last_time=None,
        cache_last_channel_len=None,
        bypass_pre_encode=False,
        stno: Optional[torch.Tensor] = None,
        enrollment_memories: Optional[dict] = None,
        enrollment_mask: Optional[torch.Tensor] = None,
        enrollment_active: Optional[torch.Tensor] = None,
    ):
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
            self.update_max_seq_length(audio_signal.size(1), audio_signal.device)
        else:
            self.update_max_seq_length(audio_signal.size(2), audio_signal.device)
        return self.forward_internal_explicit(
            audio_signal,
            length,
            cache_last_channel=cache_last_channel,
            cache_last_time=cache_last_time,
            cache_last_channel_len=cache_last_channel_len,
            bypass_pre_encode=bypass_pre_encode,
            stno=stno,
            enrollment_memories=enrollment_memories,
            enrollment_mask=enrollment_mask,
            enrollment_active=enrollment_active,
        )

    def conditioned_stream_step(
        self, processed_signal, processed_signal_length, cache_last_channel,
        cache_last_time, cache_last_channel_len, *, keep_all_outputs: bool,
        stno: torch.Tensor, enrollment_memories: Optional[dict] = None,
        enrollment_mask: Optional[torch.Tensor] = None,
        enrollment_active: Optional[torch.Tensor] = None,
    ):
        """NeMo's cache-aware step with conditioning kept as real arguments.

        The upstream helper cannot forward extension arguments. Keeping this
        five-line wrapper here prevents the cross-session scheduler from
        installing request-specific masks or enrollment on the shared model.
        """
        outputs = self(
            audio_signal=processed_signal, length=processed_signal_length,
            cache_last_channel=cache_last_channel, cache_last_time=cache_last_time,
            cache_last_channel_len=cache_last_channel_len, stno=stno,
            enrollment_memories=enrollment_memories,
            enrollment_mask=enrollment_mask, enrollment_active=enrollment_active,
        )
        return self.streaming_post_process(outputs, keep_all_outputs=keep_all_outputs)

    def forward_internal_explicit(
        self,
        audio_signal,
        length,
        cache_last_channel=None,
        cache_last_time=None,
        cache_last_channel_len=None,
        bypass_pre_encode=False,
        stno=None,
        enrollment_memories=None,
        enrollment_mask=None,
        enrollment_active=None,
    ):
        owner = object.__getattribute__(self, "_dicon_owner")
        if length is None:
            length = audio_signal.new_full(
                (audio_signal.size(0),), audio_signal.size(-1), dtype=torch.int64,
                device=audio_signal.device,
            )

        if self.training and len(self.att_context_size_all) > 1:
            cur_att_context_size = random.choices(
                self.att_context_size_all, weights=self.att_context_probs
            )[0]
        else:
            cur_att_context_size = self.att_context_size

        if not bypass_pre_encode:
            audio_signal = torch.transpose(audio_signal, 1, 2)
            if isinstance(self.pre_encode, nn.Linear):
                audio_signal = self.pre_encode(audio_signal)
            else:
                audio_signal, length = self.pre_encode(x=audio_signal, lengths=length)
                length = length.to(torch.int64)
                if self.streaming_cfg.drop_extra_pre_encoded > 0 and cache_last_channel is not None:
                    audio_signal = audio_signal[:, self.streaming_cfg.drop_extra_pre_encoded:, :]
                    length = (length - self.streaming_cfg.drop_extra_pre_encoded).clamp(min=0)
            if self.reduction_position is not None and cache_last_channel is not None:
                raise ValueError("Caching with reduction feature is not supported yet!")

        # A streaming acoustic window may contain lookahead frames that
        # streaming_post_process later drops. Conditioning is applied before
        # that trim, so the caller supplies the full window and we slice it to
        # the exact post-subsampling width here.
        if stno is not None:
            if stno.ndim != 3 or stno.shape[:2] != (audio_signal.shape[0], 4):
                raise ValueError(
                    f"explicit STNO must be (batch,4,T), got {tuple(stno.shape)}")
            if stno.shape[-1] < audio_signal.shape[1]:
                raise ValueError(
                    f"explicit STNO has {stno.shape[-1]} frames but the encoder needs "
                    f"{audio_signal.shape[1]}")
            stno = stno[..., :audio_signal.shape[1]]

        max_audio_length = audio_signal.size(1)
        if cache_last_channel is not None:
            cache_len = self.streaming_cfg.last_channel_cache_size
            cache_keep_size = max_audio_length - self.streaming_cfg.cache_drop_size
            max_audio_length = max_audio_length + cache_len
            padding_length = length + cache_len
            offset = torch.neg(cache_last_channel_len) + cache_len
        else:
            padding_length = length
            cache_last_channel_next = None
            cache_len = 0
            offset = None

        audio_signal, pos_emb = self.pos_enc(x=audio_signal, cache_len=cache_len)
        pad_mask, att_mask = self._create_masks(
            att_context_size=cur_att_context_size,
            padding_length=padding_length,
            max_audio_length=max_audio_length,
            offset=offset,
            device=audio_signal.device,
        )
        if cache_last_channel is not None:
            pad_mask = pad_mask[:, cache_len:]
            if att_mask is not None:
                att_mask = att_mask[:, cache_len:]
            cache_last_time_next = []
            cache_last_channel_next = []

        for lth, (drop_prob, layer) in enumerate(zip(self.layer_drop_probs, self.layers)):
            # Capture BEFORE conditioning. Upstream NeMo snapshots
            # `original_signal` prior to calling the layer, and therefore prior
            # to the pre-hook that used to apply FDDT — so its stochastic-depth
            # residual is taken against the UNCONDITIONED input. Capturing after
            # conditioning would change what a dropped layer returns. Inert for
            # this checkpoint (stochastic_depth_drop_prob = 0.0), but the order
            # must match upstream regardless.
            original_signal = audio_signal
            audio_signal = owner._condition_layer_input(
                audio_signal, lth, stno=stno,
                enrollment_memories=enrollment_memories,
                enrollment_mask=enrollment_mask,
                enrollment_active=enrollment_active,
            )
            if cache_last_channel is not None:
                cache_last_channel_cur = cache_last_channel[lth]
                cache_last_time_cur = cache_last_time[lth]
            else:
                cache_last_channel_cur = None
                cache_last_time_cur = None
            audio_signal = layer(
                x=audio_signal, att_mask=att_mask, pos_emb=pos_emb,
                pad_mask=pad_mask, cache_last_channel=cache_last_channel_cur,
                cache_last_time=cache_last_time_cur,
            )
            if cache_last_channel_cur is not None:
                audio_signal, cache_last_channel_cur, cache_last_time_cur = audio_signal
                cache_last_channel_next.append(cache_last_channel_cur)
                cache_last_time_next.append(cache_last_time_cur)

            if self.training and drop_prob > 0.0:
                should_drop = torch.rand(1) < drop_prob
                if should_drop:
                    audio_signal = audio_signal * 0.0 + original_signal
                else:
                    audio_signal = (audio_signal - original_signal) / (1.0 - drop_prob) + original_signal

            if self.reduction_position == lth:
                audio_signal, length = self.reduction_subsampling(x=audio_signal, lengths=length)
                max_audio_length = audio_signal.size(1)
                _, pos_emb = self.pos_enc(x=audio_signal, cache_len=cache_len)
                pad_mask, att_mask = self._create_masks(
                    att_context_size=cur_att_context_size, padding_length=length,
                    max_audio_length=max_audio_length, offset=offset,
                    device=audio_signal.device,
                )

        if self.out_proj is not None:
            audio_signal = self.out_proj(audio_signal)
        if self.reduction_position == -1:
            audio_signal, length = self.reduction_subsampling(x=audio_signal, lengths=length)
        audio_signal = torch.transpose(audio_signal, 1, 2)
        length = length.to(dtype=torch.int64)

        if cache_last_channel is not None:
            return (
                audio_signal, length,
                torch.stack(cache_last_channel_next, dim=0),
                torch.stack(cache_last_time_next, dim=0),
                torch.clamp(cache_last_channel_len + cache_keep_size, max=cache_len),
            )
        return audio_signal, length

    def __deepcopy__(self, memo):
        """Copy the encoder without traversing its unregistered parent link.

        `_dicon_owner` is set with `object.__setattr__` so it is NOT a registered
        submodule (that would create a module cycle and duplicate state keys).
        A naive deepcopy would follow it and copy the whole model twice.
        """
        cls = self.__class__
        result = cls.__new__(cls)
        memo[id(self)] = result
        owner = object.__getattribute__(self, "_dicon_owner")
        for key, value in self.__dict__.items():
            if key != "_dicon_owner":
                result.__dict__[copy.deepcopy(key, memo)] = copy.deepcopy(value, memo)
        copied_owner = memo.get(id(owner))
        if copied_owner is None:  # standalone encoder deepcopy
            copied_owner = copy.deepcopy(owner, memo)
        object.__setattr__(result, "_dicon_owner", copied_owner)
        return result


def install_explicit_conditioning(encoder: ConformerEncoder, owner) -> None:
    """Upgrade one already-constructed NeMo encoder without changing state keys."""
    if not isinstance(encoder, ExplicitConditionedConformerEncoder):
        encoder.__class__ = ExplicitConditionedConformerEncoder
    object.__setattr__(encoder, "_dicon_owner", owner)
