"""Guard the session bootstrap prompt against the ways it has actually gone stale.

`docs/SESSION_PROMPT.md` is the prompt a human pastes to start an orchestrator
session, and `~/repos/SpeechRelay/session-kickoff.md` is a symlink to it. On
2026-09-07 the versioned copy was two weeks old and still named
`perf/engine-efficiency` as the default branch, saying "there is no `main`",
while a separate untracked file outside any repository carried the current
text. Both halves of that failure are what these tests exist to prevent.

They check only what a machine can check. Whether the prose is still TRUE is
judgement and belongs to the session that ends.
"""

import datetime
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PROMPT = REPO_ROOT / "docs" / "SESSION_PROMPT.md"

# This module reads docs/SESSION_PROMPT.md, which a shipped image does not contain.
pytestmark = pytest.mark.requires_repo_checkout


@pytest.fixture(scope="module")
def text() -> str:
    return PROMPT.read_text(encoding="utf-8")


def test_prompt_exists_and_is_substantial(text: str):
    assert len(text) > 4000, "the bootstrap prompt has been truncated to a stub"


def test_last_updated_is_present_and_parseable(text: str):
    match = re.search(r"Last updated:\s*\*\*(\d{4}-\d{2}-\d{2})\*\*", text)
    assert match, "no parseable 'Last updated: **YYYY-MM-DD**' line"
    datetime.date.fromisoformat(match.group(1))


def test_maintenance_contract_is_still_stated(text: str):
    """Delete the contract and the next session has no instruction to update this."""
    assert "Every session must leave this file true" in text
    assert "docs/DECISIONS.md" in text


def test_named_default_branch_matches_the_manifest(text: str):
    """The stale copy named a branch that had stopped being the default."""
    import json

    manifest = json.loads((REPO_ROOT / ".speechrelay" / "repo.json").read_text())
    branch = manifest["repository"]["default_branch"]
    assert f"`{branch}`" in text or f" {branch} " in text, (
        f"the prompt never names the actual default branch {branch!r}"
    )
    stale = re.findall(r"`(perf/[\w./-]+)`", text)
    assert not stale, f"the prompt still names a superseded branch: {stale}"


def _resolves(sha: str) -> bool:
    result = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "cat-file", "-e", f"{sha}^{{commit}}"],
        capture_output=True,
    )
    return result.returncode == 0


def test_every_core_repo_sha_it_names_resolves(text: str):
    """A SHA that does not exist is a citation nobody can follow.

    Only lines that name THIS repository are checked: the prompt also quotes
    SHAs from the five sibling repositories, which cannot resolve here.

    A shallow clone does not contain the history to answer this, so the check
    is SKIPPED there rather than reported either way -- the CI fast tier checks
    out at the default depth, and asserting there would test the clone depth
    instead of the prompt. The governance job checks out `fetch-depth: 0` and is
    where this actually runs.
    """
    shallow = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "--is-shallow-repository"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if shallow != "false":
        pytest.skip("shallow clone: the history needed to resolve these SHAs is absent")
    unresolved = []
    for line in text.splitlines():
        if "dicon_serve" not in line:
            continue
        for sha in re.findall(r"`([0-9a-f]{7,40})`", line):
            if not _resolves(sha):
                unresolved.append((sha, line.strip()[:70]))
    assert not unresolved, f"prompt names dicon_serve SHAs that do not resolve: {unresolved}"
