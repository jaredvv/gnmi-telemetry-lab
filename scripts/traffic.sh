#!/usr/bin/env bash
# Push traffic across the fabric so the throughput panels have something to show.
#   ./scripts/traffic.sh [seconds] [bandwidth]
set -euo pipefail
DURATION="${1:-120}"
RATE="${2:-50M}"

docker exec -d clab-telemetry-client2 iperf3 -s -1
sleep 1
docker exec clab-telemetry-client1 iperf3 -c 192.168.2.10 -t "$DURATION" -b "$RATE"
