import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "check_text_hygiene.py"


def test_missing_final_newline_fails(tmp_path):
    (tmp_path / "bad.txt").write_bytes(b"no newline")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--base", "ignored", "--paths", "bad.txt"],
        cwd=tmp_path,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert result.returncode == 1
    assert "bad.txt: missing final newline" in result.stderr


def test_binary_and_generated_paths_are_excluded(tmp_path):
    (tmp_path / "generated").mkdir()
    (tmp_path / "generated" / "bad.txt").write_bytes(b"no newline")
    (tmp_path / "image.png").write_bytes(b"\x00binary")
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--base",
            "ignored",
            "--paths",
            "generated/bad.txt",
            "image.png",
        ],
        cwd=tmp_path,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert result.returncode == 0
