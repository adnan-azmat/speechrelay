"""Restore `se_dicon.nemo` as a serving-ready DiCoN model.

The checkpoint is a standard NeMo archive whose config carries the extra `fddt`
and `enrollment` blocks. Restoring it means pointing NeMo at `DiCoNRNNTBPEModel`
instead of the plain RNNT class, which is done by rewriting `cfg.target`.

`strict=False` is required and safe: the training checkpoint also contains an
auxiliary dominance head (`dom_head.*`) that exists only to shape the training
loss. It is never executed at inference, so this build does not define it and
those two tensors are dropped on load.
"""

import glob
import os

import torch
from nemo.utils import logging
from omegaconf import OmegaConf, open_dict

from dicon_serve.model.dicon import DiCoNRNNTBPEModel, default_fddt_cfg

#: Where the ASR checkpoint is looked up when no path is given.
DEFAULT_CHECKPOINT_ENV = "DICON_NEMO_PATH"

#: The backbone SE-DiCoN-en was fine-tuned from. Only used as a fallback so a
#: fresh clone can at least load *something* and report a clear error.
BACKBONE_GLOB = os.path.join(
    os.environ.get("HF_HOME", os.path.expanduser("~/.cache/huggingface")),
    "hub/models--nvidia--nemotron-speech-streaming-en-0.6b/snapshots/*/"
    "nemotron-speech-streaming-en-0.6b.nemo",
)


def resolve_checkpoint(path_or_glob: str | None = None) -> str:
    """Resolve a checkpoint path, a glob, `$DICON_NEMO_PATH`, or the backbone."""
    pattern = path_or_glob or os.environ.get(DEFAULT_CHECKPOINT_ENV) or BACKBONE_GLOB
    if os.path.isfile(pattern):
        return pattern
    matches = sorted(glob.glob(pattern))
    if not matches:
        raise FileNotFoundError(
            f"no .nemo checkpoint at {pattern!r}. Pass --nemo-path, or set "
            f"${DEFAULT_CHECKPOINT_ENV}. See docs/CONFIGURATION.md."
        )
    return matches[0]


def load_dicon_model(
    nemo_path: str | None = None, map_location: str = "cpu", *, strict: bool = False
):
    """Restore SE-DiCoN-en for inference.

    Dataset sections are blanked before construction. `restore_from` normally
    suppresses dataloader setup, but relying on that is fragile — and a serving
    process must never be able to touch a training manifest that will not exist
    on the deployment host anyway.
    """
    nemo_path = resolve_checkpoint(nemo_path)
    cfg = DiCoNRNNTBPEModel.restore_from(nemo_path, return_config=True)

    if bool((cfg.get("model_defaults", {}) or {}).get("initialize_prompt_feature", False)):
        raise ValueError(
            f"{nemo_path} is a prompt-conditioned (multilingual) backbone. This "
            "repo serves the English SE-DiCoN-en line only."
        )

    merged_fddt = dict(default_fddt_cfg())
    merged_fddt.update(dict(cfg.get("fddt", {}) or {}))
    with open_dict(cfg):
        cfg.fddt = OmegaConf.create(merged_fddt)
        cfg.target = f"{DiCoNRNNTBPEModel.__module__}.{DiCoNRNNTBPEModel.__name__}"
        cfg.train_ds = None
        cfg.validation_ds = None
        cfg.test_ds = None

    model = DiCoNRNNTBPEModel.restore_from(
        nemo_path,
        override_config_path=cfg,
        map_location=torch.device(map_location),
        strict=strict,
    )
    model.eval()
    n_params = sum(p.numel() for p in model.parameters())
    logging.info(
        f"SE-DiCoN loaded from {nemo_path}: {n_params / 1e6:.1f}M params, "
        f"fddt={model.fddt_cfg['mode']}, "
        f"enrollment={'on' if model.enroll_blocks is not None else 'off'}"
    )
    return model
