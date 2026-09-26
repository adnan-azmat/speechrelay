"""Slurm-only reference/private N3 numerical trace for independent parity review."""

import argparse
import json
from pathlib import Path

import numpy as np
import torch


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--native", action="store_true")
    p.add_argument("--output", required=True)
    p.add_argument("--checkpoint", required=True)
    a = p.parse_args()
    torch.set_num_threads(8)
    torch.manual_seed(17)
    checkpoint = a.checkpoint
    if a.native:
        from nemo.collections.asr.models import SortformerEncLabelModel
        from nemo.collections.asr.parts.utils.sortformer_utils import (
            configure_output_subsampling_factor,
        )

        m = SortformerEncLabelModel.restore_from(checkpoint, map_location="cpu").eval()
        configure_output_subsampling_factor(m, 8)
    else:
        from dicon_serve.streaming.n3_backend import load_diarizer

        m = load_diarizer(Path(checkpoint), "cpu")
    torch.manual_seed(12345)
    s = m.sortformer_modules
    for k, v in {
        "chunk_len": 8,
        "chunk_right_context": 2,
        "chunk_left_context": 0,
        "fifo_len": 264,
        "spkcache_len": 264,
        "spkcache_update_period": 222,
    }.items():
        setattr(s, k, v)
    s._check_streaming_parameters()
    outputs = {}
    rng = np.random.default_rng(12345)
    with torch.inference_mode():
        audio = torch.from_numpy(rng.standard_normal((1, 16000)).astype("float32") * 0.1)
        features, lengths = m.process_signal(audio, torch.tensor([16000]))
        outputs["features"] = features.numpy()
        outputs["feature_lengths"] = lengths.numpy()
        for asynchronous in (False, True):
            m.async_streaming = asynchronous
            b = 2 if asynchronous else 1
            state = s.init_streaming_state(batch_size=b, async_streaming=asynchronous, device="cpu")
            total = torch.zeros(b, 0, 8)
            # Cross FIFO filling and speaker-cache compression with unequal async rows.
            for _step in range(80):
                feats = torch.from_numpy(rng.standard_normal((b, 80, 128)).astype("float32"))
                lens = torch.tensor([80] if b == 1 else [80, 72])
                state, total = m.forward_streaming_step(
                    feats, lens, state, total, left_offset=0, right_offset=16
                )
            outputs["async" if asynchronous else "sync"] = total.numpy()
    np.savez(a.output, **outputs)
    print(
        json.dumps(
            {
                "pass": True,
                "native": a.native,
                "torch": torch.__version__,
                "shapes": {k: list(v.shape) for k, v in outputs.items()},
            }
        )
    )


if __name__ == "__main__":
    main()
