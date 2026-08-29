#!/usr/bin/env bash
# Run the Azure-native ACR Task. The default is deliberately validation only:
# passing --push is the explicit act that permits publication.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
REGISTRY=speechrelayacr
TASK_FILE=deploy/azure/acr-task.yaml
PUSH=false
DRY_RUN=false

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
echo "task file: $TASK_FILE"
echo "push enabled: $PUSH"
echo "ACR Task runs consume ACR Task minutes."

SOURCE_DATE_EPOCH=$(git -C "$ROOT" log -1 --format=%ct)
COMMAND=(az acr run --registry "$REGISTRY" --file "$TASK_FILE" \
         --set "SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH" "$ROOT")

if [ "$PUSH" = false ]; then
    # ACR's push step is unconditional. For validation, create a task copy
    # without precisely the marked publication block; all build/test gates stay.
    TASK_FILE=/tmp/dicon-acr-validation.yaml
    COMMAND=(az acr run --registry "$REGISTRY" --file "$TASK_FILE" \
             --set "SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH" "$ROOT")
fi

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

cleanup() {
    [ "$PUSH" = true ] || rm -f /tmp/dicon-acr-validation.yaml
}
trap cleanup EXIT
if [ "$PUSH" = false ]; then
    sed '/# PUSH_STEP_BEGIN/,/# PUSH_STEP_END/d' "$ROOT/deploy/azure/acr-task.yaml" \
        > /tmp/dicon-acr-validation.yaml
fi

"${COMMAND[@]}" 2>&1 \
    | sed "s|$SUB|<SUB>|g" \
    | sed "s|$TENANT|<TENANT>|g"
