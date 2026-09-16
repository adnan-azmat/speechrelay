#!/usr/bin/env python
"""Measure target-speaker admission on far-field meeting audio.

One harness for both corpora (AMI-SDM and NOTSOFAR <=4-speaker).  A
target-present trial enrolls the target speaker from a *different* recording
that contains them; a target-absent trial enrolls a speaker who does not appear
in the meeting at all.  Both are hard requirements, not preferences: an
enrollment drawn from the meeting under test would leak the answer.

It records the primed slot's per-frame activity in the same JSON-Lines format
as the Libri2Mix harness, so ``scripts/sweep_ts_operating_point.py`` derives the
admission curve per corpus from the same gate definition.

This harness measures admission only.  It never loads the ASR decoder, so there
is no cpWER here and none may be inferred from it.  Run it under Slurm; a login
node must not load the checkpoint.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import time
import traceback
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from evaluate_ts_accuracy import (
    _artifact_metadata,
    _assert_serving_defaults,
    _environment,
    _write_json,
)

from dicon_serve.service import target_evidence

DEFAULT_ARTIFACT = (
    "/home3/adnan/data/TS_ASR/cpu_eval_20260802/outputs/repo_readiness/prequant_current"
)
_MIN_SOLO_SECONDS = 1.0


def _sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_sessions(manifest: Path) -> list[dict[str, Any]]:
    """Parse a lhotse JSONL manifest of full-session cuts without lhotse."""
    opener = gzip.open if manifest.suffix == ".gz" else open
    sessions: list[dict[str, Any]] = []
    with opener(manifest, "rt") as source:  # type: ignore[operator]
        for line in source:
            if not line.strip():
                continue
            cut = json.loads(line)
            recording = cut["recording"]
            sessions.append(
                {
                    "session_id": str(recording["id"]),
                    "cut_id": str(cut["id"]),
                    "audio_path": str(recording["sources"][0]["source"]),
                    "duration": float(cut["duration"]),
                    "supervisions": [
                        (
                            str(sup["speaker"]),
                            float(sup["start"]),
                            float(sup["start"] + sup["duration"]),
                        )
                        for sup in cut["supervisions"]
                    ],
                }
            )
    if not sessions:
        raise ValueError(f"{manifest}: no sessions")
    ids = [session["session_id"] for session in sessions]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{manifest}: duplicate recording ids")
    sessions.sort(key=lambda session: session["session_id"])
    return sessions


def _subtract(base: tuple[float, float], blockers: Sequence[tuple[float, float]]):
    pieces = [base]
    for block_start, block_end in blockers:
        remaining = []
        for start, end in pieces:
            if block_end <= start or block_start >= end:
                remaining.append((start, end))
                continue
            if start < block_start:
                remaining.append((start, min(end, block_start)))
            if block_end < end:
                remaining.append((max(start, block_end), end))
        pieces = remaining
    return pieces


def solo_intervals(
    supervisions: Iterable[tuple[str, float, float]], min_duration: float = _MIN_SOLO_SECONDS
) -> dict[str, list[tuple[float, float]]]:
    """Per-speaker speech intervals that no other speaker overlaps.

    Enrollment is built only from these, so the 12 seconds never contain a
    second voice.  This mirrors the training-time enrollment index's rule.
    """
    by_speaker: dict[str, list[tuple[float, float]]] = {}
    for speaker, start, end in supervisions:
        by_speaker.setdefault(speaker, []).append((float(start), float(end)))
    result: dict[str, list[tuple[float, float]]] = {}
    for speaker, spans in by_speaker.items():
        blockers = [
            interval
            for other, other_spans in by_speaker.items()
            if other != speaker
            for interval in other_spans
        ]
        solo = [
            (start, end)
            for span in spans
            for start, end in _subtract(span, blockers)
            if end - start >= min_duration
        ]
        if solo:
            result[speaker] = solo
    return result


def build_index(sessions: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Map each speaker to the recordings that contain them and their solo audio."""
    index: dict[str, list[dict[str, Any]]] = {}
    for session in sessions:
        for speaker, spans in solo_intervals(session["supervisions"]).items():
            index.setdefault(speaker, []).append(
                {
                    "recording_id": session["session_id"],
                    "audio_path": session["audio_path"],
                    "spans": spans,
                    "solo_seconds": sum(end - start for start, end in spans),
                }
            )
    return index


