import asyncio
from dataclasses import fields

import pytest

import dicon_serve.cli as cli
from dicon_serve.service.app import _authorize
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.errors import Unauthorized
from dicon_serve.service.keystore import (
    FileKeyStore, KeyRecord, TableKeyStore, _ALPHABET, _SECRET_LENGTH,
)


def run(coro):
    return asyncio.run(coro)


def test_file_round_trip_and_record_is_safe(tmp_path):
    async def check():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        issued = await store.issue(label="integration")
        assert await store.verify(issued.token) == issued.record
        assert await store.revoke(issued.record.key_id)
        assert await store.verify(issued.token) is None
    run(check())
    assert {field.name for field in fields(KeyRecord)} == {
        "key_id", "label", "created_at", "revoked_at", "last_used_at"}


def test_token_has_160_random_bits_and_distinct_ids(tmp_path):
    async def check():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        first, second = await store.issue(label="one"), await store.issue(label="two")
        secret = first.token.rsplit("_", 1)[1]
        assert len(secret) == _SECRET_LENGTH
        assert set(secret) <= set(_ALPHABET)
        assert _SECRET_LENGTH * 5 >= 160  # base32 alphabet: exactly five bits/char
        assert first.record.key_id != second.record.key_id
        assert first.token != second.token
    run(check())


def test_authorize_failures_are_indistinguishable_and_empty_is_a_noop(tmp_path):
    async def check():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        issued = await store.issue(label="x")
        await store.revoke(issued.record.key_id)
        config = ServiceConfig(auth_header="Bearer static-credential-long-enough")
        messages = []
        for value in (issued.token, "srk_unknownunknownuu_" + "a" * 32, "bad", "", None):
            try:
                await _authorize(config, value, store)
            except Unauthorized as exc:
                messages.append(str(exc))
        assert messages == ["authorization failed"] * 5
        await _authorize(ServiceConfig(), None)
    run(check())


def test_static_and_issued_credentials_are_both_accepted(tmp_path):
    async def check():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        issued = await store.issue(label="x")
        config = ServiceConfig(auth_header="Bearer static-credential-long-enough")
        await _authorize(config, "Bearer static-credential-long-enough", store)
        await _authorize(config, "Bearer " + issued.token, store)
    run(check())


def test_cache_ttl_and_table_point_read(tmp_path):
    class Missing(Exception):
        status_code = 404
    class Table:
        def __init__(self):
            self.values = {}
            self.gets = 0
        def get_entity(self, *, partition_key, row_key):
            self.gets += 1
            try: return self.values[(partition_key, row_key)]
            except KeyError: raise Missing()
        def upsert_entity(self, entity, mode):
            self.values[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)
        def update_entity(self, entity, mode):
            assert mode == "merge"
            key = (entity["PartitionKey"], entity["RowKey"])
            if key not in self.values:
                raise Missing()
            self.values[key].update(entity)
        def list_entities(self, query_filter):
            raise AssertionError("verification must not scan")
    async def check():
        clock = [0.0]
        table = Table()
        store = TableKeyStore(table_client=table, clock=lambda: clock[0], track_last_used=False)
        issued = await store.issue(label="x")
        assert await store.verify(issued.token)
        assert await store.verify(issued.token)
        assert table.gets == 1
        clock[0] = 6
        assert await store.verify(issued.token)
        assert table.gets == 2
    run(check())


def test_well_formed_unknown_token_is_negative_cached():
    class Missing(Exception):
        status_code = 404

    class Table:
        def __init__(self):
            self.gets = 0

        def get_entity(self, **_kwargs):
            self.gets += 1
            raise Missing()

    async def check():
        table = Table()
        store = TableKeyStore(table_client=table, track_last_used=False)
        token = "srk_unknownunknownuu_" + "a" * 32
        assert await store.verify(token) is None
        assert await store.verify(token) is None
        assert table.gets == 1

    run(check())


