"""The agent entrypoint must have exactly one source of truth.

`AGENTS.md` owns the working agreement. `CLAUDE.md` exists only because Claude
Code loads that name automatically. Two files with real content in them drift:
the sibling repos carried a full CLAUDE.md beside a full AGENTS.md for a day and
the pointer between them sat at line 139 of 150, below everything an agent would
act on first.

Here the fix is a symlink, so there is physically one file. These tests fail if
someone replaces it with a copy.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
CLAUDE = REPO_ROOT / "CLAUDE.md"
AGENTS = REPO_ROOT / "AGENTS.md"

# This module reads AGENTS.md and its CLAUDE.md symlink, neither in a shipped image.
pytestmark = pytest.mark.requires_repo_checkout


def test_agents_md_is_the_real_file() -> None:
    assert AGENTS.is_file() and not AGENTS.is_symlink(), (
        "AGENTS.md must be the real working agreement, not a link to something else"
    )
    assert AGENTS.stat().st_size > 0, "AGENTS.md is empty"


def test_claude_md_is_a_symlink_to_agents_md() -> None:
    assert CLAUDE.is_symlink(), (
        "CLAUDE.md must be a symlink to AGENTS.md, not a copy. A copy is how the "
        "two drift: an agent updates one and the other silently goes stale."
    )
    assert os.readlink(CLAUDE) == "AGENTS.md", (
        f"CLAUDE.md must point at AGENTS.md, not {os.readlink(CLAUDE)!r}"
    )


def test_both_names_resolve_to_identical_bytes() -> None:
    assert CLAUDE.read_bytes() == AGENTS.read_bytes(), (
        "CLAUDE.md and AGENTS.md must be the same bytes; they are the same file"
    )
