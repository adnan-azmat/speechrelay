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


# ------------------------------------------------------ 4. speaker limits
# Invariant 1, re-expressed for HEAT4 (#254). Since 2026-09-27 the served
# engine is HEAT4 with N3: up to eight speaker identities, four recognized at
# once. The `dicon` engine (Sortformer, or N3 with four rows) still serves at
# most four. So a claim of five to eight speakers is true only about HEAT4 or
# N3, and a claim of more than eight is true about nothing we serve. A claim
# is judged with the Markdown section it sits in (the whole file for code):
# the section must name HEAT4 or N3. Hyphenated forms ("eight-speaker") count;
# the guard this replaced missed them. "16 speaker-rows" is a row count.
_OVER_FOUR = re.compile(r"\b(?:five|six|seven|eight|[5-8])[ -]speakers?\b(?!-)", re.I)
_OVER_EIGHT = re.compile(
    r"\b(?:nine|ten|eleven|twelve|sixteen|9|[1-9]\d)[ -]speakers?\b(?!-)", re.I
)
_HEAT4_CONTEXT = re.compile(r"heat4|\bn3\b|nemotron-3", re.I)
# The decisions record keeps superseded decisions (the 2026-09-18 "one to
# eight speakers waits for a different diarizer"), so only the eight-speaker
# ceiling applies to it.
_DECISION_RECORD = DOCS_DIR / "DECISIONS.md"
_SKIPPED_SUFFIXES = {".nemo", ".pt", ".bin", ".pyc"}


def _speaker_claim_violations(text: str, *, markdown: bool, record: bool = False) -> list[str]:
    sections = re.split(r"(?m)^(?=#{1,6} )", text) if markdown else [text]
    found = []
    for section in sections:
        found += [f"more than eight: '{m.group(0)}'" for m in _OVER_EIGHT.finditer(section)]
        if record or _HEAT4_CONTEXT.search(section):
            continue
        found += [
            f"more than four outside HEAT4: '{m.group(0)}'" for m in _OVER_FOUR.finditer(section)
        ]
    return found


@pytest.mark.parametrize(
    ("text", "allowed"),
    [
        ("## 34. Rollout\n\nHEAT4 serves up to eight speakers per session.", True),
        ("The N3 diarizer tracks eight speakers.", True),
        ("## 17. Layouts\n\n`4x4` is 16 speaker-rows at four speakers.", True),
        ("## 17. Layouts\n\nSortformer serves up to eight speakers.", False),
        ("## Pricing\n\nAn eight-speaker session costs the same.", False),
        ("## HEAT4 notes\n\n## Serving\n\nThe worker takes 6 speakers.", False),
        ("## HEAT4\n\nHEAT4 carries sixteen speakers.", False),
    ],
)
def test_speaker_claim_rule(text: str, allowed: bool) -> None:
    # The first two lines are the records the old guard refused (AZURE_VALIDATION
    # §34 had to be reworded, core 91b061b); the fifth is one it let through.
    assert (not _speaker_claim_violations(text, markdown=True)) is allowed


@requires_repo_docs
def test_speaker_limits_never_contradicted() -> None:
    offenders: list[str] = []
    for base in (DOCS_DIR, DICON_SERVE_DIR):
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix in _SKIPPED_SUFFIXES:
                continue
            try:
                text = _read_text(path)
            except (UnicodeDecodeError, OSError):
                continue
            rel = path.relative_to(REPO_ROOT)
            offenders += [
                f"{rel}: {v}"
                for v in _speaker_claim_violations(
                    text, markdown=path.suffix == ".md", record=path == _DECISION_RECORD
                )
            ]
    assert not offenders, (
        "invariant 1 violated: the dicon engine serves at most four speakers, "
        "HEAT4 with N3 at most eight (four recognized at once); these claims "
        "break that: " + "; ".join(offenders)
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
