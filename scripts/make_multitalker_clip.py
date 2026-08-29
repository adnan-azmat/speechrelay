#!/usr/bin/env python
"""Build a deterministic N-speaker mixed clip from LibriSpeech test-clean.

Issue #51 / SR-071: capacity work needs genuine multi-speaker sessions of at
least 120 s, while every published number so far used one 32.79 s two-speaker
clip. This generator lays real LibriSpeech utterances end to end in
round-robin turn order, overlaps each turn slightly with the one before it,
and writes the mix plus a JSON sidecar describing every placement.

The layout is turn-taking with pairwise overlap: each turn overlaps only the
turn immediately before it, and the generator never builds an intentional
N-way overlap. One edge case is worth knowing: the pull-back is a fraction of
the *incoming* utterance's duration, so when an utterance is more than
``(1 - r) / r`` times longer than the one before it (4x at the default
``r = 0.2``) its start lands before the turn two back has ended and three
turns are briefly active together; on LibriSpeech test-clean durations this
does happen occasionally. The sidecar therefore records the *measured*
maximum simultaneity rather than a constant, and downstream consumers should
read that field instead of assuming 2.

Everything downstream of ``--seed`` is reproducible: speaker choice, utterance
order, placement, and gains. The mix is float64 internally, each utterance is
scaled to a fixed RMS so no speaker dominates, and the result is peak
normalised to about -1 dBFS and written as 16 kHz mono PCM_16.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import math
import random
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, Sequence

import numpy as np
import soundfile as sf

SAMPLE_RATE = 16_000
RMS_TARGET = 0.05  # linear, full-scale 1.0: keeps any one speaker from dominating
PEAK_TARGET = 0.89  # about -1.0 dBFS, leaving headroom for PCM_16
# 12 s is the diarizer's 192-frame prefill gate; shorter silently misses it and
# costs 3x on TS setup (0.251 s -> 0.750 s), so this is not configurable.
ENROLLMENT_SECONDS = 12.0
MAX_SPEAKER_SLOTS = 4  # Sortformer has exactly four speaker slots
DEFAULT_LIBRISPEECH_ROOT = (
    "/home3/adnan/data/TS_ASR/librimix_dicow/data/librispeech/"
    "LibriSpeech/test-clean"
)
SIDECAR_SCHEMA_VERSION = 1


def _fail(message: str) -> NoReturn:
    """Report a usage or corpus problem and exit with code 2."""
    print(f"make_multitalker_clip: error: {message}", file=sys.stderr)
    raise SystemExit(2)


@dataclass(frozen=True)
class Turn:
    """One placed utterance: which speaker, which of their files, and when."""

    speaker_index: int
    utterance_index: int
    start_s: float
    end_s: float


def validate_speaker_count(value: int) -> int:
    """Return ``value`` unchanged if it fits Sortformer's four speaker slots.

    Raises ``ValueError`` for anything else, including non-integers: there is
    no larger Sortformer checkpoint, so a five-speaker clip is unbuildable.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"speaker count must be an int, got {value!r}")
    if not 1 <= value <= MAX_SPEAKER_SLOTS:
        raise ValueError(
            f"speaker count must be in 1..{MAX_SPEAKER_SLOTS} "
            f"(Sortformer has exactly {MAX_SPEAKER_SLOTS} slots); got {value}"
        )
    return value


