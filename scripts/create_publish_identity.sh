#!/usr/bin/env bash
# Create the Azure identity that lets GitHub Actions publish the worker image to
# ACR by digest (#43). The owner runs this once, logged in to the target Azure
# subscription and to GitHub; the orchestrator cannot create Azure identities
# from its sandbox.
#
# It creates an Entra app with NO client secret, one GitHub OIDC federated
# credential for `main`, and AcrPush on the registry, then sets the three
# repository variables the publish job reads. No client id, tenant id or
# subscription id is printed: each goes straight into `gh variable set`.
#
# Safe to re-run: an existing app, service principal, credential and role
# assignment are reused, and a credential whose subject has drifted is refused
# rather than silently trusted.
set -euo pipefail

REPO=adnan-azmat/speechrelay
REGISTRY=speechrelayacr
APP_NAME=speechrelay-github-oidc-publish
CRED_NAME=github-main
ISSUER=https://token.actions.githubusercontent.com
AUDIENCE=api://AzureADTokenExchange

for tool in az gh; do
    command -v "$tool" >/dev/null 2>&1 || { echo "ERROR: $tool is required but not on PATH" >&2; exit 1; }
done

if ! az account show >/dev/null 2>&1; then
    echo "ERROR: no active Azure login; run 'az login' first" >&2
    exit 1
fi
if ! gh auth status >/dev/null 2>&1; then
    echo "ERROR: no active GitHub login; run 'gh auth login' first" >&2
    exit 1
fi

tenant_id=$(az account show --query tenantId -o tsv)
subscription_id=$(az account show --query id -o tsv)

# GitHub appends immutable numeric owner and repository ids to the OIDC subject
# (changelog 2026-04-23). A name-only subject no longer matches the token: the
# first real dispatch failed with AADSTS700213 on 2026-09-17. Derive the ids so
# the credential follows the token, and keep the branch fixed at main because
# the publish job is workflow_dispatch on main (docs/DECISIONS.md, 2026-09-16).
owner_login=$(gh api "repos/$REPO" --jq .owner.login)
owner_id=$(gh api "repos/$REPO" --jq .owner.id)
repo_name=$(gh api "repos/$REPO" --jq .name)
repo_id=$(gh api "repos/$REPO" --jq .id)
SUBJECT="repo:${owner_login}@${owner_id}/${repo_name}@${repo_id}:ref:refs/heads/main"
# The name-only subject an earlier version of this script created; found once,
# it is migrated in place rather than treated as drift.
LEGACY_SUBJECT="repo:${REPO}:ref:refs/heads/main"

credential_params() {
    # $1 subject; $2 credential name, passed on create only because update
    # cannot change the name. One place, so create and update cannot diverge.
    if [ -n "${2:-}" ]; then
        printf '{"name": "%s", "issuer": "%s", "subject": "%s", "audiences": ["%s"]}' \
            "$2" "$ISSUER" "$1" "$AUDIENCE"
    else
        printf '{"issuer": "%s", "subject": "%s", "audiences": ["%s"]}' \
            "$ISSUER" "$1" "$AUDIENCE"
    fi
}

app_id=$(az ad app list --display-name "$APP_NAME" --query '[0].appId' -o tsv)
if [ -z "$app_id" ]; then
    app_id=$(az ad app create --display-name "$APP_NAME" --query appId -o tsv)
    echo "created app registration '$APP_NAME'"
else
    echo "reusing app registration '$APP_NAME'"
fi

sp_object_id=$(az ad sp show --id "$app_id" --query id -o tsv 2>/dev/null || true)
if [ -z "$sp_object_id" ]; then
    sp_object_id=$(az ad sp create --id "$app_id" --query id -o tsv)
    echo "created service principal"
else
    echo "reusing service principal"
fi

existing_subject=$(az ad app federated-credential list --id "$app_id" \
    --query "[?name=='$CRED_NAME'].subject" -o tsv)
if [ -z "$existing_subject" ]; then
    az ad app federated-credential create --id "$app_id" \
        --parameters "$(credential_params "$SUBJECT" "$CRED_NAME")" >/dev/null
    echo "created federated credential '$CRED_NAME'"
elif [ "$existing_subject" = "$SUBJECT" ]; then
    echo "reusing federated credential '$CRED_NAME'"
elif [ "$existing_subject" = "$LEGACY_SUBJECT" ]; then
    az ad app federated-credential update --id "$app_id" \
        --federated-credential-id "$CRED_NAME" \
        --parameters "$(credential_params "$SUBJECT")" >/dev/null
    echo "migrated federated credential '$CRED_NAME' to the immutable subject"
else
    echo "ERROR: federated credential '$CRED_NAME' already exists with subject" >&2
    echo "       '$existing_subject', expected '$SUBJECT'." >&2
    echo "       Refusing to change it; inspect it and remove it by hand if it is stale." >&2
    exit 1
fi

# AcrPush is the data plane (pull/push). `az acr run` also resolves the
# registry and schedules the run through the control plane, which AcrPush does
# not grant: without Container Registry Tasks Contributor the first real
# dispatch failed with "resource ... could not be found" (2026-09-17).
acr_id=$(az acr show --name "$REGISTRY" --query id -o tsv)
for role in AcrPush "Container Registry Tasks Contributor"; do
    if az role assignment list --assignee "$sp_object_id" --role "$role" --scope "$acr_id" \
        --query '[0]' -o tsv | grep -q .; then
        echo "$role already assigned on $REGISTRY"
    else
        az role assignment create --assignee-object-id "$sp_object_id" \
            --assignee-principal-type ServicePrincipal \
            --role "$role" --scope "$acr_id" >/dev/null
        echo "assigned $role on $REGISTRY"
    fi
done

gh variable set AZURE_ACR_CLIENT_ID --repo "$REPO" --body "$app_id"
gh variable set AZURE_TENANT_ID --repo "$REPO" --body "$tenant_id"
gh variable set AZURE_SUBSCRIPTION_ID --repo "$REPO" --body "$subscription_id"
echo "set the three repository variables; no id was printed."

echo
echo "Next: dispatch the workflow on main with publish=true, then record the"
echo "digest receipt artifact as #43's first real publication evidence."
