"""Slurm-only real-model integration check for the N3 serving defaults.

This checks execution and session lifecycle; it is not an accuracy or capacity
benchmark. Supply the unchanged serving ASR artifact and a real speech WAV.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import soundfile as sf


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--diarizer", required=True)
    parser.add_argument("--wav", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--threads", type=int, default=8)
    args = parser.parse_args()

    from dicon_serve.pipeline import Pipeline, PipelineConfig
    from dicon_serve.service.engine import AudioWork
    from dicon_serve.service.protocol import Mode
    from dicon_serve.service.real_engine import RealEngineConfig, RealStreamingEngine
    from dicon_serve.service.session import Session

    audio, rate = sf.read(args.wav, dtype="float32")
    if rate != 16000 or audio.ndim != 1 or len(audio) < 192000:
        raise ValueError("Supply mono 16 kHz speech with at least 12 seconds")
    cfg = PipelineConfig(
        prequant_artifact=args.artifact,
        sortformer_nemo=args.diarizer,
        threads=args.threads,
        blank_bias=0.5,
    )
    pipe = Pipeline(cfg)
    assert pipe.streamer.streaming_cfg.valid_out_len == 10
    assert pipe.diarizer.n_slots == 8
    assert pipe.diarizer.algorithmic_latency_s == 0.8
    assert cfg.max_speakers == 4
    engine = RealStreamingEngine(
        RealEngineConfig(pipeline=cfg, max_sortformer_sessions=2, max_asr_rows=8), pipeline=pipe
    )
    began = time.monotonic()
    events = {}
    durations = {}
    try:
        streams = {
            "meeting_a": np.resize(audio, 120 * 16000 + 173),
            "meeting_b": np.resize(audio[::-1].copy(), 121 * 16000 + 79),
        }
        # Different PCM and lengths detect per-session state/flush assumptions.
        for sid, signal in streams.items():
            engine.open(Session(sid, sid, Mode.MT, 4))
            events[sid] = []
            durations[sid] = len(signal) / rate
        for start in range(0, max(map(len, streams.values())), 5120):
            work = []
            for sid, signal in streams.items():
                if start < len(signal):
                    end = min(start + 5120, len(signal))
                    work.append(AudioWork(sid, signal[start:end], final=end == len(signal)))
            result = engine.process(work)
            for sid, emitted in result.items():
                events[sid].extend(emitted)
        for sid in streams:
            complete = [e for e in events[sid] if e.kind == "completed"]
            assert len(complete) == 1, sid
            assert abs(complete[0].payload["audio_seconds"] - durations[sid]) < 1e-8
        engine.close()

        engine = RealStreamingEngine(
            RealEngineConfig(pipeline=cfg, max_sortformer_sessions=1, max_asr_rows=2), pipeline=pipe
        )
        session = Session("target", "target", Mode.TS, 1)
        engine.open(session)
        engine.enroll(session, audio[:192000])
        target = np.concatenate([audio[:192000], np.zeros(173, dtype=np.float32)])
        events["target"] = []
        for start in range(0, len(target), 5120):
            end = min(start + 5120, len(target))
            events["target"].extend(
                engine.process([AudioWork("target", target[start:end], final=end == len(target))])[
                    "target"
                ]
            )
        assert sum(e.kind == "completed" for e in events["target"]) == 1
        for state in engine.sessions.values():
            ring = state.probabilities
            assert np.isfinite(ring.slice(ring.start, ring.end)).all()
    finally:
        engine.close()
    result = {
        "passed": True,
        "asr_artifact": str(Path(args.artifact).resolve()),
        "diarizer": str(Path(args.diarizer).resolve()),
        "asr_context": cfg.att_context,
        "blank_bias": cfg.blank_bias,
        "require_artifact_hashes": cfg.require_artifact_hashes,
        "asr_valid_out_len": 10,
        "n3_slots": 8,
        "served_speaker_cap": cfg.max_speakers,
        "diarizer_buffer_seconds": pipe.diarizer.algorithmic_latency_s,
        "mt_input_seconds": durations,
        "ts_enrollment_seconds": 12,
        "event_counts": {sid: len(value) for sid, value in events.items()},
        "wall_seconds": time.monotonic() - began,
        "scope": (
            "Execution smoke only; repeated/reversed audio, legacy artifact permitted; "
            "no cpWER/capacity claim."
        ),
    }
    Path(args.output).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
