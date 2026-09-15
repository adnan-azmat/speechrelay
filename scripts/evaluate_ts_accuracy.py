#!/usr/bin/env python
"""Reference-score the production target-speaker streaming pipeline.

This is a single-arm, cross-host-pairable harness.  Run the real-model workload
through ``slurm/ts_accuracy.sbatch``; a login node must not load the checkpoint.
Target-absent trials are retained for admission safety, but deliberately have
zero weight in the target cpWER arm: false acceptance is reported separately.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import socket
import subprocess
import sys
import time
import traceback
from collections.abc import Iterable
from pathlib import Path
from typing import Any, TextIO

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from dicon_serve.service import target_evidence

DEFAULT_EVAL_ROOT = Path("/home3/adnan/DICOW/evaluation_ts_asr_methods")
DEFAULT_MANIFEST = DEFAULT_EVAL_ROOT / "datasets/l2m/wav16k/max/test/manifest.jsonl"
DEFAULT_ENROLL_INDEX = Path(
    "/home3/adnan/data/TS_ASR/dicon_manifests/enroll_librispeech_index.json"
)
NONINFERIORITY_MARGIN_PP = 0.10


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


def _write_slot_activity(
    dump: TextIO,
    trial: dict[str, Any],
    primed_slot: int,
    reference_slot: int | None,
    probabilities: np.ndarray,
) -> None:
    # Four decimal places keep the activity dump small for offline sweeps.
    json.dump(
        {
            "session_id": trial["session_id"],
            "target_present": trial["target_present"],
            "primed_slot": primed_slot,
            "reference_slot": reference_slot,
            "activity": [round(float(value), 4) for value in probabilities[:, primed_slot]],
        },
        dump,
        allow_nan=False,
    )
    dump.write("\n")
    dump.flush()


def _git(*values: str) -> str | None:
    try:
        return subprocess.check_output(["git", *values], cwd=REPO, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _artifact_metadata(artifact: Path) -> dict[str, Any]:
    """Record the signed artifact identity, including its build torch version."""
    manifest = artifact / "manifest.json"
    if not manifest.is_file():
        raise FileNotFoundError(f"int8 artifact has no manifest: {manifest}")
    payload = json.loads(manifest.read_text())
    for key in ("state_file", "state_bytes", "torch_version"):
        if key not in payload:
            raise ValueError(f"int8 artifact manifest has no {key}")
    state_file = artifact / payload["state_file"]
    if not state_file.is_file():
        raise FileNotFoundError(f"int8 artifact state file is missing: {state_file}")
    metadata = {
        "manifest_sha256": _sha256(manifest),
        "state_file_sha256": _sha256(state_file),
        "state_bytes": payload["state_bytes"],
        "torch_version": payload["torch_version"],
        "quantized_engine": payload.get("quantized_engine"),
        "precision": payload.get("precision"),
        "manifest": payload,
    }
    sums = artifact / "SHA256SUMS"
    if sums.is_file():
        metadata["sha256sums_sha256"] = _sha256(sums)
    return metadata


def _environment(args: argparse.Namespace, pipeline: Any) -> dict[str, Any]:
    import torch

    affinity: set[int] = set()
    try:
        for task in Path("/proc/self/task").iterdir():
            affinity.update(os.sched_getaffinity(int(task.name)))
    except (OSError, ValueError):
        affinity = set(os.sched_getaffinity(0))
    physical: set[tuple[str, str]] = set()
    for cpu in affinity:
        topology = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        try:
            physical.add(
                (
                    (topology / "physical_package_id").read_text().strip(),
                    (topology / "core_id").read_text().strip(),
                )
            )
        except OSError:
            physical.clear()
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
        "allocated_physical_cores": len(physical) if physical else None,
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


def _trial_hash_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The complete, stable trial identity; source-manifest bytes alone are insufficient."""
    return [
        {
            **{
                key: row[key]
                for key in (
                    "session_id",
                    "mix_clean",
                    "textgrid",
                    "target_present",
                    "target_speaker",
                    "enrollment_audio",
                    "enrollment_source_id",
                )
            },
            "enrollment_utterance_ids": row.get(
                "enrollment_utterance_ids", [row["enrollment_source_id"]]
            ),
        }
        for row in sorted(rows, key=lambda item: str(item["session_id"]))
    ]


