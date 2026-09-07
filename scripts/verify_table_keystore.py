#!/usr/bin/env python3
"""Real-Azure verification harness for TableKeyStore (issue #70 / SR-102).

``TableKeyStore`` in ``dicon_serve/service/keystore.py`` has only ever been
exercised against in-memory fakes written from the same mental model as the
code itself, so a fake and the code can agree while both are wrong about the
real service. This harness exercises the backend against REAL Azure Table
Storage: round-trip fidelity of every record field, verify() against the
stored digest, MERGE versus REPLACE semantics, the billing accumulator under
concurrency, and teardown. No paid tier runs on this backend until this
harness passes against a real account.

The Azure SDK is pinned in this repo's constraint set and production image;
the lazy import lets this module still be imported where it is absent (a bare
checkout or dev environment). Install it into a THROWAWAY virtualenv if needed:

    python3 -m venv /tmp/sr102-verify
    /tmp/sr102-verify/bin/pip install azure-data-tables azure-identity
    /tmp/sr102-verify/bin/python scripts/verify_table_keystore.py \\
        --endpoint https://<account>.table.core.windows.net

The endpoint may instead come from DICON_VERIFY_TABLE_ENDPOINT; if neither is
given the harness refuses to run (exit 2). Optional flags: ``--table-name``
(default ``apikeysverify`` plus 8 random characters; the exact name
``apikeys`` is refused outright), ``--keep`` (skip teardown), and
``--prove-race`` (also run the falsification arm with a deliberately broken
writer).

This run costs REAL Azure Table transactions and creates a real table, which
teardown deletes again unless ``--keep`` is given. It must NEVER be pointed at
a production table: it refuses the exact name ``apikeys``, it only ever writes
into a table it created itself, and it prints key IDs only -- never tokens,
secrets, salts, digests, connection strings, subscription IDs or tenant IDs
(every printed exception text is routed through ``_redact``). A crashed run
can leave an orphaned ``apikeysverify*`` table behind; those are safe to
delete manually.

Exit codes: 0 every gate passed; 1 a gate failed or the run itself failed;
2 refused before touching Azure (no endpoint, or the production table name);
3 the Azure SDK is not installed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import secrets
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

_ROOT = str(Path(__file__).resolve().parent.parent)

try:
    from dicon_serve.service.keystore import (
        _ALPHABET,
        _KEY_ID_LENGTH,
        _PARTITION,
        TableKeyStore,
    )
except ModuleNotFoundError:
    # Standalone or throwaway-venv runs: find the checkout this script lives in.
    # keystore and its service-package imports are stdlib-only, so this adds
    # no requirement beyond the two lazily imported Azure packages.
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    from dicon_serve.service.keystore import (
        _ALPHABET,
        _KEY_ID_LENGTH,
        _PARTITION,
        TableKeyStore,
    )

_TABLE_NAME_PREFIX = "apikeysverify"
_TABLE_NAME_SUFFIX_LENGTH = 8
_PRODUCTION_TABLE_NAME = "apikeys"
_ENDPOINT_ENV = "DICON_VERIFY_TABLE_ENDPOINT"

_RACE_WRITERS = 4
# Multiples of 0.25: every amount and every partial sum is exactly
# representable in binary floating point, so the race gates can never fail
# for a rounding reason.
_RACE_AMOUNTS: tuple[float, ...] = tuple(0.25 * index for index in range(1, 13))

# Every exception message printed below is routed through _redact first: an
# SDK error can carry a URL with a SAS signature or a bearer token, and those
# must never land in a log or a transcript.
_REDACTIONS: tuple[tuple[re.Pattern, str], ...] = (
    # A full issued token: the trailing 32 characters are 160 bits of secret.
    (re.compile(r"srk_[a-z2-7]{16}_[a-z2-7]{32}"), "srk_[REDACTED-TOKEN]"),
    # SAS query parameters and connection-string keys.
    (
        re.compile(
            r"(?i)\b(sig|se|st|sp|spr|sr|sv|tn|accountkey|sharedaccesskey)"
            r"=([^&\s'\"\\]+)"
        ),
        r"\1=[REDACTED]",
    ),
    # Bearer tokens in headers or error text.
    (re.compile(r"(?i)\bbearer\s+\S+"), "Bearer [REDACTED]"),
    # Subscription and tenant IDs are GUIDs and must never be printed.
    (
        re.compile(
            r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
            r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
        ),
        "[REDACTED-GUID]",
    ),
)


def _redact(text: str) -> str:
    """Strip credential-shaped material from any text that will be printed."""
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def default_table_name() -> str:
    """A fresh per-run table name that can never collide with a real table."""
    suffix = "".join(secrets.choice(_ALPHABET) for _ in range(_TABLE_NAME_SUFFIX_LENGTH))
    return _TABLE_NAME_PREFIX + suffix


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="verify_table_keystore",
        description="Verify TableKeyStore against real Azure Table Storage "
        "(see the module docstring: this costs real transactions).",
    )
    parser.add_argument(
        "--endpoint",
        default=None,
        help="Azure Table endpoint URL, e.g. "
        f"https://<account>.table.core.windows.net; "
        f"fallback: {_ENDPOINT_ENV}",
    )
    parser.add_argument(
        "--table-name",
        default=None,
        help=f"table to create and verify against (default: "
        f"{_TABLE_NAME_PREFIX}<8 random chars>; the exact "
        f"name {_PRODUCTION_TABLE_NAME!r} is refused)",
    )
    parser.add_argument(
        "--keep", action="store_true", help="skip teardown and leave the table behind"
    )
    parser.add_argument(
        "--prove-race",
        action="store_true",
        help="also run the falsification arm (gate 9) with a deliberately unconditional writer",
    )
    return parser.parse_args(argv)


def exit_code(results: Sequence[tuple[str, str]]) -> int:
    """0 only when at least one gate ran, every gate passed and none skipped."""
    if not results:
        return 1
    return 0 if all(status == "PASS" for status, _ in results) else 1


def _listed_table_names(service_client: Any) -> set[str]:
    names: set[str] = set()
    for item in service_client.list_tables():
        name = getattr(item, "name", None)
        if name is None and isinstance(item, dict):
            name = item.get("name") or item.get("TableName")
        if isinstance(name, str):
            names.add(name)
    return names


class _CapturingStore(TableKeyStore):
    """TableKeyStore that remembers the exact _StoredKey issue() wrote."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.put_stored: list[Any] = []

    async def _put(self, stored: Any) -> None:
        self.put_stored.append(stored)
        await super()._put(stored)


