import asyncio
import concurrent.futures
import json
import threading
from dataclasses import fields
from datetime import datetime, timedelta, timezone

import pytest

import dicon_serve.cli as cli
from dicon_serve.service import keystore
from dicon_serve.service.app import Principal, _authorize
from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.errors import Unauthorized
from dicon_serve.service.keystore import (
    _ALPHABET,
    _SECRET_LENGTH,
    FileKeyStore,
    KeyRecord,
    TableKeyStore,
)
from dicon_serve.service.server import build_key_store_from_env


def run(coro):
    return asyncio.run(coro)


def _unknown_token(index: int) -> str:
    """Generate a distinct syntactically valid token with an exact-width ID."""
    return "srk_" + _ALPHABET[index] * 16 + "_" + _ALPHABET[-1] * 32


def test_file_round_trip_and_record_is_safe(tmp_path):
    async def check():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        issued = await store.issue(label="integration")
        assert await store.verify(issued.token) == issued.record
        assert await store.revoke(issued.record.key_id)
        assert await store.verify(issued.token) is None

    run(check())
    assert [field.name for field in fields(KeyRecord)] == [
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
    ]


def test_file_revocation_entry_reads_as_no_key_and_survives_rewrites(tmp_path):
    # The control plane's file store revokes a key it never published by
    # writing only key_id and revoked_at (#217): a fence, not a key.
    path = tmp_path / "keys.json"
    fence = {"key_id": "f" * 16, "revoked_at": "2026-09-26T09:30:00.000000+00:00"}
    path.write_text(json.dumps([fence]), encoding="utf-8")

    async def check():
        store = FileKeyStore(path, track_last_used=False)
        assert await store.verify("srk_" + "f" * 16 + "_" + "a" * 32) is None
        issued = await store.issue(label="after")
        assert [record.key_id for record in await store.list_keys()] == [issued.record.key_id]

    run(check())
    assert fence in json.loads(path.read_text(encoding="utf-8"))


def test_consumption_accumulates_and_old_file_records_keep_unlimited_defaults(tmp_path):
    async def check():
        path = tmp_path / "keys.json"
        store = FileKeyStore(path, track_last_used=False)
        issued = await store.issue(label="metered")
        await store.add_consumption(issued.record.key_id, 1.25)
        await store.add_consumption(issued.record.key_id, 2.75)
        reloaded = FileKeyStore(path, track_last_used=False)
        assert (await reloaded._get(issued.record.key_id)).record.consumed_audio_seconds == 4.0

        raw = json.loads(path.read_text())
        raw[0].pop("quota_audio_seconds")
        raw[0].pop("consumed_audio_seconds")
        path.write_text(json.dumps(raw))
        legacy = await FileKeyStore(path, track_last_used=False)._get(issued.record.key_id)
        assert (legacy.record.quota_audio_seconds, legacy.record.consumed_audio_seconds) == (
            None,
            0.0,
        )

    run(check())


@pytest.mark.parametrize("seconds", [-1.0, float("inf"), float("nan")])
def test_consumption_rejects_negative_or_nonfinite_values(tmp_path, seconds):
    async def check():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        issued = await store.issue(label="metered")
        with pytest.raises(ValueError):
            await store.add_consumption(issued.record.key_id, seconds)

    run(check())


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
        assert await _authorize(config, "Bearer static-credential-long-enough", store) == Principal(
            "static", None
        )
        assert await _authorize(config, "Bearer " + issued.token, store) == Principal(
            "key", issued.record.key_id
        )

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
            try:
                return self.values[(partition_key, row_key)]
            except KeyError:
                raise Missing() from None

        def create_entity(self, entity):
            self.values[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)

        def update_entity(self, entity, mode):
            assert mode == "merge"
            key = (entity["PartitionKey"], entity["RowKey"])
            if key not in self.values:
                raise Missing()
            self.values[key].update(entity)

        def query_entities(self, query_filter):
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


