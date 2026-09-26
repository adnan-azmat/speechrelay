#!/usr/bin/env python3
"""Check changed maintained text without rewriting it."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

EXCLUDED_PREFIXES = (
    ".git/",
    "vendor/",
    "dicon_serve/streaming/n3_private/",
    "vendored/",
    "third_party/",
    "models/",
    "model/",
    "generated/",
    "build/",
    "dist/",
    # Archived records are kept byte-for-byte; one carries Markdown hard line
    # breaks (trailing spaces), and rewriting them would alter the record.
    "docs/archive/",
)
EXCLUDED_SUFFIXES = (
    ".pyc",
    ".pyo",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".pdf",
    ".nemo",
    ".onnx",
    ".pt",
    ".pth",
    ".bin",
    ".zip",
    ".tar",
    ".gz",
)


def changed_files(root: Path, base: str, head: str) -> list[str]:
    result = subprocess.run(
        ["git", "diff", "--name-only", "-z", f"{base}...{head}"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ValueError(f"cannot determine changed files for {base}...{head}")
    return [p.decode("utf-8", "surrogateescape") for p in result.stdout.split(b"\0") if p]


def excluded(path: str, contents: bytes) -> bool:
    return (
        path.startswith(EXCLUDED_PREFIXES) or path.endswith(EXCLUDED_SUFFIXES) or b"\0" in contents
    )


def inspect(root: Path, paths: list[str]) -> list[str]:
    errors: list[str] = []
    python_files: list[str] = []
    for path in paths:
        file = root / path
        if not file.is_file():
            continue
        contents = file.read_bytes()
        if excluded(path, contents):
            continue
        if contents and not contents.endswith(b"\n"):
            errors.append(f"{path}: missing final newline")
        for number, line in enumerate(contents.splitlines(), 1):
            if line.rstrip(b" \t") != line:
                errors.append(f"{path}:{number}: trailing whitespace")
            if b"\t" in line[: len(line) - len(line.lstrip(b" \t"))]:
                errors.append(f"{path}:{number}: tab indentation")
        if path.endswith(".py"):
            python_files.append(path)
    if python_files:
        for command in (
            ["ruff", "check", *python_files],
            ["ruff", "format", "--check", *python_files],
        ):
            result = subprocess.run(
                command,
                cwd=root,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )
            if result.returncode:
                errors.append(result.stdout.strip() or f"{' '.join(command[:3])} failed")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--paths", nargs="*", help="test-only explicit paths; bypasses git diff")
    args = parser.parse_args()
    root = Path.cwd()
    try:
        paths = args.paths if args.paths is not None else changed_files(root, args.base, args.head)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    errors = inspect(root, paths)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"text hygiene passed for {len(paths)} changed path(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
