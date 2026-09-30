import hashlib
import json
import re
from collections import OrderedDict
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from dicon_serve.service.app import Principal, _enforce_entitlements, _storage_surface
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.engine import EngineEvent
from dicon_serve.service.errors import Forbidden, InvalidRequest
from dicon_serve.service.keystore import KeyRecord
from dicon_serve.service.protocol import (
    Completed,
    ErrorEvent,
    FinalTranscript,
    HeatSessionCreate,
    Mode,
    PartialTranscript,
    QuotaWarning,
    SessionCreate,
    StateEvent,
)
from dicon_serve.service.scheduler import Scheduler

ROOT = Path(__file__).parents[1] / "contracts" / "v1"

# This module reads contracts/v1/, which a shipped image does not contain.
pytestmark = pytest.mark.requires_repo_checkout


def canonical(value):
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()


def validate(schema, value, root=None):
    """Small deterministic validator for the Draft 2020-12 features we publish."""
    root = root or schema
    if "$ref" in schema:
        target = root
        for part in schema["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        return validate(target, value, root)
    if "const" in schema:
        assert value == schema["const"]
    if "enum" in schema:
        assert value in schema["enum"]
    if "anyOf" in schema:
        assert any(_valid(option, value, root) for option in schema["anyOf"])
    if "type" in schema:
        expected = schema["type"]
        types = {
            "object": dict,
            "array": list,
            "string": str,
            "boolean": bool,
            "null": type(None),
            "integer": int,
            "number": (int, float),
        }
        assert isinstance(value, types[expected]) and not (
            expected in {"integer", "number"} and isinstance(value, bool)
        )
    if "pattern" in schema:
        assert re.fullmatch(schema["pattern"], value)
    if "minimum" in schema:
        assert value >= schema["minimum"]
    if "exclusiveMinimum" in schema:
        assert value > schema["exclusiveMinimum"]
    if isinstance(value, dict):
        assert set(schema.get("required", ())) <= set(value)
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            assert set(value) <= set(properties)
        for key, child in properties.items():
            if key in value:
                validate(child, value[key], root)
    if isinstance(value, list) and "items" in schema:
        assert len(value) >= schema.get("minItems", 0)
        for item in value:
            validate(schema["items"], item, root)
    for condition in schema.get("allOf", ()):
        if _valid(condition.get("if", {}), value, root):
            validate(condition.get("then", {}), value, root)
    return None


def _valid(schema, value, root):
    try:
        validate(schema, value, root)
    except AssertionError:
        return False
    return True


def test_fixture_is_canonical_and_versioned_to_this_supplier_revision():
    fixture = ROOT / "speechrelay-contracts.json"
    value = json.loads(fixture.read_text())
    assert fixture.read_bytes() == canonical(value)
    assert value["supplier_revision"] == "c6ebf2b23635ee964022cefa219a51f6d85707f0"
    metadata_path = ROOT / "metadata.json"
    metadata = json.loads(metadata_path.read_text())
    assert metadata["supplier_git_revision"] == value["supplier_revision"]
    assert metadata["fixture_sha256"] == hashlib.sha256(fixture.read_bytes()).hexdigest()


def test_examples_validate_against_runtime_models_and_contract_enums():
    bundle = json.loads((ROOT / "speechrelay-contracts.json").read_text())
    schema = json.loads((ROOT / "speechrelay-contracts.schema.json").read_text())
    validate(schema, bundle)
    examples = bundle["examples"]
    record = examples["token_record"]
    assert set(record) == {field.name for field in KeyRecord.__dataclass_fields__.values()} | {
        "salt",
        "digest",
    }
    models = {
        "session.state": StateEvent,
        "transcript.partial": PartialTranscript,
        "session.completed": Completed,
        "error": ErrorEvent,
        "quota.warning": QuotaWarning,
    }
    for event in examples["session_events"]:
        models[event["type"]].model_validate(event)
    assert {"conflict", "overload", "not_ready"} <= set(
        ErrorEvent.model_fields["code"].annotation.__args__
    )
    assert QuotaWarning.model_fields["type"].default == "quota.warning"


def test_contract_schema_rejects_required_field_and_incompatible_enum_regressions():
    # These two guards are intentionally direct and finite: the fixture's JSON
    # Schema encodes the same constraints without making this fast test depend
    # on an unpinned JSON Schema implementation.
    bundle = json.loads((ROOT / "speechrelay-contracts.json").read_text())
    schema = json.loads((ROOT / "speechrelay-contracts.schema.json").read_text())
    example = bundle["examples"]
    broken = dict(example["token_record"])
    broken.pop("digest")
    bundle["examples"] = dict(example, token_record=broken)
    with pytest.raises(AssertionError):
        validate(schema, bundle)
    bundle = json.loads((ROOT / "speechrelay-contracts.json").read_text())
    invalid_policy = dict(example["playground_entitlement_policy"])
    invalid_policy.pop("issued_scopes")
    bundle["examples"] = dict(example, playground_entitlement_policy=invalid_policy)
    with pytest.raises(AssertionError):
        validate(schema, bundle)
    bundle = json.loads((ROOT / "speechrelay-contracts.json").read_text())
    bad = dict(next(event for event in example["session_events"] if event["type"] == "error"))
    bad["code"] = "incompatible"
    bundle["examples"] = dict(example, session_events=[bad])
    with pytest.raises(AssertionError):
        validate(schema, bundle)
    with pytest.raises(ValidationError):
        ErrorEvent.model_validate(bad)
    bundle = json.loads((ROOT / "speechrelay-contracts.json").read_text())
    invalid_policy = dict(example["playground_entitlement_policy"])
    invalid_policy["allowed_modes"] = ["asr"]
    bundle["examples"] = dict(example, playground_entitlement_policy=invalid_policy)
    with pytest.raises(AssertionError):
        validate(schema, bundle)
    bundle = json.loads((ROOT / "speechrelay-contracts.json").read_text())
    invalid_policy = dict(example["playground_entitlement_policy"])
    invalid_policy["unknown"] = True
    bundle["examples"] = dict(example, playground_entitlement_policy=invalid_policy)
    with pytest.raises(AssertionError):
        validate(schema, bundle)


def test_playground_issued_scopes_are_derived_from_policy():
    policy = json.loads((ROOT / "speechrelay-contracts.json").read_text())["examples"][
        "playground_entitlement_policy"
    ]

    def derived_scopes(value):
        modes = {"mt_asr": "mode_mt", "ts_asr": "mode_ts"}
        scopes = [value["scope"]]
        scopes.extend(modes[mode] for mode in value["allowed_modes"])
        scopes.append(f"speakers_{value['max_expected_speakers']}")
        if value["store_content"]:
            scopes.append("store_content")
        # Every grant this policy issues is a playground grant (#103).
        scopes.append("surface_playground")
        return scopes

    assert policy["issued_scopes"][0] == policy["scope"]
    assert derived_scopes(policy) == policy["issued_scopes"]
    changed_speakers = dict(policy, max_expected_speakers=3)
    assert derived_scopes(changed_speakers) != policy["issued_scopes"]


def test_playground_issued_scopes_are_enforced_by_worker():
    policy = json.loads((ROOT / "speechrelay-contracts.json").read_text())["examples"][
        "playground_entitlement_policy"
    ]

    class Metrics:
        def inc(self, _name):
            pass

    class SchedulerStub:
        metrics = Metrics()
        config = ServiceConfig(asr_engine="heat4", heat4_artifact="heat4.nemo")

    principal = Principal(kind="key", key_id="a" * 16, scopes=tuple(policy["issued_scopes"]))
    scheduler = SchedulerStub()
    _enforce_entitlements(
        principal, HeatSessionCreate(mode=Mode.MT, expected_num_speakers=8), scheduler
    )
    with pytest.raises(InvalidRequest, match="heat4 supports mt_asr only"):
        _enforce_entitlements(
            principal, HeatSessionCreate(mode=Mode.TS, expected_num_speakers=2), scheduler
        )

    class OldEngineStub:
        metrics = Metrics()
        config = ServiceConfig()

    # A worker still on the previous engine must refuse the eight-speaker
    # playground grant outright, never read it as unrestricted.
    with pytest.raises(Forbidden, match="malformed speaker entitlement"):
        _enforce_entitlements(
            principal, SessionCreate(mode=Mode.MT, expected_num_speakers=2), OldEngineStub()
        )
    recording = HeatSessionCreate(mode=Mode.MT, expected_num_speakers=2, store_content=True)
    _enforce_entitlements(principal, recording, scheduler)
    # An account whose retention is Off gets the same grant without
    # store_content, and the worker must then refuse to record.
    off = Principal(
        kind="key",
        key_id="a" * 16,
        scopes=tuple(s for s in policy["issued_scopes"] if s != "store_content"),
    )
    with pytest.raises(Forbidden, match="token is not entitled to content retention"):
        _enforce_entitlements(off, recording, scheduler)


def _recorded_transcript_lines(tmp_path):
    """Replay the pinned source events through the real scheduler and recorder."""
    source = json.loads((ROOT / "speechrelay-contracts.json").read_text())["examples"][
        "stored_transcript_source"
    ]
    scheduler = Scheduler(Mock, ServiceConfig(content_spool_path=str(tmp_path)))
    engine = Mock()
    engine.open.return_value = None
    engine.metrics.return_value = {}
    sessions = OrderedDict()
    accepted = scheduler._create(sessions, engine, SessionCreate(mode=Mode.MT, store_content=True))
    session = sessions[accepted.session_id]
    for event in source:
        # Engine events, private keys and all: the scheduler strips `_` keys
        # from the wire and hands HEAT4's `_word_times` to the turns (#271).
        kind = event["type"].removeprefix("transcript.")
        payload = {k: v for k, v in event.items() if k != "type"}
        scheduler._engine_event(session, EngineEvent(kind, payload))
    scheduler._emit(session, "completed", {"audio_seconds": 3.0, "reason": "end_of_stream"})
    scheduler._content_recorder.shutdown()
    text = (tmp_path / session.session_id / "transcript.jsonl").read_text(encoding="utf-8")
    # Identifiers are random per session; the fixture uses the session_events placeholders.
    return (
        text.replace(session.session_id, "session-1")
        .replace(session.request_id, "request-1")
        .splitlines()
    )


def test_stored_transcript_lines_are_what_the_recorder_writes(tmp_path):
    # Consumers parse these exact lines, so a producer change must fail here
    # before the stored format can drift from the download readers (#102).
    # The play consumer replays the same source through its own turn builder
    # and must arrive at the same turns (#268).
    examples = json.loads((ROOT / "speechrelay-contracts.json").read_text())["examples"]
    pinned = examples["stored_transcript_lines"]
    assert _recorded_transcript_lines(tmp_path) == pinned
    for event in examples["stored_transcript_source"]:
        model = PartialTranscript if event["type"] == "transcript.partial" else FinalTranscript
        wire = {k: v for k, v in event.items() if not k.startswith("_")}
        model.model_validate({**wire, "session_id": "s", "request_id": "r", "seq": 0})
    lines = [json.loads(line) for line in pinned]
    finals = [line for line in lines if line["type"] == "transcript.final"]
    turns = [line for line in lines if line["type"] == "transcript.turn"]
    assert len(finals) + len(turns) == len(lines)
    for line in finals:
        FinalTranscript.model_validate(line)
    # The turns carry every final word once, in spoken order.
    for final in finals:
        spoken = [t["text"] for t in turns if t["speaker"] == final["speaker"]]
        assert " ".join(spoken) == final["text"]
    assert [t["start_s"] for t in turns] == sorted(t["start_s"] for t in turns)
    # A turn's spoken span comes from its own words and precedes publication;
    # words only a final added have no time, so their turns have no span.
    timed = [t for t in turns if "speech_start_s" in t]
    assert 0 < len(timed) < len(turns)
    for turn in timed:
        assert turn["speech_start_s"] < turn["speech_end_s"] <= turn["end_s"]


def _recorded_playground_manifest(tmp_path):
    """Produce a playground manifest through the real scheduler and recorder."""
    record = json.loads((ROOT / "speechrelay-contracts.json").read_text())["examples"][
        "token_record"
    ]
    principal = Principal(
        kind="key",
        key_id=record["key_id"],
        scopes=tuple(record["scopes"].split(",")),
        project_id=record["project_id"],
    )
    scheduler = Scheduler(Mock, ServiceConfig(content_spool_path=str(tmp_path)))
    engine = Mock()
    engine.open.return_value = None
    engine.metrics.return_value = {}
    sessions = OrderedDict()
    accepted = scheduler._create(
        sessions,
        engine,
        SessionCreate(mode=Mode.MT, store_content=True),
        key_id=principal.key_id,
        principal_kind=principal.kind,
        project_id=principal.project_id,
        storage_surface=_storage_surface(principal),
    )
    session = sessions[accepted.session_id]
    scheduler._content_recorder.close(session, sample_rate=16000, reason="completed")
    scheduler._content_recorder.shutdown()
    manifest = json.loads((tmp_path / session.session_id / "manifest.json").read_text())
    # Identifiers and clocks vary per run; the fixture uses fixed placeholders.
    return dict(
        manifest,
        session_id="session-1",
        request_id="request-1",
        started_utc="2026-09-07T00:00:00.000Z",
        ended_utc="2026-09-07T00:00:01.000Z",
    )


def test_stored_playground_manifest_is_what_the_recorder_writes(tmp_path):
    # The control plane decides history ownership from these fields. A non-null
    # project_id is deliberate: playground keys carry one for usage (#103).
    pinned = json.loads((ROOT / "speechrelay-contracts.json").read_text())["examples"][
        "stored_playground_manifest"
    ]
    assert _recorded_playground_manifest(tmp_path) == pinned
    assert pinned["surface"] == "playground"
    assert pinned["project_id"] is not None


def engine_policies():
    return {
        "dicon": {"expected_num_speakers": ["auto", 1, 2, 3, 4], "recognition_stream_limit": 4},
        "heat4": {
            "expected_num_speakers": ["auto", 1, 2, 3, 4, 5, 6, 7, 8],
            "recognition_stream_limit": 4,
        },
    }


def test_engine_contract_keeps_default_and_gates_eight_identities():
    pinned = json.loads((ROOT / "speechrelay-contracts.json").read_text())["examples"][
        "asr_engine_policies"
    ]
    assert pinned == engine_policies()
    for engine, policy in pinned.items():
        model = HeatSessionCreate if engine == "heat4" else SessionCreate
        for count in policy["expected_num_speakers"]:
            assert model(mode=Mode.MT, expected_num_speakers=count).expected_num_speakers == count
    with pytest.raises(ValidationError):
        SessionCreate(mode=Mode.MT, expected_num_speakers=8)
