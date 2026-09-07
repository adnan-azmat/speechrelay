#!/usr/bin/env python3
"""Evaluate enrollment-to-Sortformer-slot matching with independent audio.

This is a real-model job and intentionally refuses to run outside Slurm unless
``--allow-non-slurm`` is supplied.  Input is JSONL, one session per line::

    {"session_id": "s1", "enrollment_audio": "enroll.wav",
     "enrollment_source_id": "speaker-book-elsewhere",
     "mixture_source_id": "meeting-s1",
     "evidence_method": "sortformer_causal_soft_mask", "target_present": true,
     "target_slot": 1,
     "evidence": [{"slot": 0, "end_s": 1.0, "audio": "slot0-000.wav"},
                  {"slot": 1, "end_s": 1.0, "audio": "slot1-000.wav"}]}

Evidence audio is causal audio attributed to each Sortformer slot for that
window.  ``target_slot`` is used only after a decision is made.  Source IDs are
required and must differ, making accidental same-recording enrollment a hard
error. Paths may be absolute or relative to the manifest directory.

Example Slurm submission (adapt resource flags to the cluster)::

    sbatch --cpus-per-task=16 --mem=32G --time=02:00:00 \
      --output=/persistent/logs/match-%j.log --wrap \
      '/home3/adnan/conda-envs/dicon-cpu/bin/python \
       scripts/evaluate_speaker_matching.py --manifest data/matching.jsonl \
       --output /persistent/results/match.json'
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import socket
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import soundfile as sf
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dicon_serve.streaming.speaker_embedding import (
    DEFAULT_TITANET_NEMO,
    SpeakerEmbeddingAdapter,
)


@dataclass(frozen=True)
class MatchPolicy:
    threshold: float
    margin: float
    min_evidence_s: float
    consecutive_windows: int


def _parse_floats(value: str) -> list[float]:
    values = [float(item) for item in value.split(",")]
    if not values or any(not math.isfinite(item) for item in values):
        raise argparse.ArgumentTypeError("expected comma-separated finite numbers")
    return values


def _path(value: str, base: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else base / path


def _load_audio(path: Path) -> np.ndarray:
    audio, sample_rate = sf.read(path, dtype="float32", always_2d=False)
    if sample_rate != 16_000:
        raise ValueError(f"{path}: expected 16000 Hz, got {sample_rate}")
    if audio.ndim != 1:
        raise ValueError(f"{path}: expected mono audio, got shape {audio.shape}")
    if not bool(np.isfinite(audio).all()):
        raise ValueError(f"{path}: audio contains non-finite samples")
    return np.ascontiguousarray(audio, dtype=np.float32)


def _embed_many(
    embedder,
    paths: Sequence[Path],
    batch_size: int,
    masks: Sequence[Path | None] | None = None,
) -> list[np.ndarray]:
    result: list[np.ndarray] = []
    for start in range(0, len(paths), batch_size):
        audios = [_load_audio(path) for path in paths[start : start + batch_size]]
        selected_masks = (
            None
            if masks is None
            else [
                None if path is None else np.load(path)
                for path in masks[start : start + batch_size]
            ]
        )
        result.extend(
            embedder.embed_batch(audios)
            if selected_masks is None
            else embedder.embed_batch(audios, masks=selected_masks)
        )
    return result


class _PyannoteWeightedEmbedder:
    """Optional weighted-pooling WeSpeaker adapter used only by Slurm screens."""

    def __init__(self, checkpoint: Path):
        from pyannote.audio.pipelines.speaker_verification import (
            PretrainedSpeakerEmbedding,
        )

        self.checkpoint = checkpoint
        self.model = PretrainedSpeakerEmbedding(str(checkpoint), device=torch.device("cpu"))

    def embed_batch(self, audios, sample_rate: int = 16_000, masks=None):
        if sample_rate != 16_000:
            raise ValueError("weighted speaker embedding requires 16 kHz audio")
        width = max(len(audio) for audio in audios)
        waveforms = torch.zeros(len(audios), 1, width)
        for index, audio in enumerate(audios):
            waveforms[index, 0, : len(audio)] = torch.from_numpy(audio)
        weights = None
        if masks is not None:
            mask_width = max(len(mask) if mask is not None else 1 for mask in masks)
            weights = torch.zeros(len(audios), mask_width)
            for index, mask in enumerate(masks):
                if mask is None:
                    weights[index] = 1.0
                else:
                    weights[index, : len(mask)] = torch.from_numpy(
                        np.asarray(mask, dtype=np.float32)
                    )
        embeddings = np.asarray(self.model(waveforms, masks=weights), dtype=np.float32)
        norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
        if not np.isfinite(embeddings).all() or np.any(norms <= 0):
            raise RuntimeError("weighted embedding returned invalid vectors")
        return embeddings / norms

    def metadata(self):
        return {
            "adapter": "pyannote_wespeaker_weighted_pooling",
            "checkpoint": self.checkpoint.name,
            "device": "cpu",
            "precision": "float32",
            "l2_normalized": True,
        }


class _RedimNet2Embedder:
    """Evaluation-only adapter for a pinned local ReDimNet2 checkout/weight."""

    def __init__(self, source: Path, checkpoint: Path, model_name: str):
        source = source.resolve()
        checkpoint = checkpoint.resolve()
        if not (source / "redimnet2" / "redimnet2.py").is_file():
            raise FileNotFoundError(f"invalid ReDimNet2 source checkout: {source}")
        if not checkpoint.is_file():
            raise FileNotFoundError(f"ReDimNet2 checkpoint not found: {checkpoint}")
        sys.path.insert(0, str(source))
        from redimnet2.redimnet2 import ReDimNet2Wrap

        try:
            payload = torch.load(checkpoint, map_location="cpu", weights_only=False)
        except TypeError:
            payload = torch.load(checkpoint, map_location="cpu")
        model = ReDimNet2Wrap(**payload["model_config"])
        model.load_state_dict(payload["state_dict"], strict=True)
        self.model = model.cpu().eval()
        self.checkpoint = checkpoint
        self.checkpoint_sha256 = hashlib.sha256(checkpoint.read_bytes()).hexdigest()
        self.model_name = model_name
        self.parameters = sum(parameter.numel() for parameter in model.parameters())

    @torch.inference_mode()
    def embed_batch(self, audios, sample_rate: int = 16_000, masks=None):
        if sample_rate != 16_000:
            raise ValueError("ReDimNet2 requires 16 kHz audio")
        if masks is not None:
            raise ValueError("ReDimNet2 does not support weighted pooling masks")
        # The upstream wrapper has no length argument. Run variable-length clips
        # independently so zero padding cannot become speaker evidence.
        embeddings = []
        for audio in audios:
            value = torch.from_numpy(np.asarray(audio, dtype=np.float32)).unsqueeze(0)
            embeddings.append(self.model(value).float().cpu())
        stacked = torch.cat(embeddings, dim=0)
        norms = torch.linalg.vector_norm(stacked, dim=1, keepdim=True)
        if not bool(torch.isfinite(stacked).all()) or bool((norms <= 0).any()):
            raise RuntimeError("ReDimNet2 returned invalid embeddings")
        return (stacked / norms).numpy().astype(np.float32, copy=False)

    def metadata(self):
        return {
            "adapter": "redimnet2",
            "model": self.model_name,
            "checkpoint": self.checkpoint.name,
            "checkpoint_sha256": self.checkpoint_sha256,
            "parameters": self.parameters,
            "device": "cpu",
            "precision": "float32",
            "l2_normalized": True,
            "variable_length_batching": False,
        }


class _TimedEmbedder:
    """Record comparable embedding cost without changing backend behavior."""

    def __init__(self, backend):
        self.backend = backend
        self.wall_s = 0.0
        self.audio_s = 0.0
        self.clips = 0

    def embed_batch(self, audios, sample_rate: int = 16_000, masks=None):
        started = time.perf_counter()
        if masks is None:
            result = self.backend.embed_batch(audios, sample_rate=sample_rate)
        else:
            result = self.backend.embed_batch(audios, sample_rate=sample_rate, masks=masks)
        self.wall_s += time.perf_counter() - started
        self.audio_s += sum(len(audio) / sample_rate for audio in audios)
        self.clips += len(audios)
        return result

    def metadata(self):
        metadata = dict(self.backend.metadata())
        metadata["measurement"] = {
            "clips": self.clips,
            "audio_s": self.audio_s,
            "wall_s": self.wall_s,
            "rtf": self.wall_s / max(self.audio_s, 1e-9),
        }
        return metadata


def match_session(
    enrollment: np.ndarray,
    evidence: Sequence[dict[str, object]],
    policy: MatchPolicy,
) -> dict[str, object]:
    """Make a causal decision from embeddings, without access to target labels."""
    latest: dict[int, np.ndarray] = {}
    durations: dict[int, float] = {}
    pending_slot: int | None = None
    pending_count = 0
    timeline: list[dict[str, object]] = []

    grouped: dict[float, list[dict[str, object]]] = {}
    for item in evidence:
        grouped.setdefault(float(item["end_s"]), []).append(item)

    for end_s in sorted(grouped):
        for item in grouped[end_s]:
            slot = int(item["slot"])
            duration_s = float(item["duration_s"])
            embedding = np.asarray(item["embedding"], dtype=np.float32)
            latest[slot] = embedding
            # Evidence files are cumulative at each causal update, matching the
            # production engine's re-embedding of its bounded candidate buffer.
            durations[slot] = duration_s

        scores: dict[int, float] = {}
        for slot, embedding in latest.items():
            if durations[slot] < policy.min_evidence_s:
                continue
            norm = float(np.linalg.norm(embedding))
            if norm > 0:
                scores[slot] = float(np.dot(enrollment, embedding / norm))

        ranked = sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))
        best_slot = ranked[0][0] if ranked else None
        best_score = ranked[0][1] if ranked else float("-inf")
        second_score = ranked[1][1] if len(ranked) > 1 else -1.0
        accepted = (
            best_slot is not None
            and best_score >= policy.threshold
            and best_score - second_score >= policy.margin
        )
        candidate = best_slot if accepted else None
        if candidate is not None and candidate == pending_slot:
            pending_count += 1
        else:
            pending_slot = candidate
            pending_count = 1 if candidate is not None else 0

        timeline.append(
            {
                "end_s": end_s,
                "scores": {str(slot): score for slot, score in ranked},
                "evidence_s": {str(slot): durations[slot] for slot in sorted(durations)},
                "candidate_slot": candidate,
                "candidate_run": pending_count,
            }
        )
        if candidate is not None and pending_count >= policy.consecutive_windows:
            return {
                "locked_slot": candidate,
                "lock_end_s": end_s,
                "lock_score": best_score,
                "lock_margin": best_score - second_score,
                "timeline": timeline,
            }

    return {
        "locked_slot": None,
        "lock_end_s": None,
        "lock_score": None,
        "lock_margin": None,
        "timeline": timeline,
    }


def _percentiles(values: Iterable[float]) -> dict[str, object]:
    data = np.asarray(list(values), dtype=np.float64)
    if not len(data):
        return {"n": 0, "mean": None, "p50": None, "p95": None, "p99": None}
    p50, p95, p99 = np.percentile(data, [50, 95, 99])
    return {
        "n": len(data),
        "mean": float(data.mean()),
        "p50": float(p50),
        "p95": float(p95),
        "p99": float(p99),
    }


def summarize(rows: Sequence[dict[str, object]]) -> dict[str, object]:
    present = [row for row in rows if row["target_present"]]
    absent = [row for row in rows if not row["target_present"]]
    correct = [row for row in present if row["correct"]]
    rejected = [row for row in present if row["locked_slot"] is None]
    wrong = [row for row in present if row["locked_slot"] is not None and not row["correct"]]
    false_accepts = [row for row in absent if row["locked_slot"] is not None]
    denominator_present = max(len(present), 1)
    denominator_absent = max(len(absent), 1)
    return {
        "sessions": len(rows),
        "target_present_sessions": len(present),
        "target_absent_sessions": len(absent),
        "correct_identifications": len(correct),
        "identification_accuracy": (len(correct) / denominator_present if present else None),
        "false_rejections": len(rejected),
        "false_rejection_rate": (len(rejected) / denominator_present if present else None),
        "misidentifications": len(wrong),
        "misidentification_rate": len(wrong) / denominator_present if present else None,
        "false_accepts": len(false_accepts),
        "false_accept_rate": (len(false_accepts) / denominator_absent if absent else None),
        "correct_lock_latency_s": _percentiles(
            float(row["lock_end_s"]) for row in correct if row["lock_end_s"] is not None
        ),
    }


def _read_manifest(path: Path, shard_index: int, num_shards: int) -> list[dict[str, object]]:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return rows[shard_index::num_shards]


def _validate_row(row: dict[str, object], base: Path) -> None:
    required = {
        "session_id",
        "enrollment_audio",
        "enrollment_source_id",
        "mixture_source_id",
        "evidence_method",
        "target_present",
        "evidence",
    }
    missing = required - row.keys()
    if missing:
        raise ValueError(f"session row missing fields: {sorted(missing)}")
    if not row["enrollment_source_id"] or not row["mixture_source_id"]:
        raise ValueError("source IDs must be non-empty")
    if row["enrollment_source_id"] == row["mixture_source_id"]:
        raise ValueError(f"session {row['session_id']}: enrollment leaks from mixture source")
    if not str(row["evidence_method"]).startswith("sortformer_causal_"):
        raise ValueError("evidence_method must describe causal Sortformer evidence")
    target_present = row["target_present"]
    if not isinstance(target_present, bool):
        raise ValueError("target_present must be a boolean")
    if target_present and "target_slot" not in row:
        raise ValueError("target-present session requires target_slot for scoring")
    if not target_present and row.get("target_slot") is not None:
        raise ValueError("target-absent session must not set target_slot")

    enrollment_path = _path(str(row["enrollment_audio"]), base).resolve()
    evidence = row["evidence"]
    if not isinstance(evidence, list) or not evidence:
        raise ValueError("evidence must be a non-empty list")
    for item in evidence:
        if not isinstance(item, dict) or not {"slot", "end_s", "audio"} <= item.keys():
            raise ValueError("each evidence item requires slot, end_s, and audio")
        slot = int(item["slot"])
        if not 0 <= slot <= 3:
            raise ValueError(f"evidence slot must be 0..3, got {slot}")
        if not math.isfinite(float(item["end_s"])) or float(item["end_s"]) <= 0:
            raise ValueError("evidence end_s must be finite and positive")
        if _path(str(item["audio"]), base).resolve() == enrollment_path:
            raise ValueError("enrollment audio path is reused as slot evidence")


def _write_output(
    output_path: Path,
    *,
    manifest_path: Path,
    embedder: object,
    policies: Sequence[MatchPolicy],
    results: Sequence[list[dict[str, object]]],
    started: float,
    complete: bool,
) -> None:
    payload = {
        "schema_version": 1,
        "complete": complete,
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "runtime": {
            "slurm_job_id": os.environ.get("SLURM_JOB_ID"),
            "hostname": socket.gethostname(),
            "elapsed_s": time.perf_counter() - started,
            "torch_threads": torch.get_num_threads(),
        },
        "embedding": embedder.metadata(),
        "arms": [
            {"policy": asdict(policy), "summary": summarize(rows), "sessions": rows}
            for policy, rows in zip(policies, results, strict=False)
        ],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_suffix(output_path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n")
    temporary.replace(output_path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, default=DEFAULT_TITANET_NEMO)
    parser.add_argument(
        "--backend",
        choices=("titanet", "pyannote_weighted", "redimnet2_b0", "redimnet2_b1"),
        default="titanet",
    )
    parser.add_argument("--redimnet-source", type=Path)
    parser.add_argument("--thresholds", type=_parse_floats, default=[0.50, 0.55, 0.60])
    parser.add_argument("--margins", type=_parse_floats, default=[0.00, 0.05])
    parser.add_argument("--min-evidence-s", type=float, default=2.0)
    parser.add_argument("--consecutive-windows", type=int, default=2)
    parser.add_argument("--embedding-batch-size", type=int, default=16)
    parser.add_argument("--checkpoint-every", type=int, default=10)
    parser.add_argument("--threads", type=int, default=16)
    parser.add_argument("--num-shards", type=int, default=1)
    parser.add_argument("--shard-index", type=int, default=0)
    parser.add_argument("--max-sessions", type=int)
    parser.add_argument("--allow-non-slurm", action="store_true")
    args = parser.parse_args()

    if not os.environ.get("SLURM_JOB_ID") and not args.allow_non_slurm:
        parser.error("real-model evaluation must run under Slurm")
    if args.threads < 1 or args.embedding_batch_size < 1 or args.checkpoint_every < 1:
        parser.error("threads, batch size, and checkpoint interval must be positive")
    if args.num_shards < 1 or not 0 <= args.shard_index < args.num_shards:
        parser.error("shard-index must be within num-shards")
    if args.min_evidence_s <= 0 or args.consecutive_windows < 1:
        parser.error("matching evidence settings must be positive")
    if any(not -1 <= item <= 1 for item in args.thresholds):
        parser.error("thresholds must be in [-1, 1]")
    if any(not 0 <= item <= 2 for item in args.margins):
        parser.error("margins must be in [0, 2]")

    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    started = time.perf_counter()
    manifest_path = args.manifest.resolve()
    rows = _read_manifest(manifest_path, args.shard_index, args.num_shards)
    if args.max_sessions is not None:
        rows = rows[: args.max_sessions]
    policies = [
        MatchPolicy(threshold, margin, args.min_evidence_s, args.consecutive_windows)
        for threshold in args.thresholds
        for margin in args.margins
    ]
    results: list[list[dict[str, object]]] = [[] for _ in policies]
    if args.backend == "titanet":
        backend = SpeakerEmbeddingAdapter(args.checkpoint)
    elif args.backend == "pyannote_weighted":
        backend = _PyannoteWeightedEmbedder(args.checkpoint)
    else:
        if args.redimnet_source is None:
            parser.error("--redimnet-source is required for a ReDimNet2 backend")
        backend = _RedimNet2Embedder(
            args.redimnet_source, args.checkpoint, args.backend.removeprefix("redimnet2_")
        )
    embedder = _TimedEmbedder(backend)

    for index, row in enumerate(rows):
        _validate_row(row, manifest_path.parent)
        enrollment_path = _path(str(row["enrollment_audio"]), manifest_path.parent)
        enrollment = embedder.embed_batch([_load_audio(enrollment_path)])[0]
        evidence_rows = row["evidence"]
        paths = [_path(str(item["audio"]), manifest_path.parent) for item in evidence_rows]
        mask_paths = [
            (_path(str(item["weights"]), manifest_path.parent) if "weights" in item else None)
            for item in evidence_rows
        ]
        embeddings = _embed_many(
            embedder,
            paths,
            args.embedding_batch_size,
            masks=mask_paths if any(mask_paths) else None,
        )
        evidence = []
        for item, path, embedding in zip(evidence_rows, paths, embeddings, strict=False):
            info = sf.info(path)
            evidence.append(
                {
                    "slot": int(item["slot"]),
                    "end_s": float(item["end_s"]),
                    "duration_s": float(item.get("duration_s", info.frames / info.samplerate)),
                    "embedding": embedding,
                }
            )

        for arm, policy in zip(results, policies, strict=False):
            decision = match_session(enrollment, evidence, policy)
            locked_slot = decision["locked_slot"]
            target_present = bool(row["target_present"])
            target_slot = int(row["target_slot"]) if target_present else None
            arm.append(
                {
                    "session_id": str(row["session_id"]),
                    "evidence_method": str(row["evidence_method"]),
                    "target_present": target_present,
                    "target_slot": target_slot,
                    "correct": target_present and locked_slot == target_slot,
                    **decision,
                }
            )
        if (index + 1) % args.checkpoint_every == 0:
            _write_output(
                args.output,
                manifest_path=manifest_path,
                embedder=embedder,
                policies=policies,
                results=results,
                started=started,
                complete=False,
            )
        print(f"[{index + 1}/{len(rows)}] {row['session_id']}", flush=True)

    _write_output(
        args.output,
        manifest_path=manifest_path,
        embedder=embedder,
        policies=policies,
        results=results,
        started=started,
        complete=True,
    )


if __name__ == "__main__":
    main()
