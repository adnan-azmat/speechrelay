#!/bin/bash
# Save worker session logs before a scale set goes to capacity 0 (#233).
#
# Container logs live on the instance and are destroyed at scale-in. Workers
# have no inbound path, so this reads them through `az vmss run-command`, which
# returns only the last few kilobytes of output: filter on the instance to
# session lifecycle, backpressure and failure lines, and ask for a narrow
# window if the output is cut short. Each container ends with its totals,
# which survive the cut.
#
#   scripts/capture_worker_logs.sh <resource-group> <out-dir> [since, default 3h]
set -euo pipefail
GROUP=${1:?resource group}
OUT=${2:?output directory}
SINCE=${3:-3h}
VMSS=dicon-workers
mkdir -p "$OUT"
read -r -d '' SCRIPT <<EOF || true
for c in \$(docker ps -a --format '{{.Names}}' | grep '^dicon-serve-'); do
  echo "== \$c"
  docker logs --since $SINCE "\$c" 2>&1 \
    | grep -E '"event":"(session\.|websocket\.|worker\.|drain|backpressure)|coalesc|overflow|"level":"(warning|error)"' \
    | cut -c1-400 >/tmp/dicon-capture
  cat /tmp/dicon-capture
  # Output past the limit is cut from the front, so totals go last.
  echo "-- \$c totals"
  grep -o '"event":"[a-z._]*"\|"level":"[a-z]*"' /tmp/dicon-capture | sort | uniq -c
done
EOF
for instance in $(az vmss list-instances -g "$GROUP" -n "$VMSS" --query "[].instanceId" -o tsv); do
  az vmss run-command invoke -g "$GROUP" -n "$VMSS" --instance-id "$instance" \
    --command-id RunShellScript --scripts "$SCRIPT" \
    --query "value[0].message" -o tsv >"$OUT/worker-$instance.log"
  echo "instance $instance: $(grep -c . "$OUT/worker-$instance.log") lines -> $OUT/worker-$instance.log"
done