def test_table_consumption_etags_make_interleaved_writes_exact():
    class Missing(Exception):
        status_code = 404

    class PreconditionFailed(Exception):
        status_code = 412

    class Table:
        def __init__(self, initial_readers):
            self.values = {}
            self.etags = {}
            self.initial_readers = initial_readers
            self.reads = 0
            self.updates = 0
            self.lock = threading.Lock()
            self.barrier = threading.Barrier(initial_readers)
            self.initial_updates_done = threading.Event()
            self.serialized = threading.Lock()

        def get_entity(self, *, partition_key, row_key):
            key = (partition_key, row_key)
            with self.lock:
                self.reads += 1
                wait = self.reads <= self.initial_readers
            if wait:
                self.barrier.wait(timeout=30)
            else:
                assert self.initial_updates_done.wait(timeout=30)
                assert self.serialized.acquire(timeout=30)
            try:
                entity = dict(self.values[key])
            except KeyError:
                raise Missing() from None
            entity["odata.etag"] = str(self.etags[key])
            return entity

        def create_entity(self, entity):
            key = (entity["PartitionKey"], entity["RowKey"])
            self.values[key] = dict(entity)
            self.etags[key] = self.etags.get(key, 0) + 1

        def update_entity(self, entity, mode, *, etag=None, match_condition=None):
            assert mode == "merge"
            if etag is not None:
                assert match_condition == "if-not-modified"
            key = (entity["PartitionKey"], entity["RowKey"])
            with self.lock:
                self.updates += 1
                initial = self.updates <= self.initial_readers
            try:
                if key not in self.values:
                    raise Missing()
                if etag is not None and etag != str(self.etags[key]):
                    raise PreconditionFailed()
                self.values[key].update(entity)
                self.etags[key] += 1
            finally:
                if initial:
                    if self.updates == self.initial_readers:
                        self.initial_updates_done.set()
                else:
                    self.serialized.release()

    async def check():
        count = 12
        # asyncio.to_thread's default executor holds min(32, cpu_count + 4)
        # threads. The barrier below needs `count` of them at once, so on a
        # small CI runner fewer participants than that can ever arrive and the
        # test would HANG rather than fail. Own the executor so the test does
        # not depend on the host's core count.
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=count + 2)
        asyncio.get_running_loop().set_default_executor(executor)
        table = Table(count)
        stores = [
            TableKeyStore(table_client=table, consumption_backoff=0.0, track_last_used=False)
            for _ in range(3)
        ]
        issued = await stores[0].issue(label="metered")
        amounts = list(range(1, count + 1))
        await asyncio.gather(
            *(
                stores[index % len(stores)].add_consumption(issued.record.key_id, amount)
                for index, amount in enumerate(amounts)
            )
        )
        stored = await stores[0]._get(issued.record.key_id)
        assert stored.record.consumed_audio_seconds == sum(amounts)
        executor.shutdown(wait=True)

    run(check())


def test_table_consumption_exhaustion_raises_after_bounded_collisions():
    class PreconditionFailed(Exception):
        status_code = 412

    class Table:
        def __init__(self):
            self.values = {}
            self.updates = 0

        def get_entity(self, *, partition_key, row_key):
            entity = dict(self.values[(partition_key, row_key)])
            entity["odata.etag"] = "one"
            return entity

        def create_entity(self, entity):
            self.values[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)

        def update_entity(self, entity, mode, *, etag, match_condition):
            self.updates += 1
            raise PreconditionFailed()

    async def check():
        table = Table()
        store = TableKeyStore(table_client=table, consumption_backoff=0.0, track_last_used=False)
        issued = await store.issue(label="metered")
        with pytest.raises(RuntimeError, match=issued.record.key_id):
            await store.add_consumption(issued.record.key_id, 1)
        assert table.updates == keystore._CONSUMPTION_MAX_ATTEMPTS

    run(check())


def test_table_consumption_missing_key_is_a_noop():
    class Missing(Exception):
        status_code = 404

    class Table:
        def get_entity(self, **_kwargs):
            raise Missing()

    async def check():
        store = TableKeyStore(table_client=Table(), consumption_backoff=0.0, track_last_used=False)
        await store.add_consumption("a" * 16, 1)

    run(check())


def test_table_consumption_without_an_etag_fails_loudly():
    class Table:
        def __init__(self):
            self.values = {}
            self.updates = 0

        def get_entity(self, *, partition_key, row_key):
            return dict(self.values[(partition_key, row_key)])

        def create_entity(self, entity):
            self.values[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)

        def update_entity(self, *args, **kwargs):
            self.updates += 1

    async def check():
        table = Table()
        store = TableKeyStore(table_client=table, consumption_backoff=0.0, track_last_used=False)
        issued = await store.issue(label="metered")
        with pytest.raises(RuntimeError, match="no ETag"):
            await store.add_consumption(issued.record.key_id, 1)
        assert table.updates == 0

    run(check())


