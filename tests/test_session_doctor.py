import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import session_doctor  # noqa: E402


def run(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, check=True, text=True, stdout=subprocess.PIPE
    )


def make_repo(tmp_path, branch="main"):
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    run(root, "init", "-b", branch)
    run(root, "config", "user.email", "doctor@example.invalid")
    run(root, "config", "user.name", "Doctor")
    (root / ".speechrelay").mkdir()
    (root / ".speechrelay" / "repo.json").write_text(
        (Path(__file__).parents[1] / ".speechrelay/repo.json").read_text()
    )
    (root / "README").write_text("ok\n")
    run(root, "add", ".")
    run(root, "commit", "-m", "initial")
    return root


def test_doctor_fresh_and_wrong_branch(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    monkeypatch.delenv("HF_TOKEN", raising=False)
    data = session_doctor.report(root)
    assert data["dirty"] is False
    assert data["branch_status"] == "expected"
    assert data["checks"]["text_hygiene"]["status"] == "unknown"
    assert data["environment"]["HF_TOKEN"] is False
    assert data["network"] == "unknown"
    assert "gh" in data["tools"]
    wrong = make_repo(tmp_path / "other", branch="topic")
    assert session_doctor.report(wrong)["branch_status"] == "unexpected"


def test_branch_uses_manifest_default_branch(tmp_path, monkeypatch):
    root = make_repo(tmp_path, branch="release")
    manifest = json.loads((root / ".speechrelay/repo.json").read_text())
    manifest["repository"]["default_branch"] = "release"
    monkeypatch.setattr(session_doctor, "load_manifest", lambda _: (manifest, []))
    assert session_doctor.report(root)["branch_status"] == "expected"


def test_github_probe_success_is_verified_and_suppressed(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    calls = []
    original_run = session_doctor.subprocess.run

    def probe(command, *args, **kwargs):
        if command == session_doctor._GITHUB_PROBE:
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, "secret response")
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(session_doctor.shutil, "which", lambda _: "/bin/tool")
    monkeypatch.setattr(session_doctor.subprocess, "run", probe)
    data = session_doctor.report(root, probe_github_queue=True)
    assert data["network"] == "verified"
    command, kwargs = calls[-1]
    assert command == session_doctor._GITHUB_PROBE
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert "secret response" not in json.dumps(data)


def test_github_probe_offline_or_missing_is_unknown(tmp_path, monkeypatch):
    root = make_repo(tmp_path)

    monkeypatch.setattr(session_doctor.shutil, "which", lambda _: "/bin/gh")
    monkeypatch.setattr(
        session_doctor.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 1, "offline"),
    )
    assert session_doctor.report(root, probe_github_queue=True)["network"] == "unknown"

    monkeypatch.setattr(session_doctor.shutil, "which", lambda _: None)
    assert session_doctor.report(root, probe_github_queue=True)["network"] == "unknown"


def test_doctor_dirty_missing_tool_and_no_secret_leak(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    (root / "README").write_text("changed\n")
    monkeypatch.setenv("HF_TOKEN", "do-not-print-this-secret")
    monkeypatch.setattr(
        session_doctor.shutil,
        "which",
        lambda tool: None if tool == "ruff" else "/bin/tool",
    )
    data = session_doctor.report(root)
    encoded = json.dumps(data, sort_keys=True)
    assert data["dirty"] is True
    assert data["tools"]["ruff"] is False
    assert "do-not-print-this-secret" not in encoded
    assert all(item["status"] != "pass" for item in data["checks"].values())


def test_run_checks_handles_missing_executable_and_failure(tmp_path, monkeypatch):
    root = make_repo(tmp_path)
    original_run = session_doctor.subprocess.run

    def missing_python(command, *args, **kwargs):
        if command[0] == "python":
            raise FileNotFoundError(command[0])
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(session_doctor.subprocess, "run", missing_python)
    data = session_doctor.report(root, run_checks=True)
    assert all(
        item == {"status": "unknown", "sha": data["sha"]}
        for item in data["checks"].values()
    )

    def failed_python(command, *args, **kwargs):
        if command[0] == "python":
            return subprocess.CompletedProcess(command, 1)
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(session_doctor.subprocess, "run", failed_python)
    data = session_doctor.report(root, run_checks=True)
    assert all(
        item == {"status": "fail", "sha": data["sha"]}
        for item in data["checks"].values()
    )

    def timed_out_python(command, *args, **kwargs):
        if command[0] == "python":
            raise subprocess.TimeoutExpired(command, 1)
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(session_doctor.subprocess, "run", timed_out_python)
    data = session_doctor.report(root, run_checks=True)
    assert all(
        item == {"status": "unknown", "sha": data["sha"]}
        for item in data["checks"].values()
    )


def test_stale_receipt_never_passes(tmp_path):
    root = make_repo(tmp_path)
    (root / ".speechrelay" / "check-evidence.json").write_text(
        json.dumps({"text_hygiene": {"sha": "old-sha", "status": "pass"}})
    )
    data = session_doctor.report(root)
    assert data["checks"]["text_hygiene"] == {"status": "stale", "sha": "old-sha"}
    assert data["checks"]["governance_tests"]["status"] == "unknown"


def test_manifest_rejects_unknown_and_unsafe_commands(tmp_path):
    root = make_repo(tmp_path)
    path = root / ".speechrelay/repo.json"
    payload = json.loads(path.read_text())
    payload["unexpected"] = True
    payload["checks"]["bad"] = ["python", "-c", "print('nope')"]
    path.write_text(json.dumps(payload))
    data = session_doctor.report(root)
    assert data["manifest"]["valid"] is False
    assert any("unsafe command" in error for error in data["manifest"]["errors"])
