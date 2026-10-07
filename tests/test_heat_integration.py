"""Offline admission and artifact gates; real inference runs only under Slurm."""

import asyncio
import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from dicon_serve.service.app import create_app
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import EchoEngine
from dicon_serve.service.heat_artifact import verify_heat4_artifact
from dicon_serve.service.keystore import FileKeyStore


def config(engine):
    return ServiceConfig(
        asr_engine=engine,
        heat4_artifact="heat4.nemo" if engine == "heat4" else None,
        max_speakers_per_session=8 if engine == "heat4" else 4,
        max_asr_rows=4,
        batch_wait_ms=1,
        drain_timeout_seconds=0.01,
    )


@pytest.mark.parametrize("engine", ["dicon", "heat4"])
@pytest.mark.parametrize("count", [5, 8, "auto"])
def test_engine_gates_http_and_websocket_speaker_counts(engine, count):
    app = create_app(EchoEngine, config(engine))
    accepted = engine == "heat4" or count == "auto"
    with TestClient(app) as client:
        response = client.post(
            "/v1/sessions", json={"mode": "mt_asr", "expected_num_speakers": count}
        )
        assert response.status_code == (200 if accepted else 422)
        if accepted:
            assert client.get("/v1/metadata").json()["limits"]["asr_engine"] == engine
    with (
        TestClient(create_app(EchoEngine, config(engine))) as client,
        client.websocket_connect("/v1/stream", subprotocols=["dicon.v1"]) as ws,
    ):
        ws.send_json({"type": "session.create", "mode": "mt_asr", "expected_num_speakers": count})
        event = ws.receive_json()
        assert event["type"] == ("session.accepted" if accepted else "error")
        if not accepted:
            assert event["code"] == "validation"


@pytest.mark.parametrize(
    "engine,scope,count,accepted",
    [
        ("heat4", "speakers_8", 8, True),
        ("heat4", "speakers_5", 5, True),
        ("heat4", "speakers_5", "auto", False),
        ("heat4", "speakers_08", 2, False),
        ("heat4", "speakers_9", 2, False),
        ("dicon", "speakers_8", 2, False),
    ],
)
def test_engine_gates_entitlements(tmp_path, engine, scope, count, accepted):
    store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
    issued = asyncio.run(store.issue(label="fixture", scopes=("asr", "mode_mt", scope)))
    with TestClient(create_app(EchoEngine, config(engine), store)) as client:
        response = client.post(
            "/v1/sessions",
            json={"mode": "mt_asr", "expected_num_speakers": count},
            headers={"Authorization": "Bearer " + issued.token},
        )
        assert response.status_code == (200 if accepted else 403)


def test_manifest_hash_and_policy_are_required(tmp_path):
    checkpoint = tmp_path / "heat4.nemo"
    checkpoint.write_bytes(b"fixture weights")
    manifest = {
        "arm": "heat4",
        "recognition_streams": 4,
        "routing": "least_recent",
        "attribution_anchor": "span",
        "attribution_lookback_seconds": 1.28,
        "sha256": hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    assert verify_heat4_artifact(str(checkpoint)) == checkpoint
    checkpoint.write_bytes(b"changed weights")
    with pytest.raises(ValueError, match="SHA256"):
        verify_heat4_artifact(str(checkpoint))
    manifest["routing"] = "first_free"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="policy"):
        verify_heat4_artifact(str(checkpoint))


@pytest.mark.parametrize("count", [1, 2])
def test_heat_reserves_four_rows_even_for_small_expected_count(count):
    from dataclasses import replace

    cfg = replace(config("heat4"), max_asr_rows=2)
    with TestClient(create_app(EchoEngine, cfg)) as client:
        response = client.post(
            "/v1/sessions", json={"mode": "mt_asr", "expected_num_speakers": count}
        )
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "overload"


def test_server_wires_explicit_heat_precision_without_default_artifact(monkeypatch):
    from dicon_serve.service import heat_engine, server

    for name in ("DICON_PREQUANT_ARTIFACT", "DICON_MAX_SPEAKERS_PER_SESSION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DICON_ASR_ENGINE", "heat4")
    monkeypatch.setenv("DICON_HEAT4_ARTIFACT", "heat4.nemo")
    monkeypatch.setenv("DICON_HEAT4_PRECISION", "int8")
    monkeypatch.setattr(server, "create_app", lambda factory, cfg, store: (factory(), cfg))
    monkeypatch.setattr(server, "build_key_store_from_env", lambda _: None)
    monkeypatch.setattr(heat_engine, "HeatStreamingEngine", lambda cfg: cfg)
    engine, cfg = server.build_app_from_env()
    assert cfg.max_speakers_per_session == 8
    assert engine.pipeline.quantize_asr
    assert not engine.pipeline.quantize_diar
    assert engine.pipeline.nemo_path == "heat4.nemo"
    assert engine.pipeline.prequant_artifact is None
    assert engine.max_asr_batch_rows == 2