def test_table_consumption_merge_preserves_key_fields_and_token():
    class Table:
        def __init__(self):
            self.values = {}
            self.etags = {}

        def get_entity(self, *, partition_key, row_key):
            key = (partition_key, row_key)
            entity = dict(self.values[key])
            entity["odata.etag"] = str(self.etags[key])
            return entity

        def create_entity(self, entity):
            key = (entity["PartitionKey"], entity["RowKey"])
            self.values[key] = dict(entity)
            self.etags[key] = 1

        def update_entity(self, entity, mode, *, etag, match_condition):
            assert mode == "merge"
            key = (entity["PartitionKey"], entity["RowKey"])
            assert etag == str(self.etags[key])
            self.values[key].update(entity)
            self.etags[key] += 1

    async def check():
        store = TableKeyStore(table_client=Table(), consumption_backoff=0.0, track_last_used=False)
        issued = await store.issue(
            label="metered", ttl_seconds=60, scopes=("asr",), project_id="project-123"
        )
        original = await store._get(issued.record.key_id)
        await store._put(
            keystore._StoredKey(
                keystore._replace(original.record, quota_audio_seconds=100),
                original.salt,
                original.digest,
            )
        )
        await store.add_consumption(issued.record.key_id, 2.5)
        stored = await store._get(issued.record.key_id)
        assert stored.record.consumed_audio_seconds == 2.5
        assert stored.record.quota_audio_seconds == 100
        assert stored.record.expires_at == issued.record.expires_at
        assert stored.record.scopes == ("asr",)
        assert stored.record.project_id == "project-123"
        assert await store.verify(issued.token) is not None

    run(check())


@pytest.mark.parametrize("backoff", [float("nan"), float("inf"), -0.01])
def test_table_consumption_backoff_rejects_invalid_values(backoff):
    with pytest.raises(ValueError):
        TableKeyStore(table_client=object(), consumption_backoff=backoff)


def test_expiry_is_enforced_on_warm_cache_without_sleeping(tmp_path, monkeypatch):
    async def check():
        created = datetime(2026, 8, 29, tzinfo=timezone.utc)
        now = [created]
        cache_clock = [0.0]
        monkeypatch.setattr(keystore, "_utcnow", lambda: now[0])
        store = FileKeyStore(
            tmp_path / "keys.json", clock=lambda: cache_clock[0], track_last_used=False
        )
        issued = await store.issue(label="short", ttl_seconds=3)
        assert issued.record.expires_at == created + timedelta(seconds=3)
        assert await store.verify(issued.token) == issued.record  # warm the five-second cache
        now[0] = issued.record.expires_at
        cache_clock[0] = 4.0
        assert await store.verify(issued.token) is None

    run(check())


def test_expiry_scopes_and_project_round_trip_on_file_and_table_backends(tmp_path):
    class Table:
        def __init__(self):
            self.values = {}

        def get_entity(self, *, partition_key, row_key):
            return self.values[(partition_key, row_key)]

        def create_entity(self, entity):
            self.values[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)

    async def check():
        for store in (
            FileKeyStore(tmp_path / "keys.json", track_last_used=False),
            TableKeyStore(table_client=Table(), track_last_used=False),
        ):
            issued = await store.issue(
                label="scoped", ttl_seconds=60, scopes=("asr", "admin"), project_id="project-123"
            )
            stored = await store._get(issued.record.key_id)
            assert stored.record.expires_at == issued.record.expires_at
            assert stored.record.scopes == ("asr", "admin")
            assert stored.record.project_id == "project-123"
            assert keystore._decode(keystore._encode(stored)).record == stored.record

    run(check())


@pytest.mark.parametrize("scopes", [("ASR",), ("has-dash",), ("space here",)])
def test_issue_rejects_invalid_scope_names(tmp_path, scopes):
    async def check():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        with pytest.raises(ValueError):
            await store.issue(label="invalid", scopes=scopes)

    run(check())


@pytest.mark.parametrize("project_id", ["", "project space", "project!", "x" * 65, 7])
def test_issue_rejects_invalid_project_ids(tmp_path, project_id):
    async def check():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        with pytest.raises(ValueError):
            await store.issue(label="invalid", project_id=project_id)

    run(check())


