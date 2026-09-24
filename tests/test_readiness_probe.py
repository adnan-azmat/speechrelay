import importlib.util
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.requires_repo_checkout


@pytest.fixture
def probe():
    path = Path(__file__).resolve().parents[1] / "scripts" / "readiness_probe.py"
    spec = importlib.util.spec_from_file_location("readiness_probe", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fake(probe, *, fleet: str, worker: int, schema: str = "level"):
    def fetch(url, timeout):
        if url == probe.CONTROL_HEALTH:
            return 200, json.dumps({"status": "ok", "schema": {"state": schema}}).encode()
        if url == probe.FLEET_STATUS:
            return 200, json.dumps({"fleet": fleet}).encode()
        if url == probe.WORKER_READY:
            return worker, b""
        return 200, b""

    return fetch


def failed(results):
    return [r["check"] for r in results if not r["ok"]]


def test_a_closed_window_expects_the_fleet_down(probe):
    assert failed(probe.evaluate("closed", fake(probe, fleet="down", worker=530))) == []
    # Up outside a declared window is a finding: someone left it running.
    assert failed(probe.evaluate("closed", fake(probe, fleet="up", worker=200))) == [
        "control:fleet",
        "worker:ready",
    ]


def test_an_open_window_needs_the_worker_path_ready(probe):
    assert failed(probe.evaluate("open", fake(probe, fleet="up", worker=200))) == []
    assert failed(probe.evaluate("open", fake(probe, fleet="down", worker=530))) == [
        "control:fleet",
        "worker:ready",
    ]


def test_a_database_behind_the_code_fails_health(probe):
    results = probe.evaluate("closed", fake(probe, fleet="down", worker=530, schema="behind"))
    assert failed(results) == ["control:health"]


def test_alerts_only_after_consecutive_failures(probe, tmp_path):
    state = tmp_path / "probe.json"
    assert [probe.record(state, True) for _ in range(3)] == [1, 2, 3]
    assert probe.record(state, False) == 0
    assert probe.record(state, True) == 1
