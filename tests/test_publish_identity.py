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

# Reads scripts/ and .github/, which a shipped image does not contain. The reads
# are fixtures so deselection skips them: module-level reads still execute during
# collection and broke the in-image fast tier on 2026-09-17.
pytestmark = pytest.mark.requires_repo_checkout

VARIABLES = ("AZURE_ACR_CLIENT_ID", "AZURE_TENANT_ID", "AZURE_SUBSCRIPTION_ID")


@pytest.fixture(scope="module")
def script() -> str:
    return (REPO_ROOT / "scripts" / "create_publish_identity.sh").read_text()


@pytest.fixture(scope="module")
def workflow() -> str:
    return (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()


@pytest.mark.parametrize("name", VARIABLES)
def test_script_sets_every_variable_the_workflow_reads(
    name: str, script: str, workflow: str
) -> None:
    assert f"gh variable set {name} " in script, f"the setup script never sets {name}"
    assert f"vars.{name}" in workflow, f"the publish job never reads vars.{name}"


def test_the_federated_subject_is_immutable_and_main_only(script: str) -> None:
    # GitHub appends the immutable owner and repository ids to the OIDC subject
    # (changelog 2026-04-23); a name-only subject failed with AADSTS700213 on
    # the first real dispatch (2026-09-17). The script must derive the ids and
    # keep the suffix fixed at main.
    assert "REPO=adnan-azmat/speechrelay" in script
    assert 'gh api "repos/$REPO"' in script
    assert ".owner.id" in script and "--jq .id" in script
    assert (
        'SUBJECT="repo:${owner_login}@${owner_id}/${repo_name}@${repo_id}:ref:refs/heads/main"'
        in script
    ), "the federated subject must embed the immutable ids and main's branch suffix"
    assert "LEGACY_SUBJECT" in script, "a name-only credential must migrate, not refuse"


def test_the_identity_creates_no_stored_secret(script: str) -> None:
    assert "--password" not in script
    assert "credential reset" not in script


def test_the_identity_can_schedule_a_task_and_push(script: str) -> None:
    # AcrPush alone cannot run `az acr run`: it lacks the control-plane
    # registries/read and scheduleRun actions, which failed the first real
    # dispatch with "resource ... could not be found" (2026-09-17). Both roles
    # are needed, at the registry scope.
    assert "AcrPush" in script
    assert "Container Registry Tasks Contributor" in script
    assert 'az role assignment create --assignee-object-id "$sp_object_id"' in script
