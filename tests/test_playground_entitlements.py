"""Entitlement and session-owner checks with the deterministic echo worker."""

from __future__ import annotations

import asyncio
import io
import logging

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from dicon_serve.service.app import create_app
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.keystore import FileKeyStore


def _issue_keys(tmp_path):
    async def prepare():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        restricted = await store.issue(label="restricted", scopes=("asr", "mode_mt", "speakers_2"))
        plain = await store.issue(label="plain", scopes=("asr",))
        legacy = await store.issue(label="legacy")
        other = await store.issue(label="other", scopes=("asr",))
        return store, restricted, plain, legacy, other

    return asyncio.run(prepare())


def _headers(issued):
    return {"Authorization": "Bearer " + issued.token}


def _wav() -> bytes:
    payload = io.BytesIO()
    sf.write(payload, np.zeros(1600, dtype=np.float32), 16_000, format="WAV")
    return payload.getvalue()


def test_scoped_key_enforces_mode_speaker_and_retention_entitlements(tmp_path):
    store, restricted, _, _, _ = _issue_keys(tmp_path)
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01), store)
    headers = _headers(restricted)
    with TestClient(app) as client:
        for request, message in (
            ({"mode": "ts_asr"}, "token is not entitled to this mode"),
            (
                {"mode": "mt_asr", "expected_num_speakers": 4},
                "token is not entitled to this speaker count",
            ),
            (
                {"mode": "mt_asr", "expected_num_speakers": "auto"},
                "token is not entitled to this speaker count",
            ),
            # expected_num_speakers is pinned to 2 here on purpose. It defaults
            # to "auto", which counts as 4, so without the pin this case is
            # refused by the SPEAKER branch and would still pass with the
            # store_content check deleted entirely.
            (
                {"mode": "mt_asr", "expected_num_speakers": 2, "store_content": True},
                "token is not entitled to content retention",
            ),
        ):
            response = client.post("/v1/sessions", json=request, headers=headers)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "forbidden"
            assert response.json()["error"]["message"] == message
        accepted = client.post(
            "/v1/sessions",
            json={
                "mode": "mt_asr",
                "expected_num_speakers": 2,
            },
            headers=headers,
        )
        assert accepted.status_code == 200
        assert "entitlement_rejections" in app.state.scheduler.metrics.render()


def test_websocket_creation_reports_forbidden_entitlement_handshake(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="dicon_serve.transport")
    store, restricted, _, _, _ = _issue_keys(tmp_path)
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01), store)
    with TestClient(app) as client:
        with (
            pytest.raises(WebSocketDisconnect) as excinfo,
            client.websocket_connect(
                "/v1/stream", subprotocols=["dicon.v1"], headers=_headers(restricted)
            ) as websocket,
        ):
            websocket.send_json({"type": "session.create", "mode": "ts_asr"})
            error = websocket.receive_json()
            assert error["code"] == "forbidden"
            assert error["retryable"] is False
            websocket.receive_json()
        assert excinfo.value.code == 4400
    # The refusal is logged with its code and without the key (#240).
    [refused] = [r for r in caplog.records if r.getMessage() == "websocket.refused"]
    assert refused.fields == {"stage": "create", "code": "forbidden", "retryable": False}
    assert restricted.record.key_id not in caplog.text


def test_mode_and_speakerless_scopes_and_unscoped_keys_remain_unrestricted(tmp_path):
    store, _, plain, legacy, _ = _issue_keys(tmp_path)
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01), store)
    with TestClient(app) as client:
        assert (
            client.post(
                "/v1/sessions", json={"mode": "ts_asr"}, headers=_headers(plain)
            ).status_code
            == 200
        )
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01), store)
    with TestClient(app) as client:
        assert (
            client.post(
                "/v1/sessions",
                json={
                    "mode": "mt_asr",
                    "expected_num_speakers": 4,
                },
                headers=_headers(plain),
            ).status_code
            == 200
        )
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01), store)
    with TestClient(app) as client:
        assert (
            client.post(
                "/v1/sessions", json={"mode": "ts_asr"}, headers=_headers(legacy)
            ).status_code
            == 200
        )


def test_unscoped_key_refuses_content_retention_but_keeps_legacy_capabilities(tmp_path):
    store, _, _, legacy, _ = _issue_keys(tmp_path)
    config = ServiceConfig(
        batch_wait_ms=1, drain_timeout_seconds=0.01, content_spool_path=str(tmp_path / "spool")
    )
    app = create_app(EchoEngine, config, store)
    with TestClient(app) as client:
        response = client.post(
            "/v1/sessions",
            json={"mode": "mt_asr", "expected_num_speakers": 2, "store_content": True},
            headers=_headers(legacy),
        )
        assert response.status_code == 403
        assert response.json()["error"]["message"] == "token is not entitled to content retention"
    app = create_app(EchoEngine, config, store)
    with TestClient(app) as client:
        response = client.post(
            "/v1/sessions",
            json={"mode": "mt_asr", "expected_num_speakers": 2},
            headers=_headers(legacy),
        )
        assert response.status_code == 200


