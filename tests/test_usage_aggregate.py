"""Fast checks for the offline usage-batch aggregator (SR-030, sub-part 3).

Synthetic batches only -- no model, no audio, no network, no real shipped
blobs. What is under test is the reducer's four governing facts: cumulative
records aggregate by MAX per session (never a sum), billing is audio
PROCESSED (never the submitted figure), at-least-once delivery is idempotent
but a conflicting record_id stops the run, and a null project_id is
UNATTRIBUTED -- legitimate, never dropped, never invented.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts/usage_aggregate.py"
_SCRIPT_SPEC = importlib.util.spec_from_file_location("usage_aggregate", _SCRIPT_PATH)
assert _SCRIPT_SPEC is not None and _SCRIPT_SPEC.loader is not None
_SCRIPT = importlib.util.module_from_spec(_SCRIPT_SPEC)
sys.modules[_SCRIPT_SPEC.name] = _SCRIPT
_SCRIPT_SPEC.loader.exec_module(_SCRIPT)


def _record(
    session_id: str = "s-1",
    seq: int = 0,
    audio: float = 0.0,
    submitted: float | None = None,
    key_id: str | None = "key-a",
    project_id: str | None = "proj-a",
    principal_kind: str = "key",
    mode: str = "mt",
    terminal: bool = False,
    reason: str | None = None,
    emitted_at: str = "2026-08-28T12:00:00.000Z",
    schema_version: int = 2,
    record_id: str | None = None,
) -> dict:
    """A record exactly as dicon_serve/service/usage.py emits it.

    Schema v1 predates project_id, so for it the key is absent entirely.
    """
    record = {
        "schema_version": schema_version,
        "record_id": record_id if record_id is not None else f"{session_id}:{seq}",
        "session_id": session_id,
        "key_id": key_id,
        "principal_kind": principal_kind,
        "mode": mode,
        "cumulative_audio_seconds": audio,
        "cumulative_submitted_audio_seconds": submitted if submitted is not None else audio,
        "seq": seq,
        "emitted_at": emitted_at,
        "terminal": terminal,
        "reason": reason if terminal else None,
    }
    if schema_version == 2:
        record["project_id"] = project_id
    return record


def _write_batch(root: Path, batch_date: str, name: str, records: list[dict]) -> Path:
    path = root / "usage" / "v1" / batch_date / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(record, sort_keys=True) + "\n" for record in records), encoding="utf-8"
    )
    return path


def _run(root: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> tuple[int, str, str]:
    rc = _SCRIPT.main([str(root), *extra])
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def _report_of(
    root: Path, capsys: pytest.CaptureFixture[str], *extra: str
) -> tuple[int, dict, str]:
    rc, out, err = _run(root, capsys, *extra)
    return rc, json.loads(out), err


def test_aggregation_takes_max_per_session_not_sum(tmp_path: Path, capsys) -> None:
    """Cumulative records replayed or re-emitted must never be summed."""
    _write_batch(
        tmp_path,
        "2026-08-28",
        "batch-a",
        [
            _record(seq=0, audio=10.0),
            _record(seq=1, audio=20.0),
            _record(seq=2, audio=30.0, terminal=True, reason="completed"),
        ],
    )
    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    assert report["grand_total"] == {"audio_seconds": 30.0, "sessions": 1}
    (session,) = report["session_detail"]
    assert session["cumulative_audio_seconds"] == 30.0
    assert session["record_count"] == 3


def test_two_sessions_sum_their_maxima(tmp_path: Path, capsys) -> None:
    _write_batch(
        tmp_path,
        "2026-08-28",
        "batch-a",
        [
            _record(session_id="s-1", seq=0, audio=10.0),
            _record(session_id="s-1", seq=1, audio=30.0, terminal=True, reason="completed"),
            _record(session_id="s-2", seq=0, audio=5.0, terminal=True, reason="completed"),
        ],
    )
    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    assert report["grand_total"] == {"audio_seconds": 35.0, "sessions": 2}


def test_two_runs_over_the_same_input_are_byte_identical(tmp_path: Path, capsys) -> None:
    _write_batch(
        tmp_path,
        "2026-08-28",
        "batch-a",
        [
            _record(seq=0, audio=10.0),
            _record(seq=1, audio=30.0, terminal=True, reason="completed"),
        ],
    )
    rc1, out1, _ = _run(tmp_path, capsys)
    rc2, out2, _ = _run(tmp_path, capsys)
    assert rc1 == rc2 == 0
    assert out1 == out2


def test_at_least_once_redelivery_is_deduplicated_and_counted(tmp_path: Path, capsys) -> None:
    """The same batch arriving under a second name changes no billed figure."""
    records = [
        _record(session_id="s-1", seq=0, audio=10.0),
        _record(session_id="s-1", seq=1, audio=20.0),
        _record(session_id="s-1", seq=2, audio=30.0, terminal=True, reason="completed"),
        _record(session_id="s-2", seq=0, audio=5.0, terminal=True, reason="completed"),
    ]
    batch = _write_batch(tmp_path, "2026-08-28", "batch-a", records)
    rc, once, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    assert once["duplicate_records"] == 0

    batch.with_name("batch-a.redelivered").write_bytes(batch.read_bytes())
    rc, twice, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    assert twice["duplicate_records"] == len(records)
    assert twice["grand_total"] == once["grand_total"]
    once_no_count = {key: value for key, value in once.items() if key != "duplicate_records"}
    twice_no_count = {key: value for key, value in twice.items() if key != "duplicate_records"}
    assert twice_no_count == once_no_count


def test_line_and_file_order_do_not_change_the_answer(tmp_path: Path, capsys) -> None:
    records_day1 = [
        _record(session_id="s-1", seq=0, audio=10.0, emitted_at="2026-08-28T10:00:00.000Z"),
        _record(
            session_id="s-2",
            seq=0,
            audio=7.0,
            emitted_at="2026-08-28T10:01:00.000Z",
            terminal=True,
            reason="completed",
        ),
    ]
    records_day2 = [
        _record(session_id="s-1", seq=1, audio=20.0, emitted_at="2026-08-29T10:00:00.000Z"),
        _record(
            session_id="s-1",
            seq=2,
            audio=40.0,
            emitted_at="2026-08-29T10:01:00.000Z",
            terminal=True,
            reason="completed",
        ),
    ]
    ordered = tmp_path / "ordered"
    _write_batch(ordered, "2026-08-28", "a-first", records_day1)
    _write_batch(ordered, "2026-08-29", "b-second", records_day2)
    shuffled = tmp_path / "shuffled"
    _write_batch(shuffled, "2026-08-29", "zz", list(reversed(records_day2)))
    _write_batch(shuffled, "2026-08-28", "aa", list(reversed(records_day1)))

    rc1, out1, _ = _run(ordered, capsys)
    rc2, out2, _ = _run(shuffled, capsys)
    assert rc1 == rc2 == 0
    assert out1 == out2


def test_billing_uses_processed_seconds_not_submitted(tmp_path: Path, capsys) -> None:
    """A cancelled session with queued audio bills only what was processed."""
    _write_batch(
        tmp_path,
        "2026-08-28",
        "batch-a",
        [
            _record(seq=0, audio=12.0, submitted=30.0, terminal=True, reason="cancelled"),
        ],
    )
    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    assert report["grand_total"]["audio_seconds"] == 12.0
    (bucket,) = report["rollup"]
    assert bucket["audio_seconds"] == 12.0
    (session,) = report["session_detail"]
    assert session["cumulative_audio_seconds"] == 12.0
    assert session["cumulative_submitted_audio_seconds"] == 30.0


def test_schema_v1_aggregates_as_unattributed_and_is_not_dropped(tmp_path: Path, capsys) -> None:
    _write_batch(
        tmp_path,
        "2026-08-28",
        "batch-a",
        [
            _record(schema_version=1, audio=7.5, terminal=True, reason="completed"),
        ],
    )
    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    assert report["sessions"] == 1
    (session,) = report["session_detail"]
    assert session["project_id"] is None
    assert session["cumulative_audio_seconds"] == 7.5
    (bucket,) = report["rollup"]
    assert bucket["project_id"] is None
    assert bucket["audio_seconds"] == 7.5


def test_unknown_schema_version_is_refused_and_not_aggregated(tmp_path: Path, capsys) -> None:
    """Silently ignoring a future record under-bills; coercing it mis-bills."""
    future = _record(session_id="s-future", audio=99.0)
    future["schema_version"] = 3
    _write_batch(
        tmp_path,
        "2026-08-28",
        "batch-a",
        [
            _record(session_id="s-known", audio=5.0, terminal=True, reason="completed"),
            future,
        ],
    )
    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc != 0
    assert report["unsupported_schema_records"] == 1
    assert report["sessions"] == 1
    assert report["grand_total"]["audio_seconds"] == 5.0


def test_conflicting_record_id_is_reported_and_fails(tmp_path: Path, capsys) -> None:
    """Two contents under one record_id is a data-integrity failure, never hidden."""
    good = _record(audio=10.0)
    evil = dict(good)
    evil["cumulative_audio_seconds"] = 99.0
    _write_batch(tmp_path, "2026-08-28", "batch-a", [good, evil])
    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc != 0
    (conflict,) = report["conflicts"]
    assert conflict["record_id"] == "s-1:0"
    assert {value["cumulative_audio_seconds"] for value in conflict["values"]} == {10.0, 99.0}
    assert report["sessions"] == 0
    assert report["grand_total"]["audio_seconds"] == 0


@pytest.mark.parametrize(
    "bad_line",
    [
        "this is not json",
        json.dumps({"schema_version": 2}),
        json.dumps(_record(audio=-1.0)),
        json.dumps(_record(audio=float("inf"))),
    ],
)
def test_malformed_line_aborts_naming_file_and_line(tmp_path: Path, capsys, bad_line: str) -> None:
    batch = _write_batch(tmp_path, "2026-08-28", "batch-a", [_record(audio=1.0)])
    with batch.open("a", encoding="utf-8") as handle:
        handle.write(bad_line + "\n")
    rc, out, err = _run(tmp_path, capsys)
    assert rc != 0
    assert out == ""
    assert str(batch) in err
    assert ":2:" in err


def test_tolerate_bad_lines_counts_them_and_still_fails(tmp_path: Path, capsys) -> None:
    """A tolerated run can never be mistaken for a clean one."""
    batch = _write_batch(tmp_path, "2026-08-28", "batch-a", [_record(audio=1.0)])
    with batch.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
    rc, report, err = _report_of(tmp_path, capsys, "--tolerate-bad-lines")
    assert rc != 0
    assert report["bad_lines"] == 1
    assert report["grand_total"]["audio_seconds"] == 1.0
    assert "1 bad line(s) tolerated" in err


def test_since_until_filter_on_path_date_and_midnight_straddle_lists_both(
    tmp_path: Path, capsys
) -> None:
    """The filter follows the usage/v1/<date>/ segment, not emitted_at."""
    _write_batch(
        tmp_path,
        "2026-08-28",
        "b-1",
        [
            _record(seq=0, audio=10.0, emitted_at="2026-08-28T23:59:59.000Z"),
        ],
    )
    # Path date is the 29th although emitted_at is before midnight: a filter
    # that (wrongly) used emitted_at would drop this record from --since 29.
    _write_batch(
        tmp_path,
        "2026-08-29",
        "b-2",
        [
            _record(
                seq=1,
                audio=25.0,
                emitted_at="2026-08-28T23:59:59.500Z",
                terminal=True,
                reason="completed",
            ),
        ],
    )

    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    (session,) = report["session_detail"]
    assert session["dates"] == ["2026-08-28", "2026-08-29"]
    assert session["cumulative_audio_seconds"] == 25.0

    rc, report, _ = _report_of(tmp_path, capsys, "--since", "2026-08-29")
    assert rc == 0
    (session,) = report["session_detail"]
    assert session["dates"] == ["2026-08-29"]
    assert session["cumulative_audio_seconds"] == 25.0

    rc, report, _ = _report_of(tmp_path, capsys, "--until", "2026-08-28")
    assert rc == 0
    (session,) = report["session_detail"]
    assert session["dates"] == ["2026-08-28"]
    assert session["cumulative_audio_seconds"] == 10.0
    assert session["terminal"] is False
    assert session["reason"] is None

    rc, report, _ = _report_of(tmp_path, capsys, "--since", "2026-08-30")
    assert rc == 0
    assert report["sessions"] == 0


def test_rollup_key_is_key_project_mode(tmp_path: Path, capsys) -> None:
    """Two projects under one key stay separate; project_id is attribution."""
    _write_batch(
        tmp_path,
        "2026-08-28",
        "batch-a",
        [
            _record(
                session_id="s-1",
                key_id="key-a",
                project_id="proj-a",
                mode="mt",
                audio=10.0,
                terminal=True,
                reason="completed",
            ),
            _record(
                session_id="s-2",
                key_id="key-a",
                project_id="proj-b",
                mode="mt",
                audio=20.0,
                terminal=True,
                reason="completed",
            ),
            _record(
                session_id="s-3",
                key_id="key-a",
                project_id="proj-a",
                mode="ts",
                audio=30.0,
                terminal=True,
                reason="completed",
            ),
            _record(
                session_id="s-4",
                key_id="key-b",
                project_id="proj-a",
                mode="mt",
                audio=40.0,
                terminal=True,
                reason="completed",
            ),
        ],
    )
    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    entries = {
        (bucket["key_id"], bucket["project_id"], bucket["mode"]): bucket["audio_seconds"]
        for bucket in report["rollup"]
    }
    assert entries == {
        ("key-a", "proj-a", "mt"): 10.0,
        ("key-a", "proj-b", "mt"): 20.0,
        ("key-a", "proj-a", "ts"): 30.0,
        ("key-b", "proj-a", "mt"): 40.0,
    }
    assert report["grand_total"]["audio_seconds"] == 100.0


def test_output_contains_no_secret_key_names(tmp_path: Path, capsys) -> None:
    _write_batch(
        tmp_path,
        "2026-08-28",
        "batch-a",
        [
            _record(terminal=True, reason="completed"),
        ],
    )
    rc, out, _ = _run(tmp_path, capsys)
    assert rc == 0
    forbidden = {"token", "secret", "salt", "digest"}

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                assert key not in forbidden
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(json.loads(out))


def test_attribution_uses_highest_seq_then_emitted_at_then_record_id(
    tmp_path: Path, capsys
) -> None:
    _write_batch(
        tmp_path,
        "2026-08-28",
        "batch-a",
        [
            _record(
                session_id="s-1",
                record_id="s-1:x",
                seq=5,
                key_id="key-early",
                project_id="proj-early",
                emitted_at="2026-08-28T12:00:00.000Z",
                audio=1.0,
            ),
            _record(
                session_id="s-1",
                record_id="s-1:y",
                seq=5,
                key_id="key-late",
                project_id="proj-late",
                emitted_at="2026-08-28T12:00:01.000Z",
                audio=2.0,
            ),
            _record(
                session_id="s-2",
                record_id="s-2:a",
                seq=0,
                key_id="key-a",
                emitted_at="2026-08-28T12:00:00.000Z",
                audio=1.0,
            ),
            _record(
                session_id="s-2",
                record_id="s-2:b",
                seq=0,
                key_id="key-b",
                emitted_at="2026-08-28T12:00:00.000Z",
                audio=2.0,
            ),
            _record(
                session_id="s-3",
                record_id="s-3:9",
                seq=9,
                key_id="key-high",
                emitted_at="2026-08-28T11:00:00.000Z",
                audio=1.0,
            ),
            _record(
                session_id="s-3",
                record_id="s-3:1",
                seq=1,
                key_id="key-low",
                emitted_at="2026-08-28T12:00:00.000Z",
                audio=2.0,
            ),
        ],
    )
    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    by_id = {session["session_id"]: session for session in report["session_detail"]}
    assert (by_id["s-1"]["key_id"], by_id["s-1"]["project_id"]) == ("key-late", "proj-late")
    assert by_id["s-2"]["key_id"] == "key-b"
    assert by_id["s-3"]["key_id"] == "key-high"


def test_terminal_is_any_and_reason_comes_from_the_terminal_record(tmp_path: Path, capsys) -> None:
    _write_batch(
        tmp_path,
        "2026-08-28",
        "batch-a",
        [
            _record(session_id="s-1", seq=0, audio=1.0),
            _record(session_id="s-1", seq=1, audio=2.0, terminal=True, reason="completed"),
            _record(session_id="s-2", seq=0, audio=3.0),
        ],
    )
    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    by_id = {session["session_id"]: session for session in report["session_detail"]}
    assert by_id["s-1"]["terminal"] is True
    assert by_id["s-1"]["reason"] == "completed"
    assert by_id["s-2"]["terminal"] is False
    assert by_id["s-2"]["reason"] is None


def test_empty_input_is_a_clean_zero_report(tmp_path: Path, capsys) -> None:
    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    assert report["grand_total"] == {"audio_seconds": 0, "sessions": 0}
    assert report["session_detail"] == []
    assert report["rollup"] == []
    assert report["conflicts"] == []
    assert report["duplicate_records"] == 0


def test_files_outside_the_usage_v1_layout_are_ignored(tmp_path: Path, capsys) -> None:
    _write_batch(tmp_path, "2026-08-28", "batch-a", [_record(audio=4.0)])
    (tmp_path / "stray.jsonl").write_text("not even json\n", encoding="utf-8")
    (tmp_path / "usage" / "v2" / "2026-08-28").mkdir(parents=True)
    (tmp_path / "usage" / "v2" / "2026-08-28" / "batch").write_text(
        "not read either\n", encoding="utf-8"
    )
    (tmp_path / "usage" / "v1" / "2026-13-01").mkdir(parents=True)
    (tmp_path / "usage" / "v1" / "2026-13-01" / "batch").write_text(
        "no such date\n", encoding="utf-8"
    )
    rc, report, _ = _report_of(tmp_path, capsys)
    assert rc == 0
    assert report["grand_total"]["audio_seconds"] == 4.0


def test_output_flag_writes_the_report_to_a_file(tmp_path: Path, capsys) -> None:
    _write_batch(tmp_path, "2026-08-28", "batch-a", [_record(audio=2.5)])
    out_path = tmp_path / "reports" / "report.json"
    rc, out, _ = _run(tmp_path, capsys, "--output", str(out_path))
    assert rc == 0
    assert out == ""
    report = json.loads(out_path.read_text(encoding="utf-8"))
    assert report["grand_total"]["audio_seconds"] == 2.5


def test_bad_date_argument_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _SCRIPT.main([str(tmp_path), "--since", "2026-13-45"])
    assert excinfo.value.code == 2
