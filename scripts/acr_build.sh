#!/usr/bin/env bash
# Run the Azure-native ACR Task. The default is deliberately validation only:
# passing --push is the explicit act that permits publication.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
REGISTRY=speechrelayacr
PUSH=false
DRY_RUN=false
# ACR resolves --file INSIDE the uploaded source context, not on the caller's
# filesystem (measured: run cu1 failed with "failed to load template at path
# ... no such file or directory" for an absolute local path). The task file is
# therefore staged at the context root under this name and removed on exit.
# deploy/ itself is excluded from the context by .dockerignore, which is why
# the file cannot be referenced where it lives.
STAGED_TASK_FILE=acr-task-run.yaml

usage() {
    echo "usage: scripts/acr_build.sh [--push] [--dry-run]"
}

for arg in "$@"; do
    case "$arg" in
        --push) PUSH=true ;;
        --dry-run) DRY_RUN=true ;;
        -h|--help) usage; exit 0 ;;
        *) echo "ERROR: unknown argument: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

echo "registry: $REGISTRY"
echo "task file: deploy/azure/acr-task.yaml (staged into the context as $STAGED_TASK_FILE)"
echo "push enabled: $PUSH"
echo "ACR Task runs consume ACR Task minutes."

SOURCE_DATE_EPOCH=$(git -C "$ROOT" log -1 --format=%ct)
# --timeout raises the whole-run budget from the 3600 s service default: the
# task declares stepTimeout 3600 per step for seven steps, and a slow agent or
# index must not kill a gate-passing build mid-way.
COMMAND=(az acr run --registry "$REGISTRY" --file "$STAGED_TASK_FILE" \
         --timeout 10800 \
         --set "SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH" "$ROOT")

if [ "$DRY_RUN" = true ]; then
    printf 'would run:'
    printf ' %q' "${COMMAND[@]}"
    printf '\n'
    exit 0
fi

if ! command -v az >/dev/null 2>&1; then
    echo "ERROR: az is not installed; install Azure CLI and log in before running ACR Tasks." >&2
    exit 1
fi

# Do not let account identifiers escape through task output. The account probe
# also makes an absent or expired login a clear local failure.
if ! SUB=$(az account show --query id -o tsv); then
    echo "ERROR: Azure CLI is not logged in; run az login interactively first." >&2
    exit 1
fi
if ! TENANT=$(az account show --query tenantId -o tsv 2>/dev/null); then
    echo "ERROR: Azure CLI has no active tenant; run az login interactively first." >&2
    exit 1
fi

if [ -e "$ROOT/$STAGED_TASK_FILE" ]; then
    echo "ERROR: $ROOT/$STAGED_TASK_FILE already exists; refusing to overwrite it." >&2
    exit 1
fi

# ACR's push step is unconditional. For validation, stage a task copy without
# precisely the marked publication block; all build/test gates stay.
if [ "$PUSH" = false ]; then
    sed '/# PUSH_STEP_BEGIN/,/# PUSH_STEP_END/d' "$ROOT/deploy/azure/acr-task.yaml" \
        > "$ROOT/$STAGED_TASK_FILE"
else
    cp "$ROOT/deploy/azure/acr-task.yaml" "$ROOT/$STAGED_TASK_FILE"
fi
cleanup() { rm -f "$ROOT/$STAGED_TASK_FILE"; }
trap cleanup EXIT

"${COMMAND[@]}" 2>&1 \
    | sed "s|$SUB|<SUB>|g" \
    | sed "s|$TENANT|<TENANT>|g"
