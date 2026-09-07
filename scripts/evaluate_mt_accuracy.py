#!/usr/bin/env python
"""Reference-score the production multi-talker streaming pipeline.

This is deliberately a single-arm harness.  ``Pipeline.transcribe`` creates
the same ``RealStreamingEngine`` used by the service, which feeds 320 ms audio
chunks through fp32 streaming Sortformer and its emitted STNO into the
per-channel-int8 RNNT.  The separate Sortformer pass records DER components;
it is also streaming and never supplies an oracle or constant ASR mask.

Run the real-model workload through ``slurm/mt_accuracy.sbatch``, not on a
login node.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import socket
import subprocess
import sys
import time
import traceback
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import torch

os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dicon_serve.pipeline import Pipeline, PipelineConfig
from dicon_serve.runtime import current_rss_gb, peak_rss_gb
from dicon_serve.streaming.diarizer import SORTFORMER_FRAME_HZ

# The FULL LibriSpeechMix test-clean-2mix cutset: 2620 cuts, 523.2 min, every
# cut carrying exactly 2 supervisions. Deliberately not the 26-cut
# bakeoff_20260804 subset, which is far too small to support a non-inferiority
# verdict -- and 2620 is the same cut count the paired max_asr_batch_rows gates
# in docs/DECISIONS.md were decided on.
DEFAULT_MANIFEST = Path(
    "/home3/adnan/data/TS_ASR/librimix_dicow/manifests/librispeechmix/"
    "librispeechmix_cutset_test-clean-2mix.jsonl.gz"
)
DEFAULT_DICONE = Path("/home3/adnan/repos/DiCoNe")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def _git(*values: str) -> str | None:
    try:
        return subprocess.check_output(
            ["git", *values], cwd=Path(__file__).resolve().parents[1], text=True
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _environment(args: argparse.Namespace, pipeline: Pipeline) -> dict[str, Any]:
    affinity: set[int] = set()
    try:
        for task in Path("/proc/self/task").iterdir():
            affinity.update(os.sched_getaffinity(int(task.name)))
    except (OSError, ValueError):
        affinity = set(os.sched_getaffinity(0))
    physical_cores: set[tuple[str, str]] = set()
    for cpu in affinity:
        topology = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        try:
            physical_cores.add(
                (
                    (topology / "physical_package_id").read_text().strip(),
                    (topology / "core_id").read_text().strip(),
                )
            )
        except OSError:
            physical_cores.clear()
            break
    return {
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "python": sys.version,
        "torch": torch.__version__,
        "numpy": np.__version__,
        "slurm_job_id": os.environ.get("SLURM_JOB_ID"),
        "slurm_cpus_per_task": os.environ.get("SLURM_CPUS_PER_TASK"),
        "allocated_logical_cpus": len(affinity),
        "allocated_physical_cores": len(physical_cores) if physical_cores else None,
        "torch_threads": torch.get_num_threads(),
        "torch_interop_threads": torch.get_num_interop_threads(),
        "thread_environment": {
            key: os.environ.get(key)
            for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OMP_PROC_BIND", "OMP_PLACES")
        },
        "cpu_features": pipeline.features,
        "git_commit": _git("rev-parse", "HEAD"),
        "git_dirty": bool(_git("status", "--porcelain")),
        "artifact": str(Path(args.artifact).resolve()),
    }


def _scoring_tools(dicone: Path):
    sys.path.append(str(dicone))
    from dicon.eval.scoring import aggregate, score_session
    from dicon.eval.seglst import normalize_hyp_segments, reference_segments, words_to_segments
    from dicon.txt_norm import get_text_norm

    return (
        aggregate,
        score_session,
        normalize_hyp_segments,
        reference_segments,
        words_to_segments,
        get_text_norm,
    )


def _load_cut(cut) -> np.ndarray:
    if int(cut.sampling_rate) != 16_000:
        raise ValueError(f"{cut.id}: expected 16000 Hz, got {cut.sampling_rate}")
    if not cut.supervisions:
        raise ValueError(f"{cut.id}: no reference supervisions")
    missing = [str(s.id) for s in cut.supervisions if not s.text or s.speaker is None]
    if missing:
        raise ValueError(f"{cut.id}: every supervision needs text and speaker; bad={missing}")
    audio = cut.load_audio()
    if audio.ndim != 2 or audio.shape[0] != 1:
        raise ValueError(f"{cut.id}: expected mono audio, got {audio.shape}")
    audio = np.ascontiguousarray(audio[0], dtype=np.float32)
    if not len(audio) or not bool(np.isfinite(audio).all()):
        raise ValueError(f"{cut.id}: audio is empty or non-finite")
    return audio


def _words(speaker: dict[str, Any]):
    """Adapt the service's public word records to DiCoNe scoring events."""
    from dicon_serve.streaming.events import WordEvent

    return [
        WordEvent(word["w"], float(word["start"]), float(word["end"]), 0.0)
        for word in speaker["words"]
    ]


