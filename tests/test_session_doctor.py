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
    assert data["network"] == "not attempted"
    wrong = make_repo(tmp_path / "other", branch="topic")
    assert session_doctor.report(wrong)["branch_status"] == "unexpected"


def test_doctor_dirty_missing_tool_offline_and_no_secret_leak(tmp_path, monkeypatch):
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