def test_old_record_without_project_id_authenticates_as_unattributed(tmp_path):
    async def check():
        path = tmp_path / "keys.json"
        store = FileKeyStore(path, track_last_used=False)
        issued = await store.issue(label="old", project_id="project-123")
        raw = json.loads(path.read_text())
        raw[0].pop("project_id")
        path.write_text(json.dumps(raw))
        legacy = FileKeyStore(path, track_last_used=False)
        record = await legacy.verify(issued.token)
        assert record is not None and record.project_id is None
        assert await _authorize(ServiceConfig(), issued.token, legacy) == Principal(
            "key", issued.record.key_id
        )

    run(check())


@pytest.mark.parametrize("ttl_seconds", [0, -1])
def test_issue_rejects_nonpositive_ttl(tmp_path, ttl_seconds):
    async def check():
        store = FileKeyStore(tmp_path / "keys.json", track_last_used=False)
        with pytest.raises(ValueError):
            await store.issue(label="invalid", ttl_seconds=ttl_seconds)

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


def test_lookup_throttle_bounds_distinct_valid_unknown_storage_reads(tmp_path, caplog):
    class CountingStore(FileKeyStore):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.gets = 0

        async def _get(self, key_id):
            self.gets += 1
            return await super()._get(key_id)

    class Metrics:
        def __init__(self):
            self.calls = []

        def inc(self, name, value=1.0):
            self.calls.append((name, value))

    async def check():
        clock = [0.0]
        store = CountingStore(
            tmp_path / "keys.json",
            clock=lambda: clock[0],
            lookup_rate=1,
            lookup_burst=3,
            track_last_used=False,
        )
        metrics = Metrics()
        store.set_metrics(metrics)
        tokens = [_unknown_token(index) for index in range(8)]
        # Control: these exact, well-formed tokens reach storage without the throttle.
        control = CountingStore(
            tmp_path / "control.json", lookup_rate=None, lookup_burst=None, track_last_used=False
        )
        for token in tokens:
            assert await control.verify(token) is None
        assert control.gets == len(tokens)
        for token in tokens:
            assert await store.verify(token) is None
        assert store.gets == 3
        assert metrics.calls == [("keystore_lookup_throttled", 1.0)] * 5

    run(check())
    assert caplog.text.count("keystore.lookup_throttled") == 1


def test_lookup_throttle_refunds_valid_verification_and_cache_hits_cost_nothing(tmp_path):
    class CountingStore(FileKeyStore):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.gets = 0

        async def _get(self, key_id):
            self.gets += 1
            return await super()._get(key_id)

    async def check():
        clock = [0.0]
        store = CountingStore(
            tmp_path / "keys.json",
            clock=lambda: clock[0],
            lookup_rate=1,
            lookup_burst=2,
            track_last_used=False,
        )
        issued = await store.issue(label="valid")
        assert await store.verify(issued.token) == issued.record
        for _ in range(20):
            assert await store.verify(issued.token) == issued.record
        assert store._lookup_tokens == 2  # cached verifies leave a full bucket full
        assert await store.verify(_unknown_token(0)) is None
        assert store._lookup_tokens == 1
        assert await store.verify(issued.token) == issued.record
        assert await store.verify(_unknown_token(1)) is None
        assert await store.verify(issued.token) == issued.record  # works while junk drains it
        assert store._lookup_tokens == 0
        assert store.gets == 3

    run(check())


def test_lookup_throttle_refills_and_admin_operations_bypass_it(tmp_path):
    class CountingStore(FileKeyStore):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.gets = 0

        async def _get(self, key_id):
            self.gets += 1
            return await super()._get(key_id)

    async def check():
        clock = [0.0]
        store = CountingStore(
            tmp_path / "keys.json",
            clock=lambda: clock[0],
            lookup_rate=2,
            lookup_burst=1,
            track_last_used=False,
        )
        issued = await store.issue(label="revoked")
        assert await store.verify(_unknown_token(0)) is None
        assert await store.verify(_unknown_token(1)) is None
        assert store.gets == 1
        clock[0] = 0.5
        assert await store.verify(_unknown_token(1)) is None
        assert store.gets == 2
        assert await store.revoke(issued.record.key_id)
        assert [record.key_id for record in await store.list_keys()] == [issued.record.key_id]
        assert (await store._get(issued.record.key_id)).record.revoked_at is not None
        assert await store.verify(issued.token) is None

    run(check())