class _UnconditionalWriteStore(TableKeyStore):
    """The pre-fix ``_add_consumption`` body, kept for the --prove-race arm.

    A read-modify-write with no ETag and no match condition: two writers that
    read the same balance each write their own total, and one increment is
    lost. This is the broken input the race gate must be shown to fail on.
    """

    async def _add_consumption(self, key_id: str, seconds: float) -> None:
        stored = await self._get(key_id)
        if stored is None:
            return
        entity = {
            "PartitionKey": _PARTITION,
            "RowKey": key_id,
            "consumed_audio_seconds": stored.record.consumed_audio_seconds + seconds,
        }
        try:
            await asyncio.to_thread(self._table.update_entity, entity, mode=self._update_mode)
        except Exception as exc:
            if getattr(exc, "status_code", None) != 404:
                raise


def _make_store(endpoint: str, table_name: str, store_cls: type = TableKeyStore) -> TableKeyStore:
    # No verification cache and no last-used observability: every read must
    # hit the real table, and no background flush may race the gates.
    return store_cls(
        endpoint=endpoint, table_name=table_name, track_last_used=False, cache_seconds=0.0
    )


async def _race_totals(endpoint: str, table_name: str, store_cls: type) -> tuple[float, float]:
    """Run _RACE_WRITERS stores x _RACE_AMOUNTS concurrent accruals; return
    (expected, observed) consumed_audio_seconds."""
    stores = [_make_store(endpoint, table_name, store_cls) for _ in range(_RACE_WRITERS)]
    issued = await stores[0].issue(label="race")
    await asyncio.gather(
        *(
            stores[index % _RACE_WRITERS].add_consumption(issued.record.key_id, amount)
            for index, amount in enumerate(_RACE_AMOUNTS)
        )
    )
    read = await stores[0]._get(issued.record.key_id)
    assert read is not None, "the race key vanished during the race"
    return sum(_RACE_AMOUNTS), read.record.consumed_audio_seconds