def choose_enrollment(
    index: dict[str, list[dict[str, Any]]],
    speaker: str,
    exclude_recording: str,
    min_seconds: float,
) -> dict[str, Any] | None:
    """The best non-leaky enrollment recording for ``speaker``, or None.

    ``exclude_recording`` is the meeting under test: using it would put the
    answer in the prompt.  Candidates are ranked by solo audio, then recording
    id, so the choice is deterministic.
    """
    candidates = [
        candidate
        for candidate in index.get(speaker, [])
        if candidate["recording_id"] != exclude_recording
        and candidate["solo_seconds"] >= min_seconds
    ]
    if not candidates:
        return None
    return max(
        candidates, key=lambda candidate: (candidate["solo_seconds"], candidate["recording_id"])
    )


def choose_absent_speakers(
    index: dict[str, list[dict[str, Any]]],
    present_speakers: set[str],
    exclude_recording: str,
    min_seconds: float,
    count: int,
) -> list[str]:
    """Speakers who do not appear in the meeting and have usable enrollment."""
    chosen = []
    for speaker in sorted(index):
        if speaker in present_speakers:
            continue
        if choose_enrollment(index, speaker, exclude_recording, min_seconds) is None:
            continue
        chosen.append(speaker)
        if len(chosen) == count:
            break
    return chosen


def _load_audio(path: Path, start_s: float | None, duration_s: float | None) -> np.ndarray:
    import soundfile as sf

    frames = -1 if duration_s is None else round(duration_s * 16_000)
    start = 0 if start_s is None else round(start_s * 16_000)
    audio, sample_rate = sf.read(path, dtype="float32", frames=frames, start=start)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sample_rate != 16_000:
        raise ValueError(f"{path}: expected 16 kHz, got {sample_rate}")
    return audio.astype(np.float32)


def build_enrollment(candidate: dict[str, Any], min_seconds: float) -> np.ndarray | None:
    """Concatenate the candidate's solo spans to exactly ``min_seconds``."""
    samples: list[np.ndarray] = []
    total = 0
    for start, end in candidate["spans"]:
        samples.append(_load_audio(Path(candidate["audio_path"]), start, end - start))
        total += len(samples[-1])
        if total >= min_seconds * 16_000:
            return np.concatenate(samples)[: int(min_seconds * 16_000)]
    return None


def speaker_activity(
    supervisions: Iterable[tuple[str, float, float]], speakers: Sequence[str], n_samples: int
) -> np.ndarray:
    activity = np.zeros((len(speakers), n_samples), dtype=np.float32)
    positions = {speaker: index for index, speaker in enumerate(speakers)}
    for speaker, start, end in supervisions:
        if speaker not in positions:
            continue
        activity[positions[speaker], max(0, int(start * 16_000)) : int(end * 16_000)] = 1.0
    return activity


def _trial_row(
    trial: dict[str, Any], primed_slot: int, probabilities: np.ndarray
) -> dict[str, Any]:
    """The sweep's exact slot-activity record; four decimals keep dumps small."""
    return {
        "session_id": trial["session_id"],
        "target_present": bool(trial["target_present"]),
        "primed_slot": int(primed_slot),
        "reference_slot": trial["reference_slot"],
        "activity": [round(float(value), 4) for value in probabilities[:, primed_slot]],
    }


def slot_weights(slot_probs: np.ndarray, other_probs: np.ndarray) -> np.ndarray:
    """Soft mask for one slot: its posterior times one minus the best other slot.

    The same construction as ``generate_speaker_matching_manifest.py``'s
    ``soft_masked`` evidence, so an embedding comparison is against the slot's
    own audio rather than the overlap it shares with another slot.
    """
    return np.clip(
        np.asarray(slot_probs, dtype=np.float32)
        * (1.0 - np.asarray(other_probs, dtype=np.float32)),
        0.0,
        1.0,
    )


