#!/bin/bash
# Save worker session logs before a scale set goes to capacity 0 (#233).
#
# Container logs live on the instance and are destroyed at scale-in. Workers
# have no inbound path, so this reads them through `az vmss run-command`, which
# returns only about the last 4 KB of output and cuts from the front (#266: one
# run-command for both containers kept only dicon-serve-1). So each container
# is filtered on the instance to session lifecycle, backpressure and failure
# lines, compressed, and fetched in pieces small enough to arrive whole. The
# line counts are printed first and checked against what arrived.
#
#   scripts/capture_worker_logs.sh <resource-group> <out-dir> [since, default 3h]
set -euo pipefail
GROUP=${1:?resource group}
OUT=${2:?output directory}
SINCE=${3:-3h}
VMSS=dicon-workers
# Base64 bytes per run-command; well under the ~4 KB limit. Overridable so a
# live check can force the multi-piece path on a small log.
PIECE=${CAPTURE_PIECE_BYTES:-3000}
mkdir -p "$OUT"

# Prints only the script's stdout; run-command wraps it in [stdout]/[stderr].
rc() {
  az vmss run-command invoke -g "$GROUP" -n "$VMSS" --instance-id "$1" \
    --command-id RunShellScript --scripts "$2" --query "value[0].message" -o tsv \
    | sed -n '/^\[stdout\]$/,/^\[stderr\]$/p' | sed '1d;$d'
}

status=0
for instance in $(az vmss list-instances -g "$GROUP" -n "$VMSS" --query "[].instanceId" -o tsv); do
  containers=$(rc "$instance" "docker ps -a --format '{{.Names}}' | grep '^dicon-serve-' | sort")
  for c in $containers; do
    stage=/var/tmp/dicon-capture-$c
    # Totals first: all lines, kept lines, and the base64 size to fetch.
    read -r all kept size < <(rc "$instance" "
      docker logs --since $SINCE $c >$stage.all 2>&1
      grep -E '\"event\":\"(session\\.|websocket\\.|worker\\.|drain|backpressure)|coalesc|overflow|\"level\":\"(warning|error)\"' $stage.all \
        | cut -c1-400 >$stage.log || true
      gzip -9c $stage.log | base64 -w0 >$stage.b64
      echo \$(wc -l <$stage.all) \$(wc -l <$stage.log) \$(wc -c <$stage.b64)")
    file="$OUT/worker-$instance-$c.log"
    # One failed container must not cost the others their capture.
    if [ -z "${size:-}" ]; then
      echo "instance $instance $c: no totals came back; not captured" >&2
      status=1
      continue
    fi
    : >"$file.b64"
    for ((at = 1; at <= size; at += PIECE)); do
      rc "$instance" "cut -c$at-$((at + PIECE - 1)) $stage.b64" | tr -d '\n' >>"$file.b64"
    done
    base64 -d "$file.b64" | gunzip >"$file" || true
    rm -f "$file.b64"
    rc "$instance" "rm -f $stage.all $stage.log $stage.b64" >/dev/null
    grep -o '"event":"[a-z._]*"\|"level":"[a-z]*"' "$file" | sort | uniq -c >"$file.totals" || true
    got=$(wc -l <"$file")
    echo "instance $instance $c: $got of $kept kept lines ($all in the container log) -> $file"
    if [ "$got" != "$kept" ]; then
      echo "instance $instance $c: INCOMPLETE capture" >&2
      status=1
    fi
  done
done
exit $status
