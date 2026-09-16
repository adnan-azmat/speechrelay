"""The publish setup script and the CI job must agree on one interface.

`scripts/create_publish_identity.sh` is what the owner runs once to create the
Azure identity; `.github/workflows/ci.yml` reads the variables it sets. A rename
on either side would leave a dispatch that fails to log in, so pin the names and
the federated subject together rather than reading one side alone.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (REPO_ROOT / "scripts" / "create_publish_identity.sh").read_text()
WORKFLOW = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()

# Reads .github/workflows/ci.yml, which a shipped image does not contain.
pytestmark = pytest.mark.requires_repo_checkout

VARIABLES = ("AZURE_ACR_CLIENT_ID", "AZURE_TENANT_ID", "AZURE_SUBSCRIPTION_ID")


@pytest.mark.parametrize("name", VARIABLES)
def test_script_sets_every_variable_the_workflow_reads(name: str) -> None:
    assert f"gh variable set {name} " in SCRIPT, f"the setup script never sets {name}"
    assert f"vars.{name}" in WORKFLOW, f"the publish job never reads vars.{name}"


def test_the_federated_subject_is_main_only() -> None:
    assert "REPO=adnan-azmat/speechrelay" in SCRIPT
    assert 'SUBJECT="repo:${REPO}:ref:refs/heads/main"' in SCRIPT, (
        "the federated credential must name repo:adnan-azmat/speechrelay's main "
        "branch, or GitHub's OIDC token will not be exchangeable"
    )


def test_the_identity_creates_no_stored_secret() -> None:
    assert "--password" not in SCRIPT
    assert "credential reset" not in SCRIPT