async def _run_gates(
    endpoint: str, table_name: str, table_client: Any, prove_race: bool
) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []

    async def run(prefix: str, body: Callable[[], Awaitable[str]]) -> None:
        try:
            message = await body()
        except AssertionError as exc:
            results.append(("FAIL", f"{prefix}: {_redact(str(exc)) or 'assertion failed'}"))
        except Exception as exc:
            results.append(("FAIL", f"{prefix}: unexpected error: {_redact(repr(exc))}"))
        else:
            results.append(("PASS", f"{prefix}: {message}"))

    async def round_trip() -> str:
        store = _make_store(endpoint, table_name, _CapturingStore)
        issued = await store.issue(
            label="round-trip", ttl_seconds=3600, scopes=("asr", "admin"), project_id="proj-1"
        )
        written = store.put_stored[0]
        read = await store._get(issued.record.key_id)
        assert read is not None, "the issued entity did not read back at all"
        problems: list[str] = []
        fields = (
            "key_id",
            "label",
            "created_at",
            "revoked_at",
            "last_used_at",
            "quota_audio_seconds",
            "consumed_audio_seconds",
            "expires_at",
            "scopes",
            "project_id",
        )
        for name in fields:
            expected = getattr(written.record, name)
            actual = getattr(read.record, name)
            if expected != actual:
                problems.append(f"{name}: wrote {expected!r}, read {actual!r}")
        # Compare datetimes as datetime objects: this is where a real service
        # silently coercing the ISO string to Edm.DateTime would show up.
        for name in ("created_at", "revoked_at", "last_used_at", "expires_at"):
            value = getattr(read.record, name)
            if value is not None and type(value) is not datetime:
                problems.append(f"{name}: read back as {type(value).__name__}, not datetime")
        if read.salt != written.salt:
            problems.append(f"salt bytes differ ({len(read.salt)} vs {len(written.salt)} bytes)")
        if read.digest != written.digest:
            problems.append("digest bytes differ")
        assert not problems, "; ".join(problems)
        return (
            f"all {len(fields)} record fields plus the salt and digest bytes "
            f"are identical after a real round trip; datetimes compared as "
            f"exact datetime objects"
        )

    async def verify_token() -> str:
        store = _make_store(endpoint, table_name)
        issued = await store.issue(label="verify")
        record = await store.verify(issued.token)
        assert record is not None, "verify() rejected the token read back from the real table"
        assert record.key_id == issued.record.key_id, "verify() returned a different key's record"
        return "verify() accepts the real token whose salt+digest live in the real table"

    async def empty_scopes() -> str:
        store = _make_store(endpoint, table_name)
        issued = await store.issue(label="unrestricted")
        read = await store._get(issued.record.key_id)
        assert read is not None, "the unrestricted key did not read back"
        assert read.record.scopes == (), (
            f"scopes=() came back as {read.record.scopes!r}: the empty-string "
            f"property did not survive the real service"
        )
        return "scopes=() round-trips as UNRESTRICTED () despite the empty-string encoding"

    async def quota_none() -> str:
        store = _make_store(endpoint, table_name)
        issued = await store.issue(label="no-quota")
        read = await store._get(issued.record.key_id)
        assert read is not None, "the no-quota key did not read back"
        assert read.record.quota_audio_seconds is None, (
            f"quota_audio_seconds=None came back as {read.record.quota_audio_seconds!r}"
        )
        return "quota_audio_seconds=None round-trips as None (not 0.0, not missing-as-error)"

    async def project_none() -> str:
        store = _make_store(endpoint, table_name)
        issued = await store.issue(label="unattributed")
        read = await store._get(issued.record.key_id)
        assert read is not None, "the unattributed key did not read back"
        assert read.record.project_id is None, (
            f"project_id=None came back as {read.record.project_id!r}"
        )
        return "project_id=None round-trips as UNATTRIBUTED None"

    async def revoke_merge() -> str:
        store = _make_store(endpoint, table_name)
        issued = await store.issue(label="merge")
        stale = issued.record.created_at  # strictly before the revoke below
        assert await store.revoke(issued.record.key_id), "revoke() returned False for a live key"
        await store._set_last_used(issued.record.key_id, stale)
        read = await store._get(issued.record.key_id)
        assert read is not None, "the revoked key did not read back"
        assert read.record.revoked_at is not None, (
            "the last_used_at MERGE write un-revoked the key: revoked_at is gone"
        )
        assert read.record.last_used_at == stale, (
            f"the stale last_used_at write did not land at all: {read.record.last_used_at!r}"
        )
        assert await store.verify(issued.token) is None, "verify() still accepts a revoked key"
        return (
            "revoke survives a stale MERGE last_used_at write; the record "
            "stays revoked and verify() returns None"
        )

    async def replace_preserves() -> str:
        store = _make_store(endpoint, table_name)
        issued = await store.issue(label="replace")
        await store.add_consumption(issued.record.key_id, 5.0)
        before = await store._get(issued.record.key_id)
        assert before is not None and before.record.consumed_audio_seconds == 5.0, (
            f"accrual did not land before the REPLACE test: "
            f"{None if before is None else before.record.consumed_audio_seconds!r}"
        )
        await store._put(before)  # mode="replace", exactly as issue() writes
        after = await store._get(issued.record.key_id)
        assert after is not None, "the key did not read back after the REPLACE"
        observed = after.record.consumed_audio_seconds
        assert (
            observed == 5.0
            and after.record == before.record
            and after.salt == before.salt
            and after.digest == before.digest
        ), (
            f"REPLACE wiped accrued state: consumed_audio_seconds wrote 5.0, "
            f"observed {observed!r}; full-record equality "
            f"{after.record == before.record}"
        )
        return (
            "observed behaviour: REPLACE of the full entity PRESERVED accrued "
            "state (consumed_audio_seconds stayed 5.0, every field intact) -- "
            "matches what keystore.py assumes"
        )

    async def race() -> str:
        expected, observed = await _race_totals(endpoint, table_name, TableKeyStore)
        assert observed == expected, (
            f"lost updates under concurrency: expected {expected} s, observed "
            f"{observed} s (lost {expected - observed} s)"
        )
        return (
            f"{_RACE_WRITERS} separate stores x {len(_RACE_AMOUNTS)} concurrent "
            f"add_consumption calls of distinct amounts summed exactly to "
            f"{expected} s"
        )

    async def not_found() -> str:
        store = _make_store(endpoint, table_name)
        unknown_id = "".join(secrets.choice(_ALPHABET) for _ in range(_KEY_ID_LENGTH))
        try:
            await asyncio.to_thread(
                table_client.get_entity, partition_key=_PARTITION, row_key=unknown_id
            )
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            assert status == 404, (
                f"the real unknown-key error carried status_code {status!r}; "
                f"keystore._get assumes 404 ({_redact(repr(exc))})"
            )
        else:
            raise AssertionError(
                "get_entity on an unknown row succeeded; keystore._get assumes a raised 404"
            )
        assert await store._get(unknown_id) is None, "_get did not map the real 404 to None"
        return "the real unknown-key error carries status_code == 404 and _get maps it to None"

    await run("gate 1 round-trip fidelity", round_trip)
    await run("gate 2 verify() accepts the real token", verify_token)
    await run("gate 3 empty scopes stay UNRESTRICTED", empty_scopes)
    await run("gate 4 quota_audio_seconds=None round-trips", quota_none)
    await run("gate 5 project_id=None round-trips", project_none)
    await run("gate 6 revoke MERGE cannot be un-revoked", revoke_merge)
    await run("gate 7 REPLACE does not wipe accrued state", replace_preserves)
    await run("gate 8 concurrent consumption sums exactly", race)
    if prove_race:
        try:
            expected, observed = await _race_totals(endpoint, table_name, _UnconditionalWriteStore)
        except Exception as exc:
            results.append(
                ("FAIL", f"gate 9 falsification: unexpected error: {_redact(repr(exc))}")
            )
        else:
            lost = expected - observed
            if lost > 0:
                results.append(
                    (
                        "PASS",
                        f"gate 9 falsification: the deliberately "
                        f"unconditional writer lost {lost} s of "
                        f"{expected} s, so this harness has been shown "
                        f"to fail against broken input",
                    )
                )
            else:
                results.append(
                    (
                        "FAIL",
                        f"gate 9 falsification: the deliberately "
                        f"unconditional writer lost nothing "
                        f"({observed} s of {expected} s); the race did "
                        f"not reproduce, so a green gate 8 is not yet "
                        f"evidence that this check can fail",
                    )
                )
    await run("gate 10 404 on unknown key", not_found)
    return results


