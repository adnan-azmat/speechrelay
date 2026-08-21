#!/usr/bin/env python
"""Pair two ``diagnose_asr_batch.py --cutset`` runs against each other.

The in-run gate compares batched arms against the rows=1 baseline *inside* one
process. This script compares the SAME arm across two runs — e.g. the Intel
reference against an AMD host — and reuses ``_paired_bootstrap`` from
``diagnose_asr_batch`` so the statistic is identical to the in-run one.

Run A is the baseline and run B the candidate, so a POSITIVE ``delta_pp`` means
B made more errors. Pairing is refused unless both runs completed, scored the
same corpus, and recorded the same decoding configuration and thread layout,
session for session. Every guarded field is REQUIRED on both sides: a field that
is absent (or recorded as null) is a hard failure, never an implicit match.

The mean-difference statistic is deliberately paired with a divergence report,
because a mean is structurally blind to symmetric disagreement: two runs can
differ on many sessions, in both directions, and still net to ~0 pp. The
divergence block counts that disagreement so a verdict cannot be read as
"the transcripts are identical" when it only says "the error rate is the same".
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from diagnose_asr_batch import _paired_bootstrap

#: Config fields that must agree, or the two runs did not decode alike.
#:
#: Only ``shuffle_seed``, ``batch_rows`` and ``schedules`` are load-bearing:
#: they are derived from the run's own arguments, so a mismatch is real.
#: ``attention_context`` and ``blank_bias`` are HARDCODED STRING/LITERAL
#: CONSTANTS in diagnose_asr_batch.py (``_corpus_report``, the ``config`` dict)
#: rather than read back from the loaded model. Guarding them compares two
#: copies of the same literal, so they can only catch a change to the emitting
#: script between the two runs — they do NOT prove either run actually decoded
#: at ``[70, 13]`` with bias 0.5. Do not read more into a passing guard.
CONFIG_KEYS = (
    "shuffle_seed",
    "batch_rows",
    "schedules",
    "attention_context",
    "blank_bias",
)

#: Environment fields that must agree. Thread count is not part of ``config``,
#: but a 2-thread run against a 16-thread run is exactly the kind of numeric
#: difference this tool exists to detect, so it cannot be left unguarded.
ENVIRONMENT_KEYS = ("torch_threads", "allocated_physical_cores")

#: Statuses that mean the run reached its end. ``diagnose_asr_batch`` checkpoints
#: partial reports to the final path with ``status: running``, so a crashed run
#: is valid JSON with a populated ``sessions`` list.
COMPLETE_STATUSES = ("passed", "failed_noninferiority")


def _require(report: dict[str, Any], path: tuple[str, ...], label: str) -> Any:
    """Return ``report[path...]``, refusing absent or null values.

    ``a.get(k) != b.get(k)`` silently pairs two runs that both lack ``k``. A
    field nobody recorded is not evidence that the two runs agreed on it, so
    every guarded lookup goes through here.
    """
    node: Any = report
    for key in path:
        if not isinstance(node, dict) or key not in node:
            raise ValueError(f"run does not record {label}; refusing to pair")
        node = node[key]
    if node is None:
        raise ValueError(f"run records {label} as null; refusing to pair")
    return node


def _agree(
    a: dict[str, Any], b: dict[str, Any], path: tuple[str, ...], label: str
) -> Any:
    left = _require(a, path, label)
    right = _require(b, path, label)
    if left != right:
        raise ValueError(f"runs disagree on {label}: {left!r} vs {right!r}")
    return left


def _check_complete(report: dict[str, Any], side: str) -> None:
    status = _require(report, ("status",), "status")
    if status not in COMPLETE_STATUSES:
        raise ValueError(f"{side} run did not finish (status {status!r})")
    requested = _require(report, ("requested_cuts",), "requested_cuts")
    completed = _require(report, ("completed_cuts",), "completed_cuts")
    if requested != completed:
        raise ValueError(
            f"{side} run is partial: {completed} of {requested} cuts completed"
        )


def _arms(config: dict[str, Any]) -> tuple[str, ...]:
    """Arm names in a deterministic order, so the per-arm seeds are stable."""
    return ("independent", *sorted(config["schedules"]))


def _rows(report: dict[str, Any], arm: str) -> list[dict[str, Any]]:
    """Score rows plus hypothesis text for one arm, one entry per session."""
    sessions = report.get("sessions") or []
    if not sessions:
        raise ValueError("report has no scored sessions")
    try:
        nodes = [
            session["independent"]
            if arm == "independent"
            else session["batched"][arm]
            for session in sessions
        ]
    except KeyError as error:
        raise ValueError(f"report has no arm {arm!r}") from error
    rows = []
    for node in nodes:
        if "text" not in node:
            raise ValueError(f"arm {arm!r} has no hypothesis text; refusing to pair")
        rows.append({**node["score"], "text": node["text"]})
    return rows


def _divergence(
    baseline: list[dict[str, Any]], candidate: list[dict[str, Any]]
) -> dict[str, Any]:
    """Count how much the two runs actually disagree, in both directions.

    ``delta_pp`` is a mean over all sessions and cancels symmetric disagreement.
    These counts do not: they answer "how many transcripts differ, and by how
    much, which way" — the question a cross-host regression report is really
    being asked.
    """
    differing_texts = sum(
        left["text"] != right["text"] for left, right in zip(baseline, candidate)
    )
    deltas = [
        (right["cp_errors"] - left["cp_errors"], left["session_id"])
        for left, right in zip(baseline, candidate)
        if right["cp_errors"] != left["cp_errors"]
    ]
    worse = sum(delta for delta, _ in deltas if delta > 0)
    better = -sum(delta for delta, _ in deltas if delta < 0)
    worst: dict[str, Any] | None = None
    if deltas:
        delta, session_id = max(deltas, key=lambda item: abs(item[0]))
        worst = {
            "session_id": session_id,
            "delta_errors": int(delta),
            "direction": "candidate_worse" if delta > 0 else "candidate_better",
        }
    return {
        "sessions": len(baseline),
        "differing_texts": int(differing_texts),
        "discordant_sessions": len(deltas),
        "words_worse_in_candidate": int(worse),
        "words_better_in_candidate": int(better),
        "net_words": int(worse - better),
        "worst_session": worst,
        "note": (
            "the honest N for the difference distribution is "
            "discordant_sessions, not sessions"
        ),
    }


def pair(
    a: dict[str, Any],
    b: dict[str, Any],
    *,
    arm: str = "independent",
    samples: int = 10_000,
    seed: int = 20260805,
) -> dict[str, Any]:
    """Paired bootstrap of arm ``arm`` in run ``b`` against run ``a``."""
    _check_complete(a, "baseline")
    _check_complete(b, "candidate")
    _agree(a, b, ("cutset_sha256",), "cutset_sha256")
    for key in CONFIG_KEYS:
        _agree(a, b, ("config", key), f"config {key!r}")
    for key in ENVIRONMENT_KEYS:
        _agree(a, b, ("environment", key), f"environment {key!r}")
    baseline, candidate = _rows(a, arm), _rows(b, arm)
    if len(baseline) != len(candidate):
        raise ValueError(
            f"runs scored {len(baseline)} and {len(candidate)} sessions"
        )
    if [row["session_id"] for row in baseline] != [
        row["session_id"] for row in candidate
    ]:
        raise ValueError("session ids are not aligned; refusing to pair")
    result = _paired_bootstrap(baseline, candidate, samples=samples, seed=seed)
    result["arm"] = arm
    result["divergence"] = _divergence(baseline, candidate)
    return result


def _status(ci95_pp: list[float], margin_pp: float) -> str:
    """Non-inferiority verdict — strict ``<``, matching the in-run gate."""
    return "passed" if ci95_pp[1] < margin_pp else "failed_noninferiority"


def _provenance(report: dict[str, Any], path: str) -> dict[str, Any]:
    """Identify a run from what it recorded, not from a hand-typed label."""
    environment = report.get("environment") or {}
    metadata = report.get("artifact_metadata") or {}
    manifest = metadata.get("manifest") or {}
    weights = (manifest.get("files") or {}).get("model_int8.pt") or {}
    return {
        "path": path,
        "hostname": environment.get("hostname"),
        "avx512_bf16": (environment.get("cpu_features") or {}).get("avx512_bf16"),
        "torch_version": environment.get("torch"),
        "torch_threads": environment.get("torch_threads"),
        "allocated_physical_cores": environment.get("allocated_physical_cores"),
        "model_int8_sha256": weights.get("sha256"),
        "artifact": environment.get("artifact"),
        "status": report.get("status"),
        "completed_cuts": report.get("completed_cuts"),
        "requested_cuts": report.get("requested_cuts"),
        "cutset_sha256": report.get("cutset_sha256"),
    }


def build_report(
    a: dict[str, Any],
    b: dict[str, Any],
    *,
    baseline_path: str,
    candidate_path: str,
    arms: tuple[str, ...] | None = None,
    samples: int = 10_000,
    seed: int = 20260805,
    margin_pp: float = 0.10,
) -> dict[str, Any]:
    """The verdict artifact, provenance and all, from the two inputs alone.

    Deliberately carries no timestamp: the file must be byte-reproducible from
    the committed code and the two input reports.
    """
    _check_complete(a, "baseline")
    _check_complete(b, "candidate")
    schedules = _agree(a, b, ("config", "schedules"), "config 'schedules'")
    every_arm = _arms({"schedules": schedules})
    selected = every_arm if arms is None else arms
    for name in selected:
        if name not in every_arm:
            raise ValueError(f"unknown arm {name!r}; runs have {every_arm}")
    for report in (a, b):
        recorded = _require(
            report,
            ("config", "noninferiority_margin_pp"),
            "config 'noninferiority_margin_pp'",
        )
        if recorded != margin_pp:
            raise ValueError(
                f"requested margin {margin_pp} pp does not match the margin "
                f"{recorded} pp recorded by the run; refusing to pair"
            )

    results = {}
    passed = True
    for name in selected:
        # Same convention as the in-run gate (diagnose_asr_batch.py:653): one
        # seed per arm, so the arms do not resample identical index sets and
        # report one pass four times.
        result = pair(
            a,
            b,
            arm=name,
            samples=samples,
            seed=seed + every_arm.index(name) + 1,
        )
        result["noninferiority_margin_pp"] = margin_pp
        result["status"] = _status(result["ci95_pp"], margin_pp)
        passed &= result["status"] == "passed"
        results[name] = result
    return {
        "tool": "scripts/pair_accuracy_runs.py",
        "protocol_version": 1,
        "baseline_run": _provenance(a, baseline_path),
        "candidate_run": _provenance(b, candidate_path),
        "cutset": a.get("cutset"),
        "cutset_sha256": a.get("cutset_sha256"),
        "base_seed": seed,
        "bootstrap_samples": samples,
        "noninferiority_margin_pp": margin_pp,
        "status": "passed" if passed else "failed_noninferiority",
        "arms": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", help="run A result JSON (the reference)")
    parser.add_argument("candidate", help="run B result JSON (the one on trial)")
    parser.add_argument(
        "--arm",
        action="append",
        help="arm to pair; repeatable (default: every arm both runs recorded)",
    )
    parser.add_argument("--bootstrap-samples", type=int, default=10_000)
    parser.add_argument("--seed", type=int, default=20260805)
    parser.add_argument("--noninferiority-margin-pp", type=float, default=0.10)
    parser.add_argument("--output", help="also write the verdict JSON here")
    args = parser.parse_args()

    if args.bootstrap_samples < 1:
        parser.error("bootstrap-samples must be positive")
    if not math.isfinite(args.noninferiority_margin_pp):
        parser.error("noninferiority margin must be finite")

    a = json.loads(Path(args.baseline).read_text())
    b = json.loads(Path(args.candidate).read_text())
    try:
        report = build_report(
            a,
            b,
            baseline_path=args.baseline,
            candidate_path=args.candidate,
            arms=tuple(args.arm) if args.arm else None,
            samples=args.bootstrap_samples,
            seed=args.seed,
            margin_pp=args.noninferiority_margin_pp,
        )
    except ValueError as error:
        parser.error(str(error))
    payload = json.dumps(report, indent=2, allow_nan=False)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload + "\n")
    print(payload)


if __name__ == "__main__":
    main()
