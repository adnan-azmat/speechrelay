#!/usr/bin/env python
"""Compare two benchmark JSON reports for artifact transcript equivalence."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def _speaker_payload(report: dict) -> list[dict]:
    return [
        {"slot": row["slot"], "text": row["text"], "words": row["words"]}
        for row in report["speakers"]
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    reference = json.loads(args.reference.read_text())
    candidate = json.loads(args.candidate.read_text())
    left, right = _speaker_payload(reference), _speaker_payload(candidate)
    result = {
        "status": "passed" if left == right else "diverged",
        "reference_artifact_torch": reference["config"]["quant_asr"]["manifest"][
            "torch_version"],
        "candidate_artifact_torch": candidate["config"]["quant_asr"]["manifest"][
            "torch_version"],
        "reference_speakers": left,
        "candidate_speakers": right,
    }
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    if result["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
