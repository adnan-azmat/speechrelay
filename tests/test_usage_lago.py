"""Offline, deterministic checks for Lago usage delivery (SR-030, sub-part 4)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from dicon_serve.service.usage_lago import LagoPushResult, events_for_input, lago_push, push_events


def _record(
    session_id="session-1",
    seq=0,
    audio=0.0,
    submitted=None,
    key_id="key-1",
    project_id="project-1",
    mode="mt",
):
    return {
        "schema_version": 2,
        "record_id": f"{session_id}:{seq}",
        "session_id": session_id,
        "key_id": key_id,
        "project_id": project_id,
        "principal_kind": "key",
        "mode": mode,
        "cumulative_audio_seconds": audio,
        "cumulative_submitted_audio_seconds": audio if submitted is None else submitted,
        "seq": seq,
        "emitted_at": "2026-08-28T12:00:00.000Z",
        "terminal": False,
        "reason": None,
    }


def _input(tmp_path: Path, *records: dict) -> str:
    batch = tmp_path / "usage" / "v1" / "2026-08-28" / "batch.ndjson"
    batch.parent.mkdir(parents=True)
    batch.write_text("".join(json.dumps(record) + "\n" for record in records))
    return str(tmp_path)


def _key_file(tmp_path: Path) -> str:
    path = tmp_path / "lago-key"
    path.write_text("not-a-real-api-key\n")
    path.chmod(0o600)
    return str(path)


class FakeTransport:
    def __init__(self, statuses):
        self.statuses = iter(statuses)
        self.events = []

    def post(self, endpoint, api_key, event):
        self.events.append(event)
        outcome = next(self.statuses)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _NOW():
    return datetime(2026, 8, 29, tzinfo=timezone.utc)


def test_one_event_per_session_transaction_is_session_id_and_max_processed(tmp_path):
    root = _input(
        tmp_path,
        _record("s-1", 0, 2, submitted=20),
        _record("s-1", 1, 5, submitted=99),
        _record("s-2", 0, 3),
    )
    events = events_for_input(root, now=_NOW)
    assert [event["transaction_id"] for event in events] == ["s-1", "s-2"]
    assert events[0]["properties"]["audio_seconds"] == 5
    assert events[0]["properties"]["audio_seconds"] != 7
    assert events[0]["properties"]["audio_seconds"] != 99


def test_rerunning_same_input_has_same_transaction_ids(tmp_path):
    root = _input(tmp_path, _record("s-2"), _record("s-1"))
    assert [event["transaction_id"] for event in events_for_input(root, now=_NOW)] == [
        event["transaction_id"] for event in events_for_input(root, now=_NOW)
    ]


@pytest.mark.parametrize("status", [409, 422])
def test_lago_duplicate_status_is_not_a_failure(status):
    result = push_events(
        [{"transaction_id": "s-1"}],
        endpoint="https://lago.invalid/events",
        api_key="key",
        transport=FakeTransport([status] * 3),
        sleep=lambda _: None,
    )
    assert result == LagoPushResult(duplicates=1)


def test_500_retries_bounded_times_then_fails():
    transport = FakeTransport([500, 500, 500])
    waits = []
    result = push_events(
        [{"transaction_id": "s-1"}],
        endpoint="https://lago.invalid/events",
        api_key="key",
        transport=transport,
        sleep=waits.append,
        random_float=lambda: 0.5,
    )
    assert result == LagoPushResult(failed=1)
    assert len(transport.events) == 3
    assert len(waits) == 2


def test_null_project_falls_back_to_key_and_is_not_dropped(tmp_path):
    events = events_for_input(
        _input(tmp_path, _record(project_id=None, key_id="key-public")), now=_NOW
    )
    assert len(events) == 1
    assert events[0]["external_subscription_id"] == "key-public"
    assert events[0]["properties"]["project_id"] is None


def test_missing_configuration_sends_nothing(tmp_path):
    root = _input(tmp_path, _record())
    transport = FakeTransport([201])
    with pytest.raises(RuntimeError, match="DICON_LAGO_ENDPOINT"):
        lago_push(root, endpoint=None, api_key_file=_key_file(tmp_path), transport=transport)
    with pytest.raises(RuntimeError, match="DICON_LAGO_API_KEY_FILE"):
        lago_push(
            root, endpoint="https://lago.invalid/events", api_key_file=None, transport=transport
        )
    assert transport.events == []


def test_event_body_has_no_sensitive_record_keys(tmp_path):
    events = events_for_input(_input(tmp_path, _record()), now=_NOW)
    transport = FakeTransport([201])
    assert push_events(
        events,
        endpoint="https://lago.invalid/events",
        api_key="key",
        transport=transport,
        sleep=lambda _: None,
    ) == LagoPushResult(posted=1)
    body = json.loads(json.dumps(transport.events[0]))

    def keys(value):
        if isinstance(value, dict):
            return set(value) | set().union(*(keys(item) for item in value.values()))
        return set()

    assert not keys(body) & {"token", "secret", "salt", "digest"}


def test_dry_run_sends_nothing(tmp_path):
    root = _input(tmp_path, _record())
    transport = FakeTransport([201])
    result, events = lago_push(
        root,
        endpoint="https://lago.invalid/events",
        api_key_file=_key_file(tmp_path),
        dry_run=True,
        transport=transport,
        now=_NOW,
    )
    assert result == LagoPushResult()
    assert len(events) == 1
    assert transport.events == []
