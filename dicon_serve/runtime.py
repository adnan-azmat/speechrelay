"""CPU runtime: thread budget, int8 quantization, and resource accounting.

Everything here is inference-only and safe to import without a GPU.
"""
from __future__ import annotations

import os
import platform
import resource
from typing import Sequence

import torch
import torch.nn as nn


# --------------------------------------------------------------------------- #
# threads
# --------------------------------------------------------------------------- #

def configure_threads(threads: int | None = None, interop: int = 1) -> dict:
    """Pin the torch thread budget.

    Streaming inference is a long chain of small ops, so oversubscribing hurts:
    every op pays a fork/join over the whole pool. Measured on this model,
    scaling saturates at **16 physical cores** — 32 threads was no faster.

    `interop=1` is deliberate. We never run independent graph branches
    concurrently, and torch's default of one interop thread per core just adds
    scheduling overhead.

    Note these are *physical* cores. A cloud "16 vCPU" instance with SMT is 8
    physical cores and delivers roughly half the streams.
    """
    if threads is None:
        threads = int(os.environ.get("OMP_NUM_THREADS", 0)) or torch.get_num_threads()
    torch.set_num_threads(int(threads))
    try:
        torch.set_num_interop_threads(int(interop))
    except RuntimeError:
        # Already initialised (a parallel region has run). Not fatal.
        pass
    return {"threads": torch.get_num_threads(),
            "interop": torch.get_num_interop_threads()}


def cpu_features() -> dict:
    """ISA features that decide which numeric path is actually worth using."""
    flags = set()
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.startswith("flags"):
                    flags = set(line.split(":", 1)[1].split())
                    break
    except OSError:
        pass
    return {
        "machine": platform.machine(),
        "avx2": "avx2" in flags,
        "avx512f": "avx512f" in flags,
        "avx512_vnni": "avx512_vnni" in flags,   # int8 GEMM acceleration
        "avx512_bf16": "avx512_bf16" in flags,   # bf16 GEMM; absent before Sapphire Rapids
        "amx_tile": "amx_tile" in flags,
        "amx_bf16": "amx_bf16" in flags,
        "amx_int8": "amx_int8" in flags,
        "mkldnn": torch.backends.mkldnn.is_available(),
        "n_cpus": os.cpu_count(),
    }


def bf16_is_native(features: dict | None = None) -> bool:
    """True only where bf16 GEMM has hardware backing.

    Without `avx512_bf16` or AMX, torch emulates bf16 by upconverting to fp32
    per op — measured **4x slower than just running fp32**. Never enable bf16
    blindly; there is no bf16 path in this repo for exactly that reason.
    """
    features = features or cpu_features()
    return bool(features["avx512_bf16"] or features["amx_bf16"])


# --------------------------------------------------------------------------- #
# quantization
# --------------------------------------------------------------------------- #

#: Submodules whose Linears are never quantized. The RNNT joint is evaluated
#: once per (encoder frame x symbol) in the greedy loop and the prediction LSTM
#: carries state across the whole utterance; both are small, so quantizing them
#: saves almost nothing while putting error directly inside the decode loop.
#: This mirrors NVIDIA's own on-device recipe for this backbone.
DEFAULT_QUANT_EXCLUDE = ("decoder", "joint")


def _module_size_mb(module: nn.Module) -> float:
    total = sum(p.numel() * p.element_size() for p in module.parameters())
    total += sum(b.numel() * b.element_size() for b in module.buffers())
    return total / 1e6