def weighted_chunks(
    audio: np.ndarray,
    frame_weights: np.ndarray,
    chunk_samples: int,
    sample_rate: int = 16_000,
) -> list[np.ndarray]:
    """Soft-masked audio in bounded chunks with at least ``0.5 s`` of weight.

    The speaker adapter caps a clip at 60 s, so a long meeting is embedded in
    chunks and averaged; a chunk whose weights sum below half a second carries
    no usable speaker evidence and is dropped rather than embedded as silence.
    """
    if chunk_samples < 1:
        raise ValueError("chunk_samples must be positive")
    samples_per_frame = round(sample_rate / target_evidence.FRAME_HZ)
    sample_weights = np.repeat(np.asarray(frame_weights, dtype=np.float32), samples_per_frame)
    if len(sample_weights) < len(audio):
        sample_weights = np.pad(sample_weights, (0, len(audio) - len(sample_weights)))
    sample_weights = sample_weights[: len(audio)]
    chunks = []
    for start in range(0, len(audio), chunk_samples):
        segment_weights = sample_weights[start : start + chunk_samples]
        if float(segment_weights.sum()) / sample_rate < 0.5:
            continue
        chunks.append(audio[start : start + chunk_samples] * segment_weights)
    return chunks


def slot_embedding(
    embedder: Any,
    audio: np.ndarray,
    slot_probs: np.ndarray,
    other_probs: np.ndarray,
    chunk_seconds: float = 30.0,
) -> np.ndarray | None:
    """Mean normalized embedding of a slot's soft-masked audio, or None."""
    chunks = weighted_chunks(
        audio, slot_weights(slot_probs, other_probs), round(chunk_seconds * 16_000)
    )
    if not chunks:
        return None
    embeddings = np.asarray(embedder.embed_batch(chunks), dtype=np.float32)
    mean = embeddings.mean(axis=0)
    norm = float(np.linalg.norm(mean))
    return mean / norm if norm else None


def profile_scores(
    enrollment_profile: np.ndarray, live_profiles: dict[int, np.ndarray], primed_slot: int
) -> dict[str, Any]:
    """Enrollment-to-slot cache similarities and the primed slot's separation.

    ``profile_margin`` is the best slot minus the second best; a small margin
    means the enrolled identity is ambiguous between two live slots.
    ``profile_primed_margin`` is the primed slot minus the best other slot.
    """
    scores = {
        int(slot): float(np.dot(enrollment_profile, profile))
        for slot, profile in live_profiles.items()
    }
    if not scores:
        return {
            "profile_primed": None,
            "profile_best_slot": None,
            "profile_best": None,
            "profile_second": None,
            "profile_margin": None,
            "profile_primed_margin": None,
        }
    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    best_slot, best = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else None
    primed = scores.get(int(primed_slot))
    others = [value for slot, value in scores.items() if slot != int(primed_slot)]
    return {
        "profile_primed": primed,
        "profile_best_slot": best_slot,
        "profile_best": best,
        "profile_second": second,
        "profile_margin": (best - second) if second is not None else None,
        "profile_primed_margin": (primed - max(others)) if primed is not None and others else None,
    }


def slot_cosine(
    embedder: Any,
    enrollment_embedding: np.ndarray,
    audio: np.ndarray,
    probabilities: np.ndarray,
    primed_slot: int,
    frame_limit: int,
    chunk_seconds: float = 30.0,
) -> float | None:
    """Enrollment cosine against the primed slot using only frames before ``frame_limit``.

    A live gate must decide at the lock, not from the whole meeting; this is the
    causal form the #112 build would use.
    """
    frame_limit = max(1, min(int(frame_limit), int(probabilities.shape[0])))
    samples_per_frame = round(16_000 / target_evidence.FRAME_HZ)
    end = min(len(audio), frame_limit * samples_per_frame)
    window = probabilities[:frame_limit]
    slot_probs = window[:, int(primed_slot)]
    others = np.delete(window, int(primed_slot), axis=1)
    other_probs = others.max(axis=1) if others.shape[1] else np.zeros_like(slot_probs)
    embedding = slot_embedding(embedder, audio[:end], slot_probs, other_probs, chunk_seconds)
    return None if embedding is None else float(np.dot(enrollment_embedding, embedding))


