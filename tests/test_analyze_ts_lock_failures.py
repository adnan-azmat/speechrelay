"""Pure, tiny-fixture tests for the TS lock-failure descriptive analysis."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "analyze_ts_lock_failures", ROOT / "scripts/analyze_ts_lock_failures.py"
)
assert SPEC and SPEC.loader
ANALYSIS = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = ANALYSIS
SPEC.loader.exec_module(ANALYSIS)


def _grid(tiers):
    chunks = ['File type = "ooTextFile"', 'Object class = "TextGrid"']
    for number, (speaker, intervals) in enumerate(tiers, 1):
        chunks.extend(
            [
                f"item [{number}]:",
                '    class = "IntervalTier"',
                f'    name = "{speaker}"',
                "    xmin = 0",
                "    xmax = 10",
                f"    intervals: size = {len(intervals)}",
            ]
        )
        for index, (start, end, text) in enumerate(intervals, 1):
            chunks.extend(
                [
                    f"    intervals [{index}]:",
                    f"        xmin = {start}",
                    f"        xmax = {end}",
                    f'        text = "{text}"',
                ]
            )
    return "\n".join(chunks) + "\n"


def _report(rows):
    counts = ANALYSIS.classify_outcomes(rows)
    return {
        "sessions": rows,
        "summary": counts,
        "cutset_sha256": "cut",
        "source_manifest_sha256": "source",
    }


def _row(session, target, admitted, correct, textgrid="grid.TextGrid", present=True):
    return {
        "session_id": session,
        "textgrid": textgrid,
        "target_present": present,
        "target_speaker": target,
        "admitted": admitted,
        "correct_slot": correct,
    }


def test_textgrid_parser_returns_active_and_silent_intervals(tmp_path):
    path = tmp_path / "grid.TextGrid"
    path.write_text(_grid([("1089", [(0, 1, "WORDS"), (1, 2, "")]), ("121", [(0, 2, "OTHER")])]))
    tiers = ANALYSIS.parse_textgrid(path)
    assert list(tiers) == ["1089", "121"]
    assert tiers["1089"] == [(0.0, 1.0, "WORDS"), (1.0, 2.0, "")]
    assert ANALYSIS.active_intervals(tiers["1089"]) == [(0.0, 1.0)]


def test_overlap_is_interval_intersection_not_total_duration():
    # Each speaker has 4 active seconds, while the actual overlap is only 2.
    assert ANALYSIS.overlap_seconds([(0, 2), (4, 6)], [(1, 3), (5, 7)]) == 2


def test_outcomes_classify_present_rows_and_ignore_absent():
    counts = ANALYSIS.classify_outcomes(
        [
            _row("correct", "1", True, True),
            _row("wrong", "1", True, False),
            _row("rejected", "1", False, False),
            _row("absent", "1", True, False, present=False),
        ]
    )
    assert counts == {
        "target_present_sessions": 3,
        "correct_target_locks": 1,
        "wrong_speaker_locks": 1,
        "false_rejections": 1,
    }


def test_instrument_guard_exits_on_named_summary_mismatch():
    report = _report([_row("one", "1", True, True)])
    report["summary"]["wrong_speaker_locks"] = 7
    with pytest.raises(SystemExit, match=r"wrong_speaker_locks.*rows=0, summary=7"):
        ANALYSIS.guard_summary(report)


def test_bad_textgrids_are_reported_and_absent_from_strata(tmp_path):
    (tmp_path / "one.TextGrid").write_text(_grid([("1", [(0, 1, "A")])]))
    (tmp_path / "missing.TextGrid").write_text(_grid([("1", [(0, 1, "A")]), ("2", [(0, 1, "B")])]))
    report = _report(
        [
            _row("one-tier", "1", True, True, "one.TextGrid"),
            _row("target-absent", "9", True, False, "missing.TextGrid"),
        ]
    )
    result = ANALYSIS.analyze_report(report, tmp_path, {"1": "F", "2": "M"})
    assert result["eligible_sessions"] == 0
    assert {item["session_id"] for item in result["excluded_sessions"]} == {
        "one-tier",
        "target-absent",
    }
    assert "exactly 2 tiers" in result["excluded_sessions"][0]["reason"]
    assert "absent from tiers" in result["excluded_sessions"][1]["reason"]
    assert all(level["n"] == 0 for stratum in result["strata"] for level in stratum["levels"])


def test_wilson_interval_known_value_and_boundaries():
    assert ANALYSIS.wilson_interval(2, 10) == pytest.approx([0.056682, 0.509838], abs=1e-6)
    for interval in (ANALYSIS.wilson_interval(0, 10), ANALYSIS.wilson_interval(10, 10)):
        assert 0 <= interval[0] <= interval[1] <= 1


def test_fisher_exact_two_sided_known_small_table():
    assert ANALYSIS.fisher_exact_two_sided(1, 9, 11, 3) == pytest.approx(0.002759456, abs=1e-6)
