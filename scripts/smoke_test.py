#!/usr/bin/env python3
"""End-to-end check of a deployed lab.

Waits until Prometheus has telemetry from every fabric node, BGP is
established everywhere, the alert rules are loaded, the always-on Watchdog
alert has reached Alertmanager, and client1 can reach
client2 across the fabric. Exits non-zero, listing what is missing, if that
doesn't happen before the timeout.

    python3 scripts/smoke_test.py [--prometheus http://localhost:9090] [--timeout 300]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from typing import Callable

DEVICES = {"spine1", "leaf1", "leaf2"}  # gnmic target names (the `source` label)
EXPECTED_BGP_SESSIONS = 4  # spine sees 2 leaves, each leaf sees the spine
ALERTMANAGER = "http://localhost:9093"


def get(prom: str, path: str, **params: str) -> dict:
    url = f"{prom}{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
    with urllib.request.urlopen(url, timeout=5) as resp:
        body = json.load(resp)
    if body.get("status") != "success":
        raise RuntimeError(body)
    return body["data"]


def query(prom: str, expr: str) -> list[dict]:
    return get(prom, "/api/v1/query", query=expr)["result"]


def build_checks(prom: str, ping: bool) -> dict[str, Callable[[], bool]]:
    def every_device_streaming() -> bool:
        r = query(prom, "count by (source) (gnmic_if_stats_interface_statistics_in_octets)")
        return {s["metric"].get("source") for s in r} >= DEVICES

    def oper_state_numeric() -> bool:
        r = query(prom, "gnmic_if_oper_interface_oper_state")
        return bool(r) and all(s["value"][1] in ("0", "1") for s in r)

    def admin_state_numeric() -> bool:
        r = query(prom, "gnmic_if_oper_interface_admin_state")
        return bool(r) and all(s["value"][1] in ("0", "1") for s in r)

    def bgp_established() -> bool:
        r = query(prom, "sum(gnmic_bgp_network_instance_protocols_bgp_neighbor_session_state)")
        return bool(r) and float(r[0]["value"][1]) == EXPECTED_BGP_SESSIONS

    def rules_loaded() -> bool:
        groups = get(prom, "/api/v1/rules")["groups"]
        return {g["name"] for g in groups} >= {"fabric", "collection"}

    def watchdog_in_alertmanager() -> bool:
        # Watchdog always fires, so if it is missing the alert path is broken.
        try:
            with urllib.request.urlopen(ALERTMANAGER + "/api/v2/alerts?active=true", timeout=5) as resp:
                return any(a["labels"].get("alertname") == "Watchdog" for a in json.load(resp))
        except OSError:
            return False

    def ping_across_fabric() -> bool:
        cmd = ["docker", "exec", "clab-telemetry-client1", "ping", "-c", "3", "-W", "1", "192.168.2.10"]
        return subprocess.run(cmd, capture_output=True).returncode == 0

    checks = {
        "interface counters from every device": every_device_streaming,
        "interface oper-state mapped to 1/0": oper_state_numeric,
        "interface admin-state mapped to 1/0": admin_state_numeric,
        f"{EXPECTED_BGP_SESSIONS} BGP sessions established": bgp_established,
        "alert rules loaded": rules_loaded,
        "Watchdog alert reaches Alertmanager": watchdog_in_alertmanager,
    }
    if ping:
        checks["client1 -> client2 ping across the fabric"] = ping_across_fabric
    return checks


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prometheus", default="http://localhost:9090")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--skip-ping", action="store_true")
    args = ap.parse_args()

    pending = build_checks(args.prometheus, ping=not args.skip_ping)
    deadline = time.monotonic() + args.timeout

    while pending and time.monotonic() < deadline:
        for name, check in list(pending.items()):
            try:
                passed = check()
            except Exception:  # Prometheus still starting, etc.
                passed = False
            if passed:
                print(f"PASS  {name}", flush=True)
                del pending[name]
        if pending:
            time.sleep(10)

    if not pending:
        print("All checks passed.")
        return 0

    for name in pending:
        print(f"FAIL  {name}")
    try:
        r = query(args.prometheus, 'count by (__name__) ({__name__=~"gnmic_.+"})')
        print("gnmic metrics present:", sorted(s["metric"]["__name__"] for s in r) or "none")
    except Exception as exc:
        print("could not reach Prometheus:", exc)
    return 1


if __name__ == "__main__":
    sys.exit(main())
