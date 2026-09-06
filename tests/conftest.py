"""Shared fixtures.

Tests come in two tiers:

  fast   pure unit tests, no model, no audio. Always run. `pytest tests/`
  slow   restore the real 3 GB checkpoint. `DICON_RUN_SLOW=1 pytest tests/`

The slow tier is what actually proves the serving path works, so run it once on
every host that will serve traffic. It is CPU-only; no GPU is needed.
"""

import os

import pytest


def nemo_path() -> str:
    return os.environ.get("DICON_NEMO_PATH", "/home3/adnan/exp/DiCoN/se_dicon/se_dicon.nemo")


def _find_wav() -> str | None:
    override = os.environ.get("DICON_TEST_WAV")
    candidates = (
        [override]
        if override
        else [
            "/home3/adnan/repos/TS-ASR-Whisper/sess_01_LOTR_JANE_mixed_input.wav",
            "/home3/adnan/repos/TS-ASR-Whisper/HP_CITR.wav",
        ]
    )
    return next((p for p in candidates if p and os.path.exists(p)), None)


@pytest.fixture(scope="session")
def model():
    """The real SE-DiCoN-en checkpoint, fp32, on CPU."""
    import torch

    path = nemo_path()
    if not os.path.exists(path):
        pytest.skip(f"checkpoint not found: {path} (set DICON_NEMO_PATH)")
    from dicon_serve.model.loading import load_dicon_model

    torch.set_num_threads(min(16, os.cpu_count() or 8))
    return load_dicon_model(path, map_location="cpu")


@pytest.fixture(scope="session")
def audio():
    """A real 16 kHz two-speaker recording."""
    import soundfile as sf

    path = _find_wav()
    if path is None:
        pytest.skip("no test wav found (set DICON_TEST_WAV)")
    data, sr = sf.read(path, dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    assert sr == 16000, f"{path} is {sr} Hz"
    return data


def pytest_collection_modifyitems(config, items):
    if os.environ.get("DICON_RUN_SLOW") == "1":
        return
    skip = pytest.mark.skip(reason="needs the real checkpoint: set DICON_RUN_SLOW=1")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip)
