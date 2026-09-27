"""The prequant artifact loader, on a toy model.

These tests pin the loader's low-level placeholder/state transfer and global
patch behavior without paying for a 3 GB restore. This repository currently has
no real-artifact integration test; that remains a deployment verification gap.
"""

from __future__ import annotations

import copy
import hashlib
import json
import sys
import types
from pathlib import Path

import pytest
import torch
import torch.nn as nn
from omegaconf import OmegaConf

from dicon_serve import prequant
from dicon_serve.prequant import (
    _artifact_file,
    _load_packed_linears,
    _replace_meta_linears,
    _sanitize_export_config,
    _sha256,
    _source_provenance,
    build_prequant_artifact,
    load_prequant_artifact,
)


class _Nested(nn.Module):
    def __init__(self):
        super().__init__()
        self.encoder = nn.Sequential(nn.Linear(7, 5))

    def forward(self, value):
        return self.encoder(value)


def test_placeholder_avoids_a_full_size_pack():
    """A correctly sized placeholder would pre-pack the real matrix and then
    throw it away — which is exactly the cost the artifact exists to avoid."""
    model = _Nested()
    assert _replace_meta_linears(model, exclude=()) == 1

    linear = model.encoder[0]
    placeholder, bias = linear._weight_bias()
    assert tuple(placeholder.shape) == (1, 1)
    assert bias is None
    # The real dimensions survive for introspection.
    assert (linear.in_features, linear.out_features) == (7, 5)


def test_loading_into_placeholders_is_bit_exact():
    torch.manual_seed(0)
    source = torch.ao.quantization.quantize_dynamic(
        _Nested().eval(), {nn.Linear}, dtype=torch.qint8, inplace=False
    )
    target = copy.deepcopy(_Nested().eval())
    assert _replace_meta_linears(target, exclude=()) == 1

    _load_packed_linears(target, source.state_dict())
    value = torch.randn(3, 7)
    torch.testing.assert_close(target(value), source(value), rtol=0, atol=0)


def test_meta_patch_is_restored_even_on_error():
    """The empty-init context patches a GLOBAL nn.Module method. If it ever
    leaked, every module built anywhere in the process would silently get meta
    parameters."""
    from dicon_serve.prequant import _init_empty_weights

    original = nn.Module.register_parameter
    try:
        with _init_empty_weights():
            assert nn.Module.register_parameter is not original
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert nn.Module.register_parameter is original


def test_meta_patch_does_not_affect_unrelated_threads():
    """The lock serializes artifact loaders, but arbitrary module construction
    in another thread does not take that lock and must retain real storage."""
    import threading

    from dicon_serve.prequant import _init_empty_weights

    result = {}

    def build_linear():
        result["is_meta"] = nn.Linear(2, 2).weight.is_meta

    with _init_empty_weights():
        thread = threading.Thread(target=build_linear)
        thread.start()
        thread.join()
    assert result["is_meta"] is False


def test_artifact_integrity_helpers_hash_and_reject_root_escape(tmp_path: Path):
    state = tmp_path / "state.pt"
    state.write_bytes(b"packed weights")
    assert _artifact_file(tmp_path, "state.pt") == state
    assert _sha256(state) == "cab41d663f29be383944be9f1414be97c639d935044aa154b5fb361fab880e8d"
    outside = tmp_path.parent / "outside.pt"
    outside.write_bytes(b"not an artifact")
    try:
        with pytest.raises(RuntimeError, match="outside"):
            _artifact_file(tmp_path, "../outside.pt")
    finally:
        outside.unlink()


def test_artifact_build_rejects_a_nonempty_destination(tmp_path: Path):
    (tmp_path / "stale").write_text("old")
    with pytest.raises(FileExistsError, match="must be empty"):
        build_prequant_artifact("unused.nemo", str(tmp_path))


def test_production_loader_rejects_a_legacy_manifest_without_hashes(tmp_path: Path):
    state = tmp_path / "model_int8.pt"
    state.write_bytes(b"state")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "format_version": 1,
                "torch_version": torch.__version__,
                "state_file": state.name,
                "state_bytes": state.stat().st_size,
            }
        )
    )
    with pytest.raises(RuntimeError, match="hash-complete"):
        load_prequant_artifact(str(tmp_path), require_hashes=True)


def test_production_loader_rejects_a_partial_hash_manifest(tmp_path: Path):
    state = tmp_path / "model_int8.pt"
    state.write_bytes(b"state")
    (tmp_path / "model_config.yaml").write_text("tokenizer: {}\n")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "format_version": 1,
                "torch_version": torch.__version__,
                "state_file": state.name,
                "state_bytes": state.stat().st_size,
                "files": {
                    state.name: {"bytes": state.stat().st_size, "sha256": _sha256(state)},
                },
            }
        )
    )
    with pytest.raises(RuntimeError, match="complete file set"):
        load_prequant_artifact(str(tmp_path), require_hashes=True)