def _hypothesis_segments(
    output: dict[str, Any], session_id: str, normalize_hyp, words_to_segments, norm
):
    segments = []
    slots = []
    for speaker in sorted(output["speakers"], key=lambda row: int(row["slot"])):
        slot = int(speaker["slot"])
        words = _words(speaker)
        segments.extend(words_to_segments(words, session_id, f"slot_{slot}", 1.0))
        slots.append(
            {
                "slot": slot,
                "text": speaker["text"],
                "words": [
                    {"word": word["w"], "start_s": word["start"], "end_s": word["end"]}
                    for word in speaker["words"]
                ],
            }
        )
    return normalize_hyp(segments, norm), slots


def _annotation(segments, uri: str):
    from pyannote.core import Annotation, Segment

    annotation = Annotation(uri=uri)
    for label, start, end in segments:
        if end > start:
            annotation[Segment(start, end)] = label
    return annotation


def _der(cut, probabilities: np.ndarray) -> dict[str, float]:
    from pyannote.core import Segment, Timeline
    from pyannote.metrics.diarization import DiarizationErrorRate

    frames = math.ceil(float(cut.duration) * SORTFORMER_FRAME_HZ)
    probabilities = probabilities[:frames]
    activity = probabilities >= 0.5
    hyp_segments = []
    for slot in range(4):
        values = activity[:, slot]
        changes = np.diff(np.concatenate([[0], values.astype(np.int8), [0]]))
        for start, end in zip(
            np.flatnonzero(changes == 1), np.flatnonzero(changes == -1), strict=False
        ):
            hyp_segments.append(
                (f"slot_{slot}", start / SORTFORMER_FRAME_HZ, end / SORTFORMER_FRAME_HZ)
            )
    ref_segments = [
        (str(s.speaker), float(s.start), float(s.start + s.duration)) for s in cut.supervisions
    ]
    metric = DiarizationErrorRate(collar=0.0, skip_overlap=False)
    components = metric(
        _annotation(ref_segments, str(cut.id)),
        _annotation(hyp_segments, str(cut.id)),
        uem=Timeline([Segment(0.0, float(cut.duration))], uri=str(cut.id)),
        detailed=True,
    )
    total = float(components["total"])
    miss = float(components["missed detection"])
    false_alarm = float(components["false alarm"])
    confusion = float(components["confusion"])
    return {
        "der": (miss + false_alarm + confusion) / max(total, 1e-9),
        "miss": miss,
        "false_alarm": false_alarm,
        "confusion": confusion,
        "total_s": total,
    }


def _der_summary(rows: list[dict[str, float]]) -> dict[str, Any]:
    sums = defaultdict(float)
    for row in rows:
        for key in ("miss", "false_alarm", "confusion", "total_s"):
            sums[key] += row[key]
    total = max(sums["total_s"], 1e-9)
    return {
        "der": (sums["miss"] + sums["false_alarm"] + sums["confusion"]) / total,
        "miss": sums["miss"] / total,
        "false_alarm": sums["false_alarm"] / total,
        "confusion": sums["confusion"] / total,
        "scored_speech_s": sums["total_s"],
        "n_sessions": len(rows),
    }


def _assert_serving_defaults(pipeline: Pipeline) -> None:
    cfg = pipeline.cfg
    if (
        pipeline.diarizer.n_slots != 4
        or cfg.att_context != [70, 13]
        or cfg.diar_chunk_len != 12
        or cfg.diar_left_context != 1
        or cfg.diar_right_context != 4
        or cfg.diar_fifo_len != 188
        or cfg.diar_spkcache_len != 188
        or cfg.min_active_s != 1.0
        or not cfg.batched
        or cfg.quantize_diar
        or not cfg.fuse_fddt_layers
    ):
        raise AssertionError("MT accuracy harness must use the measured serving defaults")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True, help="local per-channel-int8 ASR artifact")
    parser.add_argument(
        "--manifest", default=str(DEFAULT_MANIFEST), help="Lhotse multi-speaker cutset"
    )
    parser.add_argument("--output", required=True, help="run JSON path")
    parser.add_argument("--limit", type=int, help="score only the first N cuts")
    parser.add_argument("--threads", type=int, default=16)
    parser.add_argument("--checkpoint-every", type=int, default=10)
    parser.add_argument("--dicone", default=str(DEFAULT_DICONE))
    return parser


