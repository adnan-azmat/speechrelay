#!/usr/bin/env python3
"""Repository readiness report.  It writes only an explicit evidence receipt, never env values."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from repo_manifest import load_manifest

_COMMAND_TIMEOUT_SECONDS = 10
_GITHUB_PROBE = [
    "gh",
    "issue",
    "list",
    "--repo",
    "adnan-azmat/speechrelay",
    "--state",
    "open",
    "--limit",
    "1",
    "--json",
    "number",
]


def run_suppressed(command: list[str], root: Path) -> subprocess.CompletedProcess | None:
    """Run a bounded command without retaining output or raising execution errors."""
    try:
        return subprocess.run(
            command,
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=_COMMAND_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def git(root: Path, *args: str) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=_COMMAND_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, ""
    return result.returncode == 0, result.stdout.strip()


def probe_github(root: Path) -> str:
    """Return only whether the fixed read-only GitHub queue probe completed."""
    if shutil.which("gh") is None:
        return "unknown"
    result = run_suppressed(_GITHUB_PROBE, root)
    return "verified" if result is not None and result.returncode == 0 else "unknown"


def report(root: Path, run_checks: bool = False, probe_github_queue: bool = False) -> dict:
    manifest, manifest_errors = load_manifest(root)
    ok, sha = git(root, "rev-parse", "HEAD")
    sha = sha if ok else None
    ok, branch = git(root, "symbolic-ref", "--short", "HEAD")
    branch = branch if ok else "DETACHED"
    _, dirty = git(root, "status", "--porcelain")
    _, worktrees = git(root, "worktree", "list", "--porcelain")
    tool_names = (manifest or {}).get("toolchain", {}).get("required_tools", [])
    tools = {name: shutil.which(name) is not None for name in tool_names}
    environment = {name: name in os.environ for name in (manifest or {}).get("environment", [])}
    evidence = {
        name: {"status": "unknown", "sha": None} for name in (manifest or {}).get("checks", {})
    }
    evidence_file = root / ".speechrelay" / "check-evidence.json"
    try:
        recorded = json.loads(evidence_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        recorded = {}
    for name in evidence:
        item = recorded.get(name, {}) if isinstance(recorded, dict) else {}
        if (
            isinstance(item, dict)
            and item.get("sha") == sha
            and item.get("status") in {"pass", "fail", "unknown"}
        ):
            evidence[name] = {"status": item["status"], "sha": sha}
        elif item:
            evidence[name] = {
                "status": "stale",
                "sha": item.get("sha") if isinstance(item, dict) else None,
            }
    if run_checks and manifest_errors == []:
        for name, command in manifest["checks"].items():
            result = run_suppressed(command, root)
            evidence[name] = {
                "status": (
                    "unknown" if result is None else "pass" if result.returncode == 0 else "fail"
                ),
                "sha": sha,
            }
    default_branch = (manifest or {}).get("repository", {}).get("default_branch")
    return {
        "branch": branch,
        "branch_status": (
            "expected"
            if isinstance(default_branch, str) and branch == default_branch
            else "unexpected"
        ),
        "dirty": bool(dirty),
        "environment": environment,
        "manifest": {"valid": not manifest_errors, "errors": manifest_errors},
        "network": probe_github(root) if probe_github_queue else "unknown",
        "sha": sha,
        "tools": tools,
        "worktrees": worktrees.splitlines(),
        "checks": evidence,
    }


def write_evidence(root: Path, data: dict) -> bool:
    """Atomically write check outcomes only when they certify a clean committed tree."""
    if data["dirty"]:
        print("refusing to write evidence for a dirty working tree", file=sys.stderr)
        return False
    if data["sha"] is None:
        print("refusing to write evidence without a commit SHA", file=sys.stderr)
        return False
    evidence_file = root / ".speechrelay" / "check-evidence.json"
    evidence_file.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        name: {"status": item["status"], "sha": data["sha"]}
        for name, item in data["checks"].items()
    }
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=evidence_file.parent, delete=False
        ) as temporary:
            temporary.write(json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n")
            temporary_path = Path(temporary.name)
        os.replace(temporary_path, evidence_file)
    except OSError as exc:
        print(f"cannot write evidence: {exc}", file=sys.stderr)
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="emit deterministic JSON")
    parser.add_argument("--run-checks", action="store_true", help="explicitly run declared checks")
    parser.add_argument(
        "--write-evidence",
        action="store_true",
        help="run declared checks and explicitly write their evidence receipt",
    )
    parser.add_argument(
        "--probe-github",
        action="store_true",
        help="explicitly run the read-only GitHub queue probe",
    )
    args = parser.parse_args()
    data = report(Path.cwd(), args.run_checks or args.write_evidence, args.probe_github)
    if args.json:
        print(json.dumps(data, sort_keys=True, separators=(",", ":")))
    else:
        print(json.dumps(data, sort_keys=True, indent=2))
    if not data["manifest"]["valid"]:
        return 2
    if args.write_evidence:
        if not write_evidence(Path.cwd(), data):
            return 2
        if any(item["status"] != "pass" for item in data["checks"].values()):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