def _teardown(service_client: Any, table_client: Any, table_name: str) -> tuple[str, str]:
    try:
        entities = list(table_client.list_entities())
        for entity in entities:
            table_client.delete_entity(entity["PartitionKey"], entity["RowKey"])
        leftover = list(table_client.list_entities())
        assert not leftover, f"{len(leftover)} entities remain after per-entity deletion"
        service_client.delete_table(table_name)
        assert table_name not in _listed_table_names(service_client), (
            "the table is still listed after delete_table"
        )
    except Exception as exc:
        return ("FAIL", f"gate 10 teardown: {_redact(repr(exc))}")
    return (
        "PASS",
        f"gate 10 teardown: deleted {len(entities)} entities and table "
        f"{table_name!r}; a final listing shows neither",
    )


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    args = parse_args(argv)
    environ = os.environ if env is None else env
    endpoint = (args.endpoint or environ.get(_ENDPOINT_ENV) or "").strip()
    if not endpoint:
        print(
            f"verify_table_keystore: no endpoint given; pass --endpoint "
            f"https://<account>.table.core.windows.net or set {_ENDPOINT_ENV} "
            f"(this harness refuses to run by accident)"
        )
        return 2
    table_name = args.table_name or default_table_name()
    if table_name.lower() == _PRODUCTION_TABLE_NAME:
        print(
            f"verify_table_keystore: refusing to run against the production "
            f"table name {table_name!r}"
        )
        return 2
    try:
        from azure.data.tables import TableServiceClient
        from azure.identity import DefaultAzureCredential
    except ImportError as exc:
        print(
            f"verify_table_keystore: the Azure SDK is not installed "
            f"({_redact(str(exc))}); install azure-data-tables and "
            f"azure-identity into a THROWAWAY virtualenv as the module "
            f"docstring describes; never add them to this repo's pinned "
            f"requirements"
        )
        return 3

    try:
        service_client = TableServiceClient(endpoint, credential=DefaultAzureCredential())
        table_client = service_client.create_table(table_name)
    except Exception as exc:
        print(
            f"FAIL: cannot create the dedicated table {table_name!r} "
            f"({_redact(repr(exc))}); this harness only ever writes into a "
            f"table it created itself"
        )
        return 1
    print(f"created dedicated table {table_name!r} at {endpoint}")

    results: list[tuple[str, str]] = []
    warning: str | None = None
    try:
        try:
            results = asyncio.run(_run_gates(endpoint, table_name, table_client, args.prove_race))
        except Exception as exc:
            results.append(("FAIL", f"run crashed outside the gates: {_redact(repr(exc))}"))
    finally:
        if args.keep:
            try:
                leftover = len(list(table_client.list_entities()))
            except Exception:
                leftover = -1
            warning = (
                f"WARNING: --keep given; table {table_name!r} with "
                f"{leftover} entities was left behind at {endpoint}; "
                f"delete it manually"
            )
        else:
            results.append(_teardown(service_client, table_client, table_name))

    for status, message in results:
        print(f"{status}: {message}")
    if warning is not None:
        print(warning)
    passed = sum(1 for status, _ in results if status == "PASS")
    print(
        f"table keystore verification: {len(results)} gates, {passed} passed, "
        f"{len(results) - passed} failed (table {table_name!r} at {endpoint})"
    )
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
