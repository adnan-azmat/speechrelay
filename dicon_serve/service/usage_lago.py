"""Push aggregated usage to Lago's documented events API.

This is deliberately wired but not live: no Lago instance exists in this
project, this module has never been run against one, and its API shape is
documented-but-unproven against a real server.  It uses only the standard
library and keeps the transport boundary injectable for offline tests.
"""

from __future__ import annotations

import importlib.util
import json
import random
import stat
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

_MAX_ATTEMPTS = 3


class EventTransport(Protocol):
    """Small network boundary; tests supply a deterministic fake."""

    def post(self, endpoint: str, api_key: str, event: dict) -> int: ...


class UrllibEventTransport:
    """Lago event sender using the standard library only."""

    def post(self, endpoint: str, api_key: str, event: dict) -> int:
        body = json.dumps(event, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            endpoint,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            # 409 and 422 are useful statuses, not transport failures.
            return exc.code
        except urllib.error.URLError as exc:
            raise OSError("Lago transport failed") from exc


@dataclass(frozen=True)
class LagoPushResult:
    posted: int = 0
    duplicates: int = 0
    failed: int = 0


def read_api_key_file(path: str) -> str:
    """Read one Lago API key without ever including its content in an error."""
    key_path = Path(path)
    try:
        mode = stat.S_IMODE(key_path.stat().st_mode)
        if not key_path.is_file():
            raise RuntimeError("is not a regular file")
        if mode & 0o077:
            raise RuntimeError("has group or other permissions")
        key = key_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError(
            f"DICON_LAGO_API_KEY_FILE={path!r} could not be read: {exc.strerror}"
        ) from None
    if not key:
        raise RuntimeError(f"DICON_LAGO_API_KEY_FILE={path!r} is empty")
    return key


def _aggregate(input_dir: str) -> dict:
    # This imports sub-part 3's reducer rather than reimplementing cumulative
    # max-per-session aggregation here.
    module_name = "_dicon_serve_usage_aggregate"
    usage_aggregate = sys.modules.get(module_name)
    if usage_aggregate is None:
        script = Path(__file__).resolve().parents[2] / "scripts" / "usage_aggregate.py"
        spec = importlib.util.spec_from_file_location(module_name, script)
        assert spec is not None and spec.loader is not None
        usage_aggregate = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = usage_aggregate
        spec.loader.exec_module(usage_aggregate)

    root = Path(input_dir)
    if not root.is_dir():
        raise ValueError(f"not a directory: {input_dir}")
    collection = usage_aggregate._Collection()
    try:
        usage_aggregate._collect(root, collection, tolerate_bad_lines=False, since=None, until=None)
    except usage_aggregate.BadLine as exc:
        raise ValueError(f"bad line at {exc.path}:{exc.lineno}: {exc.reason}") from None
    report = usage_aggregate._report(collection)
    if report["conflicts"] or report["unsupported_schema_records"] or report["bad_lines"]:
        raise ValueError("aggregation report is not clean")
    return report


def events_for_input(
    input_dir: str, *, event_code: str = "audio_seconds", now: Callable[[], datetime] | None = None
) -> list[dict]:
    """Build one stable, safe Lago event per aggregated session."""
    timestamp = (now or (lambda: datetime.now(timezone.utc)))().astimezone(timezone.utc)
    timestamp_text = timestamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    events = []
    for session in _aggregate(input_dir)["session_detail"]:
        project_id = session["project_id"]
        key_id = session["key_id"]
        # Unattributed sessions are legitimate; use the public key_id as the
        # subscription fallback so they are billed rather than silently lost.
        subscription_id = project_id if project_id is not None else key_id
        if subscription_id is None:
            raise ValueError(f"session {session['session_id']!r} has no subscription id")
        # Lago deduplicates transaction_id.  Making it session_id turns
        # at-least-once batch delivery into exactly-once billing by construction.
        events.append(
            {
                "transaction_id": session["session_id"],
                "code": event_code,
                "external_subscription_id": subscription_id,
                "timestamp": timestamp_text,
                "properties": {
                    "audio_seconds": session["cumulative_audio_seconds"],
                    "mode": session["mode"],
                    "key_id": key_id,
                    "project_id": project_id,
                },
            }
        )
    return events


def push_events(
    events: list[dict],
    *,
    endpoint: str,
    api_key: str,
    transport: EventTransport,
    sleep: Callable[[float], None] = time.sleep,
    random_float: Callable[[], float] = random.random,
) -> LagoPushResult:
    """Send every event, retrying failures without silently dropping any."""
    posted = duplicates = failed = 0
    for event in events:
        for attempt in range(_MAX_ATTEMPTS):
            try:
                status = transport.post(endpoint, api_key, event)
            except OSError:
                status = None
            if status is not None and 200 <= status < 300:
                posted += 1
                break
            if status in (409, 422):
                duplicates += 1
                break
            if attempt + 1 == _MAX_ATTEMPTS:
                failed += 1
                break
            # Bounded full-jitter backoff; injected in tests so they never sleep.
            sleep(random_float() * min(1.0, 0.1 * (2**attempt)))
    return LagoPushResult(posted=posted, duplicates=duplicates, failed=failed)


def lago_push(
    input_dir: str,
    *,
    endpoint: str | None,
    api_key_file: str | None,
    event_code: str = "audio_seconds",
    dry_run: bool = False,
    transport: EventTransport | None = None,
    now: Callable[[], datetime] | None = None,
) -> tuple[LagoPushResult, list[dict]]:
    """Aggregate input and either print-ready events or deliver them to Lago."""
    if not endpoint:
        raise RuntimeError("DICON_LAGO_ENDPOINT must be configured")
    if not api_key_file:
        raise RuntimeError("DICON_LAGO_API_KEY_FILE must be configured")
    api_key = read_api_key_file(api_key_file)
    events = events_for_input(input_dir, event_code=event_code, now=now)
    if dry_run:
        return LagoPushResult(), events
    return push_events(
        events, endpoint=endpoint, api_key=api_key, transport=transport or UrllibEventTransport()
    ), events
