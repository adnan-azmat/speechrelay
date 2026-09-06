#!/usr/bin/env python3
"""Deterministic, idempotent offline aggregation over shipped usage batches.

Reads a local directory laid out exactly like the blob prefix,
``<input-dir>/usage/v1/<YYYY-MM-DD>/<batch file>``, reduces the cumulative
usage records inside, and emits one JSON report: the billing rollup per
``(key_id, project_id, mode)``, a grand total, and per-session detail. The
date is read from the ``usage/v1/<date>/`` path segment -- where the shipper
put the batch -- never from the file name and never from ``emitted_at``.

The Lago push is deliberately OUT OF SCOPE for this module: no HTTP client,
no Lago SDK, no guessed API shapes. This is the deterministic, idempotent
reducer a Lago push can later be built on.

Four facts govern the reduction:

1. Records are CUMULATIVE, never deltas. Aggregation takes the MAX per
   ``session_id``; summing would double-count on replay.
2. Billing is ``cumulative_audio_seconds`` -- audio PROCESSED. The submitted
   figure is carried only so an invoice can be reconciled against the
   ``session.completed`` event, and is legitimately larger: a session that
   submits audio and is then cancelled leaves accepted audio unconsumed, and
   billing it would charge for work never done.
3. Delivery to blob storage is at-least-once: the same batch can arrive again
   under the same or a different name. Identical records are deduplicated
   silently and counted as ``duplicate_records``; a record_id reappearing
   with DIFFERENT content is a conflict -- reported and failed, never
   silently resolved, because a billing system that hides a data-integrity
   failure is worse than one that stops.
4. ``project_id`` is attribution, not isolation. ``null`` is UNATTRIBUTED and
   legitimate -- every schema-v1 record (no ``project_id`` key at all)
   decodes that way, matching keystore.py's rule -- and is never dropped and
   never invented.

Exit status: 0 only on a clean aggregation. Non-zero when a malformed line
aborted the run, or when the report carries conflicts, refused unsupported
records, or (even tolerated) bad lines -- a tolerated run can never be
mistaken for a clean one. Standard library only. Never prints tokens,
transcripts, subscription ids or record bodies; ``key_id`` and ``project_id``
are public halves and do appear.

    scripts/usage_aggregate.py <input-dir> [--output PATH]
        [--tolerate-bad-lines] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import os
import re
import sys
from datetime import date
from pathlib import Path

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SUPPORTED_SCHEMA_VERSIONS = (1, 2)

# The schema-v2 record exactly as dicon_serve/service/usage.py emits it.
# Schema v1 predates project_id and is identical otherwise.
_COMMON_REQUIRED = (
    "schema_version",
    "record_id",
    "session_id",
    "key_id",
    "principal_kind",
    "mode",
    "cumulative_audio_seconds",
    "cumulative_submitted_audio_seconds",
    "seq",
    "emitted_at",
    "terminal",
    "reason",
)
_REQUIRED_BY_VERSION = {
    1: _COMMON_REQUIRED,
    2: _COMMON_REQUIRED + ("project_id",),
}


class BadLine(Exception):
    """A line that cannot be reduced; carries its location for the message."""

    def __init__(self, path: Path, lineno: int, reason: str) -> None:
        super().__init__(f"{path}:{lineno}: {reason}")
        self.path = path
        self.lineno = lineno
        self.reason = reason


@dataclasses.dataclass
class _Collection:
    variants: dict[str, list[dict]] = dataclasses.field(default_factory=dict)
    occurrences: dict[str, int] = dataclasses.field(default_factory=dict)
    dates: dict[str, set[str]] = dataclasses.field(default_factory=dict)
    bad_lines: int = 0
    unsupported: int = 0


def _path_date(parts: tuple[str, ...]) -> str | None:
    """The date of the first ``usage/v1/<date>/`` segment this file sits under.

    Files anywhere else (stray downloads, a future ``usage/v2`` prefix) carry
    no derivable date and are ignored rather than guessed at.
    """
    for i in range(len(parts) - 3):
        if parts[i] == "usage" and parts[i + 1] == "v1":
            candidate = parts[i + 2]
            if _DATE_RE.fullmatch(candidate):
                try:
                    date.fromisoformat(candidate)
                except ValueError:
                    continue
                return candidate
    return None


def _batch_files(root: Path) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            path = Path(dirpath) / name
            file_date = _path_date(path.relative_to(root).parts)
            if file_date is not None:
                found.append((path, file_date))
    return found


def _is_finite_seconds(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def _validate(raw: object) -> tuple[str, dict | None, str]:
    """Classify one parsed line.

    Returns ("ok", record, "") with the record normalized to the canonical
    billing fields, ("bad", None, reason), or ("unsupported", None, reason).
    A schema-v1 record gains ``project_id: None`` (UNATTRIBUTED).
    """
    if not isinstance(raw, dict):
        return "bad", None, "not a JSON object"
    if "schema_version" not in raw:
        return "bad", None, "missing required key 'schema_version'"
    version = raw["schema_version"]
    if isinstance(version, bool) or not isinstance(version, int):
        return "bad", None, "schema_version is not an integer"
    if version not in _SUPPORTED_SCHEMA_VERSIONS:
        return "unsupported", None, f"unsupported schema_version {version}"
    for key in _REQUIRED_BY_VERSION[version]:
        if key not in raw:
            return "bad", None, f"missing required key '{key}'"

    record_id = raw["record_id"]
    if not isinstance(record_id, str) or not record_id:
        return "bad", None, "record_id must be a non-empty string"
    session_id = raw["session_id"]
    if not isinstance(session_id, str) or not session_id:
        return "bad", None, "session_id must be a non-empty string"
    key_id = raw["key_id"]
    if key_id is not None and (not isinstance(key_id, str) or not key_id):
        return "bad", None, "key_id must be a non-empty string or null"
    project_id = None if version == 1 else raw["project_id"]
    if project_id is not None and (not isinstance(project_id, str) or not project_id):
        return "bad", None, "project_id must be a non-empty string or null"
    principal_kind = raw["principal_kind"]
    if not isinstance(principal_kind, str) or not principal_kind:
        return "bad", None, "principal_kind must be a non-empty string"
    mode = raw["mode"]
    if not isinstance(mode, str) or not mode:
        return "bad", None, "mode must be a non-empty string"
    seq = raw["seq"]
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
        return "bad", None, "seq must be a non-negative integer"
    emitted_at = raw["emitted_at"]
    if not isinstance(emitted_at, str) or not emitted_at:
        return "bad", None, "emitted_at must be a non-empty string"
    terminal = raw["terminal"]
    if not isinstance(terminal, bool):
        return "bad", None, "terminal must be a boolean"
    reason = raw["reason"]
    if reason is not None and not isinstance(reason, str):
        return "bad", None, "reason must be a string or null"
    if not _is_finite_seconds(raw["cumulative_audio_seconds"]):
        return "bad", None, "cumulative_audio_seconds must be a finite, non-negative number"
    if not _is_finite_seconds(raw["cumulative_submitted_audio_seconds"]):
        return (
            "bad",
            None,
            "cumulative_submitted_audio_seconds must be a finite, non-negative number",
        )
    return (
        "ok",
        {
            "schema_version": version,
            "record_id": record_id,
            "session_id": session_id,
            "key_id": key_id,
            "project_id": project_id,
            "principal_kind": principal_kind,
            "mode": mode,
            "cumulative_audio_seconds": raw["cumulative_audio_seconds"],
            "cumulative_submitted_audio_seconds": raw["cumulative_submitted_audio_seconds"],
            "seq": seq,
            "emitted_at": emitted_at,
            "terminal": terminal,
            "reason": reason,
        },
        "",
    )


def _collect(
    root: Path,
    coll: _Collection,
    *,
    tolerate_bad_lines: bool,
    since: date | None,
    until: date | None,
) -> None:
    for path, file_date in _batch_files(root):
        day = date.fromisoformat(file_date)
        if since is not None and day < since:
            continue
        if until is not None and day > until:
            continue
        data = path.read_bytes()
        for lineno, raw_line in enumerate(data.split(b"\n"), start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                text = stripped.decode("utf-8")
            except UnicodeDecodeError:
                status, record, reason = "bad", None, "not valid UTF-8"
            else:
                try:
                    raw = json.loads(text)
                except json.JSONDecodeError:
                    status, record, reason = "bad", None, "not valid JSON"
                else:
                    status, record, reason = _validate(raw)
            if status == "bad":
                if not tolerate_bad_lines:
                    raise BadLine(path, lineno, reason)
                coll.bad_lines += 1
                continue
            if status == "unsupported":
                coll.unsupported += 1
                continue
            assert record is not None
            rid = record["record_id"]
            coll.occurrences[rid] = coll.occurrences.get(rid, 0) + 1
            coll.dates.setdefault(rid, set()).add(file_date)
            variants = coll.variants.setdefault(rid, [])
            if record not in variants:
                variants.append(record)


def _merge(sessions: dict[str, dict], record: dict, dates: set[str]) -> None:
    session_id = record["session_id"]
    agg = sessions.get(session_id)
    if agg is None:
        agg = sessions[session_id] = {
            "audio": record["cumulative_audio_seconds"],
            "submitted": record["cumulative_submitted_audio_seconds"],
            "attr_order": None,
            "attr": None,
            "terminal": False,
            "reason_order": None,
            "reason": None,
            "record_count": 0,
            "dates": set(),
        }
    else:
        # CUMULATIVE, never deltas: max per session. Summing would
        # double-count on at-least-once redelivery.
        agg["audio"] = max(agg["audio"], record["cumulative_audio_seconds"])
        agg["submitted"] = max(agg["submitted"], record["cumulative_submitted_audio_seconds"])
    # Attribution rides the record with the highest seq; ties break on the
    # later emitted_at, then the lexically larger record_id, so the pick is
    # independent of file and line order.
    order = (record["seq"], record["emitted_at"], record["record_id"])
    if agg["attr_order"] is None or order > agg["attr_order"]:
        agg["attr_order"] = order
        agg["attr"] = {
            key: record[key] for key in ("key_id", "project_id", "mode", "principal_kind")
        }
    if record["terminal"]:
        agg["terminal"] = True
        if agg["reason_order"] is None or order > agg["reason_order"]:
            agg["reason_order"] = order
            agg["reason"] = record["reason"]
    agg["record_count"] += 1
    agg["dates"] |= dates


def _none_first(value: str | None) -> tuple[int, str]:
    return (0, "") if value is None else (1, value)


def _report(coll: _Collection) -> dict:
    conflicts: list[dict] = []
    sessions: dict[str, dict] = {}
    for rid in sorted(coll.variants):
        variants = coll.variants[rid]
        if len(variants) > 1:
            # Never silently pick one: name the record and every differing value.
            conflicts.append(
                {
                    "record_id": rid,
                    "values": sorted(variants, key=lambda rec: json.dumps(rec, sort_keys=True)),
                }
            )
            continue
        _merge(sessions, variants[0], coll.dates[rid])

    detail: list[dict] = []
    rollup: dict[tuple, dict] = {}
    grand_audio: int | float = 0
    # Iterate sessions in sorted order everywhere: float summation is
    # order-sensitive, and two runs over the same input must be byte-identical.
    for session_id in sorted(sessions):
        agg = sessions[session_id]
        attr = agg["attr"]
        detail.append(
            {
                "session_id": session_id,
                "key_id": attr["key_id"],
                "project_id": attr["project_id"],
                "principal_kind": attr["principal_kind"],
                "mode": attr["mode"],
                "cumulative_audio_seconds": agg["audio"],
                "cumulative_submitted_audio_seconds": agg["submitted"],
                "terminal": agg["terminal"],
                "reason": agg["reason"],
                "record_count": agg["record_count"],
                "dates": sorted(agg["dates"]),
            }
        )
        bucket = rollup.setdefault(
            (attr["key_id"], attr["project_id"], attr["mode"]), {"sessions": 0, "audio_seconds": 0}
        )
        bucket["sessions"] += 1
        # The billed figure: audio PROCESSED, never the submitted figure.
        bucket["audio_seconds"] += agg["audio"]
        grand_audio += agg["audio"]

    rollup_list = [
        {
            "key_id": key_id,
            "project_id": project_id,
            "mode": mode,
            "sessions": bucket["sessions"],
            "audio_seconds": bucket["audio_seconds"],
        }
        for (key_id, project_id, mode), bucket in sorted(
            rollup.items(),
            key=lambda item: (_none_first(item[0][0]), _none_first(item[0][1]), item[0][2]),
        )
    ]
    # Every occurrence after a record_id's first identical sighting is an
    # at-least-once redelivery.
    duplicate_records = sum(coll.occurrences.values()) - sum(
        len(variants) for variants in coll.variants.values()
    )
    return {
        "bad_lines": coll.bad_lines,
        "conflicts": conflicts,
        "duplicate_records": duplicate_records,
        "grand_total": {"audio_seconds": grand_audio, "sessions": len(sessions)},
        "records": len(coll.variants) - len(conflicts),
        "rollup": rollup_list,
        "session_detail": detail,
        "sessions": len(sessions),
        "unsupported_schema_records": coll.unsupported,
    }


def _date_arg(value: str) -> date:
    if not _DATE_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a real calendar date: {value!r}") from None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="usage_aggregate.py",
        description="Deterministic, idempotent aggregation over shipped usage batches.",
    )
    parser.add_argument(
        "input_dir",
        help="directory laid out like the blob prefix: "
        "<input-dir>/usage/v1/<YYYY-MM-DD>/<batch file>",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="write the JSON report to this path instead of stdout",
    )
    parser.add_argument(
        "--tolerate-bad-lines",
        action="store_true",
        help="count malformed lines in bad_lines instead of aborting; "
        "the run still exits non-zero when any are found",
    )
    parser.add_argument(
        "--since",
        type=_date_arg,
        default=None,
        help="only batches under this path date or later (inclusive)",
    )
    parser.add_argument(
        "--until",
        type=_date_arg,
        default=None,
        help="only batches under this path date or earlier (inclusive)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.since is not None and args.until is not None and args.since > args.until:
        parser.error("--since must not be after --until")
    root = Path(args.input_dir)
    if not root.is_dir():
        print(f"usage_aggregate: not a directory: {args.input_dir}", file=sys.stderr)
        return 2
    coll = _Collection()
    try:
        _collect(
            root,
            coll,
            tolerate_bad_lines=args.tolerate_bad_lines,
            since=args.since,
            until=args.until,
        )
    except BadLine as bad:
        print(
            f"usage_aggregate: bad line at {bad.path}:{bad.lineno}: {bad.reason}", file=sys.stderr
        )
        return 1
    report = _report(coll)
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is None:
        sys.stdout.write(text)
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    if report["bad_lines"]:
        print(f"usage_aggregate: {report['bad_lines']} bad line(s) tolerated", file=sys.stderr)
    if report["unsupported_schema_records"]:
        print(
            f"usage_aggregate: {report['unsupported_schema_records']} record(s) "
            f"refused: unsupported schema_version",
            file=sys.stderr,
        )
    if report["conflicts"]:
        print(
            f"usage_aggregate: {len(report['conflicts'])} conflicting record_id(s)", file=sys.stderr
        )
    if report["conflicts"] or report["unsupported_schema_records"] or report["bad_lines"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
