from collections import OrderedDict
import json
import logging
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from dicon_serve.service.app import create_app
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.protocol import Mode, SessionCreate
from dicon_serve.service.scheduler import Scheduler
from dicon_serve.service import server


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
    scheduler, _, session = _create(tmp_path, SessionCreate(mode=Mode.MT,
                                                              store_content=store_content))
    scheduler._emit(session, "completed", {"reason": "completed"})
    scheduler._content_recorder.shutdown()
    assert not list(tmp_path.iterdir())


def test_true_store_content_clamps_retention_and_writes_cancelled_manifest(tmp_path, caplog):
    scheduler, engine, session = _create(
        tmp_path, SessionCreate(mode=Mode.MT, store_content=True, retention_seconds=999999),
    )
    assert session.content_retention_seconds == 604800
    assert any(record.message == "content.retention_clamped" for record in caplog.records)
    scheduler._cancel(OrderedDict([(session.session_id, session)]), engine,
                      session.session_id, "websocket disconnect")
    scheduler._content_recorder.shutdown()
    assert (tmp_path / session.session_id / "manifest.json").exists()
    assert "\"reason\":\"cancelled\"" in (tmp_path / session.session_id / "manifest.json").read_text()


@pytest.mark.parametrize("retention", [0, -1])
def test_non_positive_retention_disables_content(tmp_path, retention):
    scheduler, _, session = _create(tmp_path, SessionCreate(mode=Mode.MT,
                                                              store_content=True,
                                                              retention_seconds=retention))
    assert not session.store_content
    scheduler._content_recorder.shutdown()
    assert not list(tmp_path.iterdir())


def test_disabled_worker_refuses_http_content_request_without_creating_session():
    app = create_app(EchoEngine, ServiceConfig(
        batch_wait_ms=1, drain_timeout_seconds=.01))
    with TestClient(app) as client:
        before = client.portal.call(app.state.scheduler.stats)["active_sessions"]
        response = client.post("/v1/sessions", json={
            "mode": "mt_asr", "store_content": True,
        })
        after = client.portal.call(app.state.scheduler.stats)["active_sessions"]

    assert response.status_code == 400
    assert response.json()["error"] == {
        "code": "validation",
        "message": "content retention is not enabled on this worker",
        "retryable": False,
    }
    assert after == before
    assert "dicon_content_unavailable_rejections_total 1.0" in (
        app.state.scheduler.metrics.render())


def test_disabled_worker_refuses_websocket_content_request():
    app = create_app(EchoEngine, ServiceConfig(
        batch_wait_ms=1, drain_timeout_seconds=.01))
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect(
                    "/v1/stream", subprotocols=["dicon.v1"]) as websocket:
                websocket.send_json({
                    "type": "session.create", "mode": "mt_asr", "store_content": True,
                })
                error = websocket.receive_json()
                assert error["type"] == "error"
                assert error["code"] == "validation"
                assert error["retryable"] is False
                websocket.receive_json()
    assert excinfo.value.code == 4400


@pytest.mark.parametrize("store_content", [None, False])
def test_disabled_worker_accepts_absent_or_false_content_request(store_content):
    app = create_app(EchoEngine, ServiceConfig(
        batch_wait_ms=1, drain_timeout_seconds=.01))
    with TestClient(app) as client:
        request = {"mode": "mt_asr"}
        if store_content is not None:
            request["store_content"] = store_content
        response = client.post("/v1/sessions", json=request)

    assert response.status_code == 200


def test_spool_configuration_without_recorder_is_visible_at_startup(
        monkeypatch, caplog):
    monkeypatch.setenv("DICON_PREQUANT_ARTIFACT", "configured-artifact")
    monkeypatch.setenv("DICON_CONTENT_SPOOL", "configured-spool")
    monkeypatch.setattr(server, "create_app", Mock(return_value=object()))

    with caplog.at_level(logging.WARNING, logger="dicon_serve.server"):
        server.build_app_from_env()

    record = next(record for record in caplog.records
                  if record.message == "content.spool_configured_but_disabled")
    assert record.fields["spool_configured"] is True
    assert "#46" in record.fields["detail"]
    assert "#47" in record.fields["detail"]
    # The warning reports THAT a spool is configured, never WHICH one. An
    # environment value must never reach a log line.
    assert "configured-spool" not in json.dumps(record.fields)