def test_lookup_limits_reject_values_that_only_look_like_a_guard(tmp_path):
    """A configured-looking limit that cannot work must fail loudly, not silently.

    A burst below one token never reaches the >= 1.0 grant threshold, so the
    bucket refuses every storage lookup forever while still reporting itself
    enabled: every issued key 401s permanently while static fleet credentials
    keep working. ``float()`` also accepts "nan" and "inf" -- NaN compares
    false against every threshold and so disables the guard without using the
    documented zero, and inf refills the whole burst on the first tick.
    """
    for burst in (0.5, 0.99):
        with pytest.raises(ValueError, match="lookup_burst must be >= 1"):
            FileKeyStore(tmp_path / "sub-one.json", lookup_rate=10.0, lookup_burst=burst)

    # Positive control: the smallest burst that CAN grant a token is accepted
    # and actually grants exactly one.
    store = FileKeyStore(
        tmp_path / "one.json", clock=lambda: 0.0, lookup_rate=10.0, lookup_burst=1.0
    )
    assert store._lookup_enabled

    async def take_twice():
        return [await store._take_lookup_token(), await store._take_lookup_token()]

    assert run(take_twice()) == [True, False]

    for name in ("DICON_KEYSTORE_LOOKUP_RATE", "DICON_KEYSTORE_LOOKUP_BURST"):
        for bad in ("nan", "inf", "-inf"):
            with pytest.raises(ValueError, match=f"{name} must be"):
                build_key_store_from_env(
                    {
                        "DICON_KEYSTORE": "file",
                        "DICON_KEYSTORE_PATH": str(tmp_path / "bad.json"),
                        name: bad,
                    }
                )
        with pytest.raises(ValueError, match=f"{name} must be positive or zero"):
            build_key_store_from_env(
                {
                    "DICON_KEYSTORE": "file",
                    "DICON_KEYSTORE_PATH": str(tmp_path / "bad.json"),
                    name: "-1",
                }
            )


def test_table_store_from_env_receives_the_lookup_limits(tmp_path):
    """The Table backend is the one this guard exists for; prove it is wired."""
    # An injected fake client keeps this offline. TableKeyStore is NEVER
    # verified against real Azure Table Storage anywhere in this tier.
    store = TableKeyStore(table_client=object(), lookup_rate=7.0, lookup_burst=9.0)
    assert (store._lookup_rate, store._lookup_burst) == (7.0, 9.0)
    assert store._lookup_enabled
    with pytest.raises(ValueError, match="lookup_burst must be >= 1"):
        TableKeyStore(table_client=object(), lookup_rate=7.0, lookup_burst=0.25)


def test_drained_warning_rearms_after_recovery(tmp_path, caplog):
    """A sustained drain must not report as quietly as a one-off blip."""
    clock = {"now": 0.0}
    store = FileKeyStore(
        tmp_path / "rearm.json", clock=lambda: clock["now"], lookup_rate=1.0, lookup_burst=1.0
    )

    async def drain():
        assert await store._take_lookup_token() is True
        assert await store._take_lookup_token() is False  # episode one

    async def recover_then_drain_again():
        clock["now"] = 10.0
        assert await store._take_lookup_token() is True  # refilled: re-arms
        assert await store._take_lookup_token() is False  # episode two

    with caplog.at_level("WARNING", logger="dicon_serve.keystore"):
        run(drain())
        run(recover_then_drain_again())
    drained = [r for r in caplog.records if r.getMessage() == "keystore.lookup_throttled"]
    assert len(drained) == 2, "two distinct drain episodes must log twice"


