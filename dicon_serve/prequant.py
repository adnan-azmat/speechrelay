"""Build-once / load-fast int8 artifact.

Loading `se_dicon.nemo` the ordinary way costs about 32 s and peaks at 7.05 GB
of RSS, because it materializes a 3 GB fp32 model *and* its state dict, and then
spends ten more seconds packing every Linear as int8. None of that work is
per-process: the result is the same every time.

This module does it once and caches the merged NeMo config, the tokenizer
assets, and the already-packed quantized state dict. Loading then:

  1. replaces each registered parameter with `meta` storage immediately, so a
     full fp32 model is never resident,
  2. installs empty quantized Linear modules,
  3. materializes storage straight from the mmapped checkpoint.

The trained fp32 Linear weights never exist in the serving process.

    cold start   32.3 s -> **18.7 s**
    peak RSS     7.05 GB -> **3.80 GB**
    artifact     1.117 GB on disk

The remaining load time is torch re-packing 233 FBGEMM matrices, which cannot
be serialized in a backend-portable way.

**Torch-version-locked.** The manifest records both torch and the build engine.
Loading refuses an implicit engine mismatch, but an explicit supported engine
override repacks the backend-neutral quantized tensors. Rebuild the artifact
after any torch upgrade.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tarfile
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path

import torch
import torch.nn as nn
from omegaconf import OmegaConf, open_dict

from dicon_serve.model.fddt_fused import fuse_fddt
from dicon_serve.runtime import DEFAULT_QUANT_EXCLUDE, quantize_dynamic_int8

FORMAT_VERSION = 1
CONFIG_NAME = "model_config.yaml"
STATE_NAME = "model_int8.pt"
MANIFEST_NAME = "manifest.json"


def _excluded(name: str, exclude: Iterable[str]) -> bool:
    return name.split(".", 1)[0] in exclude


# Serializes the global `nn.Module.register_parameter` patch below. Module-level
# so every loader in the process shares one lock.
_META_PATCH_LOCK = threading.Lock()


@contextmanager
def _init_empty_weights():
    """Make registered parameters meta without changing scalar tensor factories.

    A global `torch.device('meta')` context would also put NeMo's
    shape-arithmetic tensors on meta, and `ConvSubsampling` calls `int()` on one
    of them. Patching *registration* instead leaves those tiny scalars on CPU
    while discarding each newly constructed parameter right after it is
    registered.

    This patches a **global** `nn.Module` method, so it is serialized under a
    process-wide lock. Without the lock two overlapping artifact loads could
    restore each other's wrapper and leave the process permanently patched —
    after which any unrelated thread constructing any module would silently get
    meta parameters.
    """
    with _META_PATCH_LOCK:
        old_parameter = nn.Module.register_parameter
        loader_thread = threading.get_ident()

        def register_parameter(module, name, param):
            old_parameter(module, name, param)
            # The monkeypatch is process-global, but its effect must not be.
            # An unrelated thread may construct a module while this model is
            # being built; giving that module meta weights corrupts it silently.
            if param is not None and threading.get_ident() == loader_thread:
                module._parameters[name] = nn.Parameter(
                    param.to(device="meta"), requires_grad=param.requires_grad
                )

        nn.Module.register_parameter = register_parameter
        try:
            yield
        finally:
            nn.Module.register_parameter = old_parameter


def _replace_meta_linears(root: nn.Module, exclude=DEFAULT_QUANT_EXCLUDE) -> int:
    """Swap quantization targets for placeholders without reading meta weights."""
    from torch.ao.nn.quantized.dynamic import Linear as DynamicQuantLinear

    replaced = 0
    for full_name, module in list(root.named_modules()):
        if not full_name or _excluded(full_name, exclude):
            continue
        for child_name, child in list(module.named_children()):
            child_full_name = f"{full_name}.{child_name}" if full_name else child_name
            # `quantize_dynamic`'s qconfig mapping targets the exact nn.Linear
            # type. In particular `MultiheadAttention.out_proj` is a
            # NonDynamicallyQuantizableLinear subclass and must stay fp32, so
            # the identity check below must be `type(...) is`, not isinstance.
            if _excluded(child_full_name, exclude) or type(child) is not nn.Linear:
                continue
            # DynamicQuantLinear eagerly pre-packs its constructor weight, so a
            # correctly sized placeholder would be very expensive and is thrown
            # away moments later by load_state_dict. The operator does not use
            # these metadata fields for execution; build the smallest valid
            # placeholder and keep the real dimensions for introspection.
            quant = DynamicQuantLinear(1, 1, bias_=False, dtype=torch.qint8)
            quant.in_features = child.in_features
            quant.out_features = child.out_features
            setattr(module, child_name, quant)
            replaced += 1
    return replaced


def _quantized_linears(model: nn.Module):
    from torch.ao.nn.quantized.dynamic import Linear as DynamicQuantLinear

    found = []
    for name, module in model.named_modules():
        if not isinstance(module, DynamicQuantLinear):
            continue
        parent = model
        *path, leaf = name.split(".")
        for part in path:
            parent = getattr(parent, part)
        found.append((name, parent, leaf, module))
    return found


def _load_packed_linears(model: nn.Module, state) -> None:
    """Load the packed int8 weights, then assign everything else."""
    linears = _quantized_linears(model)
    metadata = getattr(state, "_metadata", {})

    for name, _, _, module in linears:
        prefix = name + "."
        local = OrderedDict(
            (key[len(prefix) :], value) for key, value in state.items() if key.startswith(prefix)
        )
        local._metadata = {
            "": metadata.get(name, {}),
            "_packed_params": metadata.get(name + "._packed_params", {}),
        }
        module.load_state_dict(local, strict=True)

    # Avoid visiting quantized modules a second time: their loaders index keys
    # even under strict=False. Splice in parameterless leaves, load the rest,
    # then put the real modules back.
    for name, parent, leaf, _ in linears:
        setattr(parent, leaf, nn.Identity())
        prefix = name + "."
        for key in [key for key in state if key.startswith(prefix)]:
            del state[key]
    incompatible = model.load_state_dict(state, strict=False, assign=True)
    if incompatible.missing_keys or incompatible.unexpected_keys:
        raise RuntimeError(f"incompatible non-quantized artifact state: {incompatible}")
    for _, parent, leaf, module in linears:
        setattr(parent, leaf, module)


def _artifact_members(nemo_path: str, cfg) -> dict[str, str]:
    """Map `nemo:...` tokenizer references to archive member names."""
    wanted = {}
    for key in ("model_path", "vocab_path", "spe_tokenizer_vocab"):
        value = cfg.tokenizer.get(key)
        if isinstance(value, str) and value.startswith("nemo:"):
            wanted[key] = value[5:]
    if not wanted:
        return {}
    with tarfile.open(nemo_path, "r:*") as archive:
        by_base = {Path(m.name).name: m.name for m in archive.getmembers() if m.isfile()}
    missing = [name for name in wanted.values() if name not in by_base]
    if missing:
        raise FileNotFoundError(f"tokenizer artifacts missing from {nemo_path}: {missing}")
    return {key: by_base[name] for key, name in wanted.items()}


def _extract_tokenizer_assets(nemo_path: str, cfg, artifact_dir: Path) -> None:
    members = _artifact_members(nemo_path, cfg)
    assets = artifact_dir / "tokenizer"
    assets.mkdir(parents=True, exist_ok=True)
    with tarfile.open(nemo_path, "r:*") as archive, open_dict(cfg):
        for key, member_name in members.items():
            source = archive.extractfile(member_name)
            if source is None:
                raise FileNotFoundError(member_name)
            destination = assets / Path(member_name).name
            with destination.open("wb") as output:
                shutil.copyfileobj(source, output)
            cfg.tokenizer[key] = str(Path("tokenizer") / destination.name)


def _source_provenance(nemo_path: str) -> dict:
    """Identify the source checkpoint without leaking the build host.

    The absolute path this used to record baked the builder's filesystem layout
    and username into every published artifact. The basename plus a content
    hash identifies the checkpoint strictly better, and hashing it is a few
    seconds against a build that already restores and reserialises the model.
    """
    return {
        "source_nemo": os.path.basename(nemo_path),
        "source_nemo_sha256": _sha256(Path(nemo_path)),
    }


def _sanitize_export_config(cfg) -> None:
    """Strip training-only wiring from the config the artifact ships.

    `restore_from` suppresses dataset setup while reconstructing a model;
    direct construction (which loading an artifact does) would not. `dicon_data`
    is training augmentation/normalisation config that serving never reads, so
    it is dropped outright rather than nulled.
    """
    with open_dict(cfg):
        cfg.train_ds = None
        cfg.validation_ds = None
        cfg.test_ds = None
        cfg.pop("dicon_data", None)


def build_prequant_artifact(
    nemo_path: str, artifact_dir: str, *, heat4_policy: dict | None = None
) -> dict:
    """Restore, quantize, fuse and persist a CPU-loadable artifact, once.

    `heat4_policy` marks a HEAT4 export: it is restored strictly, as serving
    restores it, and its routing policy is recorded for the loader to check.
    """
    out = Path(artifact_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise FileExistsError(
            f"artifact destination must be empty so stale files cannot be signed: {out}"
        )

    from dicon_serve.model.loading import load_dicon_model, resolve_checkpoint

    nemo_path = resolve_checkpoint(nemo_path)

    t0 = time.perf_counter()
    model = load_dicon_model(nemo_path, map_location="cpu", strict=heat4_policy is not None)
    restore_s = time.perf_counter() - t0

    t0 = time.perf_counter()
    quant_report = quantize_dynamic_int8(model, per_channel=True)
    quantize_s = time.perf_counter() - t0
    fusion_report = fuse_fddt(model)

    # Start from the exact merged config held by the restored model.
    cfg = OmegaConf.create(OmegaConf.to_container(model.cfg, resolve=False))
    _extract_tokenizer_assets(nemo_path, cfg, out)
    _sanitize_export_config(cfg)
    OmegaConf.save(cfg, out / CONFIG_NAME)

    state_path = out / STATE_NAME
    t0 = time.perf_counter()
    torch.save(model.state_dict(), state_path)
    serialize_s = time.perf_counter() - t0

    manifest = {
        "format": "dicon-serve-dynamic-int8",
        "format_version": FORMAT_VERSION,
        "torch_version": torch.__version__,
        "quantized_engine": torch.backends.quantized.engine,
        **_source_provenance(nemo_path),
        "precision": "int8 dynamic, per-channel",
        "exclude": list(DEFAULT_QUANT_EXCLUDE),
        "fddt_fused_on_load": True,
        "state_file": STATE_NAME,
        "state_bytes": state_path.stat().st_size,
        "build_timing_s": {
            "restore_fp32": round(restore_s, 4),
            "quantize_int8": round(quantize_s, 4),
            "serialize": round(serialize_s, 4),
        },
        "quantization": quant_report,
        "fusion": fusion_report,
    }
    if heat4_policy is not None:
        manifest["heat4"] = dict(heat4_policy)
    manifest["files"] = {
        str(path.relative_to(out)): {
            "bytes": path.stat().st_size,
            "sha256": _sha256(path),
        }
        for path in sorted(out.rglob("*"))
        if path.is_file() and path.name != MANIFEST_NAME
    }
    (out / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def load_prequant_artifact(
    artifact_dir: str,
    map_location: str = "cpu",
    quantized_engine: str | None = None,
    fuse_fddt_layers: bool = True,
    require_hashes: bool = False,
):
    """Load an artifact without ever allocating the trained fp32 Linear weights.

    `quantized_engine` is an explicit process-wide Torch backend override. The
    artifact stores backend-neutral quantized tensors, so a supported runtime
    may pack them for a different engine than the build host used. oneDNN loads
    ~27.5% faster but runs ~4.5% slower; FBGEMM is the default because load
    happens once and inference runs forever.
    """
    from dicon_serve.model.dicon import DiCoNRNNTBPEModel

    if str(map_location) != "cpu":
        raise ValueError("the pre-quantized artifact is CPU-only")
    root = Path(artifact_dir).resolve()
    manifest = json.loads((root / MANIFEST_NAME).read_text())
    if manifest.get("format_version") != FORMAT_VERSION:
        raise ValueError(
            f"unsupported artifact format {manifest.get('format_version')}; "
            f"expected {FORMAT_VERSION}"
        )
    if manifest.get("torch_version") != torch.__version__:
        raise RuntimeError(
            "quantized packed parameters are torch-version-specific: artifact has "
            f"{manifest.get('torch_version')}, runtime has {torch.__version__}. "
            "Rebuild with scripts/build_prequant_artifact.py."
        )

    state_path = _artifact_file(root, str(manifest["state_file"]))
    if state_path.stat().st_size != int(manifest.get("state_bytes", -1)):
        raise RuntimeError("quantized state size does not match its manifest")
    files = manifest.get("files")
    if require_hashes and not files:
        raise RuntimeError("production loading requires a hash-complete artifact manifest")
    if require_hashes:
        on_disk = {
            str(path.relative_to(root))
            for path in root.rglob("*")
            if path.is_file() and path.name not in {MANIFEST_NAME, "SHA256SUMS"}
        }
        recorded = set(files)
        if recorded != on_disk:
            missing = sorted(on_disk - recorded)
            stale = sorted(recorded - on_disk)
            raise RuntimeError(
                "artifact manifest does not cover the complete file set: "
                f"unrecorded={missing}, absent={stale}"
            )
    for relative, expected in (files or {}).items():
        path = _artifact_file(root, relative)
        if path.stat().st_size != int(expected["bytes"]):
            raise RuntimeError(f"artifact size mismatch: {relative}")
        if _sha256(path) != expected["sha256"]:
            raise RuntimeError(f"artifact SHA-256 mismatch: {relative}")

    artifact_engine = manifest.get("quantized_engine")
    if quantized_engine is not None:
        supported = tuple(torch.backends.quantized.supported_engines)
        if quantized_engine not in supported or quantized_engine == "none":
            raise ValueError(
                f"unsupported quantized engine {quantized_engine!r}; available: {supported}"
            )
        torch.backends.quantized.engine = quantized_engine
    elif artifact_engine not in (None, torch.backends.quantized.engine):
        raise RuntimeError(
            "quantized engine differs from the artifact build; pass "
            "quantized_engine explicitly to repack its backend-neutral weights: "
            f"artifact has {artifact_engine}, runtime has "
            f"{torch.backends.quantized.engine}"
        )

    cfg = OmegaConf.load(root / CONFIG_NAME)
    with open_dict(cfg):
        for key in ("model_path", "vocab_path", "spe_tokenizer_vocab"):
            value = cfg.tokenizer.get(key)
            if value and not os.path.isabs(value):
                cfg.tokenizer[key] = str((root / value).resolve())

    with _init_empty_weights():
        model = DiCoNRNNTBPEModel(cfg=cfg)
    n_replaced = _replace_meta_linears(model, tuple(manifest["exclude"]))
    state = torch.load(state_path, map_location="cpu", weights_only=True, mmap=True)
    _load_packed_linears(model, state)
    del state

    # Conformer builds its non-persistent sinusoidal table on the encoder's
    # parameter device, which was meta during empty construction. It is derived
    # data, not checkpoint state, so regenerate it exactly on CPU.
    pos_enc = model.encoder.pos_enc
    if getattr(pos_enc, "pe", None) is not None and pos_enc.pe.is_meta:
        length = (pos_enc.pe.shape[1] + 1) // 2
        dtype = pos_enc.pe.dtype
        del pos_enc.pe
        pos_enc.extend_pe(length=length, device=torch.device("cpu"), dtype=dtype)

    meta = [name for name, value in model.named_parameters() if value.is_meta]
    if meta:
        raise RuntimeError(f"artifact left meta parameters unmaterialized: {meta[:8]}")
    meta_buffers = [name for name, value in model.named_buffers() if value.is_meta]
    if meta_buffers:
        raise RuntimeError(f"artifact left meta buffers unmaterialized: {meta_buffers[:8]}")

    model.eval()
    artifact_supports_fusion = manifest.get("fddt_fused_on_load") is True
    if fuse_fddt_layers and not artifact_supports_fusion:
        raise RuntimeError(
            "artifact does not declare load-time FDDT fusion support; rebuild it "
            "or load with fuse_fddt_layers=False"
        )
    fusion_report = fuse_fddt(model) if fuse_fddt_layers else None
    model._prequant_report = {
        "artifact": str(root),
        "n_quantized_modules": n_replaced,
        "runtime_quantized_engine": torch.backends.quantized.engine,
        "fusion": fusion_report,
        "manifest": manifest,
    }
    return model


def _artifact_file(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if root not in path.parents or not path.is_file():
        raise RuntimeError(f"artifact file is missing or outside its root: {relative}")
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
