#!/usr/bin/env python
"""Compare incremental Sortformer state packing with an independent run."""

from __future__ import annotations

import argparse
import json
import math
import sys
import traceback
from pathlib import Path

import numpy as np
import soundfile as sf
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dicon_serve.streaming.alignment import StnoAligner
from dicon_serve.streaming.diarizer_batch import (
    BatchedSortformerStreamingStno,
    SortformerBatchScheduler,
)


def _chunks(diarizer, audio: np.ndarray):
    signal = torch.from_numpy(audio).unsqueeze(0).to(diarizer.device)
    length = torch.tensor([len(audio)], device=diarizer.device)
    features, lengths = diarizer.model.process_signal(
        audio_signal=signal, audio_signal_length=length
    )
    offset = torch.zeros(1, dtype=torch.long, device=diarizer.device)
    result = []
    for _, feat, feat_len, left, right in diarizer.model.sortformer_modules.streaming_feat_loader(
        feat_seq=features, feat_seq_length=lengths, feat_seq_offset=offset
    ):
        output_frames = math.ceil(
            (int(feat_len[0]) - int(left) - int(right)) / diarizer.subsampling
        )
        result.append((feat[0].clone(), int(feat_len[0]), output_frames, int(left), int(right)))
    return result


def _run(
    diarizer, chunks, stagger: int, prefill: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray, list]:
    scheduler = SortformerBatchScheduler(diarizer, max_batch_sessions=4)
    scheduler.add_session("a")
    scheduler.add_session("b")
    if prefill is not None:
        scheduler.prime_session_audio("a", prefill)
        scheduler.prime_session_audio("b", prefill)
    outputs = {"a": [], "b": []}
    for tick in range(len(chunks) + stagger):
        for session_id, index in (("a", tick), ("b", tick - stagger)):
            if 0 <= index < len(chunks):
                feat, length, n_out, left, right = chunks[index]
                scheduler.submit_features(
                    session_id, feat, length, n_out, left_offset=left, right_offset=right
                )
        for session_id, probs in scheduler.tick().items():
            outputs[session_id].append(probs)
    return (np.concatenate(outputs["a"]), np.concatenate(outputs["b"]), scheduler.step_times)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--nemo", required=True)
    parser.add_argument("--wav", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--seconds", type=float, default=12.0)
    parser.add_argument("--prefill-wav")
    args = parser.parse_args()
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"status": "failed"}
    try:
        audio, rate = sf.read(args.wav, dtype="float32")
        audio = np.ascontiguousarray(audio[: int(args.seconds * rate)])
        if rate != 16_000 or audio.ndim != 1:
            raise ValueError("wav must be 16 kHz mono")
        aligner = StnoAligner(
            sample_rate=rate,
            hop_samples=160,
            n_fft=512,
            stft_pad_amount=512,
            subsampling_factor=8,
            conv_all_paddings=2,
            conv_kernel_size=3,
            conv_stride=2,
            conv_ceil_mode=False,
            conv_repeat_num=3,
        )
        diarizer = BatchedSortformerStreamingStno(
            aligner,
            nemo_path=Path(args.nemo),
            chunk_len=12,
            chunk_right_context=4,
            fifo_len=188,
            spkcache_len=188,
        )
        chunks = _chunks(diarizer, audio)
        prefill = None
        if args.prefill_wav:
            enrollment, enrollment_rate = sf.read(args.prefill_wav, dtype="float32")
            if enrollment_rate != rate or enrollment.ndim != 1:
                raise ValueError("prefill wav must be 16 kHz mono")
            prefill = np.concatenate(
                (np.ascontiguousarray(enrollment[: 12 * rate]), np.zeros(rate, dtype=np.float32))
            )
        independent = (
            diarizer.slot_probs_for_audios([audio])[0]
            if prefill is None
            else diarizer.slot_probabilities_after_prefill(prefill, audio)[0]
        )
        a, b, timing = _run(diarizer, chunks, stagger=3, prefill=prefill)
        n = min(len(independent), len(a), len(b))
        state = diarizer.model.sortformer_modules.init_streaming_state(
            batch_size=1, async_streaming=True, device=diarizer.device
        )
        fields = {
            name: None if getattr(state, name, None) is None else list(getattr(state, name).shape)
            for name in (*SortformerBatchScheduler._STATE_FIELDS, "fifo_preds", "spk_perm")
        }
        report = {
            "status": "passed",
            "audio_seconds": len(audio) / rate,
            "prefilled": prefill is not None,
            "chunks": len(chunks),
            "frames": {"independent": len(independent), "a": len(a), "b": len(b)},
            "max_abs": {
                "a_vs_independent": float(np.max(np.abs(a[:n] - independent[:n]))),
                "b_vs_independent": float(np.max(np.abs(b[:n] - independent[:n]))),
                "a_vs_b": float(np.max(np.abs(a[:n] - b[:n]))),
            },
            "mean_abs": {
                "a_vs_independent": float(np.mean(np.abs(a[:n] - independent[:n]))),
                "b_vs_independent": float(np.mean(np.abs(b[:n] - independent[:n]))),
                "a_vs_b": float(np.mean(np.abs(a[:n] - b[:n]))),
            },
            "batches": [size for size, _ in timing],
            "initial_state_shapes": fields,
        }
    except Exception:
        report["traceback"] = traceback.format_exc()
        raise
    finally:
        output.write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
