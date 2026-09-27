"""Verify the selected HEAT4 export before constructing any model."""

import hashlib
import json
from pathlib import Path


def verify_heat4_artifact(path: str) -> Path:
    checkpoint = Path(path)
    manifest = json.loads(checkpoint.with_name("manifest.json").read_text())
    required = {
        "arm": "heat4",
        "recognition_streams": 4,
        "routing": "least_recent",
        "attribution_anchor": "span",
        "attribution_lookback_seconds": 1.28,
    }
    if any(manifest.get(key) != value for key, value in required.items()):
        raise ValueError("HEAT4 manifest has an unsupported routing or attribution policy")
    digest = hashlib.sha256()
    with checkpoint.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != manifest.get("sha256"):
        raise ValueError("HEAT4 checkpoint SHA256 mismatch")
    return checkpoint
