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

from __future__ import annotations
import math
import torch

class N3InferenceMethods:
    def _call_pre_encode(self, features, lengths):
        """
        Invoke heterogeneous encoder pre-encode modules through one streaming interface.

        Streaming and export callers provide time-major features and require a ``(features, lengths)`` result,
        while supported pre-encode modules expose different interfaces. ``torch.nn.Linear`` returns only projected
        features, ``FeatureStacking`` expects channel-first input, and other subsamplers accept time-major input with
        keyword arguments. This helper adapts those cases without changing the caller-facing layout.

        Args:
            features (torch.Tensor): Input features with shape ``(B, T, D)``.
            lengths (torch.Tensor): Valid feature lengths with shape ``(B,)``.

        Returns:
            pre_encoded_features (torch.Tensor): Pre-encoded features with shape ``(B, T', D')``.
            pre_encoded_lengths (torch.Tensor): Valid pre-encoded lengths with shape ``(B,)``.
        """
        from .components import FeatureStacking

        if isinstance(self.encoder.pre_encode, torch.nn.Linear):
            return self.encoder.pre_encode(features), lengths
        if isinstance(self.encoder.pre_encode, FeatureStacking):
            return self.encoder.pre_encode(features.transpose(1, 2), lengths)
        return self.encoder.pre_encode(x=features, lengths=lengths)

    def frontend_encoder(self, processed_signal, processed_signal_length, bypass_pre_encode: bool = False):
        """
        Generate encoder outputs from frontend encoder.

        Args:
            processed_signal (torch.Tensor): tensor containing audio-feature
                (mel spectrogram, mfcc, etc.).
            processed_signal_length (torch.Tensor): tensor containing lengths
                of audio signal in integers.

        Returns:
            emb_seq (torch.Tensor): tensor containing encoder outputs.
            emb_seq_length (torch.Tensor): tensor containing lengths of encoder outputs.
        """
        emb_seq, emb_seq_length = self.encoder(
            audio_signal=processed_signal,
            length=processed_signal_length,
            bypass_pre_encode=bypass_pre_encode,
        )
        emb_seq = emb_seq.transpose(1, 2)
        if self.sortformer_modules.encoder_proj is not None:
            emb_seq = self.sortformer_modules.encoder_proj(emb_seq)
        return emb_seq, emb_seq_length

    def forward_infer(
        self,
        emb_seq: torch.Tensor,
        emb_seq_length: torch.Tensor,
        return_logits: bool = False,
    ) -> Union[torch.Tensor, Tuple[torch.Tensor, torch.Tensor, Optional[torch.Tensor]]]:
        """
        The main forward pass for diarization for offline diarization inference.

        Args:
            emb_seq (torch.Tensor): Tensor containing FastConformer encoder states (embedding vectors).
                Shape: (batch_size, diar_frame_count, emb_dim)
            emb_seq_length (torch.Tensor): Tensor containing lengths of FastConformer encoder states.
                Shape: (batch_size,)
            return_logits (bool): Whether to return aligned raw speaker logits with the probabilities.

        Returns:
            Sorted speaker probabilities with shape ``(batch_size, diar_frame_count, num_speakers)``. When
            ``return_logits`` is ``True``, returns ``(preds, logits, activity_logits)`` with raw speaker logits and
            optional raw three-class activity logits. ``activity_logits`` is ``None`` when the auxiliary head is
            disabled.
        """
        encoder_mask = self.sortformer_modules.length_to_mask(emb_seq_length, emb_seq.shape[1])
        trans_emb_seq = (
            self.transformer_encoder(encoder_states=emb_seq, encoder_mask=encoder_mask)
            if self.transformer_encoder is not None
            else emb_seq
        )
        trans_emb_seq = self.sortformer_modules.upsample_hidden(trans_emb_seq)
        if self.high_resolution:
            output_mask = encoder_mask.repeat_interleave(self.upsample_factor, dim=1)
        else:
            output_mask = encoder_mask
        logits = self.sortformer_modules.forward_speaker_logits(trans_emb_seq)
        preds = torch.sigmoid(logits) * output_mask.unsqueeze(-1)
        if return_logits:
            activity_logits = self.sortformer_modules.forward_activity_logits(trans_emb_seq)
            return preds, logits, activity_logits
        return preds

    def _extract_async_high_resolution_chunk_preds(
        self,
        high_resolution_preds,
        spkcache_lengths,
        fifo_lengths,
        chunk_lengths,
        max_chunk_len,
        lc_enc,
    ):
        """
        Gather ragged high-resolution chunk predictions without synchronizing lengths to Python.

        Args:
            high_resolution_preds (torch.Tensor): Predictions over packed speaker-cache, FIFO, and chunk frames with
                shape ``(B, T_packed * upsample_factor, S)``.
            spkcache_lengths (torch.Tensor): Per-row valid speaker-cache lengths in encoder frames, with shape
                ``(B,)``.
            fifo_lengths (torch.Tensor): Per-row valid FIFO lengths in encoder frames, with shape ``(B,)``.
            chunk_lengths (torch.Tensor): Per-row valid central-chunk lengths in encoder frames, with shape ``(B,)``.
            max_chunk_len (int): Physical central-chunk capacity in encoder frames after excluding both contexts.
            lc_enc (int): Number of encoded left-context frames preceding the central chunk in packed time.

        Returns:
            chunk_preds (torch.Tensor): Gathered predictions with shape
                ``(B, max_chunk_len * upsample_factor, S)`` and zero padding after each valid row.
        """
        batch_size, _, num_speakers = high_resolution_preds.shape
        output_length = max_chunk_len * self.upsample_factor
        output_positions = torch.arange(output_length, device=high_resolution_preds.device).unsqueeze(0)
        output_lengths = chunk_lengths.unsqueeze(1) * self.upsample_factor
        start_indices = (spkcache_lengths + fifo_lengths + lc_enc).unsqueeze(1) * self.upsample_factor
        source_indices = start_indices + output_positions
        valid_mask = output_positions < output_lengths
        padding_index = high_resolution_preds.shape[1]
        source_indices = torch.where(valid_mask, source_indices, padding_index)
        padded_preds = torch.cat(
            [
                high_resolution_preds,
                high_resolution_preds.new_zeros((batch_size, 1, num_speakers)),
            ],
            dim=1,
        )
        return torch.gather(
            padded_preds,
            1,
            source_indices.unsqueeze(-1).expand(-1, -1, num_speakers),
        )

    def forward_streaming_step(
        self,
        processed_signal: torch.Tensor,
        processed_signal_length: torch.Tensor,
        streaming_state: Any,
        total_preds: torch.Tensor,
        drop_extra_pre_encoded: int = 0,
        left_offset: int = 0,
        right_offset: int = 0,
        return_logits: bool = False,
        total_logits: Optional[torch.Tensor] = None,
        total_activity_logits: Optional[torch.Tensor] = None,
    ) -> Union[
        Tuple[Any, torch.Tensor],
        Tuple[Any, torch.Tensor, torch.Tensor, Optional[torch.Tensor]],
    ]:
        """
        One-step forward pass for diarization inference in streaming mode.

        Args:
            processed_signal (torch.Tensor): Tensor containing audio waveform
                Shape: (batch_size, num_samples)
            processed_signal_length (torch.Tensor): Tensor containing lengths of audio waveforms
                Shape: (batch_size,)
            streaming_state (SortformerStreamingState):
                    Tensor variables that contain the streaming state of the model.
                    Find more details in the `SortformerStreamingState` class in `sortformer_modules.py`.

                Attributes:
                    spkcache (torch.Tensor): Speaker cache to store embeddings from start
                    spkcache_lengths (torch.Tensor): Lengths of the speaker cache
                    spkcache_preds (torch.Tensor): The speaker predictions for the speaker cache parts
                    spkcache_compressed (bool or torch.Tensor): Speaker-cache compression status
                    fifo (torch.Tensor): FIFO queue to save the embedding from the latest chunks
                    fifo_lengths (torch.Tensor): Lengths of the FIFO queue
                    fifo_preds (torch.Tensor): The speaker predictions for the FIFO queue parts
                    spk_perm (torch.Tensor): Speaker permutation information for the speaker cache

            total_preds (torch.Tensor): Tensor containing total predicted speaker activity probabilities
                Shape: (batch_size, cumulative pred length, num_speakers)
            drop_extra_pre_encoded (int): Number of leading pre-encoded frames to discard before streaming updates.
            left_offset (int): left offset for the current chunk
            right_offset (int): right offset for the current chunk
            return_logits (bool): Whether to accumulate and return aligned raw speaker logits.
            total_logits (Optional[torch.Tensor]): Tensor containing cumulative raw speaker logits. Used only when
                ``return_logits=True``.
                Shape: (batch_size, cumulative pred length, num_speakers)
            total_activity_logits (Optional[torch.Tensor]): Cumulative raw three-class activity logits. Used only
                when ``return_logits=True`` and the activity head is enabled.
                Shape: (batch_size, cumulative pred length, 3)

        Returns:
            streaming_state (SortformerStreamingState):
                    Tensor variables that contain the updated streaming state of the model from
                    this function call.
            total_preds (torch.Tensor):
                Tensor containing the updated total predicted speaker activity probabilities.
                Shape: (batch_size, cumulative pred length, num_speakers)
            total_logits (torch.Tensor): Updated cumulative raw speaker logits, returned only when requested.
                Shape: (batch_size, cumulative pred length, num_speakers)
            total_activity_logits (Optional[torch.Tensor]): Updated cumulative raw activity logits, or ``None`` when
                the activity head is disabled.
        """
        native_output_factor = 1 if self.high_resolution else self.encoder.subsampling_factor
        if return_logits:
            if self.output_subsampling_factor // native_output_factor > 1:
                raise ValueError(
                    "return_logits=True is not supported when final speaker probabilities are downsampled."
                )
            if total_logits is None and total_preds.shape[1] != 0:
                raise ValueError("total_logits is required when total_preds already contains previous chunks.")
            if total_logits is not None and total_logits.shape != total_preds.shape:
                raise ValueError(
                    f"total_logits and total_preds must have the same shape, got "
                    f"{total_logits.shape} and {total_preds.shape}."
                )
            activity_head_enabled = self.sortformer_modules.activity_head is not None
            if activity_head_enabled and total_activity_logits is None and total_preds.shape[1] != 0:
                raise ValueError(
                    "total_activity_logits is required when the activity head is enabled and total_preds already "
                    "contains previous chunks."
                )
            if not activity_head_enabled and total_activity_logits is not None:
                raise ValueError("total_activity_logits must be None when the activity head is disabled.")
            if total_activity_logits is not None:
                expected_batch_time = total_preds.shape[:2]
                if (
                    total_activity_logits.ndim != 3
                    or total_activity_logits.shape[:2] != expected_batch_time
                    or total_activity_logits.shape[2] != 3
                ):
                    raise ValueError(
                        "total_activity_logits must align with total_preds in batch/time and have three classes, "
                        f"got {total_activity_logits.shape} and {total_preds.shape}."
                    )

        chunk_pre_encode_embs, chunk_pre_encode_lengths = self._call_pre_encode(
            processed_signal, processed_signal_length
        )
        # To match the output of the ASR model, we need to drop the extra pre-encoded embeddings
        if drop_extra_pre_encoded > 0:
            chunk_pre_encode_embs = chunk_pre_encode_embs[:, drop_extra_pre_encoded:, :]
            chunk_pre_encode_lengths = chunk_pre_encode_lengths - drop_extra_pre_encoded

        if self.async_streaming:
            output_length = None
            if self.async_pad_to_max:
                output_length = (
                    streaming_state.spkcache.shape[1]
                    + streaming_state.fifo.shape[1]
                    + self.sortformer_modules.chunk_left_context
                    + self.sortformer_modules.chunk_len
                    + self.sortformer_modules.chunk_right_context
                )
            spkcache_fifo_chunk_pre_encode_embs, spkcache_fifo_chunk_pre_encode_lengths = (
                self.sortformer_modules.concat_and_pad(
                    [streaming_state.spkcache, streaming_state.fifo, chunk_pre_encode_embs],
                    [streaming_state.spkcache_lengths, streaming_state.fifo_lengths, chunk_pre_encode_lengths],
                    output_length=output_length,
                )
            )
        else:
            spkcache_fifo_chunk_pre_encode_embs = self.sortformer_modules.concat_embs(
                [streaming_state.spkcache, streaming_state.fifo, chunk_pre_encode_embs],
                dim=1,
                # A Sortformer nested in ParallelExpertEncoder can retain Lightning's cached
                # construction device after its parent moves. Activations are
                # authoritative for streaming lengths and masks.
                device=chunk_pre_encode_embs.device,
            )
            spkcache_fifo_chunk_pre_encode_lengths = (
                streaming_state.spkcache.shape[1] + streaming_state.fifo.shape[1] + chunk_pre_encode_lengths
            )
        spkcache_fifo_chunk_fc_encoder_embs, spkcache_fifo_chunk_fc_encoder_lengths = self.frontend_encoder(
            processed_signal=spkcache_fifo_chunk_pre_encode_embs,
            processed_signal_length=spkcache_fifo_chunk_pre_encode_lengths,
            bypass_pre_encode=True,
        )
        outputs = self.forward_infer(
            emb_seq=spkcache_fifo_chunk_fc_encoder_embs,
            emb_seq_length=spkcache_fifo_chunk_fc_encoder_lengths,
            return_logits=return_logits,
        )
        if return_logits:
            spkcache_fifo_chunk_preds, spkcache_fifo_chunk_logits, spkcache_fifo_chunk_activity_logits = outputs
        else:
            spkcache_fifo_chunk_preds = outputs

        lc_enc = round(left_offset / self.encoder.subsampling_factor)
        rc_enc = math.ceil(right_offset / self.encoder.subsampling_factor)
        high_resolution_preds = None
        chunk_activity_logits = None
        inv_spk_perm = None
        if (
            not self.async_streaming
            and streaming_state.spk_perm is not None
            and (self.high_resolution or return_logits)
        ):
            inv_spk_perm = torch.stack(
                [
                    torch.argsort(streaming_state.spk_perm[batch_index])
                    for batch_index in range(spkcache_fifo_chunk_preds.shape[0])
                ]
            )
        if self.high_resolution:
            high_resolution_preds = spkcache_fifo_chunk_preds
            spkcache_fifo_chunk_preds = self.sortformer_modules.downsample_preds(
                high_resolution_preds, self.upsample_factor
            ).detach()
            if inv_spk_perm is not None:
                high_resolution_preds = torch.stack(
                    [
                        high_resolution_preds[batch_index, :, inv_spk_perm[batch_index]]
                        for batch_index in range(high_resolution_preds.shape[0])
                    ]
                )
        if return_logits and inv_spk_perm is not None:
            spkcache_fifo_chunk_logits = torch.stack(
                [
                    spkcache_fifo_chunk_logits[batch_index, :, inv_spk_perm[batch_index]]
                    for batch_index in range(spkcache_fifo_chunk_logits.shape[0])
                ]
            )

        spkcache_fifo_chunk_preds = self.sortformer_modules.apply_mask_to_preds(
            spkcache_fifo_chunk_preds, spkcache_fifo_chunk_fc_encoder_lengths
        )
        if self.async_streaming:
            saved_spkcache_lengths = streaming_state.spkcache_lengths.clone()
            saved_fifo_lengths = streaming_state.fifo_lengths.clone()
            streaming_state, chunk_preds = self.sortformer_modules.streaming_update_async(
                streaming_state=streaming_state,
                chunk=chunk_pre_encode_embs,
                chunk_lengths=chunk_pre_encode_lengths,
                preds=spkcache_fifo_chunk_preds,
                lc=lc_enc,
                rc=rc_enc,
            )
            if self.high_resolution or return_logits:
                max_chunk_len = chunk_pre_encode_embs.shape[1] - lc_enc - rc_enc
                chunk_lengths = (chunk_pre_encode_lengths - lc_enc).clamp(min=0, max=max_chunk_len)
            if self.high_resolution:
                chunk_preds = self._extract_async_high_resolution_chunk_preds(
                    high_resolution_preds=high_resolution_preds,
                    spkcache_lengths=saved_spkcache_lengths,
                    fifo_lengths=saved_fifo_lengths,
                    chunk_lengths=chunk_lengths,
                    max_chunk_len=max_chunk_len,
                    lc_enc=lc_enc,
                )
            if return_logits:
                chunk_logits = self._extract_async_high_resolution_chunk_preds(
                    high_resolution_preds=spkcache_fifo_chunk_logits,
                    spkcache_lengths=saved_spkcache_lengths,
                    fifo_lengths=saved_fifo_lengths,
                    chunk_lengths=chunk_lengths,
                    max_chunk_len=max_chunk_len,
                    lc_enc=lc_enc,
                )
                if spkcache_fifo_chunk_activity_logits is not None:
                    chunk_activity_logits = self._extract_async_high_resolution_chunk_preds(
                        high_resolution_preds=spkcache_fifo_chunk_activity_logits,
                        spkcache_lengths=saved_spkcache_lengths,
                        fifo_lengths=saved_fifo_lengths,
                        chunk_lengths=chunk_lengths,
                        max_chunk_len=max_chunk_len,
                        lc_enc=lc_enc,
                    )
        else:
            saved_spkcache_len = streaming_state.spkcache.shape[1]
            saved_fifo_len = streaming_state.fifo.shape[1]
            streaming_state, chunk_preds = self.sortformer_modules.streaming_update(
                streaming_state=streaming_state,
                chunk=chunk_pre_encode_embs,
                preds=spkcache_fifo_chunk_preds,
                lc=lc_enc,
                rc=rc_enc,
            )
            if self.high_resolution:
                chunk_len = chunk_pre_encode_embs.shape[1] - lc_enc - rc_enc
                start = (saved_spkcache_len + saved_fifo_len + lc_enc) * self.upsample_factor
                chunk_preds = high_resolution_preds[:, start : start + chunk_len * self.upsample_factor]
                if return_logits:
                    chunk_logits = spkcache_fifo_chunk_logits[:, start : start + chunk_len * self.upsample_factor]
                    if spkcache_fifo_chunk_activity_logits is not None:
                        chunk_activity_logits = spkcache_fifo_chunk_activity_logits[
                            :, start : start + chunk_len * self.upsample_factor
                        ]
            elif return_logits:
                chunk_len = chunk_pre_encode_embs.shape[1] - lc_enc - rc_enc
                start = saved_spkcache_len + saved_fifo_len + lc_enc
                chunk_logits = spkcache_fifo_chunk_logits[:, start : start + chunk_len]
                if spkcache_fifo_chunk_activity_logits is not None:
                    chunk_activity_logits = spkcache_fifo_chunk_activity_logits[:, start : start + chunk_len]
        native_output_factor = 1 if self.high_resolution else self.encoder.subsampling_factor
        downsample_factor = self.output_subsampling_factor // native_output_factor
        if downsample_factor > 1:
            chunk_preds = self.sortformer_modules.downsample_preds(chunk_preds, downsample_factor)
        total_preds = torch.cat([total_preds, chunk_preds], dim=1)

        if return_logits:
            if total_logits is None:
                total_logits = chunk_logits
            else:
                total_logits = torch.cat([total_logits, chunk_logits], dim=1)
            if chunk_activity_logits is not None:
                if total_activity_logits is None:
                    total_activity_logits = chunk_activity_logits
                else:
                    total_activity_logits = torch.cat([total_activity_logits, chunk_activity_logits], dim=1)
            return streaming_state, total_preds, total_logits, total_activity_logits
        return streaming_state, total_preds

