"""Verify the selected HEAT4 export before constructing any model."""

import hashlib
import json
from pathlib import Path

HEAT4_POLICY = {
    "arm": "heat4",
    "recognition_streams": 4,
    "routing": "least_recent",
    "attribution_anchor": "span",
    "attribution_lookback_seconds": 1.28,
}


def _check_policy(recorded: dict) -> None:
    if any(recorded.get(key) != value for key, value in HEAT4_POLICY.items()):
        raise ValueError("HEAT4 manifest has an unsupported routing or attribution policy")


def is_heat4_prequant(path: str) -> bool:
    """A HEAT4 `.nemo` export is restored; anything else is a pre-quantized directory."""
    return Path(path).suffix != ".nemo"


def verify_heat4_prequant(path: str) -> Path:
    """Check the policy the pre-quantized build copied from its verified export.

    File sizes and hashes are checked by `load_prequant_artifact` with
    `require_hashes`, which the service always sets.
    """
    root = Path(path)
    manifest = json.loads((root / "manifest.json").read_text())
    if manifest.get("format") != "dicon-serve-dynamic-int8":
        raise ValueError("HEAT4 artifact is not a pre-quantized int8 build")
    _check_policy(manifest.get("heat4") or {})
    return root


def verify_heat4_artifact(path: str) -> Path:
    checkpoint = Path(path)
    manifest = json.loads(checkpoint.with_name("manifest.json").read_text())
    _check_policy(manifest)
    digest = hashlib.sha256()
    with checkpoint.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != manifest.get("sha256"):
        raise ValueError("HEAT4 checkpoint SHA256 mismatch")
    return checkpoint
