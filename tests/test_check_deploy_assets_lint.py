import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "check_deploy_assets.py"
_spec = importlib.util.spec_from_file_location("check_deploy_assets", SCRIPT)
check_deploy_assets = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_deploy_assets)
lint_findings = check_deploy_assets.lint_findings

# Captured verbatim from CI run 34931840740 (#110).
UPGRADE_NOTICE = (
    "WARNING: A new Bicep release is available: v0.47.16. "
    'Upgrade now by running "az bicep upgrade".'
)
# Shape captured from a local run with a deliberately unused parameter (#110).
UNUSED_PARAM = (
    "WARNING: /repo/deploy/azure/main.bicep(693,7) : Warning no-unused-params: "
    'Parameter "unused" is declared but never used. '
    "[https://aka.ms/bicep/linter-diagnostics#no-unused-params]"
)


def test_upgrade_notice_alone_is_not_a_finding():
    assert lint_findings(UPGRADE_NOTICE + "\n") == ""


def test_real_lint_warning_survives_next_to_upgrade_notice():
    assert lint_findings(f"{UPGRADE_NOTICE}\n{UNUSED_PARAM}\n") == UNUSED_PARAM


def test_other_warning_lines_are_not_filtered():
    other = "WARNING: A new Bicep release is available: soon. Maybe upgrade."
    assert lint_findings(other) == other
