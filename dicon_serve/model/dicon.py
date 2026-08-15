"""SE-DiCoN-en: cache-aware streaming FastConformer-RNNT + STNO + enrollment.

This is the **inference-only** model class. It is a NeMo `EncDecRNNTBPEModel`
with two additions grafted onto the encoder:

    FDDT          per-layer conditioning on the diarizer's STNO mask
    enrollment    cross-attention over a speaker's enrollment audio, layers 0-7

Everything training-side (dataloaders, losses, aux heads, validation) is absent
by design; see `docs/DESIGN.md`. `load_dicon_model` blanks the checkpoint's
`train_ds`/`validation_ds`/`test_ds` so no data path is even reachable.

Cache-safety
------------
Conditioning only transforms the *current* chunk's `x`. Per-layer attention and
conv caches hold activations of past frames that were FDDT-transformed when
their chunk was current — exactly what an offline forward would have computed.
(Verified against `MultiHeadAttention.update_cache` semantics.)

Two ways to supply the mask:

    set_stno(mask)                one forward's worth, (B, 4, T_enc)
    set_stno_buffer(mask, off)    the whole utterance; layer 0 slices the next
                                  chunk and advances the offset

Streaming uses the buffer form, because a streaming step does not know in
advance how many encoder frames its mel chunk will produce.
"""

from __future__ import annotations

import copy
from typing import Optional

import torch
from omegaconf import DictConfig

from nemo.collections.asr.models.rnnt_bpe_models import EncDecRNNTBPEModel
from nemo.utils import logging

from dicon_serve.model.encoder import install_explicit_conditioning
from dicon_serve.model.fddt import FDDT, require_supported

#: STNO channel order, everywhere in this repo.
STNO_ORDER = ("silence", "target", "non_target", "overlap")


class _EnrollmentCaptureComplete(Exception):
    """Internal control flow: every enrollment tensor the model uses exists."""


def default_fddt_cfg() -> dict:
    """The FDDT settings SE-DiCoN-en was trained with."""
    return dict(
        mode="per_layer",
        use_initial=True,
        non_target_rate=0.5,
        is_diagonal=True,
        fddt_init="suppressive",
        apply_to_n_layers=-1,
    )


