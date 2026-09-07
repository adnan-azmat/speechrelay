#!/usr/bin/env python
"""Measure ``torch.compile`` on fixed Sortformer streaming-step shapes.

Run with ``TORCH_LOGS=graph_breaks,recompiles`` so PyTorch prints the detailed
causes while this script records their counts in the JSON report.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import statistics
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dicon_serve.streaming.alignment import StnoAligner
from dicon_serve.streaming.diarizer_batch import (
    BatchedSortformerStreamingStno,
    SortformerBatchScheduler,
)


@dataclass(frozen=True)
class FixedInput:
    name: str
    signal: torch.Tensor
    length: torch.Tensor
    left_offset: int
    right_offset: int


class CompileLogCounter(logging.Handler):
    """Count the diagnostic records enabled by TORCH_LOGS."""

    def __init__(self) -> None:
        super().__init__()
        self.graph_breaks = 0
        self.recompiles = 0
        self.examples: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.endswith(".__graph_breaks"):
            self.graph_breaks += 1
            kind = "graph_break"
        elif record.name.endswith(".__recompiles"):
            self.recompiles += 1
            kind = "recompile"
        else:
            return
        if len(self.examples) < 20:
            first_line = record.getMessage().splitlines()[0]
            self.examples.append(f"{kind}: {first_line}")

    def snapshot(self) -> dict[str, Any]:
        return {
            "graph_breaks": self.graph_breaks,
            "recompiles": self.recompiles,
            "examples": list(self.examples),
        }

    def reset_counts(self) -> None:
        self.graph_breaks = 0
        self.recompiles = 0
        self.examples.clear()


def _dynamo_counters() -> dict[str, dict[str, int]]:
    from torch._dynamo.utils import counters

    return {
        category: {str(key): int(value) for key, value in values.items()}
        for category, values in counters.items()
        if values
    }


def _counter_delta(
    before: dict[str, dict[str, int]], after: dict[str, dict[str, int]]
) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    for category in before.keys() | after.keys():
        keys = before.get(category, {}).keys() | after.get(category, {}).keys()
        changed = {
            key: after.get(category, {}).get(key, 0) - before.get(category, {}).get(key, 0)
            for key in keys
        }
        if any(changed.values()):
            result[category] = changed
    return result


def _fixed_inputs(
    diarizer: BatchedSortformerStreamingStno, batch_sizes: list[int], audio_seconds: float
) -> list[FixedInput]:
    """Use the real loader to discover one tensor per production shape signature."""
    sample_rate = int(diarizer.model.preprocessor._cfg.sample_rate)
    generator = torch.Generator(device="cpu").manual_seed(20260815)
    audio = torch.randn(int(sample_rate * audio_seconds), generator=generator) * 0.01
    signal = audio.unsqueeze(0).to(diarizer.device)
    signal_length = torch.tensor([signal.shape[1]], dtype=torch.long, device=diarizer.device)
    features, feature_lengths = diarizer.model.process_signal(
        audio_signal=signal, audio_signal_length=signal_length
    )
    offset = torch.zeros(1, dtype=torch.long, device=diarizer.device)
    unique: dict[tuple[int, int, int, int], tuple[torch.Tensor, int, int, int]] = {}
    loader = diarizer.model.sortformer_modules.streaming_feat_loader(
        feat_seq=features, feat_seq_length=feature_lengths, feat_seq_offset=offset
    )
    for _, chunk, lengths, left, right in loader:
        signature = (chunk.shape[1], int(lengths[0]), int(left), int(right))
        unique.setdefault(signature, (chunk[0].clone(), int(lengths[0]), int(left), int(right)))
    if not unique:
        raise RuntimeError("Sortformer streaming loader produced no chunks")

    result = []
    for batch_size in batch_sizes:
        for index, (signature, values) in enumerate(unique.items()):
            chunk, length, left, right = values
            batched = chunk.unsqueeze(0).expand(batch_size, -1, -1).clone()
            lengths = torch.full((batch_size,), length, dtype=torch.long, device=diarizer.device)
            width, valid, _, _ = signature
            result.append(
                FixedInput(
                    name=f"b{batch_size}-shape{index}-w{width}-n{valid}-l{left}-r{right}",
                    signal=batched,
                    length=lengths,
                    left_offset=left,
                    right_offset=right,
                )
            )
    return result


def _step(model, function: Callable, fixed: FixedInput, state, n_slots: int):
    total = torch.zeros(
        (fixed.signal.shape[0], 0, n_slots), dtype=torch.float32, device=fixed.signal.device
    )
    return function(
        processed_signal=fixed.signal,
        processed_signal_length=fixed.length,
        streaming_state=state,
        total_preds=total,
        left_offset=fixed.left_offset,
        right_offset=fixed.right_offset,
    )


def _new_state(model, fixed: FixedInput):
    return model.sortformer_modules.init_streaming_state(
        batch_size=fixed.signal.shape[0], async_streaming=True, device=fixed.signal.device
    )


def _tensor_fields(state) -> dict[str, torch.Tensor]:
    names = (*SortformerBatchScheduler._STATE_FIELDS, "fifo_preds", "spk_perm")
    return {
        name: value
        for name in names
        if isinstance((value := getattr(state, name, None)), torch.Tensor)
    }


def _agreement(
    model, compiled: Callable, fixed: FixedInput, n_slots: int, steps: int, atol: float, rtol: float
) -> dict[str, Any]:
    eager_state = _new_state(model, fixed)
    compiled_state = _new_state(model, fixed)
    max_abs = 0.0
    checked = 0
    for _ in range(steps):
        eager_state, eager_preds = _step(
            model, model.forward_streaming_step, fixed, eager_state, n_slots
        )
        compiled_state, compiled_preds = _step(model, compiled, fixed, compiled_state, n_slots)
        pairs = [("predictions", eager_preds, compiled_preds)]
        eager_fields = _tensor_fields(eager_state)
        compiled_fields = _tensor_fields(compiled_state)
        if eager_fields.keys() != compiled_fields.keys():
            raise AssertionError(
                f"state tensor fields differ: eager={sorted(eager_fields)}, "
                f"compiled={sorted(compiled_fields)}"
            )
        pairs.extend((name, eager_fields[name], compiled_fields[name]) for name in eager_fields)
        for name, eager, treatment in pairs:
            if eager.shape != treatment.shape:
                raise AssertionError(
                    f"{fixed.name} {name} shape differs: {eager.shape} vs {treatment.shape}"
                )
            difference = float((eager - treatment).abs().max()) if eager.numel() else 0.0
            max_abs = max(max_abs, difference)
            checked += 1
            torch.testing.assert_close(
                treatment,
                eager,
                atol=atol,
                rtol=rtol,
                msg=lambda message, name=name: f"{fixed.name} {name}: {message}",
            )
    return {"passed": True, "steps": steps, "tensors_checked": checked, "max_abs": max_abs}


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(fraction * len(ordered)))
    return ordered[index]


def _timing(
    model, function: Callable, fixed: FixedInput, n_slots: int, steps: int
) -> dict[str, float]:
    state = _new_state(model, fixed)
    durations = []
    for _ in range(steps):
        started = time.perf_counter()
        state, _ = _step(model, function, fixed, state, n_slots)
        durations.append(time.perf_counter() - started)
    return {
        "mean_seconds": statistics.fmean(durations),
        "median_seconds": statistics.median(durations),
        "p99_seconds": _percentile(durations, 0.99),
        "min_seconds": min(durations),
    }


@torch.inference_mode()
def _run(args) -> dict[str, Any]:
    aligner = StnoAligner(
        sample_rate=16_000,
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
        device="cpu",
        nemo_path=Path(args.nemo),
        chunk_len=12,
        chunk_right_context=4,
        fifo_len=188,
        spkcache_len=188,
    )
    model = diarizer.model
    fixed_inputs = _fixed_inputs(diarizer, args.batch_sizes, args.audio_seconds)

    torch._dynamo.reset()
    from torch._dynamo.utils import counters

    counters.clear()
    log_counter = CompileLogCounter()
    torch_logger = logging.getLogger("torch")
    torch_logger.addHandler(log_counter)
    try:
        compiled = torch.compile(
            model.forward_streaming_step,
            backend=args.backend,
            fullgraph=args.fullgraph,
            dynamic=False,
        )
        before_warmup = _dynamo_counters()
        for fixed in fixed_inputs:
            _step(model, compiled, fixed, _new_state(model, fixed), diarizer.n_slots)
        after_warmup = _dynamo_counters()
        warmup_logs = log_counter.snapshot()
        log_counter.reset_counts()

        agreement = {
            fixed.name: _agreement(
                model, compiled, fixed, diarizer.n_slots, args.agreement_steps, args.atol, args.rtol
            )
            for fixed in fixed_inputs
        }
        after_agreement = _dynamo_counters()
        agreement_logs = log_counter.snapshot()
        log_counter.reset_counts()
        before_timing = _dynamo_counters()
        eager_timing = {
            fixed.name: _timing(
                model, model.forward_streaming_step, fixed, diarizer.n_slots, args.steps
            )
            for fixed in fixed_inputs
        }
        compiled_timing = {
            fixed.name: _timing(model, compiled, fixed, diarizer.n_slots, args.steps)
            for fixed in fixed_inputs
        }
        after_timing = _dynamo_counters()
        measured_logs = log_counter.snapshot()
    finally:
        torch_logger.removeHandler(log_counter)

    timing = {}
    for fixed in fixed_inputs:
        eager = eager_timing[fixed.name]
        treatment = compiled_timing[fixed.name]
        timing[fixed.name] = {
            "eager": eager,
            "compiled": treatment,
            "speedup_mean": eager["mean_seconds"] / treatment["mean_seconds"],
            "speedup_median": eager["median_seconds"] / treatment["median_seconds"],
        }
    return {
        "status": "passed",
        "torch_version": torch.__version__,
        "backend": args.backend,
        "fullgraph": args.fullgraph,
        "torch_logs": os.environ.get("TORCH_LOGS", ""),
        "logging_note": (
            "Set TORCH_LOGS=graph_breaks,recompiles for detailed causes and log counts."
        ),
        "fixed_shapes": [
            {
                "name": item.name,
                "signal": list(item.signal.shape),
                "lengths": item.length.tolist(),
                "left_offset": item.left_offset,
                "right_offset": item.right_offset,
            }
            for item in fixed_inputs
        ],
        "agreement": agreement,
        "timing": timing,
        "compile_diagnostics": {
            "warmup_counter_delta": _counter_delta(before_warmup, after_warmup),
            "warmup_logs": warmup_logs,
            "agreement_counter_delta": _counter_delta(after_warmup, after_agreement),
            "agreement_logs": agreement_logs,
            "measured_counter_delta": _counter_delta(before_timing, after_timing),
            "measured_logs": measured_logs,
            "final_counters": after_timing,
        },
    }


def _batch_sizes(value: str) -> list[int]:
    values = [int(item) for item in value.split(",")]
    if not values or any(item < 1 for item in values):
        raise argparse.ArgumentTypeError("batch sizes must be positive comma-separated integers")
    return values


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare eager and compiled Sortformer streaming steps. Run with "
        "TORCH_LOGS=graph_breaks,recompiles for compiler diagnostics."
    )
    parser.add_argument("--nemo", required=True, help="Sortformer .nemo checkpoint")
    parser.add_argument("--output", required=True, help="JSON report path")
    parser.add_argument("--batch-sizes", type=_batch_sizes, default=[1, 2, 4])
    parser.add_argument("--audio-seconds", type=float, default=6.0)
    parser.add_argument(
        "--steps", type=int, default=20, help="timed eager and compiled steps per fixed shape"
    )
    parser.add_argument("--agreement-steps", type=int, default=3)
    parser.add_argument("--backend", default="inductor")
    parser.add_argument("--fullgraph", action="store_true")
    parser.add_argument("--atol", type=float, default=1e-5)
    parser.add_argument("--rtol", type=float, default=1e-4)
    args = parser.parse_args()
    if args.audio_seconds <= 0 or args.steps < 1 or args.agreement_steps < 1:
        parser.error("audio seconds, steps, and agreement steps must be positive")

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"status": "failed"}
    try:
        report = _run(args)
    except Exception:
        report["traceback"] = traceback.format_exc()
        raise
    finally:
        output.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