@pytest.mark.parametrize("configured", [False, True])
def test_operational_principals_are_unaffected_on_creation_paths(configured):
    config = ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01)
    headers = {}
    if configured:
        credential = "Bearer " + "x" * 16
        config = ServiceConfig(auth_header=credential, batch_wait_ms=1, drain_timeout_seconds=0.01)
        headers = {"Authorization": credential}
    app = create_app(EchoEngine, config)
    with TestClient(app) as client:
        assert (
            client.post("/v1/sessions", json={"mode": "mt_asr"}, headers=headers).status_code == 200
        )
        with client.websocket_connect(
            "/v1/stream", subprotocols=["dicon.v1"], headers=headers
        ) as websocket:
            websocket.send_json({"type": "session.create", "mode": "mt_asr"})
            assert websocket.receive_json()["type"] == "session.accepted"
        response = client.post(
            "/v1/transcriptions?mode=mt_asr",
            content=_wav(),
            headers={**headers, "Content-Type": "audio/wav"},
        )
        assert response.status_code == 200


def test_file_transcription_path_enforces_entitlements_too(tmp_path):
    """The third creation transport: policy must not hold only on the two others."""
    store, restricted, _, _, _ = _issue_keys(tmp_path)
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01), store)
    headers = {**_headers(restricted), "Content-Type": "audio/wav"}
    with TestClient(app) as client:
        response = client.post(
            "/v1/transcriptions?mode=mt_asr&expected_num_speakers=4",
            content=_wav(),
            headers=headers,
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"
        allowed = client.post(
            "/v1/transcriptions?mode=mt_asr&expected_num_speakers=2",
            content=_wav(),
            headers=headers,
        )
        assert allowed.status_code == 200


def test_malformed_speaker_entitlement_fails_closed(tmp_path):
    """An issuance typo must narrow the grant, never silently widen it."""

    async def prepare():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        return store, await store.issue(label="typo", scopes=("asr", "mode_mt", "speakers_10"))

    store, typo = asyncio.run(prepare())
    app = create_app(EchoEngine, ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01), store)
    with TestClient(app) as client:
        response = client.post(
            "/v1/sessions",
            json={
                "mode": "mt_asr",
                "expected_num_speakers": 4,
            },
            headers=_headers(typo),
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"


def test_store_content_scope_grants_what_its_absence_refuses(tmp_path):
    """The positive half of the retention entitlement, on a recording worker."""

    async def prepare():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        return store, await store.issue(
            label="retain", scopes=("asr", "mode_mt", "speakers_2", "store_content")
        )

    store, retain = asyncio.run(prepare())
    app = create_app(
        EchoEngine,
        ServiceConfig(
            batch_wait_ms=1, drain_timeout_seconds=0.01, content_spool_path=str(tmp_path / "spool")
        ),
        store,
    )
    with TestClient(app) as client:
        response = client.post(
            "/v1/sessions",
            json={
                "mode": "mt_asr",
                "expected_num_speakers": 2,
                "store_content": True,
            },
            headers=_headers(retain),
        )
        assert response.status_code == 200


def _close_for(client, url, headers):
    with (
        pytest.raises(WebSocketDisconnect) as excinfo,
        client.websocket_connect(url, subprotocols=["dicon.v1"], headers=headers) as websocket,
    ):
        websocket.receive_json()
        websocket.receive_json()
    return excinfo.value.code, excinfo.value.reason


def test_session_owner_cannot_be_replaced_or_resumed_by_another_key(tmp_path):
    store, _, first, _, second = _issue_keys(tmp_path)
    app = create_app(
        EchoEngine,
        ServiceConfig(
            batch_wait_ms=1,
            resume_enabled=True,
            resume_buffer_events=16,
            resume_grace_seconds=30,
            drain_timeout_seconds=0.01,
        ),
        store,
    )
    first_headers = _headers(first)
    second_headers = _headers(second)
    with TestClient(app) as client:
        accepted = client.post(
            "/v1/sessions", json={"mode": "mt_asr"}, headers=first_headers
        ).json()
        unknown = _close_for(client, "/v1/sessions/missing/stream", second_headers)
        denied = _close_for(client, accepted["websocket_url"], second_headers)
        assert denied == unknown == (4409, "unknown or already connected session")
        unknown_resume = _close_for(
            client, "/v1/sessions/missing/stream?last_seq=0", second_headers
        )
        denied_resume = _close_for(
            client, accepted["websocket_url"] + "?last_seq=0", second_headers
        )
        assert denied_resume[0] == unknown_resume[0] == 4404
        assert "cannot be resumed: unknown" in denied_resume[1]
        with client.websocket_connect(
            accepted["websocket_url"], subprotocols=["dicon.v1"], headers=first_headers
        ) as websocket:
            websocket.send_json({"type": "stream.start"})
            assert websocket.receive_json()["state"] == "streaming"
        assert "session_ownership_rejections" in app.state.scheduler.metrics.render()