def test_lookup_throttle_refill_point_never_moves_backwards(tmp_path):
    """A stale timestamp must not replenish the bucket.

    ``verify`` samples ``now`` before it awaits, so under concurrency a caller
    can reach the bucket holding a timestamp older than one already recorded.
    An earlier revision advanced the refill point to whatever it was handed;
    a single backwards step then credited time that had already been spent and
    handed out a FULL burst with zero real time elapsed, leaving the sustained
    rate unbounded under exactly the concurrent load this guard exists to
    bound. The bucket must only ever move forward.
    """
    clock = {"now": 100.0}
    store = FileKeyStore(
        tmp_path / "backwards.json", clock=lambda: clock["now"], lookup_rate=10.0, lookup_burst=5.0
    )

    async def take(count):
        granted = 0
        for _ in range(count):
            if await store._take_lookup_token():
                granted += 1
        return granted

    async def drain_then_step_back():
        assert await take(5) == 5  # positive control: the bucket did work
        assert await store._take_lookup_token() is False  # now empty

        clock["now"] = 99.0  # a concurrent caller's older sample
        assert await store._take_lookup_token() is False

        clock["now"] = 100.0  # no real time has passed
        return await take(10)

    assert run(drain_then_step_back()) == 0
    assert store._lookup_refilled_at == 100.0

    async def real_time_still_refills():
        clock["now"] = 100.5  # half a second at 10/s == 5 tokens
        granted = 0
        for _ in range(10):
            if await store._take_lookup_token():
                granted += 1
        return granted

    assert run(real_time_still_refills()) == 5  # forward time is still honoured


def test_lookup_throttle_can_be_disabled_and_env_parses_limits(tmp_path):
    class CountingStore(FileKeyStore):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.gets = 0

        async def _get(self, key_id):
            self.gets += 1
            return await super()._get(key_id)

    async def check():
        store = CountingStore(
            tmp_path / "keys.json", lookup_rate=None, lookup_burst=None, track_last_used=False
        )
        for index in range(5):
            assert await store.verify(_unknown_token(index)) is None
        assert store.gets == 5
        default_store = FileKeyStore(tmp_path / "default.json", track_last_used=False)
        issued = await default_store.issue(label="default")
        assert await default_store.verify(issued.token) == issued.record

    run(check())
    assert build_key_store_from_env({}) is None
    store = build_key_store_from_env(
        {
            "DICON_KEYSTORE": "file",
            "DICON_KEYSTORE_PATH": str(tmp_path / "env.json"),
            "DICON_KEYSTORE_LOOKUP_RATE": "12.5",
            "DICON_KEYSTORE_LOOKUP_BURST": "7",
        }
    )
    assert store._lookup_rate == 12.5
    assert store._lookup_burst == 7
    disabled_rate = build_key_store_from_env(
        {
            "DICON_KEYSTORE": "file",
            "DICON_KEYSTORE_PATH": str(tmp_path / "disabled-rate.json"),
            "DICON_KEYSTORE_LOOKUP_RATE": "0",
        }
    )
    assert not disabled_rate._lookup_enabled
    disabled_burst = build_key_store_from_env(
        {
            "DICON_KEYSTORE": "file",
            "DICON_KEYSTORE_PATH": str(tmp_path / "disabled-burst.json"),
            "DICON_KEYSTORE_LOOKUP_BURST": "0",
        }
    )
    assert not disabled_burst._lookup_enabled
    with pytest.raises(ValueError, match="DICON_KEYSTORE_LOOKUP_RATE must be a number"):
        build_key_store_from_env(
            {
                "DICON_KEYSTORE": "file",
                "DICON_KEYSTORE_PATH": str(tmp_path / "bad.json"),
                "DICON_KEYSTORE_LOOKUP_RATE": "not-a-number",
            }
        )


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
        store = RecordingStore(tmp_path / "keys.json", clock=lambda: clock[0], last_used_seconds=60)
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
                raise Missing() from None

        def create_entity(self, entity):
            self.values[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)

        def update_entity(self, entity, mode):
            assert mode == "merge"
            self.values[(entity["PartitionKey"], entity["RowKey"])].update(entity)

        def query_entities(self, query_filter):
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


@pytest.mark.parametrize("fenced", [False, True])
def test_file_issue_refuses_raw_id_collision(tmp_path, monkeypatch, fenced):
    path = tmp_path / "keys.json"
    monkeypatch.setattr(keystore.secrets, "choice", lambda _: "f")

    async def check():
        store = FileKeyStore(path, track_last_used=False)
        if fenced:
            path.write_text(
                json.dumps([{"key_id": "f" * 16, "revoked_at": "2026-09-26T09:30:00.000000+00:00"}])
            )
        else:
            await store.issue(label="original")
        original = path.read_bytes()
        with pytest.raises(ValueError, match="already exists"):
            await store.issue(label="collision")
        assert path.read_bytes() == original
        if fenced:
            assert await store.verify("srk_" + "f" * 16 + "_" + "f" * 32) is None

    run(check())
