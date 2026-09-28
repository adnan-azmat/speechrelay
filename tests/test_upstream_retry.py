"""A full worker refuses a retryable upgrade with 503 so nginx tries another (#82)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from dicon_serve.service.app import UPSTREAM_RETRY_HEADER, create_app
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import EchoEngine

_CREATE = {"type": "session.create", "mode": "mt_asr", "expected_num_speakers": 1}


def _app():
    config = ServiceConfig(
        max_sessions=1, max_sortformer_sessions=1, max_asr_rows=4, batch_wait_ms=1
    )
    return create_app(EchoEngine, config)


def _open(client: TestClient, *, retryable: bool):
    headers = {UPSTREAM_RETRY_HEADER: "1"} if retryable else {}
    return client.websocket_connect("/v1/stream", subprotocols=["dicon.v1"], headers=headers)


def test_a_full_worker_refuses_a_retryable_upgrade_with_503():
    with TestClient(_app()) as client, _open(client, retryable=True) as first:
        first.send_json(_CREATE)
        assert first.receive_json()["type"] == "session.accepted"
        with pytest.raises(WebSocketDenialResponse) as denied, _open(client, retryable=True):
            pass
        assert denied.value.status_code == 503
        assert denied.value.json()["error"] == {
            "code": "overload",
            "message": "active-session limit reached",
            "retryable": True,
        }
        # The ingress's last try is unmarked: the client gets today's frame.
        with _open(client, retryable=False) as last:
            last.send_json(_CREATE)
            assert last.receive_json()["code"] == "overload"
        assert "dicon_upstream_retry_refusals_total 1.0" in client.get("/metrics").text
