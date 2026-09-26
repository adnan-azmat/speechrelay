"""Load released N3 without changing the pinned ASR NeMo runtime.

N3's private inference modules come from the pinned NeMo Speech source recorded
in ``n3_private/PROVENANCE.json``. The existing ASR imports remain untouched.
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path


def _archive_member(archive, suffix):
    members = [member for member in archive.getmembers() if member.name.lstrip("./") == suffix]
    if len(members) != 1 or not members[0].isfile():
        raise ValueError(f"Expected exactly one regular {suffix} in diarizer checkpoint")
    return archive.extractfile(members[0])


def load_diarizer(path: Path, device: str = "cpu"):
    """Restore N3 strictly at 80 ms output resolution, or an explicit old Sortformer."""
    import torch
    from omegaconf import OmegaConf

    with tarfile.open(path) as archive:
        cfg = OmegaConf.load(
            io.StringIO(_archive_member(archive, "model_config.yaml").read().decode())
        )
        target = cfg.encoder.get("_target_", "")
        if target != "nemo.collections.asr.modules.TransformerEncoder":
            from nemo.collections.asr.models import SortformerEncLabelModel

            model = SortformerEncLabelModel.restore_from(str(path), map_location=device)
            model.diarizer_name = "Sortformer"
            return model.eval()
        if not cfg.get("high_resolution") or cfg.sortformer_modules.num_spks != 8:
            raise ValueError("Only released eight-speaker high-resolution N3 is supported")
        model = _build_n3(cfg)
        state = torch.load(
            _archive_member(archive, "model_weights.ckpt"), map_location="cpu", weights_only=True
        )
        model.load_state_dict(state, strict=True)
    return model.to(device).eval()


def _build_n3(cfg):
    import torch
    from nemo.collections.asr.modules import AudioToMelSpectrogramPreprocessor
    from omegaconf import OmegaConf

    from .n3_private.inference import N3InferenceMethods
    from .n3_private.sortformer_modules import SortformerModules
    from .n3_private.transformer_encoder import TransformerEncoder

    def options(config):
        return {
            key: value
            for key, value in OmegaConf.to_container(config, resolve=True).items()
            if key != "_target_"
        }

    class N3Model(N3InferenceMethods, torch.nn.Module):
        def __init__(self):
            super().__init__()
            self._cfg = cfg
            self.cfg = cfg
            self.preprocessor = AudioToMelSpectrogramPreprocessor(**options(cfg.preprocessor))
            self.preprocessor._cfg = cfg.preprocessor
            self.encoder = TransformerEncoder(**options(cfg.encoder))
            module_options = options(cfg.sortformer_modules)
            module_options.update(subsampling_factor=8, upsample_factor=8, use_activity_head=True)
            self.sortformer_modules = SortformerModules(**module_options)
            self.transformer_encoder = None
            self.high_resolution = True
            self.output_subsampling_factor = 8
            self._cfg.output_subsampling_factor = 8
            self.upsample_factor = 8
            self.async_streaming = False
            self.async_pad_to_max = False
            self.streaming_mode = True
            self.diarizer_name = "Nemotron-3-Diarization"

        @property
        def device(self):
            return next(self.parameters()).device

        def process_signal(self, audio_signal, audio_signal_length):
            return self.preprocessor(
                input_signal=audio_signal.to(self.device),
                length=audio_signal_length.to(self.device),
            )

    return N3Model()
