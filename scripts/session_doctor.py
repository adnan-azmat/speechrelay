#!/usr/bin/env python3
"""Read-only repository readiness report.  It never writes or exposes env values."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

from repo_manifest import load_manifest


def git(root: Path, *args: str) -> tuple[bool, str]:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0, result.stdout.strip()


def report(root: Path, run_checks: bool = False) -> dict:
    manifest, manifest_errors = load_manifest(root)
    ok, sha = git(root, "rev-parse", "HEAD")
    sha = sha if ok else None
    ok, branch = git(root, "symbolic-ref", "--short", "HEAD")
    branch = branch if ok else "DETACHED"
    _, dirty = git(root, "status", "--porcelain")
    _, worktrees = git(root, "worktree", "list", "--porcelain")
    tool_names = (manifest or {}).get("toolchain", {}).get("required_tools", [])
    tools = {name: shutil.which(name) is not None for name in tool_names}
    environment = {
        name: name in os.environ for name in (manifest or {}).get("environment", [])
    }
    evidence = {
        name: {"status": "unknown", "sha": None}
        for name in (manifest or {}).get("checks", {})
    }
    evidence_file = root / ".speechrelay" / "check-evidence.json"
    try:
        recorded = json.loads(evidence_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        recorded = {}
    for name in evidence:
        item = recorded.get(name, {}) if isinstance(recorded, dict) else {}
        if item.get("sha") == sha and item.get("status") == "pass":
            evidence[name] = {"status": "pass", "sha": sha}
        elif item:
            evidence[name] = {"status": "stale", "sha": item.get("sha")}
    if run_checks and manifest_errors == []:
        for name, command in manifest["checks"].items():
            result = subprocess.run(
                command,
                cwd=root,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            evidence[name] = {
                "status": "pass" if result.returncode == 0 else "fail",
                "sha": sha,
            }
    return {
        "branch": branch,
        "branch_status": "expected" if branch == "main" else "unexpected",
        "dirty": bool(dirty),
        "environment": environment,
        "manifest": {"valid": not manifest_errors, "errors": manifest_errors},
        "network": "not attempted",
        "sha": sha,
        "tools": tools,
        "worktrees": worktrees.splitlines(),
        "checks": evidence,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="emit deterministic JSON")
    parser.add_argument(
        "--run-checks", action="store_true", help="explicitly run declared checks"
    )
    args = parser.parse_args()
    data = report(Path.cwd(), args.run_checks)
    if args.json:
        print(json.dumps(data, sort_keys=True, separators=(",", ":")))
    else:
        print(json.dumps(data, sort_keys=True, indent=2))
    return 0 if data["manifest"]["valid"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
