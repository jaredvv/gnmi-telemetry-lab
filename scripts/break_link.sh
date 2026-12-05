#!/usr/bin/env bash
# Simulate a failure: shut leaf2's uplink, watch the alerts fire, then restore it.
#   ./scripts/break_link.sh [seconds-down]
set -euo pipefail
DOWN_FOR="${1:-90}"

echo "Shutting leaf2 ethernet-1/49 for ${DOWN_FOR}s (expect InterfaceDown + BgpSessionDown)"
docker exec clab-telemetry-leaf2 sr_cli -ec "set / interface ethernet-1/49 admin-state disable"
sleep "$DOWN_FOR"
docker exec clab-telemetry-leaf2 sr_cli -ec "set / interface ethernet-1/49 admin-state enable"
echo "Restored. Alerts resolve within about a minute."
