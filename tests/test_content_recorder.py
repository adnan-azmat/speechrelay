import json
import queue
import threading

import numpy as np

from dicon_serve.service.content import ContentRecorder
from dicon_serve.service.metrics import Metrics
from dicon_serve.service.protocol import Mode
from dicon_serve.service.scheduler import _pcm_to_float
from dicon_serve.service.session import Session


def _session() -> Session:
    return Session(
        "session", "request", Mode.MT, "auto", store_content=True, content_retention_seconds=60
    )


def test_none_spool_is_inert(tmp_path):
    recorder = ContentRecorder(None, Metrics())
    session = _session()
    recorder.open(session, sample_rate=16000)
    recorder.audio(session, b"pcm")
    recorder.transcript(session, {"text": "final"})
    recorder.close(session, sample_rate=16000, reason="completed")
    recorder.shutdown()
    assert recorder._thread is None
    assert not list(tmp_path.iterdir())


def test_recorder_writes_bit_exact_pcm_transcript_and_manifest_last(tmp_path):
    recorder = ContentRecorder(str(tmp_path), Metrics())
    session = _session()
    incoming = np.array([-32768, -1, 0, 1, 32767], dtype="<i2").tobytes()
    session.audio_samples = 20
    session.queued_audio_samples = 4
    written = threading.Event()
    original_write = recorder._write
    transcript_writes = 0

    def write_and_signal(record):
        nonlocal transcript_writes
        original_write(record)
        if record[0] == "transcript":
            transcript_writes += 1
            # Track the last asserted record: first-record signalling flakes on loaded builders.
            if transcript_writes == 2:
                written.set()

    recorder._write = write_and_signal
    recorder.open(session, sample_rate=8)
    recorder.audio(session, _pcm_to_float(incoming))
    recorder.transcript(session, {"type": "transcript.final", "text": "one"})
    recorder.transcript(session, {"type": "transcript.final", "text": "two"})
    assert written.wait(1)
    directory = tmp_path / session.session_id
    assert (directory / "audio.pcm").read_bytes() == incoming
    assert len((directory / "transcript.jsonl").read_text().splitlines()) == 2
    assert not (directory / "manifest.json").exists()
    recorder.close(session, sample_rate=8, reason="completed")
    recorder.shutdown()
    manifest = json.loads((directory / "manifest.json").read_text())
    assert manifest["audio_bytes"] == len(incoming)
    assert manifest["transcript_lines"] == 2
    assert manifest["audio_seconds"] == 2.0


def test_full_queue_drops_without_raising(tmp_path):
    metrics = Metrics()
    recorder = ContentRecorder(str(tmp_path), metrics)
    original_queue = recorder._queue
    full = queue.Queue(maxsize=1)
    full.put(object())
    recorder._queue = full
    recorder.audio(_session(), b"pcm")
    assert "dicon_content_records_dropped_total 1.0" in metrics.render()
    original_queue.put(object())
    # Restore a queue that can receive the shutdown sentinel; the daemon's
    # unexpected item is intentionally handled as a dropped failed write.
    recorder._queue = original_queue
    recorder.shutdown()