def corpus_sha256(rows: Iterable[dict[str, Any]]) -> str:
    encoded = json.dumps(_trial_hash_rows(rows), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _speakers(session: str, tiers: dict[str, Any]) -> list[str]:
    ids = [session.split("_", 1)[0].split("-")[0], session.split("_", 1)[1].split("-")[0]]
    found = [speaker for speaker in ids if speaker in tiers]
    return found if len(found) == 2 else sorted(tiers)


def enrollment_utterances(
    index: dict[str, list[list[Any]]],
    speaker: str,
    session: str,
    first_path: str,
    choose_enrollment: Any,
) -> list[list[Any]]:
    """Return the selected first utterance plus independent fillers in index order."""
    entries = index.get(str(speaker), [])
    first = next((entry for entry in entries if str(entry[1]) == str(first_path)), None)
    if first is None:
        raise ValueError(f"{session}: selected enrollment is absent from index")
    selected = [first]
    first_used = False
    for entry in entries:
        if not first_used and entry is first:
            first_used = True
            continue
        # Calling the published chooser on a singleton deliberately reuses its
        # non-leaky utterance-id rule rather than duplicating it here.
        if choose_enrollment({str(speaker): [entry]}, speaker, session) is not None:
            selected.append(entry)
    return selected


def build_enrollment(
    index: dict[str, list[list[Any]]],
    speaker: str,
    session: str,
    first_path: str,
    choose_enrollment: Any,
    load_wav: Any,
) -> tuple[np.ndarray, list[str]] | None:
    """Concatenate independent speech until the exact 12-second enrollment is ready."""
    samples: list[np.ndarray] = []
    utterance_ids: list[str] = []
    for utterance_id, path, _ in enrollment_utterances(
        index, speaker, session, first_path, choose_enrollment
    ):
        samples.append(load_wav(Path(path)))
        utterance_ids.append(str(utterance_id))
        if sum(len(audio) for audio in samples) >= 12 * 16_000:
            enrollment = np.concatenate(samples)[: 12 * 16_000]
            return enrollment, utterance_ids
    return None


def _enumerate_trials(manifest: Path, eval_root: Path, enroll_index: Path) -> list[dict[str, Any]]:
    # These definitions deliberately come from evaluate_ts_prefill.py's existing
    # protocol helpers; importing, rather than copying, keeps non-leaky enrollment
    # and TextGrid interpretation from silently drifting.
    sys.path.insert(0, str(REPO / "scripts"))
    from evaluate_target_profile import choose_enrollment, parse_textgrid
    from generate_speaker_matching_manifest import _absent_enrollment

    source = [json.loads(line) for line in manifest.read_text().splitlines() if line.strip()]
    source.sort(key=lambda item: str(item["session_id"]))
    ids = [str(item["session_id"]) for item in source]
    if len(ids) != len(set(ids)):
        raise ValueError("source manifest has duplicate session_id values")
    index = json.loads(enroll_index.read_text())
    trials = []
    for position, item in enumerate(source):
        session = str(item["session_id"])
        tiers = parse_textgrid(eval_root / item["textgrid"])
        speakers = _speakers(session, tiers)
        if len(speakers) != 2:
            raise ValueError(f"{session}: expected exactly two reference speakers")
        target_present = position % 5 != 0  # §9's explicit 4:1 present/absent protocol.
        if target_present:
            target_speaker = speakers[position % len(speakers)]
            enrollment = choose_enrollment(index, target_speaker, session)
            if enrollment is None:
                raise ValueError(f"{session}: no independent enrollment for {target_speaker}")
            enrollment_source = Path(enrollment).stem
        else:
            target_speaker, enrollment_source, enrollment = _absent_enrollment(index, set(speakers))
        trials.append(
            {
                "session_id": session,
                "mix_clean": str(item["mix_clean"]),
                "textgrid": str(item["textgrid"]),
                "target_present": target_present,
                "target_speaker": str(target_speaker),
                "enrollment_audio": str(enrollment),
                "enrollment_source_id": str(enrollment_source),
            }
        )
    return trials


def _config(limit: int | None) -> dict[str, Any]:
    # pair_accuracy_runs.py guards its five legacy keys unmodified.  TS-specific
    # settings are additive and pinned here rather than exposed as tuning flags.
    return {
        "cohort_size": 1,
        "batch_rows": 2,
        "schedules": {},
        "shuffle_seed": 0,
        "attention_context": [70, 13],
        "blank_bias": 0.5,
        "rnnt_decoding": "greedy",
        "stno": "streaming_sortformer_target_slot",
        "enrollment": "independent_full_12_s",
        "text_normalization": "whisper_nsf",
        "bootstrap_samples": 10_000,
        "noninferiority_margin_pp": NONINFERIORITY_MARGIN_PP,
        "max_asr_batch_rows": 2,
        "diarizer": "fp32_streaming_sortformer_4_slots",
        "diarizer_cadence": [12, 4],
        "diar_fifo_len": 188,
        "diar_min_active_s": 1.0,
        "fddt_fusion": True,
        "limit": limit,
        "gate_eligible": limit is None,
    }


def _summary(rows: list[dict[str, Any]], aggregate) -> dict[str, Any]:
    present = [row for row in rows if row["target_present"]]
    absent = [row for row in rows if not row["target_present"]]
    correct = [row for row in present if row["correct_slot"]]
    rejected = [row for row in present if not row["admitted"]]
    wrong = [row for row in present if row["admitted"] and not row["correct_slot"]]
    false_accepts = [row for row in absent if row["admitted"]]
    lock_times = [row["lock_s"] for row in correct if row["lock_s"] is not None]
    scores = [row["independent"]["score"] for row in present]
    target = aggregate(scores) if scores else None
    if target is not None:
        target.update(
            {
                "cp_errors": sum(score["cp_errors"] for score in scores),
                "cp_length": sum(score["cp_length"] for score in scores),
            }
        )
    return {
        "sessions": len(rows),
        "target_present_sessions": len(present),
        "target_absent_sessions": len(absent),
        "correct_target_locks": len(correct),
        "target_lock_rate": len(correct) / len(present) if present else None,
        "false_rejections": len(rejected),
        "false_rejection_rate": len(rejected) / len(present) if present else None,
        "wrong_speaker_locks": len(wrong),
        "wrong_speaker_lock_rate": len(wrong) / len(present) if present else None,
        "target_absent_false_accepts": len(false_accepts),
        "target_absent_false_accept_rate": len(false_accepts) / len(absent) if absent else None,
        "mean_correct_lock_s": float(np.mean(lock_times)) if lock_times else None,
        "target_cpwer": target,
    }


def build_report(
    *,
    trials: list[dict[str, Any]],
    limit: int | None,
    environment: dict[str, Any],
    artifact_metadata: dict[str, Any],
    requested_cuts: int | None = None,
    excluded_enrollment_session_ids: list[str] | None = None,
    requested_trials: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Construct the checkpointable schema from the trials the caller selected."""
    planned = trials if requested_trials is None else requested_trials
    excluded = [] if excluded_enrollment_session_ids is None else excluded_enrollment_session_ids
    return {
        "status": "running",
        "mode": "ts_accuracy",
        "protocol_version": 1,
        "cutset": "enumerated_libri2mix_max_trials",
        "cutset_sha256": corpus_sha256(trials),
        "source_manifest_sha256": None,
        "requested_cuts": len(planned) if requested_cuts is None else requested_cuts,
        "completed_cuts": 0,
        "enrollment_excluded_cuts": len(excluded),
        "excluded_enrollment_session_ids": excluded,
        "limit": limit,
        "gate_eligible": limit is None,
        "config": _config(limit),
        "environment": environment,
        "artifact_metadata": artifact_metadata,
        "sessions": [],
    }


def build_prepared_report(
    *,
    prepared_trials: list[dict[str, Any]],
    limit: int | None,
    environment: dict[str, Any],
    artifact_metadata: dict[str, Any],
    requested_cuts: int,
    excluded_enrollment_session_ids: list[str],
    requested_trials: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a report after selection and enrollment filtering have completed."""
    return build_report(
        trials=prepared_trials,
        limit=limit,
        environment=environment,
        artifact_metadata=artifact_metadata,
        requested_cuts=requested_cuts,
        excluded_enrollment_session_ids=excluded_enrollment_session_ids,
        requested_trials=requested_trials,
    )


def _assert_serving_defaults(pipeline: Any) -> None:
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
        raise AssertionError("TS accuracy harness must use the measured serving defaults")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True, help="local per-channel-int8 ASR artifact")
    parser.add_argument(
        "--manifest", default=str(DEFAULT_MANIFEST), help="Libri2Mix-max source manifest"
    )
    parser.add_argument("--eval-root", default=str(DEFAULT_EVAL_ROOT))
    parser.add_argument("--enroll-index", default=str(DEFAULT_ENROLL_INDEX))
    parser.add_argument("--output", required=True, help="run JSON path")
    parser.add_argument("--limit", type=int, help="smoke only: first N deterministic trials")
    parser.add_argument("--threads", type=int, default=16)
    parser.add_argument("--checkpoint-every", type=int, default=10)
    parser.add_argument("--dicone", default="/home3/adnan/repos/DiCoNe")
    parser.add_argument(
        "--dump-slot-activity",
        help="write primed-slot activity traces as JSON Lines",
    )
    return parser


def main() -> None:
    args = _parser().parse_args()
    if args.limit is not None and args.limit < 1:
        raise SystemExit("--limit must be positive")
    if args.threads < 1 or args.checkpoint_every < 1:
        raise SystemExit("--threads and --checkpoint-every must be positive")
    manifest, eval_root, enroll_index = (
        Path(args.manifest).resolve(),
        Path(args.eval_root).resolve(),
        Path(args.enroll_index).resolve(),
    )
    artifact, output = Path(args.artifact).resolve(), Path(args.output)
    if not manifest.is_file() or not enroll_index.is_file() or not artifact.is_dir():
        raise FileNotFoundError("manifest, enrollment index, and artifact directory must exist")
    report: dict[str, Any] = {
        "status": "failed",
        "mode": "ts_accuracy",
        "started_unix_s": time.time(),
    }
    activity_dump = None
    try:
        if args.dump_slot_activity is not None:
            activity_dump = Path(args.dump_slot_activity).open("w")  # noqa: SIM115
        artifact_metadata = _artifact_metadata(artifact)
        trials = _enumerate_trials(manifest, eval_root, enroll_index)
        if not trials:
            raise ValueError("manifest selected no trials")
        selected = trials if args.limit is None else trials[: args.limit]
        # Imports are delayed so --help and the fast report tests never load a model.
        sys.path.extend([str(REPO), str(REPO / "scripts"), str(Path(args.dicone))])
        from dicon.eval.scoring import aggregate, score_session
        from dicon.txt_norm import get_text_norm
        from evaluate_target_profile import (
            choose_enrollment,
            greedy_map,
            hyp_segments,
            load_wav,
            parse_textgrid,
            ref_segments,
            tier_activity,
        )

        from dicon_serve.pipeline import Pipeline, PipelineConfig
        from dicon_serve.runtime import current_rss_gb, peak_rss_gb
        from dicon_serve.streaming.diarizer_batch import BatchedSortformerStreamingStno

        load_started = time.perf_counter()
        pipeline = Pipeline(
            PipelineConfig(
                prequant_artifact=str(artifact),
                threads=args.threads,
                diar_mask_mode="soft",
                blank_bias=0.5,
            )
        )
        _assert_serving_defaults(pipeline)
        diarizer = BatchedSortformerStreamingStno.from_loaded(
            pipeline.diarizer.model, pipeline.aligner, "cpu"
        )
        prepared: list[tuple[dict[str, Any], np.ndarray]] = []
        excluded_session_ids: list[str] = []
        index = json.loads(enroll_index.read_text())
        for trial in selected:
            enrollment_data = build_enrollment(
                index,
                trial["target_speaker"],
                trial["session_id"],
                trial["enrollment_audio"],
                choose_enrollment,
                load_wav,
            )
            if enrollment_data is None:
                excluded_session_ids.append(trial["session_id"])
                continue
            enrollment, utterance_ids = enrollment_data
            trial = {**trial, "enrollment_utterance_ids": utterance_ids}
            prepared.append((trial, enrollment))
        report = build_prepared_report(
            prepared_trials=[trial for trial, _ in prepared],
            limit=args.limit,
            environment=_environment(args, pipeline),
            artifact_metadata=artifact_metadata,
            requested_cuts=len(selected),
            excluded_enrollment_session_ids=excluded_session_ids,
            requested_trials=selected,
        )
        report.update(
            {
                "started_unix_s": time.time(),
                "model_load_s": time.perf_counter() - load_started,
                "source_manifest_sha256": _sha256(manifest),
            }
        )
        _write_json(output, report)
        norm, decode_s = get_text_norm("whisper_nsf"), 0.0
        for number, (trial, enrollment) in enumerate(prepared, 1):
            audio = load_wav(eval_root / trial["mix_clean"])
            if len(enrollment) != 12 * 16_000:
                raise ValueError(f"{trial['session_id']}: enrollment must provide the full 12 s")
            tiers = parse_textgrid(eval_root / trial["textgrid"])
            speakers = _speakers(trial["session_id"], tiers)
            activities = np.stack(
                [tier_activity(tiers[speaker], len(audio)) for speaker in speakers]
            )
            prefix = np.concatenate((enrollment, np.zeros(16_000, dtype=np.float32)))
            _, prefix_probs = diarizer.streaming_state_and_probabilities_for_audio(
                prefix, chunk_len=12
            )
            primed_slot = int(np.argmax(prefix_probs.sum(axis=0)))
            probabilities, _ = diarizer.slot_probabilities_after_prefill(
                prefix, audio, prefill_chunk_len=12
            )
            if probabilities.ndim != 2 or probabilities.shape[1] != 4:
                raise AssertionError(
                    f"{trial['session_id']}: Sortformer did not emit exactly four slots"
                )
            mapping = greedy_map(activities, probabilities >= 0.5, pipeline.aligner, len(audio))
            target_index = (
                speakers.index(trial["target_speaker"]) if trial["target_present"] else None
            )
            reference_slot = None if target_index is None else mapping.get(target_index)
            active = probabilities[:, primed_slot] >= target_evidence.THRESHOLD
            lock_frame = target_evidence.first_active_frame(
                active, target_evidence.required_frames()
            )
            admitted = lock_frame is not None
            lock_s = None if lock_frame is None else (lock_frame + 1) / target_evidence.FRAME_HZ
            result = None
            pipeline.streamer.set_enrollments([enrollment])
            if admitted:
                stno = pipeline.diarizer.stno_for_slot(probabilities, primed_slot, len(audio))[None]
                before = time.perf_counter()
                result = pipeline.streamer.stream_utterance(audio, stno)[0]
                decode_s += time.perf_counter() - before
            text = "" if result is None else result.text
            if trial["target_present"]:
                references = ref_segments(
                    tiers, [trial["target_speaker"]], trial["session_id"], norm
                )
                score = score_session(
                    references,
                    []
                    if result is None
                    else hyp_segments(
                        [result],
                        [trial["target_speaker"]],
                        trial["session_id"],
                        len(audio) / 16_000,
                        norm,
                    ),
                )
            else:
                # pair_accuracy_runs needs a score per session.  Absent trials have no
                # target transcript, so zero denominator keeps them OUT of target cpWER.
                score = {
                    "session_id": trial["session_id"],
                    "cp_errors": 0,
                    "cp_length": 0,
                    "cp_wer": 0.0,
                }
            report["sessions"].append(
                {
                    **trial,
                    "audio_s": len(audio) / 16_000,
                    "primed_slot": primed_slot,
                    "reference_slot": reference_slot,
                    "admitted": admitted,
                    "correct_slot": bool(
                        trial["target_present"] and admitted and primed_slot == reference_slot
                    ),
                    "lock_s": lock_s,
                    "target_slot_speech_s": float(active.sum() / target_evidence.FRAME_HZ),
                    "production_text": None if result is None else result.text,
                    "independent": {"text": text, "score": score},
                }
            )
            if activity_dump is not None:
                _write_slot_activity(
                    activity_dump, trial, primed_slot, reference_slot, probabilities
                )
            report["completed_cuts"] = number
            if number % args.checkpoint_every == 0:
                _write_json(output, report)
            print(
                f"[{number}/{len(prepared)}] {trial['session_id']} admitted={admitted}", flush=True
            )
        summary = _summary(report["sessions"], aggregate)
        arm = {"status": "passed", "summary": summary["target_cpwer"]}
        report.update(
            {
                "status": "passed",
                "summary": summary,
                "baseline": arm,
                "arms": {"independent": arm},
                "decode_s": decode_s,
                "audio_s": sum(row["audio_s"] for row in report["sessions"]),
                "current_rss_gb": current_rss_gb(),
                "peak_rss_gb": peak_rss_gb(),
            }
        )
    except Exception:
        report["status"] = "failed"
        report["traceback"] = traceback.format_exc()
        raise
    finally:
        if activity_dump is not None:
            activity_dump.close()
        report["finished_unix_s"] = time.time()
        _write_json(output, report)


if __name__ == "__main__":
    main()