def _speakers_arg(text: str) -> int:
    try:
        value = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from exc
    try:
        return validate_speaker_count(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _seconds_arg(text: str) -> float:
    try:
        value = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from exc
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("seconds must be a positive number")
    return value


def _overlap_ratio_arg(text: str) -> float:
    try:
        value = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from exc
    if not math.isfinite(value) or not 0.0 <= value <= 0.5:
        raise argparse.ArgumentTypeError("overlap ratio must be in [0.0, 0.5]")
    return value


def plan_turns(
    durations: Sequence[Sequence[float]],
    seconds: float,
    overlap_ratio: float,
) -> list[Turn]:
    """Lay out round-robin turns until the timeline reaches ``seconds``.

    ``durations[i]`` lists speaker ``i``'s utterance durations in order; each
    speaker cycles back to its first utterance when its list runs out, so a
    clip of any length is always producible. A turn starts ``overlap_ratio``
    of its own duration before the previous turn ended, so overlap is
    pairwise between consecutive turns by design. The last turn's ``end_s`` is
    at least ``seconds``; the renderer truncates to the exact clip length.
    """
    if seconds <= 0:
        raise ValueError("seconds must be positive")
    if not 0.0 <= overlap_ratio < 1.0:
        raise ValueError("overlap_ratio must be in [0.0, 1.0)")
    if not durations:
        raise ValueError("need at least one speaker")
    pools: list[list[float]] = []
    for speaker_durations in durations:
        if not speaker_durations:
            raise ValueError("every speaker needs at least one utterance")
        for duration in speaker_durations:
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError(
                    f"utterance duration must be positive: {duration!r}"
                )
        pools.append([float(duration) for duration in speaker_durations])

    turns: list[Turn] = []
    taken = [0] * len(pools)
    prev_end_s = 0.0
    turn_index = 0
    # Each turn advances prev_end_s by duration * (1 - overlap_ratio) > 0,
    # so the loop always terminates.
    while prev_end_s < seconds:
        speaker_index = turn_index % len(pools)
        pool = pools[speaker_index]
        utterance_index = taken[speaker_index] % len(pool)
        taken[speaker_index] += 1
        duration = pool[utterance_index]
        start_s = max(0.0, prev_end_s - overlap_ratio * duration)
        end_s = start_s + duration
        turns.append(Turn(speaker_index, utterance_index, start_s, end_s))
        prev_end_s = end_s
        turn_index += 1
    return turns


def _events(
    turns: Sequence[Turn],
) -> list[tuple[float, int, int]]:
    """Boundary events ``(time, delta, speaker_index)`` for a sweep.

    Ends sort before starts at the same instant, so a turn that ends exactly
    where another starts never counts as simultaneous with it.
    """
    events: list[tuple[float, int, int]] = []
    for turn in turns:
        if turn.end_s > turn.start_s:
            events.append((turn.start_s, 1, turn.speaker_index))
            events.append((turn.end_s, -1, turn.speaker_index))
    events.sort(key=lambda event: (event[0], event[1]))
    return events


def measured_overlap_ratio(turns: Sequence[Turn], seconds: float) -> float:
    """Fraction of the clip covered by two or more turns.

    Computed from the placement alone, never from the audio, and clipped to
    ``[0, seconds]`` because samples beyond the truncation point do not exist
    in the written file.
    """
    if seconds <= 0:
        raise ValueError("seconds must be positive")
    clipped: list[Turn] = []
    for turn in turns:
        start = min(max(0.0, turn.start_s), seconds)
        end = min(max(0.0, turn.end_s), seconds)
        if end > start:
            clipped.append(Turn(turn.speaker_index, turn.utterance_index, start, end))
    events = _events(clipped)
    if not events:
        return 0.0
    overlap_s = 0.0
    active = 0
    prev_t = events[0][0]
    for time_s, delta, _ in events:
        if active >= 2:
            overlap_s += time_s - prev_t
        active += delta
        prev_t = time_s
    return overlap_s / seconds


def max_simultaneous_speakers(turns: Sequence[Turn]) -> int:
    """Largest number of distinct speakers active at any instant."""
    active: dict[int, int] = {}
    peak = 0
    for _, delta, speaker_index in _events(turns):
        count = active.get(speaker_index, 0) + delta
        if count <= 0:
            active.pop(speaker_index, None)
        else:
            active[speaker_index] = count
        peak = max(peak, len(active))
    return peak


def render_mix(
    tracks: Sequence[np.ndarray],
    turns: Sequence[Turn],
    seconds: float,
    sample_rate: int,
) -> np.ndarray:
    """Sum ``tracks`` at their placed times, RMS-scale, and peak-normalise.

    ``tracks[k]`` is the audio for ``turns[k]``. Each track is scaled to
    ``RMS_TARGET`` so no speaker dominates; a track whose RMS is zero is
    skipped rather than dividing by zero. The result is truncated or
    zero-padded to exactly ``round(seconds * sample_rate)`` samples and peak
    normalised to ``PEAK_TARGET``. Raises ``SystemExit`` (code 2) if the mix
    is all zeros, because normalising silence is a corpus problem, not a
    representable result.
    """
    if len(tracks) != len(turns):
        raise ValueError("tracks and turns must have the same length")
    if seconds <= 0:
        raise ValueError("seconds must be positive")
    if sample_rate <= 0:
        raise ValueError("sample_rate must be positive")
    n_samples = int(round(seconds * sample_rate))
    mix = np.zeros(n_samples, dtype=np.float64)
    for track, turn in zip(tracks, turns):
        audio = np.asarray(track, dtype=np.float64).ravel()
        if audio.size == 0:
            continue
        rms = float(np.sqrt(np.mean(np.square(audio))))
        if rms == 0.0:
            continue
        start = max(0, int(round(turn.start_s * sample_rate)))
        if start >= n_samples:
            continue
        stop = min(n_samples, start + audio.size)
        mix[start:stop] += audio[: stop - start] * (RMS_TARGET / rms)
    peak = float(np.max(np.abs(mix))) if n_samples else 0.0
    if peak == 0.0:
        _fail("mix is all zeros; the corpus produced no placeable audio")
    return mix * (PEAK_TARGET / peak)


def build_enrollment(
    tracks: Sequence[np.ndarray],
    seconds: float,
    sample_rate: int,
) -> np.ndarray:
    """Concatenate one speaker's utterances into a clean enrollment clip.

    ``tracks`` are that speaker's raw utterances in the deterministic order the
    mix uses; each is scaled to ``RMS_TARGET`` so levels match the mix. The
    scaled pieces are cycled in order until at least ``seconds`` is covered,
    then truncated to exactly ``round(seconds * sample_rate)`` samples and peak
    normalised to ``PEAK_TARGET``. Raises ``SystemExit`` (code 2) or
    ``ValueError`` if all inputs are silent, because normalising silence would
    divide by zero.
    """
    if seconds <= 0:
        raise ValueError("seconds must be positive")
    if sample_rate <= 0:
        raise ValueError("sample_rate must be positive")
    if not tracks:
        _fail("enrollment needs at least one utterance")
    n_samples = int(round(seconds * sample_rate))
    # RMS-scale each utterance once so cycling reuses the same levels.
    scaled: list[np.ndarray] = []
    for track in tracks:
        audio = np.asarray(track, dtype=np.float64).ravel()
        if audio.size == 0:
            continue
        rms = float(np.sqrt(np.mean(np.square(audio))))
        if rms == 0.0:
            continue
        scaled.append(audio * (RMS_TARGET / rms))
    if not scaled:
        _fail("enrollment is all zeros; the corpus produced no placeable audio")
    # Cycle scaled pieces in order until the clip is long enough.
    pieces: list[np.ndarray] = []
    total = 0
    idx = 0
    while total < n_samples:
        piece = scaled[idx % len(scaled)]
        pieces.append(piece)
        total += piece.size
        idx += 1
    if pieces:
        concatenated = np.concatenate(pieces)[:n_samples]
    else:
        concatenated = np.zeros(n_samples, dtype=np.float64)
    # Pad if the corpus is pathologically short (should not happen with cycling,
    # but keeps the length invariant exact).
    if concatenated.size < n_samples:
        concatenated = np.pad(
            concatenated, (0, n_samples - concatenated.size), mode="constant"
        )
    peak = float(np.max(np.abs(concatenated))) if n_samples else 0.0
    if peak == 0.0:
        _fail("enrollment is all zeros; the corpus produced no placeable audio")
    return concatenated * (PEAK_TARGET / peak)


def discover_speaker_dirs(root: Path) -> list[str]:
    """Immediate all-digit subdirectory names of ``root``, sorted numerically."""
    if not root.is_dir():
        _fail(f"LibriSpeech root not found: {root}")
    names = [
        entry.name
        for entry in root.iterdir()
        if entry.is_dir() and entry.name.isascii() and entry.name.isdigit()
    ]
    names.sort(key=int)
    return names


def collect_utterances(root: Path, speaker_id: str) -> list[Path]:
    """All of one speaker's ``.flac`` files, sorted for determinism."""
    pattern = str(root / speaker_id / "**" / "*.flac")
    return [Path(path) for path in sorted(glob.glob(pattern, recursive=True))]


def utterance_duration(path: Path) -> float:
    """Duration of ``path`` in seconds, after insisting it is 16 kHz mono."""
    info = sf.info(str(path))
    if info.samplerate != SAMPLE_RATE or info.channels != 1:
        _fail(
            f"{path}: expected {SAMPLE_RATE} Hz mono, "
            f"got {info.samplerate} Hz / {info.channels} channel(s)"
        )
    return info.frames / info.samplerate


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Build a deterministic N-speaker mixed clip from LibriSpeech "
            "test-clean, with a JSON sidecar describing the placement."
        ),
    )
    parser.add_argument(
        "--librispeech-root",
        type=Path,
        default=Path(DEFAULT_LIBRISPEECH_ROOT),
        help="LibriSpeech test-clean root (default: %(default)s)",
    )
    parser.add_argument(
        "--speakers",
        type=_speakers_arg,
        default=4,
        metavar="N",
        help="number of speakers, an int in 1..4 (default: %(default)s)",
    )
    parser.add_argument(
        "--seconds",
        type=_seconds_arg,
        default=150.0,
        metavar="S",
        help="clip length in seconds, > 0 (default: %(default)s)",
    )
    parser.add_argument(
        "--overlap-ratio",
        type=_overlap_ratio_arg,
        default=0.20,
        metavar="R",
        help="pairwise overlap as a fraction of the incoming turn, in "
        "[0.0, 0.5] (default: %(default)s)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=20260830,
        metavar="N",
        help="random seed for speaker selection (default: %(default)s)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        metavar="PATH",
        help="the .wav to write",
    )
    parser.add_argument(
        "--sidecar",
        type=Path,
        default=None,
        metavar="PATH",
        help="JSON sidecar path (default: --out with a .json suffix)",
    )
    parser.add_argument(
        "--enrollment-out",
        type=Path,
        default=None,
        metavar="PATH",
        help="when given, also write a 12.0 s enrollment wav for speaker 0",
    )
    args = parser.parse_args(argv)
    if args.sidecar is None:
        args.sidecar = args.out.with_suffix(".json")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Build the clip and its sidecar; return the process exit code."""
    args = _parse_args(argv)
    root = args.librispeech_root
    speaker_dirs = discover_speaker_dirs(root)
    if len(speaker_dirs) < args.speakers:
        _fail(
            f"need at least {args.speakers} speaker directories under "
            f"{root}, found {len(speaker_dirs)}"
        )
    rng = random.Random(args.seed)
    chosen = rng.sample(speaker_dirs, args.speakers)
    chosen.sort(key=int)  # stable output order regardless of sample()'s draws

    files: list[list[Path]] = []
    durations: list[list[float]] = []
    for speaker_id in chosen:
        paths = collect_utterances(root, speaker_id)
        if not paths:
            _fail(f"speaker {speaker_id}: no .flac files under {root / speaker_id}")
        files.append(paths)
        durations.append([utterance_duration(path) for path in paths])

    turns = plan_turns(durations, args.seconds, args.overlap_ratio)

    cache: dict[tuple[int, int], np.ndarray] = {}
    tracks: list[np.ndarray] = []
    rendered: list[Turn] = []
    for turn in turns:
        key = (turn.speaker_index, turn.utterance_index)
        if key not in cache:
            path = files[turn.speaker_index][turn.utterance_index]
            audio, rate = sf.read(str(path), dtype="float64")
            if rate != SAMPLE_RATE or audio.ndim != 1:
                _fail(f"{path}: expected {SAMPLE_RATE} Hz mono audio")
            cache[key] = audio
        track = cache[key]
        # Drop silent utterances here as well as in render_mix so the sidecar
        # only ever describes turns that are actually audible in the mix.
        if np.any(track):
            tracks.append(track)
            rendered.append(turn)

    mix = render_mix(tracks, rendered, args.seconds, SAMPLE_RATE)
    sf.write(str(args.out), mix, SAMPLE_RATE, subtype="PCM_16")
    digest = hashlib.sha256(Path(args.out).read_bytes()).hexdigest()

    enrollment_digest: str | None = None
    enrollment_sources: list[str] | None = None
    if args.enrollment_out is not None:
        # Build enrollment from speaker 0's own utterances in the same
        # deterministic order the mix uses (sorted glob order).
        enroll_paths = files[0]
        enroll_tracks: list[np.ndarray] = []
        for idx, path in enumerate(enroll_paths):
            key = (0, idx)
            if key not in cache:
                audio, rate = sf.read(str(path), dtype="float64")
                if rate != SAMPLE_RATE or audio.ndim != 1:
                    _fail(f"{path}: expected {SAMPLE_RATE} Hz mono audio")
                cache[key] = audio
            enroll_tracks.append(cache[key])
        enroll = build_enrollment(
            enroll_tracks, ENROLLMENT_SECONDS, SAMPLE_RATE
        )
        sf.write(str(args.enrollment_out), enroll, SAMPLE_RATE, subtype="PCM_16")
        enrollment_digest = hashlib.sha256(
            Path(args.enrollment_out).read_bytes()
        ).hexdigest()
        enrollment_sources = [
            path.relative_to(root).as_posix() for path in enroll_paths
        ]

    sidecar: dict[str, object] = {
        "schema_version": SIDECAR_SCHEMA_VERSION,
        "seed": args.seed,
        "sample_rate": SAMPLE_RATE,
        "seconds": args.seconds,
        "speakers": chosen,
        "max_simultaneous_speakers": max_simultaneous_speakers(rendered),
        "overlap_ratio_requested": args.overlap_ratio,
        "overlap_ratio_measured": round(
            measured_overlap_ratio(rendered, args.seconds), 3
        ),
        "turns": [
            {
                "speaker_id": chosen[turn.speaker_index],
                "speaker_index": turn.speaker_index,
                "start_s": round(turn.start_s, 3),
                "end_s": round(turn.end_s, 3),
                "source": files[turn.speaker_index][turn.utterance_index]
                .relative_to(root)
                .as_posix(),
            }
            for turn in rendered
        ],
        "wav_sha256": digest,
    }
    if enrollment_digest is not None and enrollment_sources is not None:
        sidecar["enrollment"] = {
            "speaker_id": chosen[0],
            "speaker_index": 0,
            "seconds": ENROLLMENT_SECONDS,
            "sources": enrollment_sources,
            "wav_sha256": enrollment_digest,
        }
    args.sidecar.write_text(json.dumps(sidecar, indent=2) + "\n")

    print(f"wrote {args.out} ({args.seconds:.1f} s, {mix.size} samples)")
    print(f"speakers: {' '.join(chosen)}")
    print(
        f"turns: {len(rendered)} placed; measured overlap ratio "
        f"{sidecar['overlap_ratio_measured']:.3f}; max simultaneous "
        f"speakers {sidecar['max_simultaneous_speakers']}"
    )
    print(f"sidecar: {args.sidecar}")
    print(f"sha256: {digest}")
    if enrollment_digest is not None:
        print(f"enrollment: {args.enrollment_out}")
        print(f"enrollment sha256: {enrollment_digest[:16]} {enrollment_digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