def test_export_config_drops_training_only_wiring():
    """The shipped config must carry no dataset or training-augmentation
    wiring: `restore_from` suppresses dataset setup, but the artifact loader
    constructs the model directly and would act on whatever is left here."""
    cfg = OmegaConf.create(
        {
            "train_ds": {"manifest_filepath": "/data/train.json"},
            "validation_ds": {"manifest_filepath": "/data/val.json"},
            "test_ds": {"manifest_filepath": "/data/test.json"},
            "dicon_data": {"text_norm": "whisper_nsf", "aug": {"prob": 0.75}},
            "encoder": {"feat_in": 80},
        }
    )

    _sanitize_export_config(cfg)

    assert cfg.train_ds is None
    assert cfg.validation_ds is None
    assert cfg.test_ds is None
    # Dropped outright, not nulled — serving never reads it.
    assert "dicon_data" not in cfg
    # Model wiring is untouched.
    assert cfg.encoder.feat_in == 80


def test_manifest_provenance_carries_no_build_host_paths(tmp_path: Path):
    """`source_nemo` used to be an absolute path, baking the build host's
    filesystem layout and username into every published artifact."""
    source = tmp_path / "se_dicon.nemo"
    source.write_bytes(b"checkpoint bytes")

    provenance = _source_provenance(str(source))

    assert provenance["source_nemo"] == "se_dicon.nemo"
    assert str(tmp_path) not in json.dumps(provenance)
    assert provenance["source_nemo_sha256"] == hashlib.sha256(b"checkpoint bytes").hexdigest()


def test_export_config_sanitizes_a_struct_mode_config():
    """The merged config a restored model carries can be struct-mode, where
    popping an absent-from-schema key raises unless it is done under
    `open_dict`. The plain-dict test above never exercises that path."""
    cfg = OmegaConf.create(
        {
            "train_ds": {"manifest_filepath": "/data/train.json"},
            "validation_ds": None,
            "test_ds": None,
            "dicon_data": {"text_norm": "whisper_nsf"},
            "encoder": {"feat_in": 80},
        }
    )
    OmegaConf.set_struct(cfg, True)

    _sanitize_export_config(cfg)

    assert cfg.train_ds is None
    assert "dicon_data" not in cfg
    assert cfg.encoder.feat_in == 80


def test_builder_emits_a_sanitized_config_and_manifest(tmp_path: Path, monkeypatch):
    """`build_prequant_artifact` must actually *call* the sanitizers.

    The helper tests above pass even when the builder never calls them, so this
    drives the builder itself and inspects the two files it emits. It fails if
    either call site is reverted. Everything expensive is stubbed: no
    checkpoint restore, no quantization, no NeMo import, no network.
    """
    source = tmp_path / "se_dicon.nemo"
    source.write_bytes(b"checkpoint bytes")
    out = tmp_path / "artifact"

    cfg = OmegaConf.create(
        {
            "train_ds": {"manifest_filepath": "/home3/builder/data/train.json"},
            "validation_ds": {"manifest_filepath": "/home3/builder/data/val.json"},
            "test_ds": None,
            "dicon_data": {
                "text_norm": "whisper_nsf",
                "manifest_dir": "/home3/builder/data/TS_ASR/dicon_manifests",
            },
            "encoder": {"feat_in": 80},
        }
    )

    class _FakeModel:
        def __init__(self, config):
            self.cfg = config

        def state_dict(self):
            return {"encoder.weight": torch.zeros(2, 2)}

    fake_loading = types.ModuleType("dicon_serve.model.loading")
    fake_loading.resolve_checkpoint = lambda path: path
    fake_loading.load_dicon_model = lambda path, map_location="cpu", strict=False: _FakeModel(cfg)
    # Injected rather than imported: the real module pulls in NeMo, which the
    # fast tier does not otherwise pay for (SR-081).
    monkeypatch.setitem(sys.modules, "dicon_serve.model.loading", fake_loading)
    monkeypatch.setattr(
        prequant, "quantize_dynamic_int8", lambda model, per_channel=True: {"modules_quantized": 0}
    )
    monkeypatch.setattr(prequant, "fuse_fddt", lambda model: {"blocks_fused": 0})
    monkeypatch.setattr(
        prequant, "_extract_tokenizer_assets", lambda nemo_path, config, artifact_dir: None
    )

    manifest = build_prequant_artifact(str(source), str(out))

    on_disk = json.loads((out / "manifest.json").read_text())
    assert on_disk == manifest
    # Provenance identifies the checkpoint without naming the build host.
    assert on_disk["source_nemo"] == "se_dicon.nemo"
    assert on_disk["source_nemo_sha256"] == hashlib.sha256(b"checkpoint bytes").hexdigest()
    assert str(tmp_path) not in json.dumps(on_disk)

    emitted = (out / "model_config.yaml").read_text()
    assert "dicon_data" not in emitted
    assert "/home3/builder" not in emitted
    assert OmegaConf.load(out / "model_config.yaml").encoder.feat_in == 80
