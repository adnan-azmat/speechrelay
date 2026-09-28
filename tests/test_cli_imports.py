from __future__ import annotations

import subprocess
import sys


def test_ship_commands_do_not_import_the_model_stack(tmp_path) -> None:
    # The ship units run this CLI every 5 minutes beside the serving workers;
    # importing torch there cost worker 0 a lag bump at every run (#265).
    spool = tmp_path / "spool"
    spool.mkdir()
    journal = tmp_path / "usage.jsonl"
    journal.write_text("")
    script = (
        "import sys\n"
        "from dicon_serve.cli import main\n"
        "assert main(['usage', 'ship', '--dry-run']) == 0\n"
        "assert main(['content', 'ship', '--dry-run']) == 0\n"
        "heavy = sorted(m for m in ('torch', 'nemo', 'numpy') if m in sys.modules)\n"
        "print(','.join(heavy))\n"
    )
    env = {
        "PATH": "/usr/bin:/bin",
        "DICON_USAGE_JOURNAL": str(journal),
        "DICON_USAGE_BLOB_ACCOUNT": "unused",
        "DICON_CONTENT_SPOOL": str(spool),
        "DICON_CONTENT_BLOB_ACCOUNT": "unused",
    }
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == ""