def verification_fields(
    embedder: Any,
    diarizer: Any,
    enrollment: np.ndarray,
    audio: np.ndarray,
    probabilities: np.ndarray,
    primed_slot: int,
    profile_history: Any = None,
    chunk_seconds: float = 30.0,
    lock_frame: int | None = None,
) -> dict[str, Any]:
    """Per-trial verification score and ambiguity margins for the #112 probe."""
    enrollment_embedding = np.asarray(embedder.embed_batch([enrollment]), dtype=np.float32)[0]
    fields: dict[str, Any] = {
        "verify_cosine": slot_cosine(
            embedder,
            enrollment_embedding,
            audio,
            probabilities,
            primed_slot,
            probabilities.shape[0],
            chunk_seconds,
        )
    }
    offsets = {"lock": 0.0, "lock3": 3.0, "lock5": 5.0}
    for name, offset in offsets.items():
        if lock_frame is None:
            fields[f"verify_cosine_{name}"] = None
            continue
        limit = int(lock_frame) + 1 + round(offset * target_evidence.FRAME_HZ)
        fields[f"verify_cosine_{name}"] = slot_cosine(
            embedder, enrollment_embedding, audio, probabilities, primed_slot, limit, chunk_seconds
        )
    enrollment_probs, enrollment_profiles = diarizer.slot_probabilities_and_profiles(enrollment)
    if enrollment_profiles and len(enrollment_probs):
        enrollment_slot = int(np.argmax(enrollment_probs.sum(axis=0)))
        enrollment_profile = enrollment_profiles.get(
            enrollment_slot, next(iter(enrollment_profiles.values()))
        )
        live_profiles = profile_history[-1][1] if profile_history else {}
        fields.update(profile_scores(enrollment_profile, live_profiles, primed_slot))
    else:
        fields.update(profile_scores(np.zeros(1, dtype=np.float32), {}, primed_slot))
    return fields


def _shard(sessions: Sequence[dict[str, Any]], index: int, count: int) -> list[dict[str, Any]]:
    if count < 1 or not 0 <= index < count:
        raise ValueError("shard index must satisfy 0 <= index < count")
    return [session for position, session in enumerate(sessions) if position % count == index]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", default=DEFAULT_ARTIFACT, help="local int8 ASR artifact")
    parser.add_argument("--manifest", required=True, help="lhotse JSONL of full-session cuts")
    parser.add_argument("--corpus", required=True, help="corpus label, e.g. ami-sdm")
    parser.add_argument("--output", required=True, help="per-job result JSON path")
    parser.add_argument("--activity", help="slot-activity JSON Lines path")
    parser.add_argument("--max-speakers", type=int, default=0, help="0 keeps every session")
    parser.add_argument("--present-per-session", type=int, default=0, help="0 keeps every speaker")
    parser.add_argument("--absent-per-session", type=int, default=1)
    parser.add_argument(
        "--limit-sessions", type=int, help="smoke only: first N sessions of the shard"
    )
    parser.add_argument("--shard-index", type=int, default=0)
    parser.add_argument("--shard-count", type=int, default=1)
    parser.add_argument("--min-enrollment-seconds", type=float, default=12.0)
    parser.add_argument("--threads", type=int, default=16)
    parser.add_argument("--checkpoint-every", type=int, default=1)
    parser.add_argument(
        "--verify",
        action="store_true",
        help="record TitaNet and cache-profile scores per trial (loads the speaker model)",
    )
    parser.add_argument("--verify-chunk-seconds", type=float, default=30.0)
    parser.add_argument("--dicone", default="/home3/adnan/repos/DiCoNe")
    return parser


