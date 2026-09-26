"""TableKeyStore over the real Azure Table SDK, with only the socket replaced (#217).

The control plane revokes a key it never managed to publish by merging a row
that holds only ``revoked_at``. That row is the fence against a late create:
nothing may overwrite it, and the worker must read it as no usable key. These
tests run ``azure-data-tables`` and azure-core's requests transport against an
in-process table, so the SDK's own methods, verbs and error mapping are what is
exercised. The SDK is in ``requirements.txt`` (CI installs it); where it is
absent these tests skip.
"""

import asyncio
import base64
import io
import json
import re
import sys
from urllib.parse import unquote

import pytest

from dicon_serve.service.keystore import (
    _ALPHABET,
    _PARTITION,
    _SECRET_LENGTH,
    KeyRecord,
    TableKeyStore,
    _StoredKey,
    _utcnow,
)

_FENCED = "f" * 16
_REVOKED_AT = "2026-09-26T09:30:00.000000+00:00"


@pytest.fixture
def sdk():
    before = set(sys.modules)
    tables = pytest.importorskip("azure.data.tables")
    requests = pytest.importorskip("requests")
    yield tables, requests
    # test_verify_table_keystore asserts the rest of the tier never loads azure.
    for name in set(sys.modules) - before:
        if name == "azure" or name.startswith("azure."):
            del sys.modules[name]


def _server(requests):
    import urllib3

    class Table(requests.adapters.BaseAdapter):
        """One table, answering the Table REST verbs the store uses."""

        def __init__(self):
            super().__init__()
            self.rows = {}
            self.version = 0

        def _reply(self, request, status, body=None, etag=None):
            response = requests.Response()
            response.status_code = status
            response.request = request
            response.url = request.url
            response.headers["Content-Type"] = "application/json;odata=minimalmetadata"
            if etag:
                response.headers["ETag"] = etag
            response._content = b"" if body is None else json.dumps(body).encode()
            # azure-core sets a flag on the urllib3 response, so it must exist.
            response.raw = urllib3.HTTPResponse(
                body=io.BytesIO(response._content), status=status, preload_content=False
            )
            return response

        def _error(self, request, status, code):
            body = {"odata.error": {"code": code, "message": {"lang": "en-US", "value": code}}}
            response = self._reply(request, status, body)
            response.headers["x-ms-error-code"] = code
            return response

        def _etag(self):
            self.version += 1
            return f"W/\"datetime'{self.version}'\""

        def _entity(self, key):
            row = self.rows[key]
            return {**row["data"], "odata.etag": row["etag"]}

        def send(self, request, **kwargs):
            path = unquote(request.path_url.split("?")[0])
            point = re.fullmatch(r"/apikeys\(PartitionKey='(.+)',RowKey='(.+)'\)", path)
            key = point.groups() if point else None
            body = json.loads(request.body) if request.body else {}
            if request.method == "POST" and path == "/apikeys":
                key = (body["PartitionKey"], body["RowKey"])
                if key in self.rows:
                    return self._error(request, 409, "EntityAlreadyExists")
                self.rows[key] = {"data": body, "etag": self._etag()}
                return self._reply(request, 204, etag=self.rows[key]["etag"])
            if request.method == "GET" and path == "/apikeys()":
                return self._reply(request, 200, {"value": [self._entity(k) for k in self.rows]})
            if key is None:
                raise AssertionError(f"unexpected {request.method} {path}")
            if request.method == "GET":
                if key not in self.rows:
                    return self._error(request, 404, "ResourceNotFound")
                return self._reply(request, 200, self._entity(key), self.rows[key]["etag"])
            if request.method == "PUT":  # upsert, Replace mode
                self.rows[key] = {"data": body, "etag": self._etag()}
                return self._reply(request, 204, etag=self.rows[key]["etag"])
            if request.method == "PATCH":  # update or upsert, Merge mode
                if_match = request.headers.get("If-Match")
                if key not in self.rows:
                    if if_match:
                        return self._error(request, 404, "ResourceNotFound")
                    self.rows[key] = {"data": {}, "etag": ""}
                elif if_match not in (None, "*", self.rows[key]["etag"]):
                    return self._error(request, 412, "UpdateConditionNotSatisfied")
                self.rows[key] = {"data": {**self.rows[key]["data"], **body}, "etag": self._etag()}
                return self._reply(request, 204, etag=self.rows[key]["etag"])
            raise AssertionError(f"unexpected {request.method} {path}")

        def close(self):
            pass

    return Table()


def _store(sdk, table):
    tables, requests = sdk
    from azure.core import MatchConditions
    from azure.core.credentials import AzureNamedKeyCredential
    from azure.core.pipeline.transport import RequestsTransport

    session = requests.Session()
    session.mount("https://", table)
    client = tables.TableClient(
        "https://account.table.core.windows.net",
        "apikeys",
        credential=AzureNamedKeyCredential("account", base64.b64encode(b"0" * 32).decode()),
        transport=RequestsTransport(session=session, session_owner=False),
    )
    store = TableKeyStore(table_client=client, track_last_used=False, consumption_backoff=0.0)
    # Production builds these from the SDK's enums; an injected client gets the
    # plain spellings the in-memory fakes accept.
    store._update_mode = tables.UpdateMode.MERGE
    store._match_condition = MatchConditions.IfNotModified
    return store


def _fence(table):
    """The row control's revoke leaves for a key it never published."""
    table.rows[(_PARTITION, _FENCED)] = {
        "data": {"PartitionKey": _PARTITION, "RowKey": _FENCED, "revoked_at": _REVOKED_AT},
        "etag": 'W/"fence"',
    }


def test_issuing_inserts_and_cannot_overwrite_a_revocation_row(sdk):
    from azure.core.exceptions import ResourceExistsError

    table = _server(sdk[1])
    _fence(table)
    store = _store(sdk, table)

    async def check():
        issued = await store.issue(label="operator")
        assert await store.verify(issued.token) == issued.record

        late = _StoredKey(
            KeyRecord(_FENCED, "late", _utcnow(), None, None), b"\x01" * 16, b"\x02" * 32
        )
        with pytest.raises(ResourceExistsError):
            await store._put(late)

    asyncio.run(check())
    fence = table.rows[(_PARTITION, _FENCED)]["data"]
    assert fence == {"PartitionKey": _PARTITION, "RowKey": _FENCED, "revoked_at": _REVOKED_AT}


def test_a_revocation_row_reads_as_no_key_on_every_path(sdk):
    table = _server(sdk[1])
    _fence(table)
    store = _store(sdk, table)

    async def check():
        assert await store.verify(f"srk_{_FENCED}_{_ALPHABET[0] * _SECRET_LENGTH}") is None
        await store.add_consumption(_FENCED, 12.5)
        assert await store.revoke(_FENCED) is False

        issued = await store.issue(label="listed")
        await store.add_consumption(issued.record.key_id, 3.0)
        assert [record.key_id for record in await store.list_keys()] == [issued.record.key_id]
        assert (await store.verify(issued.token)).consumed_audio_seconds == 3.0

    asyncio.run(check())
    fence = table.rows[(_PARTITION, _FENCED)]["data"]
    assert fence == {"PartitionKey": _PARTITION, "RowKey": _FENCED, "revoked_at": _REVOKED_AT}
