"""Guard the benchmark harness's `expected_num_speakers` policy.

Every capacity number this project published before issue #51 was measured
with sessions taking 1, 2, 3, 4 speakers in turn, which averages 2.5 reserved
ASR rows and never once produced a genuine 4-speaker load. The `cycle` policy
must therefore stay the DEFAULT: change it and every prior figure silently
stops being comparable to every later one.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

pytest.importorskip("soundfile")
pytest.importorskip("websockets")

from benchmark_service import _expected_speakers  # noqa: E402


def test_cycle_reproduces_the_historical_rotation():
    counts = [_expected_speakers("cycle", index) for index in range(8)]
    assert counts == [1, 2, 3, 4, 1, 2, 3, 4]


def test_cycle_is_the_default_of_the_cli_and_of_every_layer():
    # A default of anything else would silently rebase every published number.
    import inspect

    import benchmark_service

    for function in (benchmark_service._one_session, benchmark_service._arm):
        signature = inspect.signature(function)
        assert signature.parameters["expected_speakers"].default == "cycle"


@pytest.mark.parametrize("policy,expected", [("1", 1), ("2", 2), ("3", 3), ("4", 4)])
def test_a_fixed_policy_gives_every_session_the_same_count(policy, expected):
    assert [_expected_speakers(policy, index) for index in range(6)] == [expected] * 6


def test_auto_is_passed_through_as_the_protocol_literal():
    # The protocol's ExpectedSpeakerCount is Literal["auto", 1, 2, 3, 4]; "auto"
    # must stay a string, not become an int.
    assert _expected_speakers("auto", 0) == "auto"
    assert _expected_speakers("auto", 3) == "auto"


def test_four_is_the_ceiling_the_diarizer_actually_has():
    # Sortformer has exactly four speaker slots and there is no larger
    # checkpoint; the CLI must not offer a fifth.
    import benchmark_service

    source = Path(benchmark_service.__file__).read_text()
    assert '"cycle", "auto", "1", "2", "3", "4"' in source
    assert '"5"' not in source