def test_server_defaults_to_one_heat4_int8_session(monkeypatch):
    from dicon_serve.service import heat_engine, server

    for name in (
        "DICON_ASR_ENGINE",
        "DICON_HEAT4_PRECISION",
        "DICON_MAX_SESSIONS",
        "DICON_MAX_ASR_ROWS",
        "DICON_MAX_SPEAKERS_PER_SESSION",
        "DICON_PREQUANT_ARTIFACT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DICON_HEAT4_ARTIFACT", "heat4.nemo")
    monkeypatch.setattr(server, "create_app", lambda factory, cfg, store: (factory(), cfg))
    monkeypatch.setattr(server, "build_key_store_from_env", lambda _: None)
    monkeypatch.setattr(heat_engine, "HeatStreamingEngine", lambda cfg: cfg)
    engine, cfg = server.build_app_from_env()
    assert (cfg.asr_engine, cfg.heat4_precision) == ("heat4", "int8")
    assert (cfg.max_sessions, cfg.max_asr_rows, cfg.max_speakers_per_session) == (1, 4, 8)
    assert engine.pipeline.quantize_asr and not engine.pipeline.quantize_diar
    # Owner, 2026-09-28: HEAT4's N3 FIFO is 192 frames; with chunk 6 (2026-10-07)
    # the update period is the 198-frame clamp.
    assert (engine.pipeline.diar_fifo_len, engine.pipeline.diar_spkcache_update_period) == (
        192,
        198,
    )
    assert engine.pipeline.diar_spkcache_len == 264


def test_prequantized_artifact_must_carry_the_heat4_policy(tmp_path):
    from dicon_serve.service.heat_artifact import HEAT4_POLICY, verify_heat4_prequant

    manifest = {"format": "dicon-serve-dynamic-int8", "heat4": dict(HEAT4_POLICY)}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    assert verify_heat4_prequant(str(tmp_path)) == tmp_path
    # An ordinary DiCoN int8 artifact has no HEAT4 policy and must not load as one.
    del manifest["heat4"]
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="policy"):
        verify_heat4_prequant(str(tmp_path))
    manifest.update(format="nemo", heat4=dict(HEAT4_POLICY))
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="pre-quantized"):
        verify_heat4_prequant(str(tmp_path))


@pytest.mark.parametrize("precision", ["int8", "fp32"])
def test_server_loads_a_heat4_directory_as_prequantized_int8(monkeypatch, precision):
    from dicon_serve.service import heat_engine, server

    for name in ("DICON_ASR_ENGINE", "DICON_PREQUANT_ARTIFACT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DICON_HEAT4_ARTIFACT", "/models/heat4_int8")
    monkeypatch.setenv("DICON_HEAT4_PRECISION", precision)
    monkeypatch.setattr(server, "create_app", lambda factory, cfg, store: (factory(), cfg))
    monkeypatch.setattr(server, "build_key_store_from_env", lambda _: None)
    monkeypatch.setattr(heat_engine, "HeatStreamingEngine", lambda cfg: cfg)
    if precision == "fp32":
        with pytest.raises(ValueError, match="int8 only"):
            server.build_app_from_env()
        return
    engine, _ = server.build_app_from_env()
    assert engine.pipeline.prequant_artifact == "/models/heat4_int8"
    assert engine.pipeline.nemo_path is None
    assert not engine.pipeline.quantize_asr and engine.pipeline.require_artifact_hashes


def _build_heat4_from_env(monkeypatch, **env):
    from dicon_serve.service import heat_engine, server

    for name in (
        "DICON_ASR_ENGINE",
        "DICON_MAX_SESSIONS",
        "DICON_WORKERS_PER_VM",
        "DICON_HOST_SLOT_DIR",
        "DICON_HOST_MAX_SESSIONS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DICON_HEAT4_ARTIFACT", "heat4.nemo")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(server, "create_app", lambda factory, cfg, store: (factory(), cfg))
    monkeypatch.setattr(server, "build_key_store_from_env", lambda _: None)
    monkeypatch.setattr(heat_engine, "HeatStreamingEngine", lambda cfg: cfg)
    return server.build_app_from_env()[1]


@pytest.mark.parametrize(
    "env",
    [
        {"DICON_MAX_SESSIONS": "2"},
        {"DICON_WORKERS_PER_VM": "2", "DICON_THREADS": "16"},
        {"DICON_WORKERS_PER_VM": "3", "DICON_THREADS": "4"},
    ],
)
def test_heat4_refuses_more_than_one_session_per_worker_or_oversized_workers(monkeypatch, env):
    with pytest.raises(ValueError, match="one session per worker"):
        _build_heat4_from_env(monkeypatch, **env)


def test_heat4_two_eight_core_workers_share_a_two_session_host_budget(monkeypatch, tmp_path):
    cfg = _build_heat4_from_env(
        monkeypatch,
        DICON_WORKERS_PER_VM="2",
        DICON_THREADS="8",
        DICON_HOST_SLOT_DIR=str(tmp_path),
        DICON_HOST_MAX_SESSIONS="3",
    )
    assert (cfg.max_sessions, cfg.host_max_sessions) == (1, 2)


def test_heat4_holds_one_session_on_the_shared_host_slots(monkeypatch, tmp_path):
    # A stale host ceiling must not widen the HEAT4 budget either.
    cfg = _build_heat4_from_env(
        monkeypatch,
        DICON_WORKERS_PER_VM="1",
        DICON_HOST_SLOT_DIR=str(tmp_path),
        DICON_HOST_MAX_SESSIONS="3",
    )
    assert (cfg.max_sessions, cfg.host_max_sessions) == (1, 1)
    assert cfg.host_slot_dir == str(tmp_path)
