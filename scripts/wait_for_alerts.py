#!/usr/bin/env python3
"""Wait until the link-failure alerts reach Alertmanager.

Checks Alertmanager (not Prometheus), because that is what a receiver such as
alarm-to-ticket actually gets. Passes when it holds an active InterfaceDown for
leaf2 ethernet-1/49 and a BgpSessionDown on spine1 for one of leaf2's
addresses, and no InterfaceDown for the port
that was shut on purpose (spine1 ethernet-1/2).

    python3 scripts/wait_for_alerts.py [--timeout 240]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request

# leaf2 as seen from spine1: its end of the shut /31 (underlay) and its loopback (overlay).
LEAF2_PEERS = {"10.0.2.1", "10.10.10.22"}
AM = "http://localhost:9093/api/v2/alerts?active=true&silenced=false&inhibited=false"


def active() -> list[dict[str, str]]:
    with urllib.request.urlopen(AM, timeout=5) as resp:
        return [a["labels"] for a in json.load(resp)]


def summary(labels: list[dict[str, str]]) -> str:
    parts = sorted(
        f"{a.get('alertname')}({a.get('source', '-')} {a.get('interface_name', '')})".replace(" )", ")")
        for a in labels
        if a.get("alertname") != "Watchdog"
    )
    return ", ".join(parts) or "none"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=int, default=240)
    args = ap.parse_args()

    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        try:
            labels = active()
        except OSError as err:
            print(f"alertmanager not reachable yet: {err}", flush=True)
            time.sleep(10)
            continue
        print("in alertmanager:", summary(labels), flush=True)
        leaf_down = any(
            a.get("alertname") == "InterfaceDown"
            and a.get("source") == "leaf2"
            and a.get("interface_name") == "ethernet-1/49"
            for a in labels
        )
        # Only a session the break can take down counts, not a leftover from lab startup.
        bgp_down = any(
            a.get("alertname") == "BgpSessionDown"
            and a.get("source") == "spine1"
            and a.get("neighbor_peer_address", "") in LEAF2_PEERS
            for a in labels
        )
        planned = [a for a in labels if a.get("alertname") == "InterfaceDown" and a.get("source") == "spine1"]
        if planned:
            print("FAIL: InterfaceDown fired for spine1, whose port was shut on purpose")
            return 1
        if leaf_down and bgp_down:
            print("OK: InterfaceDown (leaf2 ethernet-1/49) and BgpSessionDown (spine1 -> leaf2) are in Alertmanager")
            return 0
        time.sleep(10)
    print("FAIL: expected alerts never reached Alertmanager")
    return 1


if __name__ == "__main__":
    sys.exit(main())
