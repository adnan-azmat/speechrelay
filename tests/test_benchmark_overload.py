"""Fast policy tests for the overload benchmark; no service or model needed."""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import benchmark_overload as overload

_SLURM_DIR = Path(__file__).resolve().parents[1] / "slurm"

# slurm/ is excluded from the container build context (.dockerignore), while
# tests/ is COPY'd in, so this test runs in the image with no file to read.
# Skip on a MISSING DIRECTORY only: if it is present, a missing file is a real
# regression and must still fail.
requires_repo_slurm = pytest.mark.skipif(
    not _SLURM_DIR.is_dir(),
    reason="slurm/ is not present (packaged image, not a source checkout)",
)


def _session(*, post_lags=(0.105, 0.11), completed=True, close_code=None):
    return {"index": 0, "completed": completed, "close_code": close_code,
            "samples": [{"timestamp_s": 1.0, "lag_s": 0.10},
                        {"timestamp_s": 2.0, "lag_s": 0.10},
                        {"timestamp_s": 3.0, "lag_s": post_lags[0]},
                        {"timestamp_s": 4.0, "lag_s": post_lags[1]}]}


def _attempt(message=overload.SPEAKER_REFUSAL):
    return {"status": 503, "body": {"error": {"code": "overload",
            "retryable": True, "message": message}}}


def test_speaker_arm_passes_only_for_its_exact_refusal_message():
    report = overload.decide_verdict([_attempt()], [_session()], 3.0,
                                      overload.SPEAKER_REFUSAL)
    assert report["verdict"] == "PASS"


def test_wrong_cap_message_fails_even_when_it_is_retryable_overload():
    report = overload.decide_verdict([_attempt(overload.SESSION_REFUSAL)], [_session()],
                                      3.0, overload.SPEAKER_REFUSAL)
    assert report["verdict"] == "FAIL"
    assert not report["checks"]["all_attempts_refused_by_expected_cap"]


def test_rising_but_small_post_lag_slope_fails():
    # Delta is only 0.04 s, but 0.04 s/s is above the flat-lag policy limit.
    report = overload.decide_verdict([_attempt()], [_session(post_lags=(0.10, 0.14)),
                                      ], 3.0, overload.SPEAKER_REFUSAL)
    assert report["sessions"][0]["p99_delta_s"] < overload.P99_DELTA_LIMIT_S
    assert report["sessions"][0]["post_window_slope_s_per_s"] > overload.SLOPE_LIMIT_S_PER_S
    assert report["verdict"] == "FAIL"


def test_keepalive_timeout_is_not_normal_completion():
    report = overload.decide_verdict([_attempt()], [_session(close_code=1011)], 3.0,
                                      overload.SPEAKER_REFUSAL)
    assert report["verdict"] == "FAIL"
    assert not report["checks"]["all_established_completed_normally"]


def test_arm_service_cpus_narrows_the_mask_to_the_arm_width():
    """A 2-core arm handed the full model mask is not a 2-core worker.

    The refusal it proves is still real -- the speaker cap derives from
    DICON_THREADS -- but its "established session unaffected" measurement would
    run with more CPU than a shipped 2-core worker has, which is an easier test
    than the one being claimed.
    """
    assert overload.arm_service_cpus("28,29,30,31", 2) == "28,29"
    assert overload.arm_service_cpus("28,29,30,31", 4) == "28,29,30,31"


def test_arm_service_cpus_passes_through_when_unpinned():
    for value in (None, ""):
        assert overload.arm_service_cpus(value, 2) == value


def test_arm_service_cpus_refuses_a_mask_too_narrow_for_the_arm():
    with pytest.raises(SystemExit):
        overload.arm_service_cpus("28,29", 4)


@requires_repo_slurm
def test_sbatch_does_not_assign_to_the_special_SECONDS_variable():
    """`SECONDS` is a bash builtin that counts up from its assignment.

    `SECONDS=300` then reading `$SECONDS` a minute later yields 360, so the
    configured run length silently drifts upward and the >=120 guard validates
    elapsed time rather than the setting.
    """
    source = (Path(__file__).resolve().parents[1]
              / "slurm" / "benchmark_overload.sbatch").read_text()
    assert not re.search(r"^SECONDS=", source, re.MULTILINE)
    assert 'RUN_SECONDS=${DICON_BENCH_SECONDS:-300}' in source
    # No bare $SECONDS anywhere: every use must be the renamed variable.
    assert not re.search(r'\$SECONDS\b', source)
    assert not re.search(r'\$\{SECONDS\b', source)
