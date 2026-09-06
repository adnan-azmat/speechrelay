"""Strict, dependency-free validation for .speechrelay/repo.json."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_TOP = {"repository", "toolchain", "checks", "central_issue_url", "environment"}
_TOKEN = re.compile(r"^[A-Za-z0-9_./:=+@~-]+$")
_ENV = re.compile(r"^[A-Z][A-Z0-9_]*$")
_TOOL = re.compile(r"^[a-z][a-z0-9_-]*$")
_ALLOWED_COMMANDS = {
    ("python", "scripts/check_text_hygiene.py", "--base", "HEAD~1"),
    (
        "python",
        "-m",
        "pytest",
        "tests/test_session_doctor.py",
        "tests/test_check_text_hygiene.py",
        "-q",
    ),
    (
        "python",
        "-m",
        "pytest",
        "tests/test_session_doctor.py",
        "tests/test_check_text_hygiene.py",
        "tests/test_session_prompt.py",
        "-q",
    ),
}


def validate_manifest(data: Any) -> list[str]:
    """Return all schema and command-safety errors; never execute a command."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["manifest must be an object"]
    if set(data) != _TOP:
        errors.append("manifest fields must be exactly: " + ", ".join(sorted(_TOP)))
    repo = data.get("repository")
    if (
        not isinstance(repo, dict)
        or set(repo) != {"role", "default_branch"}
        or repo.get("role") != "core"
        or repo.get("default_branch") != "main"
    ):
        errors.append("repository must declare role 'core' and default_branch 'main'")
    toolchain = data.get("toolchain")
    if (
        not isinstance(toolchain, dict)
        or set(toolchain) != {"python", "required_tools"}
        or toolchain.get("python") != ">=3.10,<3.12"
    ):
        errors.append("toolchain must declare python '>=3.10,<3.12' and required_tools")
    elif (
        not isinstance(toolchain["required_tools"], list)
        or not toolchain["required_tools"]
        or any(
            not isinstance(x, str) or not _TOOL.fullmatch(x) for x in toolchain["required_tools"]
        )
    ):
        errors.append("toolchain.required_tools must be non-empty safe tool names")
    checks = data.get("checks")
    if not isinstance(checks, dict) or not checks:
        errors.append("checks must be a non-empty object")
    else:
        for name, command in checks.items():
            if (
                not isinstance(name, str)
                or not _TOOL.fullmatch(name)
                or not isinstance(command, list)
                or not command
            ):
                errors.append("each check must have a safe name and non-empty argv list")
                continue
            if tuple(command) not in _ALLOWED_COMMANDS or any(
                not isinstance(token, str)
                or not _TOKEN.fullmatch(token)
                or token.startswith("/")
                or ".." in token
                for token in command
            ):
                errors.append(f"unsafe command for check {name!r}")
    if data.get("central_issue_url") != "https://github.com/adnan-azmat/speechrelay/issues":
        errors.append("central_issue_url must be the SpeechRelay issue tracker")
    environment = data.get("environment")
    if (
        not isinstance(environment, list)
        or len(environment) != len(set(environment))
        or any(not isinstance(x, str) or not _ENV.fullmatch(x) for x in environment)
    ):
        errors.append("environment must be unique uppercase variable names")
    return errors


def load_manifest(root: Path) -> tuple[dict[str, Any] | None, list[str]]:
    try:
        data = json.loads((root / ".speechrelay" / "repo.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, [f"cannot read manifest: {exc}"]
    return data, validate_manifest(data)