def main() -> None:
    args = _parser().parse_args()
    if args.limit is not None and args.limit < 1:
        raise SystemExit("--limit must be positive")
    if args.threads < 1 or args.checkpoint_every < 1:
        raise SystemExit("--threads and --checkpoint-every must be positive")
    manifest = Path(args.manifest).resolve()
    if not manifest.is_file():
        raise FileNotFoundError(manifest)
    if not Path(args.artifact).is_dir():
        raise FileNotFoundError(args.artifact)
    output_path = Path(args.output)
    report: dict[str, Any] = {
        "status": "failed",
        "mode": "mt_accuracy",
        "started_unix_s": time.time(),
    }
    try:
        from lhotse import CutSet

        cuts = list(CutSet.from_file(manifest))
        if args.limit is not None:
            cuts = cuts[: args.limit]
        if not cuts:
            raise ValueError("manifest selected no cuts")
        load_started = time.perf_counter()
        pipeline = Pipeline(
            PipelineConfig(prequant_artifact=args.artifact, threads=args.threads, blank_bias=0.5)
        )
        _assert_serving_defaults(pipeline)
        report["model_load_s"] = time.perf_counter() - load_started
        (
            aggregate,
            score_session,
            normalize_hyp,
            reference_segments,
            words_to_segments,
            get_text_norm,
        ) = _scoring_tools(Path(args.dicone))
        norm = get_text_norm("whisper_nsf")
        report.update(
            {
                "status": "running",
                "protocol_version": 1,
                "cutset": str(manifest),
                "cutset_sha256": _sha256(manifest),
                "requested_cuts": len(cuts),
                "completed_cuts": 0,
                "config": {
                    "cohort_size": 1,
                    "batch_rows": 2,
                    "schedules": {},
                    "shuffle_seed": 0,
                    "attention_context": [70, 13],
                    "blank_bias": 0.5,
                    "rnnt_decoding": "greedy",
                    "stno": "streaming_sortformer_real",
                    "enrollment": False,
                    "text_normalization": "whisper_nsf",
                    "bootstrap_samples": 10_000,
                    "noninferiority_margin_pp": 0.10,
                    "max_asr_batch_rows": 2,
                    "diarizer": "fp32_streaming_sortformer_4_slots",
                    "diarizer_cadence": [12, 4],
                    "diar_fifo_len": 188,
                    "diar_min_active_s": 1.0,
                    "fddt_fusion": True,
                },
                "environment": _environment(args, pipeline),
                "sessions": [],
            }
        )
        _write_json(output_path, report)
        scores, ders = [], []
        for index, cut in enumerate(cuts, 1):
            audio = _load_cut(cut)
            # This is the service's bounded, chunked MT path.  Its ASR work is
            # conditioned only on STNO derived from live Sortformer probabilities.
            result = pipeline.transcribe(audio)
            # KNOWN COST, recorded rather than hidden: this is a SECOND streaming
            # diarizer pass over the same audio. transcribe() already ran the
            # diarizer internally to build its STNO masks, but does not expose the
            # slot probabilities, so DER is scored from a separate pass. Two
            # consequences to keep in mind when reading a run: the diarizer -- the
            # fixed per-session cost -- is paid twice, so wall time is NOT a
            # capacity measurement; and the DER describes a re-run of the same
            # deterministic config rather than literally the masks that produced
            # the text above. Confirm they agree on the first real run before any
            # DER number is quoted.
            probabilities = pipeline.diarizer.slot_probs_for_audio(audio)
            if probabilities.ndim != 2 or probabilities.shape[1] != 4:
                raise AssertionError(f"{cut.id}: Sortformer did not emit exactly four slots")
            hypotheses, slots = _hypothesis_segments(
                result, str(cut.id), normalize_hyp, words_to_segments, norm
            )
            references = reference_segments(cut, str(cut.id), norm)
            score = score_session(references, hypotheses)
            der = _der(cut, probabilities)
            scores.append(score)
            ders.append(der)
            report["sessions"].append(
                {
                    "session_id": str(cut.id),
                    "audio_s": float(cut.duration),
                    "reference_speakers": [
                        {
                            "speaker": str(s.speaker),
                            "text": norm(s.text),
                            "start_s": float(s.start),
                            "end_s": float(s.start + s.duration),
                        }
                        for s in cut.supervisions
                    ],
                    "independent": {
                        "text": " ".join(slot["text"] for slot in slots),
                        "score": score,
                        "speaker_slots": slots,
                        "der": der,
                    },
                }
            )
            report["completed_cuts"] = index
            report["audio_s"] = sum(row["audio_s"] for row in report["sessions"])
            report["peak_rss_gb"] = peak_rss_gb()
            if index % args.checkpoint_every == 0:
                _write_json(output_path, report)
            print(
                f"[{index}/{len(cuts)}] {cut.id} cpWER={score['cp_wer']:.4f} DER={der['der']:.4f}",
                flush=True,
            )
        summary = aggregate(scores)
        summary.update(
            {
                "cp_errors": sum(row["cp_errors"] for row in scores),
                "cp_length": sum(row["cp_length"] for row in scores),
            }
        )
        arm = {"status": "passed", "summary": summary, "der": _der_summary(ders)}
        report.update(
            {
                "status": "passed",
                "baseline": arm,
                "arms": {"independent": arm},
                "current_rss_gb": current_rss_gb(),
                "peak_rss_gb": peak_rss_gb(),
            }
        )
    except Exception:
        report["status"] = "failed"
        report["traceback"] = traceback.format_exc()
        raise
    finally:
        report["finished_unix_s"] = time.time()
        report["current_rss_gb"] = current_rss_gb()
        report["peak_rss_gb"] = peak_rss_gb()
        _write_json(output_path, report)


if __name__ == "__main__":
    main()
