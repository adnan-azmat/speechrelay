from collections import OrderedDict
from unittest.mock import Mock

import pytest

from dicon_serve.service.config import ServiceConfig
from dicon_serve.service.protocol import Mode, SessionCreate
from dicon_serve.service.scheduler import Scheduler


def _create(tmp_path, request, **config):
    scheduler = Scheduler(Mock, ServiceConfig(content_spool_path=str(tmp_path), **config))
    engine = Mock()
    engine.open.return_value = None
    engine.metrics.return_value = {}
    sessions = OrderedDict()
    accepted = scheduler._create(sessions, engine, request)
    return scheduler, engine, sessions[accepted.session_id]


@pytest.mark.parametrize("store_content", [None, False])
def test_absent_or_false_store_content_writes_nothing(tmp_path, store_content):
    scheduler, _, session = _create(tmp_path, SessionCreate(mode=Mode.MT,
                                                              store_content=store_content))
    scheduler._emit(session, "completed", {"reason": "completed"})
    scheduler._content_recorder.shutdown()
    assert not list(tmp_path.iterdir())


def test_true_store_content_clamps_retention_and_writes_cancelled_manifest(tmp_path, caplog):
    scheduler, engine, session = _create(
        tmp_path, SessionCreate(mode=Mode.MT, store_content=True, retention_seconds=999999),
    )
    assert session.content_retention_seconds == 604800
    assert any(record.message == "content.retention_clamped" for record in caplog.records)
    scheduler._cancel(OrderedDict([(session.session_id, session)]), engine,
                      session.session_id, "websocket disconnect")
    scheduler._content_recorder.shutdown()
    assert (tmp_path / session.session_id / "manifest.json").exists()
    assert "\"reason\":\"cancelled\"" in (tmp_path / session.session_id / "manifest.json").read_text()


@pytest.mark.parametrize("retention", [0, -1])
def test_non_positive_retention_disables_content(tmp_path, retention):
    scheduler, _, session = _create(tmp_path, SessionCreate(mode=Mode.MT,
                                                              store_content=True,
                                                              retention_seconds=retention))
    assert not session.store_content
    scheduler._content_recorder.shutdown()
    assert not list(tmp_path.iterdir())
