#!/usr/bin/env python
"""Real-checkpoint correctness smoke for the integrated multi-session engine."""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dicon_serve.pipeline import PipelineConfig
from dicon_serve.service.engine import AudioWork
from dicon_serve.service.protocol import Mode
from dicon_serve.service.real_engine import RealEngineConfig, RealStreamingEngine
from dicon_serve.service.session import Session


def word_distance(left: str, right: str) -> float:
    a, b = left.lower().split(), right.lower().split()
    previous = list(range(len(b) + 1))
    for index, word in enumerate(a, 1):
        current = [index]
        for column, other in enumerate(b, 1):
            current.append(
                min(
                    previous[column] + 1,
                    current[column - 1] + 1,
                    previous[column - 1] + (word != other),
                )
            )
        previous = current
    return previous[-1] / max(len(a), len(b), 1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--wav", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--threads", type=int, default=16)
    parser.add_argument("--seconds", type=float, default=20)
    args = parser.parse_args()
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"status": "failed"}
    engine = None
    try:
        audio, rate = sf.read(args.wav, dtype="float32")
        if rate != 16_000 or audio.ndim != 1:
            raise ValueError("validation wav must be 16 kHz mono")
        audio = audio[: int(args.seconds * rate)]
        engine = RealStreamingEngine(
            RealEngineConfig(
                pipeline=PipelineConfig(
                    prequant_artifact=args.artifact,
                    threads=args.threads,
                    blank_bias=0.5,
                    diar_mask_mode="hard",
                ),
                max_sortformer_sessions=4,
                max_asr_rows=8,
            )
        )
        sessions = {
            name: Session(name, f"request-{name}", Mode.MT, 2)
            for name in ("session-a", "session-b")
        }
        for session in sessions.values():
            engine.open(session)

        chunk = int(0.32 * rate)
        chunks = [audio[offset : offset + chunk] for offset in range(0, len(audio), chunk)]
        all_events = {name: [] for name in sessions}
        stagger = 3
        for tick in range(len(chunks) + stagger):
            work = []
            if tick < len(chunks):
                work.append(AudioWork("session-a", chunks[tick], tick == len(chunks) - 1))
            b_index = tick - stagger
            if 0 <= b_index < len(chunks):
                work.append(AudioWork("session-b", chunks[b_index], b_index == len(chunks) - 1))
            if not work:
                continue
            produced = engine.process(work)
            for session_id, events in produced.items():
                all_events[session_id].extend(
                    {"kind": event.kind, **event.payload} for event in events
                )

        finals = {
            sid: [event for event in events if event["kind"] == "final"]
            for sid, events in all_events.items()
        }
        completed = {
            sid: sum(event["kind"] == "completed" for event in events)
            for sid, events in all_events.items()
        }
        if completed != {"session-a": 1, "session-b": 1}:
            raise AssertionError(f"terminal event count mismatch: {completed}")
        texts = {sid: [event["text"] for event in rows] for sid, rows in finals.items()}
        if len(texts["session-a"]) != len(texts["session-b"]):
            raise AssertionError(f"staggered sessions emitted different row counts: {texts}")
        cohort_distances = [
            word_distance(left, right)
            for left, right in zip(texts["session-a"], texts["session-b"], strict=False)
        ]
        # Dynamic-int8 activations use a batch-wide scale, so an unrelated row
        # can cause small RNNT transcript differences. This smoke catches state
        # corruption; the paired corpus job, not a one-clip equality assertion,
        # is the adoption gate for accuracy equivalence.
        if max(cohort_distances, default=0.0) > 0.50:
            raise AssertionError(f"staggered transcript distance is excessive: {texts}")
        diar_batches = [batch for batch, _seconds in engine.diarizer.step_times]
        asr_batches = [batch for batch, _seconds in engine.asr.step_times]
        if max(diar_batches, default=0) < 2:
            raise AssertionError("no cross-session Sortformer batch was observed")
        if max(asr_batches, default=0) < 2:
            raise AssertionError("no cross-session ASR-row batch was observed")
        report = {
            "status": "passed",
            "audio_seconds": len(audio) / rate,
            "events": all_events,
            "final_text": texts,
            "cohort_word_distances": cohort_distances,
            "sortformer_batch_sizes": diar_batches,
            "asr_batch_sizes": asr_batches,
            "metadata": engine.metadata(),
        }
    except Exception:
        report["traceback"] = traceback.format_exc()
        raise
    finally:
        if engine is not None:
            engine.close()
        output.write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