def test_verify_rejects_bare_scheme_and_non_ascii_without_lookup(tmp_path):
    class CountingStore(FileKeyStore):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.gets = 0

        async def _get(self, key_id):
            self.gets += 1
            return await super()._get(key_id)

    async def check():
        store = CountingStore(tmp_path / "keys.json", track_last_used=False)
        assert await store.verify("Bearer") is None
        assert await store.verify("Bearer srk_é" + "a" * 50) is None
        assert store.gets == 0

    run(check())


def test_cache_size_evicts_least_recently_used_key(tmp_path):
    class CountingStore(FileKeyStore):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.gets = 0

        async def _get(self, key_id):
            self.gets += 1
            return await super()._get(key_id)

    async def check():
        store = CountingStore(tmp_path / "keys.json", cache_size=1, track_last_used=False)
        first = await store.issue(label="first")
        second = await store.issue(label="second")
        assert await store.verify(first.token)
        assert await store.verify(second.token)
        assert await store.verify(first.token)
        assert store.gets == 3

    run(check())


def test_last_used_is_coalesced_and_failures_do_not_fail_verification(tmp_path, caplog):
    class RecordingStore(FileKeyStore):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.writes = []
            self.fail = False

        async def _set_last_used(self, key_id, when):
            self.writes.append((key_id, when))
            if self.fail:
                raise RuntimeError("storage unavailable")
            await super()._set_last_used(key_id, when)

    async def check():
        clock = [0.0]
        store = RecordingStore(tmp_path / "keys.json", clock=lambda: clock[0],
                               last_used_seconds=60)
        issued = await store.issue(label="tracked")
        assert await store.verify(issued.token)
        await store.flush_last_used()
        assert len(store.writes) == 1
        clock[0] = 10
        assert await store.verify(issued.token)
        await store.flush_last_used()
        assert len(store.writes) == 1
        clock[0] = 70
        store.fail = True
        assert await store.verify(issued.token)
        await store.flush_last_used()
        assert len(store.writes) >= 2
        await store.aclose()

    run(check())
    assert "keystore.last_used_flush_failed" in caplog.text


def test_table_merge_last_used_cannot_unrevoke_a_key():
    class Missing(Exception):
        status_code = 404

    class Table:
        def __init__(self):
            self.values = {}

        def get_entity(self, *, partition_key, row_key):
            try:
                return dict(self.values[(partition_key, row_key)])
            except KeyError:
                raise Missing()

        def upsert_entity(self, entity, mode):
            self.values[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)

        def update_entity(self, entity, mode):
            assert mode == "merge"
            self.values[(entity["PartitionKey"], entity["RowKey"])].update(entity)

        def list_entities(self, query_filter):
            return []

    async def check():
        table = Table()
        store = TableKeyStore(table_client=table, track_last_used=False)
        issued = await store.issue(label="racing")
        stale_last_used = issued.record.created_at
        assert await store.revoke(issued.record.key_id)
        await store._set_last_used(issued.record.key_id, stale_last_used)
        assert (await store._get(issued.record.key_id)).record.revoked_at is not None
        assert await store.verify(issued.token) is None

    run(check())


def test_authorize_fails_closed_when_keystore_is_unavailable(tmp_path, caplog):
    class BrokenStore:
        async def verify(self, _authorization):
            raise RuntimeError("network outage")

    async def check():
        config = ServiceConfig(auth_header="Bearer static-credential-long-enough")
        with pytest.raises(Unauthorized):
            await _authorize(config, "Bearer wrong", BrokenStore())
        await _authorize(config, "Bearer static-credential-long-enough", BrokenStore())

    run(check())
    assert "keystore.verify_failed" in caplog.text


def test_key_subcommand_requires_key_prefix(monkeypatch):
    dispatched = []

    async def key_command(argv):
        dispatched.append(argv)
        return 0

    monkeypatch.setattr(cli, "_key_command", key_command)
    assert cli.main(["key", "list"]) == 0
    assert dispatched == [["list"]]
    with pytest.raises(SystemExit):
        cli.main(["list"])
    assert dispatched == [["list"]]
