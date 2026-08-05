#!/usr/bin/env python
"""Check cross-session ASR state and reference-scored int8 batch accuracy.

``--wav`` preserves the original two-row diagnostic. ``--cutset`` runs a
paired corpus evaluation through the production :class:`AsrBatchScheduler`.
Real-model execution belongs in Slurm; see ``slurm/asr_batch_accuracy.sbatch``.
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
from collections import Counter
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import soundfile as sf
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dicon_serve.pipeline import Pipeline, PipelineConfig
from dicon_serve.runtime import current_rss_gb, peak_rss_gb
from dicon_serve.streaming.asr import _cfg_value
from dicon_serve.streaming.asr_batch import AsrBatchScheduler, AsrWork, RowRef


DEFAULT_CUTSET = Path(
    "/home3/adnan/data/TS_ASR/librimix_dicow/manifests/librispeechmix/"
    "librispeechmix_cutset_test-clean-1mix.jsonl.gz"
)
DEFAULT_DICONE = Path("/home3/adnan/repos/DiCoNe")
SCHEDULES = {"aligned": 1, "stagger4": 4, "stagger8": 8}


def _work_items(pipeline: Pipeline, audio: np.ndarray):
    model = pipeline.model
    signal = torch.from_numpy(audio).unsqueeze(0)
    length = torch.tensor([len(audio)])
    mel, mel_len = model.preprocessor(input_signal=signal, length=length)
    total = int(mel_len[0])
    cfg = model.encoder.streaming_cfg
    chunk = _cfg_value(cfg.chunk_size)
    shift = _cfg_value(cfg.shift_size)
    pre = _cfg_value(cfg.pre_encode_cache_size)
    items = []
    index = 0
    while index < total:
        first = index == 0
        if first:
            value = torch.cat(
                [mel.new_zeros(1, mel.shape[1], pre), mel[:, :, :chunk]], dim=-1
            )[0]
            valid = pre + min(total, chunk)
        else:
            start = index - pre
            value = mel[0, :, start : index + chunk]
            valid = min(total, index + chunk) - start
        final = index + shift >= total
        # Conditioning is sliced to the actual post-subsampling width.
        width = (
            valid + pipeline.aligner.subsampling_factor - 1
        ) // pipeline.aligner.subsampling_factor + 4
        stno = torch.zeros(4, width)
        stno[1] = 1.0
        audio_time = (
            min((index + chunk) * pipeline.aligner.hop_samples, len(audio)) / 16_000
        )
        items.append((value.contiguous(), valid, stno, audio_time, final))
        index += shift
    return items


# ---------------------------------------------------------------------------
# Original one-waveform state smoke
# ---------------------------------------------------------------------------


def _run_wav_rows(model, items, *, stagger: int | None):
    scheduler = AsrBatchScheduler(model, att_context_size=(70, 13), max_batch_rows=4)
    refs = (
        [RowRef("a", 1, 0)]
        if stagger is None
        else [RowRef("a", 1, 0), RowRef("b", 1, 0)]
    )
    for row in refs:
        scheduler.add_row(row)
    words = {row.session_id: [] for row in refs}
    ticks = len(items) if stagger is None else len(items) + stagger
    for tick in range(ticks):
        positions = [(refs[0], tick)]
        if stagger is not None:
            positions.append((refs[1], tick - stagger))
        for row, index in positions:
            if 0 <= index < len(items):
                mel, length, stno, audio_time, final = items[index]
                scheduler.submit(AsrWork(row, mel, length, stno, audio_time, final))
        for emission in scheduler.tick():
            words[emission.row.session_id].extend(word.word for word in emission.words)
    return {key: " ".join(value) for key, value in words.items()}, scheduler


def _wav_report(args: argparse.Namespace, pipeline: Pipeline) -> dict[str, Any]:
    audio, rate = sf.read(args.wav, dtype="float32")
    audio = np.ascontiguousarray(audio[: int(args.seconds * rate)])
    if rate != 16_000 or audio.ndim != 1:
        raise ValueError("wav must be 16 kHz mono")
    items = _work_items(pipeline, audio)
    independent, independent_scheduler = _run_wav_rows(
        pipeline.model, items, stagger=None
    )
    staggered, staggered_scheduler = _run_wav_rows(pipeline.model, items, stagger=3)
    report = {
        "mode": "wav",
        "status": (
            "passed"
            if len(set((independent["a"], staggered["a"], staggered["b"]))) == 1
            else "diverged"
        ),
        "audio_seconds": len(audio) / rate,
        "steps": len(items),
        "independent": independent,
        "staggered": staggered,
        "independent_batches": [n for n, _ in independent_scheduler.step_times],
        "staggered_batches": [n for n, _ in staggered_scheduler.step_times],
    }
    return report


# ---------------------------------------------------------------------------
# Reference-scored corpus mode
# ---------------------------------------------------------------------------


def _scoring_tools(dicone: Path):
    sys.path.append(str(dicone))
    from dicon.eval.scoring import aggregate, score_session
    from dicon.eval.seglst import (
        normalize_hyp_segments,
        reference_segments,
        words_to_segments,
    )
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
    if len(cut.supervisions) != 1 or not cut.supervisions[0].text:
        raise ValueError(f"{cut.id}: corpus mode requires one non-empty reference")
    audio = cut.load_audio()
    if audio.ndim != 2 or audio.shape[0] != 1:
        raise ValueError(f"{cut.id}: expected mono audio, got {audio.shape}")
    audio = np.ascontiguousarray(audio[0], dtype=np.float32)
    if not len(audio) or not bool(np.isfinite(audio).all()):
        raise ValueError(f"{cut.id}: audio is empty or non-finite")
    return audio


def _offsets(count: int, period: int) -> list[int]:
    return [index % period for index in range(count)]


@torch.inference_mode()
def _run_cohort(
    model,
    records: Sequence[dict[str, Any]],
    *,
    max_batch_rows: int,
    offsets: Sequence[int],
) -> tuple[dict[str, list], dict[str, Any]]:
    if len(records) != len(offsets):
        raise ValueError("one start offset is required per session")
    scheduler = AsrBatchScheduler(
        model, att_context_size=(70, 13), max_batch_rows=max_batch_rows
    )
    rows = {record["cut"].id: RowRef(str(record["cut"].id), 1, 0) for record in records}
    emitted = {session_id: [] for session_id in rows}
    finals = Counter()
    submitted = Counter()
    admitted: set[str] = set()
    started = time.perf_counter()
    ticks = max(
        offset + len(record["items"]) for record, offset in zip(records, offsets)
    )
    for tick in range(ticks):
        for record, offset in zip(records, offsets):
            session_id = str(record["cut"].id)
            index = tick - offset
            if index == 0:
                scheduler.add_row(rows[session_id])
                admitted.add(session_id)
            if not 0 <= index < len(record["items"]):
                continue
            mel, length, stno, audio_time, final = record["items"][index]
            scheduler.submit(
                AsrWork(rows[session_id], mel, length, stno, audio_time, final)
            )
            submitted[session_id] += 1

        # max_batch_rows=1 and =16 see identical logical work. Draining the
        # ready set here changes only how many rows share a model forward.
        while scheduler.ready_rows:
            batch = scheduler.tick()
            if not batch:
                raise RuntimeError("ASR scheduler made no progress with ready rows")
            for result in batch:
                session_id = result.row.session_id
                if session_id not in emitted:
                    raise RuntimeError(f"emission for unknown row {result.row!r}")
                if result.error is not None:
                    raise RuntimeError(f"ASR row {result.row!r} failed: {result.error}")
                emitted[session_id].extend(result.words)
                finals[session_id] += int(result.final)

    wall_s = time.perf_counter() - started
    expected = set(rows)
    if admitted != expected:
        raise AssertionError(f"admission mismatch: {admitted ^ expected}")
    if set(emitted) != expected:
        raise AssertionError(f"emission ownership mismatch: {set(emitted) ^ expected}")
    if scheduler.ready_rows or scheduler._rows:
        raise AssertionError("ASR scheduler retained rows after final emissions")
    for record in records:
        session_id = str(record["cut"].id)
        if submitted[session_id] != len(record["items"]):
            raise AssertionError(f"{session_id}: work was lost or duplicated")
        if finals[session_id] != 1:
            raise AssertionError(
                f"{session_id}: expected one final emission, got {finals[session_id]}"
            )
        words = emitted[session_id]
        if any(
            not math.isfinite(value)
            for word in words
            for value in (word.start, word.end, word.emitted_at)
        ):
            raise AssertionError(f"{session_id}: non-finite word timestamp")
        if any(word.start < 0 or word.end < word.start for word in words):
            raise AssertionError(f"{session_id}: invalid word timestamp order")
        if any(left.start > right.start for left, right in zip(words, words[1:])):
            raise AssertionError(f"{session_id}: word timestamps moved backwards")

    step_times = scheduler.step_times
    decoder_times = scheduler.decoder_step_times
    runtime = {
        "wall_s": wall_s,
        "encoder_s": sum(seconds for _, seconds in step_times),
        "decoder_s": sum(seconds for _, seconds in decoder_times),
        "encoder_steps": len(step_times),
        "decoder_steps": len(decoder_times),
        "batch_histogram": dict(Counter(size for size, _ in step_times)),
        "batch_rows_sum": sum(size for size, _ in step_times),
        "worst_encoder_step_s": max(
            (seconds for _, seconds in step_times), default=0.0
        ),
        "worst_decoder_step_s": max(
            (seconds for _, seconds in decoder_times), default=0.0
        ),
    }
    return emitted, runtime


def _empty_runtime() -> dict[str, Any]:
    return {
        "wall_s": 0.0,
        "encoder_s": 0.0,
        "decoder_s": 0.0,
        "encoder_steps": 0,
        "decoder_steps": 0,
        "batch_histogram": Counter(),
        "batch_rows_sum": 0,
        "worst_encoder_step_s": 0.0,
        "worst_decoder_step_s": 0.0,
    }


def _merge_runtime(total: dict[str, Any], current: dict[str, Any]) -> None:
    for key in (
        "wall_s",
        "encoder_s",
        "decoder_s",
        "encoder_steps",
        "decoder_steps",
        "batch_rows_sum",
    ):
        total[key] += current[key]
    total["batch_histogram"].update(
        {int(key): value for key, value in current["batch_histogram"].items()}
    )
    for key in ("worst_encoder_step_s", "worst_decoder_step_s"):
        total[key] = max(total[key], current[key])


def _runtime_summary(
    runtime: dict[str, Any], audio_s: float, max_batch_rows: int
) -> dict[str, Any]:
    steps = int(runtime["encoder_steps"])
    return {
        **{key: value for key, value in runtime.items() if key != "batch_histogram"},
        "batch_histogram": {
            str(key): value for key, value in sorted(runtime["batch_histogram"].items())
        },
        "batch_fill_ratio": (
            runtime["batch_rows_sum"] / (steps * max_batch_rows) if steps else 0.0
        ),
        "wall_rtf": runtime["wall_s"] / max(audio_s, 1e-9),
        "compute_rtf": (runtime["encoder_s"] + runtime["decoder_s"])
        / max(audio_s, 1e-9),
        "max_batch_rows_observed": max(runtime["batch_histogram"], default=0),
    }


def _word_payload(words: Sequence) -> list[dict[str, Any]]:
    return [
        {
            "word": word.word,
            "start_s": word.start,
            "end_s": word.end,
            "emitted_at_s": word.emitted_at,
        }
        for word in words
    ]


def _score_words(cut, words: list, tools, norm) -> tuple[dict, str, str]:
    (
        _,
        score_session,
        normalize_hyp,
        reference_segments,
        words_to_segments,
        _,
    ) = tools
    speaker = str(cut.supervisions[0].speaker)
    references = reference_segments(cut, str(cut.id), norm)
    hypotheses = normalize_hyp(
        words_to_segments(words, str(cut.id), speaker, 1.0), norm
    )
    score = score_session(references, hypotheses)
    reference_text = " ".join(segment["words"] for segment in references)
    hypothesis_text = " ".join(segment["words"] for segment in hypotheses)
    return score, reference_text, hypothesis_text


def _paired_bootstrap(
    baseline: Sequence[dict],
    batched: Sequence[dict],
    *,
    samples: int,
    seed: int,
) -> dict[str, Any]:
    if [row["session_id"] for row in baseline] != [
        row["session_id"] for row in batched
    ]:
        raise AssertionError("paired score rows are not aligned")
    if [row["cp_length"] for row in baseline] != [row["cp_length"] for row in batched]:
        raise AssertionError("paired score rows have different reference lengths")
    a_errors = np.asarray([row["cp_errors"] for row in baseline], dtype=np.float64)
    b_errors = np.asarray([row["cp_errors"] for row in batched], dtype=np.float64)
    lengths = np.asarray([row["cp_length"] for row in baseline], dtype=np.float64)
    rng = np.random.default_rng(seed)
    deltas = np.empty(samples, dtype=np.float64)
    block = 200
    for start in range(0, samples, block):
        stop = min(start + block, samples)
        indices = rng.integers(0, len(baseline), size=(stop - start, len(baseline)))
        denominator = np.maximum(lengths[indices].sum(axis=1), 1.0)
        deltas[start:stop] = (
            b_errors[indices].sum(axis=1) - a_errors[indices].sum(axis=1)
        ) / denominator
    observed = (b_errors.sum() - a_errors.sum()) / max(lengths.sum(), 1.0)
    low, high = np.percentile(deltas, [2.5, 97.5])
    return {
        "delta_pp": 100.0 * float(observed),
        "ci95_pp": [100.0 * float(low), 100.0 * float(high)],
        "p_batched_worse": float(np.mean(deltas > 0)),
        "bootstrap_samples": samples,
        "seed": seed,
    }


def _aggregate_scores(aggregate, rows: Sequence[dict]) -> dict[str, Any]:
    summary = aggregate(rows)
    for prefix in ("cp", "tcp"):
        summary[f"{prefix}_errors"] = sum(row[f"{prefix}_errors"] for row in rows)
        summary[f"{prefix}_length"] = sum(row[f"{prefix}_length"] for row in rows)
    for kind in ("insertions", "deletions", "substitutions"):
        summary[f"tcp_{kind}"] = sum(row[f"tcp_{kind}"] for row in rows)
    return summary


def _environment(args: argparse.Namespace, pipeline: Pipeline) -> dict[str, Any]:
    def git(*values: str) -> str | None:
        try:
            return subprocess.check_output(
                ["git", *values], cwd=Path(__file__).resolve().parents[1], text=True
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            return None

    # OMP_PROC_BIND pins each native worker thread to one core, including the
    # main thread. Process-level sched_getaffinity(0) therefore reports one CPU
    # even while the pool correctly spans the full Slurm allocation.
    affinity: set[int] = set()
    try:
        for task in Path("/proc/self/task").iterdir():
            affinity.update(os.sched_getaffinity(int(task.name)))
    except (OSError, ValueError):
        affinity = set(os.sched_getaffinity(0))
    physical_cores = set()
    for cpu in affinity:
        topology = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        try:
            package = (topology / "physical_package_id").read_text().strip()
            core = (topology / "core_id").read_text().strip()
            physical_cores.add((package, core))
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
        "slurm_mem_per_node_mb": os.environ.get("SLURM_MEM_PER_NODE"),
        "torch_threads": torch.get_num_threads(),
        "torch_interop_threads": torch.get_num_interop_threads(),
        "thread_environment": {
            key: os.environ.get(key)
            for key in (
                "OMP_NUM_THREADS",
                "MKL_NUM_THREADS",
                "OMP_PROC_BIND",
                "OMP_PLACES",
            )
        },
        "cpu_features": pipeline.features,
        "git_commit": git("rev-parse", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain")),
        "artifact": str(Path(args.artifact).resolve()) if args.artifact else None,
        "nemo": str(Path(args.nemo).resolve()) if args.nemo else None,
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_metadata(args: argparse.Namespace) -> dict[str, Any] | None:
    if not args.artifact:
        return None
    manifest = Path(args.artifact) / "manifest.json"
    if not manifest.is_file():
        return {"manifest": None}
    return {
        "manifest_sha256": _sha256(manifest),
        "manifest": json.loads(manifest.read_text()),
    }


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def _corpus_report(
    args: argparse.Namespace,
    pipeline: Pipeline,
    output: Path,
    report: dict[str, Any],
) -> dict[str, Any]:
    from lhotse import CutSet

    tools = _scoring_tools(Path(args.dicone))
    aggregate, _, _, _, _, get_text_norm = tools
    norm = get_text_norm("whisper_nsf")
    cutset = Path(args.cutset).resolve()
    cuts = list(CutSet.from_file(cutset))
    if args.max_cuts is not None:
        cuts = cuts[: args.max_cuts]
    if not cuts:
        raise ValueError("cutset selected no cuts")
    rng = np.random.default_rng(args.seed)
    order = rng.permutation(len(cuts))
    cuts = [cuts[int(index)] for index in order]

    report.update(
        {
            "mode": "corpus",
            "status": "running",
            "protocol_version": 1,
            "cutset": str(cutset),
            "cutset_sha256": _sha256(cutset),
            "requested_cuts": len(cuts),
            "completed_cuts": 0,
            "config": {
                "cohort_size": args.batch_rows,
                "batch_rows": args.batch_rows,
                "schedules": SCHEDULES,
                "shuffle_seed": args.seed,
                "attention_context": [70, 13],
                "blank_bias": 0.5,
                "rnnt_decoding": "greedy",
                "stno": "constant_target_only_[0,1,0,0]",
                "enrollment": False,
                "text_normalization": "whisper_nsf",
                "bootstrap_samples": args.bootstrap_samples,
                "noninferiority_margin_pp": args.noninferiority_margin_pp,
            },
            "artifact_metadata": _artifact_metadata(args),
            "environment": _environment(args, pipeline),
            "sessions": [],
        }
    )
    _write_json(output, report)

    warm_audio = _load_cut(cuts[0])
    warm_record = {"cut": cuts[0], "items": _work_items(pipeline, warm_audio)}
    warm_started = time.perf_counter()
    _run_cohort(pipeline.model, [warm_record], max_batch_rows=1, offsets=[0])
    report["warmup_s"] = time.perf_counter() - warm_started

    scores = {"independent": [], **{name: [] for name in SCHEDULES}}
    runtimes = {name: _empty_runtime() for name in scores}
    audio_s = 0.0
    preprocessing_s = 0.0
    divergences = {name: {"text": 0, "word_events": 0} for name in SCHEDULES}
    session_rows: list[dict[str, Any]] = []
    cohorts = [
        cuts[start : start + args.batch_rows]
        for start in range(0, len(cuts), args.batch_rows)
    ]

    for cohort_index, cohort in enumerate(cohorts):
        prep_started = time.perf_counter()
        records = []
        for cut in cohort:
            audio = _load_cut(cut)
            records.append({"cut": cut, "items": _work_items(pipeline, audio)})
            audio_s += len(audio) / 16_000
        preprocessing_s += time.perf_counter() - prep_started

        independent_words, runtime = _run_cohort(
            pipeline.model,
            records,
            max_batch_rows=1,
            offsets=_offsets(len(records), 1),
        )
        _merge_runtime(runtimes["independent"], runtime)
        batched_words = {}
        for name, period in SCHEDULES.items():
            values, runtime = _run_cohort(
                pipeline.model,
                records,
                max_batch_rows=args.batch_rows,
                offsets=_offsets(len(records), period),
            )
            batched_words[name] = values
            _merge_runtime(runtimes[name], runtime)

        for cohort_position, record in enumerate(records):
            cut = record["cut"]
            session_id = str(cut.id)
            base_words = independent_words[session_id]
            base_score, reference, base_text = _score_words(
                cut, base_words, tools, norm
            )
            scores["independent"].append(base_score)
            row = {
                "session_id": session_id,
                "cohort_index": cohort_index,
                "cohort_position": cohort_position,
                "audio_s": float(cut.duration),
                "reference": reference,
                "independent": {
                    "text": base_text,
                    "score": base_score,
                    "words": _word_payload(base_words),
                },
                "batched": {},
            }
            for name, period in SCHEDULES.items():
                words = batched_words[name][session_id]
                score, _, text = _score_words(cut, words, tools, norm)
                scores[name].append(score)
                word_payload = _word_payload(words)
                base_payload = row["independent"]["words"]
                divergences[name]["text"] += int(text != base_text)
                divergences[name]["word_events"] += int(word_payload != base_payload)
                row["batched"][name] = {
                    "start_offset_ticks": cohort_position % period,
                    "text": text,
                    "score": score,
                    "words": word_payload,
                }
            session_rows.append(row)

        report["completed_cuts"] = len(session_rows)
        report["sessions"] = session_rows
        report["audio_s"] = audio_s
        report["preprocessing_s"] = preprocessing_s
        report["peak_rss_gb"] = peak_rss_gb()
        if (cohort_index + 1) % args.checkpoint_every == 0:
            _write_json(output, report)
        print(
            f"[{cohort_index + 1}/{len(cohorts)}] cuts={len(session_rows)} "
            f"audio_h={audio_s / 3600:.3f}",
            flush=True,
        )

    report["baseline"] = {
        "summary": _aggregate_scores(aggregate, scores["independent"]),
        "runtime": _runtime_summary(runtimes["independent"], audio_s, 1),
    }
    arms = {}
    passed = True
    for index, name in enumerate(SCHEDULES):
        paired = _paired_bootstrap(
            scores["independent"],
            scores[name],
            samples=args.bootstrap_samples,
            seed=args.seed + index + 1,
        )
        maximum = runtimes[name]["batch_histogram"]
        if name == "aligned" and max(maximum, default=0) != args.batch_rows:
            raise AssertionError("aligned arm never exercised a full ASR batch")
        arm_passed = paired["ci95_pp"][1] < args.noninferiority_margin_pp
        passed &= arm_passed
        arms[name] = {
            "status": "passed" if arm_passed else "failed_noninferiority",
            "summary": _aggregate_scores(aggregate, scores[name]),
            "paired_vs_independent": paired,
            "divergence_vs_independent": divergences[name],
            "runtime": _runtime_summary(runtimes[name], audio_s, args.batch_rows),
        }
    report.update(
        {
            "status": "passed" if passed else "failed_noninferiority",
            "arms": arms,
            "current_rss_gb": current_rss_gb(),
            "peak_rss_gb": peak_rss_gb(),
        }
    )
    return report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    weights = parser.add_mutually_exclusive_group(required=True)
    weights.add_argument("--artifact")
    weights.add_argument("--nemo")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--wav")
    inputs.add_argument(
        "--cutset",
        nargs="?",
        const=str(DEFAULT_CUTSET),
        help=f"reference-scored corpus mode (default: {DEFAULT_CUTSET})",
    )
    parser.add_argument("--output", required=True)
    parser.add_argument("--seconds", type=float, default=12.0)
    parser.add_argument("--threads", type=int, default=16)
    parser.add_argument("--batch-rows", type=int, default=16)
    parser.add_argument("--seed", type=int, default=20260805)
    parser.add_argument("--bootstrap-samples", type=int, default=10_000)
    parser.add_argument("--noninferiority-margin-pp", type=float, default=0.10)
    parser.add_argument("--checkpoint-every", type=int, default=10)
    parser.add_argument("--max-cuts", type=int)
    parser.add_argument("--dicone", default=str(DEFAULT_DICONE))
    return parser


def main() -> None:
    parser = _parser()
    args = parser.parse_args()
    if args.threads < 1 or args.batch_rows < 2:
        parser.error("threads must be positive and batch-rows must be at least two")
    if args.bootstrap_samples < 1 or args.checkpoint_every < 1:
        parser.error("bootstrap-samples and checkpoint-every must be positive")
    if args.max_cuts is not None and args.max_cuts < 1:
        parser.error("max-cuts must be positive")
    if not math.isfinite(args.noninferiority_margin_pp):
        parser.error("noninferiority margin must be finite")

    output = Path(args.output)
    report: dict[str, Any] = {
        "status": "failed",
        "mode": "corpus" if args.cutset else "wav",
        "started_unix_s": time.time(),
    }
    try:
        load_started = time.perf_counter()
        pipeline = Pipeline(
            PipelineConfig(
                prequant_artifact=args.artifact,
                nemo_path=args.nemo,
                threads=args.threads,
                blank_bias=0.5,
            )
        )
        report["model_load_s"] = time.perf_counter() - load_started
        if args.cutset:
            report = _corpus_report(args, pipeline, output, report)
            if report["status"] != "passed":
                raise AssertionError(
                    "cross-session ASR batching failed non-inferiority"
                )
        else:
            report.update(_wav_report(args, pipeline))
            if report["status"] != "passed":
                raise AssertionError("staggered ASR rows diverged")
    except Exception:
        if report["status"] in {"running", "passed"}:
            report["status"] = "failed"
        report["traceback"] = traceback.format_exc()
        raise
    finally:
        report["finished_unix_s"] = time.time()
        report["current_rss_gb"] = current_rss_gb()
        report["peak_rss_gb"] = peak_rss_gb()
        _write_json(output, report)


if __name__ == "__main__":
    main()
