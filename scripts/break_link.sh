#!/usr/bin/env bash
# Simulate a link failure as leaf2 sees it: shut spine1's end of the
# spine1-leaf2 link, so leaf2 ethernet-1/49 goes oper-down while it is still
# admin-up (like a cable cut or a far-end fault). Then restore it.
#   ./scripts/break_link.sh [seconds-down]
#
# Expect InterfaceDown for leaf2 ethernet-1/49 and BgpSessionDown on both ends.
# spine1 ethernet-1/2 is shut on purpose, so it should NOT raise InterfaceDown.
# host1 <-> host2 over VXLAN keeps working: leaf2 still reaches leaf1 via spine2.
set -euo pipefail
DOWN_FOR="${1:-90}"

echo "Shutting spine1 ethernet-1/2 (peer of leaf2 ethernet-1/49) for ${DOWN_FOR}s"
docker exec clab-telemetry-spine1 sr_cli -ec "set / interface ethernet-1/2 admin-state disable"
sleep "$DOWN_FOR"
docker exec clab-telemetry-spine1 sr_cli -ec "set / interface ethernet-1/2 admin-state enable"
echo "Restored. Alerts resolve within about a minute."
