"""Recorded content lands under the owner its verified key record names (#103)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from dicon_serve.service.app import create_app
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.content_ship import ship_once
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.keystore import FileKeyStore

PLAYGROUND_SCOPES = ("asr", "mode_mt", "speakers_2", "store_content", "surface_playground")


class RecordingUploader:
    def __init__(self):
        self.names = []

    def put(self, name, data):
        self.names.append(name)


def _record_one_session(tmp_path, name, scopes, project_id):
    async def prepare():
        store = FileKeyStore(tmp_path / f"{name}-keys.json", track_last_used=False)
        return store, await store.issue(label=name, scopes=scopes, project_id=project_id)

    store, issued = asyncio.run(prepare())
    spool = tmp_path / f"{name}-spool"
    app = create_app(
        EchoEngine,
        ServiceConfig(batch_wait_ms=1, drain_timeout_seconds=0.01, content_spool_path=str(spool)),
        store,
    )
    with TestClient(app) as client:
        response = client.post(
            "/v1/sessions",
            json={
                "mode": "mt_asr",
                "expected_num_speakers": 2,
                "store_content": True,
                "retention_seconds": 2592000,
            },
            headers={"Authorization": "Bearer " + issued.token},
        )
        assert response.status_code == 200
        session_id = response.json()["session_id"]
        client.portal.call(app.state.scheduler.cancel, session_id)
    # Leaving the client shuts the scheduler down, which drains the recorder.
    manifest = json.loads((spool / session_id / "manifest.json").read_text())
    uploader = RecordingUploader()
    result = ship_once(
        str(spool),
        uploader,
        prefix="content/v1",
        now=datetime(2026, 9, 15, tzinfo=timezone.utc),
        hostname="host",
        pid=1,
    )
    assert result.shipped == 1
    return issued, session_id, manifest, uploader.names


def test_playground_key_with_project_ships_under_its_key(tmp_path):
    issued, session_id, manifest, names = _record_one_session(
        tmp_path, "playground", PLAYGROUND_SCOPES, "playground-project"
    )
    assert manifest["surface"] == "playground"
    # Usage attribution is kept; it just does not decide the storage owner.
    assert manifest["project_id"] == "playground-project"
    assert manifest["key_id"] == issued.record.key_id
    assert {name.rsplit("/", 1)[0] for name in names} == {
        f"content/v1/30d/{issued.record.key_id}/{session_id}"
    }


def test_api_key_ships_under_its_project(tmp_path):
    scopes = tuple(scope for scope in PLAYGROUND_SCOPES if scope != "surface_playground")
    _, session_id, manifest, names = _record_one_session(tmp_path, "api", scopes, "api-project")
    assert manifest["surface"] == "api"
    assert {name.rsplit("/", 1)[0] for name in names} == {
        f"content/v1/30d/api-project/{session_id}"
    }


def test_client_cannot_select_the_playground_surface(tmp_path):
    async def prepare():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        scopes = tuple(scope for scope in PLAYGROUND_SCOPES if scope != "surface_playground")
        return store, await store.issue(label="api", scopes=scopes, project_id="api-project")

    store, issued = asyncio.run(prepare())
    app = create_app(
        EchoEngine,
        ServiceConfig(
            batch_wait_ms=1, drain_timeout_seconds=0.01, content_spool_path=str(tmp_path / "s")
        ),
        store,
    )
    with TestClient(app) as client:
        response = client.post(
            "/v1/sessions",
            json={"mode": "mt_asr", "expected_num_speakers": 2, "surface": "playground"},
            headers={"Authorization": "Bearer " + issued.token},
        )
    # SessionCreate forbids unknown fields, so a browser cannot name a surface.
    assert response.status_code == 422
