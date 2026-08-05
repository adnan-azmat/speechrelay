#!/usr/bin/env python
"""Merge completed expected-speaker-count evaluation shards."""

from __future__ import annotations

import argparse
import json
import random
import statistics
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    payloads = [json.loads(path.read_text()) for path in args.inputs]
    if not all(payload.get("complete") for payload in payloads):
        raise SystemExit("all shards must be complete")
    sessions = [session for payload in payloads for session in payload["sessions"]]
    identities = [(session["dataset"], session["session_id"]) for session in sessions]
    if len(identities) != len(set(identities)):
        raise SystemExit("shards contain duplicate sessions")
    keys = tuple(sessions[0]["arms"])
    summary = {
        key: summarize([session["arms"][key] for session in sessions]) for key in keys
    }
    baseline = [session["arms"]["auto"] for session in sessions]
    for key in keys:
        summary[key]["cp_wer_delta_vs_auto"] = paired_delta(
            baseline, [session["arms"][key] for session in sessions], "cp")
    result = {
        "complete": True,
        "hardware": [payload["hardware"] for payload in payloads],
        "precision": payloads[0]["precision"],
        "profile": payloads[0]["profile"],
        "n_completed": len(sessions),
        "sessions": sessions,
        "source_shards": [str(path) for path in args.inputs],
        "summary": summary,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")


def summarize(rows: list[dict]) -> dict:
    tcp_length = sum(row["tcp_length"] for row in rows)
    cp_length = sum(row["cp_length"] for row in rows)
    diar_reference = sum(row["der"]["reference"] for row in rows)
    return {
        "n_sessions": len(rows),
        "tcp_wer_micro": sum(row["tcp_errors"] for row in rows) / max(tcp_length, 1),
        "tcp_wer_macro": statistics.fmean(row["tcp_wer"] for row in rows),
        "cp_wer_micro": sum(row["cp_errors"] for row in rows) / max(cp_length, 1),
        "cp_wer_macro": statistics.fmean(row["cp_wer"] for row in rows),
        "der": sum(row["der"]["errors"] for row in rows) / max(diar_reference, 1),
        "mean_rows_avoided_vs_four": statistics.fmean(
            row["rows_avoided_vs_four"] for row in rows),
        "mean_stabilized_s": statistics.fmean(row["stabilized_s"] for row in rows),
        "decode_s": sum(row["decode_s"] for row in rows),
        "real_speaker_deletions": sum(row["real_speaker_deletions"] for row in rows),
    }


def paired_delta(baseline: list[dict], candidate: list[dict], prefix: str) -> dict:
    rng = random.Random(20260805)
    n = len(baseline)

    def difference(indices) -> float:
        base_errors = sum(baseline[index][f"{prefix}_errors"] for index in indices)
        base_length = sum(baseline[index][f"{prefix}_length"] for index in indices)
        candidate_errors = sum(candidate[index][f"{prefix}_errors"] for index in indices)
        candidate_length = sum(candidate[index][f"{prefix}_length"] for index in indices)
        return 100 * (candidate_errors / max(candidate_length, 1)
                      - base_errors / max(base_length, 1))

    samples = sorted(difference([rng.randrange(n) for _ in range(n)])
                     for _ in range(10_000))
    return {
        "delta_pp": difference(range(n)),
        "paired_bootstrap_ci95_pp": [samples[249], samples[9749]],
        "seed": 20260805,
        "resamples": 10_000,
    }


if __name__ == "__main__":
    main()
