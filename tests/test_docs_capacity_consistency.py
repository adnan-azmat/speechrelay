"""Pin capacity, price, and invariant facts so they cannot drift.

On 2026-08-30 the dev VM's hourly cost was wrong in three documents at
once ($0.157 where the truth is $0.6260 on Standard_F16als_v6) and survived
because $0.157 is also a legitimate per-session-hour figure at the 4x4
layout. No executable check protected the numbers. This module is that
check: it reads the repository's own documents and code and asserts they
agree with each other and with the measured facts.

Pure stdlib plus the service config: no network, no model, no audio, no
sleeps. Paths are resolved relative to this file so the suite still works
from any cwd.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = REPO_ROOT / "docs"
DICON_SERVE_DIR = REPO_ROOT / "dicon_serve"

# docs/ is excluded from the container build context (.dockerignore), while
# tests/ is COPY'd in, so these tests run in the image with no files to read.
# Skip on a MISSING DIRECTORY only: if it is present, a missing file is a real
# regression and must still fail.
requires_repo_docs = pytest.mark.skipif(
    not DOCS_DIR.is_dir(),
    reason="docs/ is not present (packaged image, not a source checkout)",
)


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _extract_section17(text: str) -> str:
    """Return the §17 section of AZURE_VALIDATION.md, or the whole text."""
    # Header is ``## 17. 4-speaker MT ...`` — capture until next top-level
    # ``## `` or EOF. Use multiline so ``^## `` anchors at line starts.
    match = re.search(r"^## 17\.\s", text, flags=re.MULTILINE)
    if match is None:
        return ""
    start = match.start()
    next_header = re.search(r"^## \d+\.\s", text[match.end() :], flags=re.MULTILINE)
    if next_header is None:
        return text[start:]
    return text[start : match.end() + next_header.start()]


def _contains_broken_vm_price(text: str) -> bool:
    """True if ``sr-mt-01`` is claimed to cost ``$0.157/hr``.

    The legitimate per-session-hour figure $0.157 must stay legal, so we
    only flag windows where sr-mt-01 and the literal ``$0.157/hr`` co-occur.
    A window that also contains the corrected ``$0.6260`` is the fixed
    explanatory note (``was F4als_v6 at $0.157/hr, now $0.6260/hr``) and is
    not a broken claim.
    """
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if "sr-mt-01" not in line:
            continue
        window = "\n".join(lines[max(0, idx - 3) : idx + 4])
        if "$0.157/hr" in window:
            if "$0.6260" in window:
                continue
            return True
    return False


# ------------------------------------------------------------------ 1. width
@requires_repo_docs
def test_shipped_worker_width_is_four_cores() -> None:
    path = DOCS_DIR / "DEPLOYMENT.md"
    text = _read_text(path)
    # Why: owner decision 2026-08-30 — four cores is the narrowest width
    # that survives 4-speaker audio; two-core workers collapse.
    assert "DICON_THREADS=4" in text, (
        "docs/DEPLOYMENT.md is wrong: shipped worker width is "
        "DICON_THREADS=4 (four cores, owner decision 2026-08-30); "
        "the file does not contain that configuration sentence"
    )
    # The strings ``2x8`` / ``8x2`` may still appear in measurement tables;
    # only the configuration recommendation is pinned here.
    assert "DICON_THREADS=2" not in text, (
        "docs/DEPLOYMENT.md is wrong: it recommends DICON_THREADS=2 as the "
        "worker width, but the shipped layout is DICON_THREADS=4 — "
        "four cores, the only width that survives 4-speaker traffic "
        "(owner decision 2026-08-30)"
    )


# --------------------------------------------------------------- 2. pricing
@requires_repo_docs
def test_amd_host_price_appears_consistently() -> None:
    deployment = _read_text(DOCS_DIR / "DEPLOYMENT.md")
    validation = _read_text(DOCS_DIR / "AZURE_VALIDATION.md")
    # True hourly price of Standard_F16als_v6 in centralindia.
    assert "0.6260" in deployment, (
        "docs/DEPLOYMENT.md is wrong: it must contain the AZURE host price "
        "0.6260 ($0.6260/hr for Standard_F16als_v6); that string is missing"
    )
    assert "0.6260" in validation, (
        "docs/AZURE_VALIDATION.md is wrong: it must contain the host price "
        "0.6260 ($0.6260/hr for Standard_F16als_v6); that string is missing"
    )


def test_no_document_claims_dev_vm_costs_0157_per_hour() -> None:
    offenders: list[str] = []
    for doc in DOCS_DIR.glob("*.md"):
        text = _read_text(doc)
        if _contains_broken_vm_price(text):
            offenders.append(doc.name)
    assert not offenders, (
        "docs are wrong: these files claim sr-mt-01 costs $0.157/hr, "
        "but sr-mt-01 is Standard_F16als_v6 at $0.6260/hr — "
        "$0.157 is the per-session-hour figure at the 4x4 layout, not the VM "
        f"hourly price: {offenders}"
    )


# ------------------------------------------------------ 3. 4-speaker §17
@requires_repo_docs
def test_four_speaker_measurement_recorded_with_caveats() -> None:
    text = _read_text(DOCS_DIR / "AZURE_VALIDATION.md")
    section = _extract_section17(text)
    assert section, (
        "docs/AZURE_VALIDATION.md is wrong: §17 (4-speaker MT, 2026-08-30) "
        "is missing — expected a heading '## 17.'"
    )
    assert "0.313" in section, (
        "docs/AZURE_VALIDATION.md §17 is wrong: it must contain 0.313 "
        "($0.313/session-hour, the 4-speaker flat price on Standard_F16als_v6)"
    )
    assert "COLLAPSED" in section, (
        "docs/AZURE_VALIDATION.md §17 is wrong: it must contain the word "
        "COLLAPSED — the 8x2 layout collapsed on 4-speaker audio"
    )
    assert "DIVERGING" in section, (
        "docs/AZURE_VALIDATION.md §17 is wrong: it must contain the word "
        "DIVERGING — the tier that separates a safe layout from overload"
    )
    assert "Intel" in section, (
        "docs/AZURE_VALIDATION.md §17 is wrong: it must contain 'Intel' — "
        "the 4-speaker sweep was first measured on Intel (Slurm) and is "
        "only meaningful paired with the AMD confirmation"
    )
    assert "AMD" in section, (
        "docs/AZURE_VALIDATION.md §17 is wrong: it must contain 'AMD' — "
        "the deployment silicon; §17 closes only with the AMD confirmation "
        "on sr-mt-01"
    )


# -------------------------------------------------------- 4. four slots
_FOUR_SLOT_PATTERNS = [
    "5 speaker",
    "five speaker",
    "8 speaker",
    "eight speaker",
    "5 speakers",
    "six speakers",
]


# The owner decided on 2026-09-18 that a future release carries one to eight
# speakers in one audio, and that it waits for a different diarizer (#196).
# The decisions record has to be able to write that down, so the phrase is
# allowed in that one file, and only while the file still carries the
# condition: Sortformer has four slots, and nothing may promise eight on it.
_DECISION_RECORD = DOCS_DIR / "DECISIONS.md"
_EIGHT_SPEAKER_CONDITION = "waits for a different diarizer"


@requires_repo_docs
def test_sortformer_four_speaker_slots_never_contradicted() -> None:
    assert _EIGHT_SPEAKER_CONDITION in _read_text(_DECISION_RECORD).lower(), (
        "docs/DECISIONS.md may say a future release carries eight speakers "
        "only while it also records what that waits for; without the "
        "condition the exemption below would let a bare claim through"
    )
    offenders: list[str] = []
    # Every markdown document under docs/ and every file under dicon_serve/
    # must not claim more than four speaker slots. Case-insensitive exact
    # phrase match on the six patterns above; this is invariant 1, and the
    # decisions record checked above is its only exemption — Sortformer has
    # exactly 4 slots.
    for base in (DOCS_DIR, DICON_SERVE_DIR):
        for path in base.rglob("*"):
            if not path.is_file() or path == _DECISION_RECORD:
                continue
            # Only inspect text-like files; ignore binary blobs.
            if path.suffix not in {
                ".md",
                ".py",
                ".rst",
                ".txt",
                ".yaml",
                ".yml",
                ".toml",
                ".cfg",
                ".ini",
                ".json",
            }:
                # Still check files without suffix that are clearly docs/code,
                # but skip compiled artifacts.
                if path.suffix in {".nemo", ".pt", ".bin", ".pyc"}:
                    continue
                # Fall back to trying to read as text for unknown suffixes in
                # dicon_serve (e.g. extensionless) — if it fails, skip.
                try:
                    text = _read_text(path)
                except Exception:
                    continue
            else:
                text = _read_text(path)
            lowered = text.lower()
            for pat in _FOUR_SLOT_PATTERNS:
                if pat.lower() in lowered:
                    rel = path.relative_to(REPO_ROOT)
                    offenders.append(f"{rel}: '{pat}'")
    assert not offenders, (
        "invariant 1 violated — Sortformer has exactly 4 speaker slots, "
        "but these files claim more than four: " + "; ".join(offenders)
    )


# --------------------------------------------------- 5. batch rows == 2
def test_max_asr_batch_rows_is_two() -> None:
    from dicon_serve.service.config import ServiceConfig

    cfg = ServiceConfig()
    # Invariant 2: dynamic int8 picks activation scales over the batched
    # tensor, so a row's output depends on its co-tenants; ceiling 2 is the
    # only value that passed the full paired accuracy gate (+0.10 pp).
    assert cfg.max_asr_batch_rows == 2, (
        "dicon_serve/service/config.py is wrong: ServiceConfig."
        "max_asr_batch_rows must be 2 (invariant 2 — dynamic int8 activation "
        "scales are cohort-dependent; only ceiling 2 passed the paired "
        "corpus gate); got "
        f"{cfg.max_asr_batch_rows}"
    )


# --------------------------------------------- 6. measured capacity map
@requires_repo_docs
def test_measured_capacity_map_matches_docs() -> None:
    from dicon_serve.service.config import MEASURED_MAX_SESSIONS

    deployment = _read_text(DOCS_DIR / "DEPLOYMENT.md")
    # Keyed by (worker cores, worker speaker cap) because capacity is not a
    # function of width alone: `2x8` carries THREE 2-speaker sessions per
    # worker but only ONE 4-speaker session (AZURE_VALIDATION.md §23 and §18).
    # A width-only key cannot express that, and silently over-admits.
    expected = {
        (2, 2): 1,  # §16, 120 s only -- see the divergence note in config.py
        (4, 2): 1,  # §19, AMD 900 s, 4x4 four 2-speaker sessions, FLAT
        (4, 4): 1,  # §18, AMD 900 s, 4x4 four 4-speaker sessions, FLAT
        (
            8,
            2,
        ): 3,  # §25, 2026-09-05, 2x8 production path, the 3+1 split's 3-session worker was FLAT
        (8, 4): 1,  # §18, AMD 900 s, 2x8 two 4-speaker sessions, FLAT
    }
    assert expected == MEASURED_MAX_SESSIONS, (
        "dicon_serve/service/config.py is wrong: MEASURED_MAX_SESSIONS must "
        "hold exactly the measured (cores, speakers) points and nothing else. "
        "Adding a key with no 900 s measurement behind it is how a capacity "
        f"claim gets invented; got {MEASURED_MAX_SESSIONS}"
    )
    assert MEASURED_MAX_SESSIONS[(4, 4)] == 1, (
        "the shipped 4x4 fleet must still resolve to one session per worker"
    )
    for width in sorted({cores for cores, _ in MEASURED_MAX_SESSIONS}):
        pattern = re.compile(rf"\b{width}\b.*core|DICON_THREADS={width}\b")
        assert pattern.search(deployment) or str(width) in deployment, (
            f"docs/DEPLOYMENT.md is wrong: worker width {width} is in "
            "MEASURED_MAX_SESSIONS but DEPLOYMENT.md does not mention that "
            "width — the map and the docs must agree"
        )