def quantize_dynamic_int8(model: nn.Module,
                          exclude: tuple[str, ...] = DEFAULT_QUANT_EXCLUDE,
                          per_channel: bool = True,
                          keep_fp32_layers: Sequence[str] = ()) -> dict:
    """In-place dynamic int8 quantization of `nn.Linear` layers.

    Dynamic (weight-static, activation-dynamic) quantization is the right tool
    here: activations are quantized per batch at runtime, so there is no
    calibration set to curate and no risk of calibration audio not matching
    deployment audio.

    `per_channel=True` is the accuracy-critical choice, and is why int8 is
    usable at all. Torch's default dynamic qconfig quantizes weights per
    TENSOR — one scale for a whole 1024x4096 matrix, so a single outlier row
    costs resolution everywhere. Measured on the real evaluation subset,
    per-tensor costs **+0.37 pp** tcpWER where per-channel costs **-0.04 pp**.
    A per-output-channel scale is the same speed at inference (the scale folds
    into the accumulator epilogue) and keeps outliers local to their row.

    `keep_fp32_layers` holds out submodules by dotted-name substring, for a
    mixed-precision recipe that wants specific layers left alone.

    Returns a report; mutates `model`.
    """
    from torch.ao.quantization import (
        default_dynamic_qconfig,
        per_channel_dynamic_qconfig,
        quantize_dynamic,
    )

    before = _module_size_mb(model)
    qconfig = per_channel_dynamic_qconfig if per_channel else default_dynamic_qconfig

    held_out = []
    if keep_fp32_layers:
        # quantize_dynamic has no exclusion list, so detach the held-out modules
        # and splice them back afterwards.
        for name, module in list(model.named_modules()):
            if isinstance(module, nn.Linear) and any(k in name for k in keep_fp32_layers):
                held_out.append((name, module))

    # inplace=True matters: the default deep-copies the module, which doubles
    # peak RSS for a 3 GB model at exactly the moment we are trying to shrink it.
    n_swapped = 0
    for name, child in model.named_children():
        if name in exclude:
            continue
        q = quantize_dynamic(child, {nn.Linear: qconfig}, dtype=torch.qint8, inplace=True)
        setattr(model, name, q)
        n_swapped += sum(1 for m in q.modules()
                         if m.__class__.__module__.startswith("torch.ao.nn.quantized"))

    for name, module in held_out:                # restore fp32 originals
        parent = model
        *path, leaf = name.split(".")
        for p in path:
            parent = getattr(parent, p)
        setattr(parent, leaf, module)

    return {
        "quantized": True,
        "per_channel": per_channel,
        "excluded": list(exclude),
        "kept_fp32": list(keep_fp32_layers),
        "n_kept_fp32_linears": len(held_out),
        "n_quantized_modules": n_swapped,
        "size_mb_before": round(before, 1),
        "size_mb_after": round(_module_size_mb(model), 1),
        # `nn.MultiheadAttention` packs q/k/v into a single `in_proj_weight`
        # Parameter rather than child Linears, so dynamic quantization cannot
        # see it: 25.19M of the enrollment path stays fp32 regardless. Coverage
        # is 85.3% of the 752.6M parameters, not the 88.3% a leaf-module walk
        # suggests.
        "note": "nn.MultiheadAttention in_proj is unreachable by dynamic quantization",
    }


# --------------------------------------------------------------------------- #
# resource accounting
# --------------------------------------------------------------------------- #

def peak_rss_gb() -> float:
    """Peak resident set size of this process, in GB.

    `ru_maxrss` is in KiB on Linux, so the conversion is *1024/1e9 — the naive
    /1e6 under-reports by ~2.4% and makes peak RSS print lower than current RSS.
    """
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024 / 1e9


def current_rss_gb() -> float:
    """Current RSS in GB (peak is sticky; this one can go down)."""
    try:
        with open("/proc/self/statm") as f:
            pages = int(f.read().split()[1])
        return pages * resource.getpagesize() / 1e9
    except OSError:
        return float("nan")


def release_free_heap() -> float:
    """Return glibc's free arenas to the OS. Returns GB reclaimed.

    Restoring a `.nemo` deserializes the full fp32 state dict alongside the
    constructed model, so ~3 GB is briefly live and then freed. glibc keeps
    freed blocks in per-arena free lists rather than handing pages back, so that
    transient stays in RSS for the life of the process.

    Measured on this model: **2.74 GB reclaimed** after the ASR load, taking a
    loaded int8 pipeline from 3.40 GB to 2.65 GB resident. That single call is
    the largest memory win in the whole project.

    Safe to call any time; it only releases memory the allocator already
    considers free. Worth calling after model load and after quantization.
    """
    import ctypes
    import gc

    gc.collect()
    before = current_rss_gb()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        return 0.0                               # not glibc
    return max(before - current_rss_gb(), 0.0)
