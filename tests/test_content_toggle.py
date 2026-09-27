import json
import logging
from collections import OrderedDict
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from dicon_serve.service import server
from dicon_serve.service.app import create_app
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.content_ship import TIERS
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.protocol import (
    RETENTION_TIERS_SECONDS,
    FinalTranscript,
    Mode,
    SessionCreate,
)
from dicon_serve.service.scheduler import Scheduler


def _create(tmp_path, request, **config):
    scheduler = Scheduler(Mock, ServiceConfig(content_spool_path=str(tmp_path), **config))
    engine = Mock()
    engine.open.return_value = None
    engine.metrics.return_value = {}
    sessions = OrderedDict()
    accepted = scheduler._create(sessions, engine, request)
    return scheduler, engine, sessions[accepted.session_id]


@pytest.mark.parametrize("store_content", [None, False])
def test_absent_or_false_store_content_writes_nothing(tmp_path, store_content):
    scheduler, _, session = _create(
        tmp_path, SessionCreate(mode=Mode.MT, store_content=store_content)
    )
    scheduler._emit(session, "completed", {"reason": "completed"})
    scheduler._content_recorder.shutdown()
    assert not list(tmp_path.iterdir())


def test_true_store_content_clamps_retention_and_writes_cancelled_manifest(tmp_path, caplog):
    scheduler, engine, session = _create(
        tmp_path,
        SessionCreate(mode=Mode.MT, store_content=True, retention_seconds=7776000),
        content_max_retention_seconds=2592000,
    )
    assert session.content_retention_seconds == 2592000
    assert any(record.message == "content.retention_clamped" for record in caplog.records)
    scheduler._cancel(
        OrderedDict([(session.session_id, session)]),
        engine,
        session.session_id,
        "websocket disconnect",
    )
    scheduler._content_recorder.shutdown()
    assert (tmp_path / session.session_id / "manifest.json").exists()
    assert '"reason":"cancelled"' in (tmp_path / session.session_id / "manifest.json").read_text()


@pytest.mark.parametrize("retention", [0, -1])
def test_non_positive_retention_disables_content(tmp_path, retention):
    scheduler, _, session = _create(
        tmp_path, SessionCreate(mode=Mode.MT, store_content=True, retention_seconds=retention)
    )
    assert not session.store_content
    scheduler._content_recorder.shutdown()
    assert not list(tmp_path.iterdir())


def test_retention_tiers_match_the_lifecycle_tiers():
    assert set(RETENTION_TIERS_SECONDS) == set(TIERS)


def test_unlisted_retention_is_refused_before_a_session_exists(tmp_path):
    app = create_app(
        EchoEngine,
        ServiceConfig(
            batch_wait_ms=1, drain_timeout_seconds=0.01, content_spool_path=str(tmp_path)
        ),
    )
    with TestClient(app) as client:
        response = client.post(
            "/v1/sessions",
            json={"mode": "mt_asr", "store_content": True, "retention_seconds": 12345},
        )
        active = client.portal.call(app.state.scheduler.stats)["active_sessions"]

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation"
    assert active == 0


def test_disabled_worker_refuses_http_content_request_without_creating_session():
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01))
    with TestClient(app) as client:
        before = client.portal.call(app.state.scheduler.stats)["active_sessions"]
        response = client.post(
            "/v1/sessions",
            json={
                "mode": "mt_asr",
                "store_content": True,
            },
        )
        after = client.portal.call(app.state.scheduler.stats)["active_sessions"]

    assert response.status_code == 400
    assert response.json()["error"] == {
        "code": "validation",
        "message": "content retention is not enabled on this worker",
        "retryable": False,
    }
    assert after == before
    assert "dicon_content_unavailable_rejections_total 1.0" in (
        app.state.scheduler.metrics.render()
    )


def test_disabled_worker_refuses_websocket_content_request():
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01))
    with (
        TestClient(app) as client,
        pytest.raises(WebSocketDisconnect) as excinfo,
        client.websocket_connect("/v1/stream", subprotocols=["dicon.v1"]) as websocket,
    ):
        websocket.send_json(
            {
                "type": "session.create",
                "mode": "mt_asr",
                "store_content": True,
            }
        )
        error = websocket.receive_json()
        assert error["type"] == "error"
        assert error["code"] == "validation"
        assert error["retryable"] is False
        websocket.receive_json()
    assert excinfo.value.code == 4400


@pytest.mark.parametrize("store_content", [None, False])
def test_disabled_worker_accepts_absent_or_false_content_request(store_content):
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01))
    with TestClient(app) as client:
        request = {"mode": "mt_asr"}
        if store_content is not None:
            request["store_content"] = store_content
        response = client.post("/v1/sessions", json=request)

    assert response.status_code == 200


def test_configured_spool_reaches_service_config_without_logging_its_value(monkeypatch, caplog):
    monkeypatch.setenv("DICON_ASR_ENGINE", "dicon")
    monkeypatch.setenv("DICON_PREQUANT_ARTIFACT", "configured-artifact")
    monkeypatch.setenv("DICON_CONTENT_SPOOL", "configured-spool")
    create = Mock(return_value=object())
    monkeypatch.setattr(server, "create_app", create)

    with caplog.at_level(logging.WARNING, logger="dicon_serve.server"):
        server.build_app_from_env()

    assert create.call_args.args[1].content_spool_path == "configured-spool"
    # An environment value must never reach a log line.
    assert all(
        "configured-spool" not in record.getMessage()
        and "configured-spool" not in json.dumps(getattr(record, "fields", {}))
        for record in caplog.records
    )


def test_configured_spool_still_writes_nothing_without_store_content(tmp_path):
    # A configured spool alone must not start recording anyone's audio.
    scheduler, _, session = _create(tmp_path, SessionCreate(mode=Mode.MT))
    scheduler._emit(session, "completed", {"reason": "completed"})
    scheduler._content_recorder.shutdown()
    assert not list(tmp_path.iterdir())


def test_stored_transcript_lines_are_complete_wire_events(tmp_path):
    # The control plane's download reads the stored line's `type`; recording the
    # bare payload left it with no discriminator and exported empty text (#102).
    scheduler, _, session = _create(tmp_path, SessionCreate(mode=Mode.MT, store_content=True))
    payload = {"speaker": "speaker_0", "text": "hello", "start_s": 0.0, "end_s": 0.5}
    scheduler._emit(session, "final", payload)
    scheduler._content_recorder.shutdown()
    lines = (tmp_path / session.session_id / "transcript.jsonl").read_text().splitlines()
    event = FinalTranscript.model_validate_json(lines[0])
    assert event.type == "transcript.final"
    assert (event.session_id, event.request_id) == (session.session_id, session.request_id)
    assert (event.speaker, event.text) == ("speaker_0", "hello")