def main() -> None:
    args = _parser().parse_args()
    if args.min_enrollment_seconds <= 0 or args.threads < 1 or args.checkpoint_every < 1:
        raise SystemExit(
            "--min-enrollment-seconds, --threads and --checkpoint-every must be positive"
        )
    if args.present_per_session < 0 or args.absent_per_session < 0:
        raise SystemExit("--present-per-session and --absent-per-session must be >= 0")
    if args.verify and args.verify_chunk_seconds <= 0:
        raise SystemExit("--verify-chunk-seconds must be positive")
    manifest, artifact, output = (
        Path(args.manifest).resolve(),
        Path(args.artifact).resolve(),
        Path(args.output),
    )
    if not manifest.is_file() or not artifact.is_dir():
        raise FileNotFoundError("manifest and artifact directory must exist")

    sessions = _read_sessions(manifest)
    if args.max_speakers:
        # Filter before indexing so enrollment comes from the same subset; a
        # NOTSOFAR <=4-speaker curve must not be seeded by a 7-speaker meeting.
        sessions = [
            session
            for session in sessions
            if len({speaker for speaker, _, _ in session["supervisions"]}) <= args.max_speakers
        ]
        if not sessions:
            raise ValueError(f"{manifest}: no sessions with at most {args.max_speakers} speakers")
    if args.limit_sessions is not None and args.limit_sessions < 1:
        raise SystemExit("--limit-sessions must be positive")
    index = build_index(sessions)
    shard = _shard(sessions, args.shard_index, args.shard_count)
    if args.limit_sessions is not None:
        shard = shard[: args.limit_sessions]
    activity_dump = None
    report: dict[str, Any] = {
        "status": "failed",
        "mode": "ts_admission_meetings",
        "corpus": args.corpus,
        "started_unix_s": time.time(),
    }
    try:
        if args.activity is not None:
            Path(args.activity).parent.mkdir(parents=True, exist_ok=True)
            activity_dump = Path(args.activity).open("w")  # noqa: SIM115

        sys.path.extend([str(REPO), str(REPO / "scripts"), str(Path(args.dicone))])
        from evaluate_target_profile import greedy_map

        from dicon_serve.pipeline import Pipeline, PipelineConfig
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
        embedder = None
        if args.verify:
            from dicon_serve.streaming.speaker_embedding import SpeakerEmbeddingAdapter

            embedder = SpeakerEmbeddingAdapter()
            report["verification"] = {"embedder": embedder.metadata()}
        report.update(
            {
                "started_unix_s": time.time(),
                "model_load_s": time.perf_counter() - load_started,
                "manifest_sha256": _sha256(manifest),
                "environment": _environment(args, pipeline),
                "artifact_metadata": _artifact_metadata(artifact),
                "config": {
                    "corpus": args.corpus,
                    "max_speakers": args.max_speakers,
                    "present_per_session": args.present_per_session,
                    "absent_per_session": args.absent_per_session,
                    "shard_index": args.shard_index,
                    "shard_count": args.shard_count,
                    "limit_sessions": args.limit_sessions,
                    "gate_eligible": args.limit_sessions is None,
                    "verify": args.verify,
                    "verify_chunk_seconds": args.verify_chunk_seconds,
                    "min_enrollment_seconds": args.min_enrollment_seconds,
                    "gate": {
                        "threshold": target_evidence.THRESHOLD,
                        "required_frames": target_evidence.required_frames(),
                    },
                },
                "sessions_total": len(sessions),
                "sessions_in_shard": [session["session_id"] for session in shard],
                "requested_cuts": 0,
                "completed_cuts": 0,
                "trials": [],
            }
        )
        _write_json(output, report)

        for session in shard:
            n_speakers = len({speaker for speaker, _, _ in session["supervisions"]})
            if args.max_speakers and n_speakers > args.max_speakers:
                print(f"skip {session['session_id']}: {n_speakers} speakers", flush=True)
                continue
            audio = _load_audio(Path(session["audio_path"]), None, None)
            speakers = sorted({speaker for speaker, _, _ in session["supervisions"]})
            activities = speaker_activity(session["supervisions"], speakers, len(audio))
            present = (
                speakers if args.present_per_session == 0 else speakers[: args.present_per_session]
            )
            trials: list[dict[str, Any]] = []
            for target in present:
                enrollment = choose_enrollment(
                    index, target, session["session_id"], args.min_enrollment_seconds
                )
                if enrollment is not None:
                    trials.append(
                        {"target_present": True, "target_speaker": target, "enrollment": enrollment}
                    )
            absent = choose_absent_speakers(
                index,
                set(speakers),
                session["session_id"],
                args.min_enrollment_seconds,
                args.absent_per_session,
            )
            for target in absent:
                enrollment = choose_enrollment(
                    index, target, session["session_id"], args.min_enrollment_seconds
                )
                trials.append(
                    {"target_present": False, "target_speaker": target, "enrollment": enrollment}
                )

            for trial in trials:
                enrollment = build_enrollment(trial["enrollment"], args.min_enrollment_seconds)
                if enrollment is None:
                    print(f"skip {session['session_id']}: short enrollment", flush=True)
                    continue
                prefix = np.concatenate((enrollment, np.zeros(16_000, dtype=np.float32)))
                _, prefix_probs = diarizer.streaming_state_and_probabilities_for_audio(
                    prefix, chunk_len=12
                )
                primed_slot = int(np.argmax(prefix_probs.sum(axis=0)))
                probabilities, profile_history = diarizer.slot_probabilities_after_prefill(
                    prefix, audio, prefill_chunk_len=12
                )
                if probabilities.ndim != 2 or probabilities.shape[1] != 4:
                    raise AssertionError(
                        f"{session['session_id']}: Sortformer did not emit exactly four slots"
                    )
                mapping = greedy_map(
                    activities,
                    probabilities >= target_evidence.THRESHOLD,
                    pipeline.aligner,
                    len(audio),
                )
                reference_slot = None
                if trial["target_present"]:
                    reference_slot = mapping.get(speakers.index(trial["target_speaker"]))
                active = probabilities[:, primed_slot] >= target_evidence.THRESHOLD
                lock_frame = target_evidence.first_active_frame(
                    active, target_evidence.required_frames()
                )
                admitted = lock_frame is not None
                correct = bool(
                    trial["target_present"] and admitted and primed_slot == reference_slot
                )
                row = {
                    "session_id": session["session_id"],
                    "target_present": trial["target_present"],
                    "target_speaker": trial["target_speaker"],
                    "enrollment_recording": trial["enrollment"]["recording_id"],
                    "reference_slot": reference_slot,
                    "primed_slot": primed_slot,
                    "admitted": admitted,
                    "correct_slot": correct,
                    "lock_s": None
                    if lock_frame is None
                    else (lock_frame + 1) / target_evidence.FRAME_HZ,
                }
                if embedder is not None:
                    row.update(
                        verification_fields(
                            embedder,
                            diarizer,
                            enrollment,
                            audio,
                            probabilities,
                            primed_slot,
                            profile_history=profile_history,
                            chunk_seconds=args.verify_chunk_seconds,
                            lock_frame=lock_frame,
                        )
                    )
                report["trials"].append(row)
                report["completed_cuts"] = len(report["trials"])
                if activity_dump is not None:
                    sweep_trial = {
                        "session_id": session["session_id"],
                        "target_present": trial["target_present"],
                        "reference_slot": reference_slot,
                    }
                    json.dump(_trial_row(sweep_trial, primed_slot, probabilities), activity_dump)
                    activity_dump.write("\n")
                    activity_dump.flush()
                if report["completed_cuts"] % args.checkpoint_every == 0:
                    _write_json(output, report)
                print(
                    f"[{report['completed_cuts']}] {session['session_id']} "
                    f"{trial['target_speaker']} admitted={admitted}",
                    flush=True,
                )

        present_rows = [row for row in report["trials"] if row["target_present"]]
        absent_rows = [row for row in report["trials"] if not row["target_present"]]
        report["requested_cuts"] = len(report["trials"])
        report["summary"] = {
            "present_trials": len(present_rows),
            "absent_trials": len(absent_rows),
            "correct_locks": sum(row["correct_slot"] for row in present_rows),
            "wrong_locks": sum(
                row["target_present"] and row["admitted"] and not row["correct_slot"]
                for row in present_rows
            ),
            "false_rejections": sum(not row["admitted"] for row in present_rows),
            "absent_false_accepts": sum(row["admitted"] for row in absent_rows),
        }
        report["status"] = "passed"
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