class DiCoNRNNTBPEModel(EncDecRNNTBPEModel):
    """Streaming RNNT conditioned on a diarizer mask and optional enrollment."""

    _SERVING_LOAD_ALLOWED_UNEXPECTED = frozenset({"dom_head.weight", "dom_head.bias"})

    def __init__(self, cfg: DictConfig, trainer=None):
        super().__init__(cfg=cfg, trainer=trainer)
        self._init_conditioning(cfg)

    # ------------------------------------------------------------- construction

    def _init_conditioning(self, cfg: DictConfig):
        fddt = dict(default_fddt_cfg())
        fddt.update(dict(cfg.get("fddt", {})))
        require_supported(fddt)
        if fddt["mode"] != "per_layer":
            raise ValueError(
                f"fddt.mode={fddt['mode']!r}: SE-DiCoN-en is 'per_layer'. "
                "The input_only/both/off variants are training-repo ablations."
            )
        self.fddt_cfg = fddt

        mask_film = dict(cfg.get("mask_film", {}) or {})
        if mask_film.get("enabled", False):
            raise ValueError("mask_film is not supported by the SE-DiCoN-en serving build")
        enrollment_cfg = dict(cfg.get("enrollment", {}) or {})
        if enrollment_cfg.get("speaker_film", False):
            raise ValueError("enrollment.speaker_film is not supported by the serving build")

        # Mask state. `_stno` is one forward's mask; `_stno_buffer` is the whole
        # utterance with a running offset that layer 0 advances.
        self._stno: Optional[torch.Tensor] = None
        self._stno_buffer: Optional[torch.Tensor] = None
        self._stno_offset = 0

        # Enrollment state: per-layer static memories {layer_idx: (B, T_e, d)},
        # plus the key-padding mask and the per-batch "has enrollment" flag.
        self._enroll_memories: Optional[dict] = None
        self._enrollment_mask: Optional[torch.Tensor] = None
        self._enrollment_active: Optional[torch.Tensor] = None
        self._enroll_disabled = False       # set while encoding enrollment itself
        self._enroll_capture: Optional[dict] = None
        self._stop_enroll_capture_early = False
        self._enroll_layer_set = frozenset()
        self._enroll_block_pos: dict = {}
        self.enroll_cfg: dict = {}
        self.enroll_layers: list = []
        self.enroll_blocks = None

        d_model = int(cfg.encoder.d_model)
        n_layers = len(self.encoder.layers)
        n_apply = n_layers if fddt["apply_to_n_layers"] in (-1, None) else int(fddt["apply_to_n_layers"])
        if not 1 <= n_apply <= n_layers:
            raise ValueError(
                f"fddt.apply_to_n_layers={n_apply} is outside the encoder range 1..{n_layers}"
            )

        self.fddts = torch.nn.ModuleList(
            FDDT(d_model, non_target_rate=1.0, fddt_init=fddt["fddt_init"])
            for _ in range(n_apply)
        )
        # DiCoW's pre-layer suppressive FDDT, applied to the layer-0 input before
        # the per-layer stack. This one starts suppressive (non_target_rate).
        self.initial_fddt = (
            FDDT(d_model, non_target_rate=float(fddt["non_target_rate"]),
                 fddt_init=fddt["fddt_init"])
            if fddt["use_initial"] else None
        )

        install_explicit_conditioning(self.encoder, self)
        self._init_enrollment(cfg, d_model, n_apply)
        logging.info(f"DiCoN conditioning attached: fddt layers 0..{n_apply - 1}, "
                     f"enrollment layers {self.enroll_layers or 'none'}")

    def load_state_dict(self, state_dict, strict: bool = True, assign: bool = False):
        """Permit only the checkpoint's known training-only dominance head.

        NeMo restoration needs ``strict=False`` because this serving class does
        not define ``dom_head``. Plain non-strict loading would also discard any
        future architecture drift, including missing FDDT or enrollment weights,
        and could return a model that serves silently wrong transcripts.
        """
        if strict:
            return super().load_state_dict(state_dict, strict=True, assign=assign)
        incompatible = super().load_state_dict(state_dict, strict=False, assign=assign)
        bad_unexpected = (
            set(incompatible.unexpected_keys) - self._SERVING_LOAD_ALLOWED_UNEXPECTED
        )
        if incompatible.missing_keys or bad_unexpected:
            raise RuntimeError(
                "incompatible SE-DiCoN serving checkpoint: "
                f"missing={incompatible.missing_keys}, "
                f"unexpected={sorted(bad_unexpected)}"
            )
        return incompatible

    def _init_enrollment(self, cfg: DictConfig, d_model: int, n_apply: int):
        enroll = dict(cfg.get("enrollment", {}) or {})
        if not enroll.get("enabled", False):
            return
        from dicon_serve.model.enrollment import CrossAttentionEnrollBlock

        if enroll.get("n_layers"):
            self.enroll_layers = list(range(int(enroll["n_layers"])))
        else:  # back-compat: an explicit layer list (retired pilot convention)
            self.enroll_layers = [int(x) for x in enroll.get("layers", range(8))]
        if max(self.enroll_layers) >= n_apply:
            raise ValueError(f"enrollment layers {self.enroll_layers} exceed the "
                             f"conditioned range 0..{n_apply - 1}")
        self.enroll_cfg = enroll
        self._enroll_layer_set = frozenset(self.enroll_layers)
        self._enroll_block_pos = {layer: i for i, layer in enumerate(self.enroll_layers)}
        self.enroll_blocks = torch.nn.ModuleList(
            CrossAttentionEnrollBlock(
                d_model,
                num_heads=int(enroll.get("num_heads", 8)),
                ffn_dim=int(enroll.get("ffn_dim", 4 * d_model)),
                dropout=float(enroll.get("dropout", 0.1)),
            )
            for _ in self.enroll_layers
        )

    def __deepcopy__(self, memo):
        """Deep-copy while dropping Lightning's uncopyable method proxies.

        Lightning may cache a `wrapt.FunctionWrapper` for methods such as
        `training_step`; wrapt deliberately rejects deepcopy. The class
        descriptor is the correct fallback on a copied model.
        """
        cls = self.__class__
        result = cls.__new__(cls)
        memo[id(self)] = result
        for key, value in self.__dict__.items():
            if type(value).__name__ == "FunctionWrapper":
                continue
            result.__dict__[copy.deepcopy(key, memo)] = copy.deepcopy(value, memo)
        if hasattr(result, "encoder") and hasattr(result.encoder, "_dicon_owner"):
            object.__setattr__(result.encoder, "_dicon_owner", result)
        return result

    # ------------------------------------------------------------- mask channel

    def set_stno(self, stno: Optional[torch.Tensor]):
        """(B, 4, T_enc) mask covering exactly the next encoder forward."""
        self._stno = stno
        self._stno_buffer = None

    def set_stno_buffer(self, buffer: torch.Tensor, offset: int = 0):
        """(B, 4, T_total) mask for all audio so far; layer 0 consumes it in order."""
        self._stno_buffer = buffer
        self._stno_offset = offset
        self._stno = None

    def clear_stno(self):
        self._stno = None
        self._stno_buffer = None
        self._stno_offset = 0

    def _stno_for(self, x: torch.Tensor, stno: Optional[torch.Tensor] = None) -> torch.Tensor:
        stno = self._stno if stno is None else stno
        if stno is None:
            raise RuntimeError("DiCoN: encoder forward ran without an STNO mask. "
                               "Call set_stno() or set_stno_buffer() first.")
        if stno.shape[0] != x.shape[0]:
            raise RuntimeError(f"DiCoN: stno batch {stno.shape[0]} != input batch {x.shape[0]}")
        t = x.shape[1]
        if stno.shape[-1] == t:
            return stno
        # The mel STFT yields one more tensor frame than the valid length
        # (center padding: 1 + floor(n/hop) vs floor(n/hop)), which the conv
        # stack can turn into one extra PADDING encoder frame depending on
        # parity. StnoAligner predicts the valid length, so tolerate a small
        # right-side overhang and pad it with silence; anything larger is a real
        # alignment bug and must raise.
        overhang = t - stno.shape[-1]
        if 0 < overhang <= 2:
            pad = stno.new_zeros(stno.shape[0], 4, overhang)
            pad[:, 0] = 1.0                      # silence
            return torch.cat([stno, pad], dim=-1)
        raise RuntimeError(f"DiCoN: stno length {stno.shape[-1]} != encoder frames {t}")

    # ------------------------------------------------------- enrollment channel

    def set_enrollment_memories(self, memories: Optional[dict],
                                key_padding_mask: Optional[torch.Tensor] = None,
                                active_mask: Optional[torch.Tensor] = None):
        self._enroll_memories = memories
        self._enrollment_mask = key_padding_mask
        self._enrollment_active = active_mask

    def clear_enrollment_memory(self):
        self.set_enrollment_memories(None, None, None)

    @torch.inference_mode()
    def compute_enrollment_memories(self, enroll_audio: torch.Tensor,
                                    enroll_lens: torch.Tensor, *,
                                    stop_after_capture: bool = True):
        """Encode enrollment audio once and capture each enrollment layer's input.

        The returned per-layer tensors are **projected attention keys/values**
        (`CrossAttentionEnrollBlock.project_memory`), not raw encoder states.
        They are twice as wide as the captured memory and are the only form the
        blocks accept at streaming time.

        This is SE-DiCoW's co-encoding, made static: layer-k queries later attend
        layer-k enrollment states. The enrollment pass runs with enrollment
        itself disabled (`_enroll_disabled`) and an all-target mask. Once the
        input to the last enrollment layer has been captured, later encoder
        layers cannot affect any stored memory and are skipped.

        `enroll_lens[i] == 0` means "speaker i has no enrollment": its memory is
        zeroed and its `active` flag is False, which makes every cross-attention
        block an exact identity for that batch element.

        Returns `(memories, key_padding_mask, active)` — hold it per stream and
        re-install it with `set_enrollment_memories` before each forward when
        streams share one model serially. Concurrent forwards are not safe.
        """
        if self.enroll_blocks is None:
            return None
        device = enroll_audio.device
        active = enroll_lens.to(device) > 0
        if not bool(active.any()):
            self.clear_enrollment_memory()
            return None

        # Rows with no enrollment still need a non-zero length or the encoder
        # chokes; they are masked out afterwards.
        dummy_len = min(enroll_audio.shape[1], int(self.cfg.sample_rate))
        encode_lens = torch.where(active, enroll_lens.to(device),
                                  torch.full_like(enroll_lens.to(device), dummy_len))

        saved = (self._stno, self._stno_buffer, self._stno_offset)
        was_disabled = self._enroll_disabled
        was_stopping_early = self._stop_enroll_capture_early
        try:
            self._enroll_disabled = True
            self._enroll_capture = {}
            self._stop_enroll_capture_early = bool(stop_after_capture)
            t_enc = self.aligner.enc_len(int(enroll_audio.shape[1]))
            stno = enroll_audio.new_zeros(enroll_audio.shape[0], 4, t_enc)
            stno[:, 1] = 1.0                     # all-target: FDDT is identity
            self.set_stno(stno)

            processed, processed_len = self.preprocessor(
                input_signal=enroll_audio, length=encode_lens)
            try:
                _, encoded_len = self.encoder(audio_signal=processed, length=processed_len)
            except _EnrollmentCaptureComplete:
                # StnoAligner is the serving contract for exact sample-to-
                # encoder geometry. It gives the same valid lengths the full
                # encoder would have returned, without running discarded
                # layers merely to obtain them.
                encoded_len = torch.tensor(
                    [self.aligner.enc_len(int(value)) for value in encode_lens],
                    dtype=torch.long, device=device)

            memories = self._enroll_capture
            missing = self._enroll_layer_set - set(memories)
            if missing:
                raise RuntimeError(f"DiCoN enrollment capture missed layers {sorted(missing)}")

            t_mem = next(iter(memories.values())).shape[1]
            steps = torch.arange(t_mem, device=device)[None, :]
            mask = steps >= encoded_len[:, None].to(device)
            mask = mask | (~active)[:, None]
            if (~active).any():
                inactive = ~active
                memories = {k: v.clone() for k, v in memories.items()}
                for v in memories.values():
                    v[inactive] = 0.0
                mask[inactive, :] = True
                mask[inactive, 0] = False        # keep one key unmasked: MHA NaN-guards
            # Project each layer's memory into attention keys/values now. They
            # are constant for the session, so every streaming step would
            # otherwise repeat this over the full enrollment length.
            memories = {layer: self.enroll_blocks[self._enroll_block_pos[layer]]
                        .project_memory(value)
                        for layer, value in memories.items()}
            state = (memories, mask, active[:, None, None])
            self.set_enrollment_memories(*state)
            return state
        finally:
            self._enroll_capture = None
            self._enroll_disabled = was_disabled
            self._stop_enroll_capture_early = was_stopping_early
            self._stno, self._stno_buffer, self._stno_offset = saved

    # ------------------------------------------------- the conditioning callback

    def _condition_layer_input(self, x, layer_idx: int, stno=None,
                               enrollment_memories=None, enrollment_mask=None,
                               enrollment_active=None):
        """Called by the encoder immediately before each Conformer layer."""
        if layer_idx == 0 and stno is None and self._stno_buffer is not None:
            t = x.shape[1]
            sl = self._stno_buffer[..., self._stno_offset:self._stno_offset + t]
            if sl.shape[-1] < t:                 # ran off the end: pad with silence
                pad = sl.new_zeros(sl.shape[0], 4, t - sl.shape[-1])
                pad[:, 0] = 1.0
                sl = torch.cat([sl, pad], dim=-1)
            self._stno = sl
            self._stno_offset += t

        stno = self._stno_for(x, stno)
        if layer_idx == 0 and self.initial_fddt is not None:
            x = self.initial_fddt(x, stno)
        if layer_idx < len(self.fddts):
            x = self.fddts[layer_idx](x, stno)

        if layer_idx in self._enroll_layer_set:
            if self._enroll_capture is not None:
                # We ARE the enrollment pass: record this layer's input as the
                # memory later queries will attend to.
                self._enroll_capture[layer_idx] = x
                if (self._stop_enroll_capture_early
                        and layer_idx == max(self._enroll_layer_set)):
                    raise _EnrollmentCaptureComplete
            elif not self._enroll_disabled and (
                enrollment_memories is not None or self._enroll_memories is not None
            ):
                pos = self._enroll_block_pos[layer_idx]
                explicit = enrollment_memories is not None
                # Both dicts are keyed by LAYER index, not block position. They
                # only coincide because this checkpoint enrolls layers 0-7;
                # indexing the explicit one by position would break the moment
                # `enrollment.layers` was not `range(n)`.
                memories = enrollment_memories if explicit else self._enroll_memories
                mem = memories[layer_idx]
                mask = enrollment_mask if explicit else self._enrollment_mask
                active = enrollment_active if explicit else self._enrollment_active
                x = self.enroll_blocks[pos](
                    x, mem.to(device=x.device, dtype=x.dtype),
                    key_padding_mask=mask.to(x.device) if mask is not None else None,
                    active_mask=active.to(x.device) if active is not None else None,
                )
        return x

    # ----------------------------------------------------------------- utilities

    @property
    def aligner(self):
        """Sample-to-encoder-frame alignment, derived once from this model."""
        cached = self.__dict__.get("_aligner")
        if cached is None:
            from dicon_serve.streaming.alignment import StnoAligner

            cached = StnoAligner.from_model(self)
            self.__dict__["_aligner"] = cached
        return cached
