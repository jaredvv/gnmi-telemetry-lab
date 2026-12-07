#!/usr/bin/env python3
"""End-to-end check of a deployed lab.

Waits until Prometheus has telemetry from every fabric node, the eBGP
underlay and iBGP EVPN overlay are established everywhere, the alert rules are
loaded, the always-on Watchdog alert has reached Alertmanager, client1 can
reach client2 across the routed fabric, host1 can reach host2 over the
EVPN-VXLAN overlay, every overlay peer carries the expected EVPN routes, and
each leaf has a VXLAN tunnel to the other. Exits non-zero, listing what is
missing, if that doesn't happen before the timeout.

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

DEVICES = {"spine1", "spine2", "leaf1", "leaf2"}  # gnmic target names (the `source` label)
# Underlay peers are /31 link addresses (10.0.x.x); overlay peers are system0
# loopbacks (10.10.10.x).
UNDERLAY = 'neighbor_peer_address=~"10[.]0[.].+"'
OVERLAY = 'neighbor_peer_address=~"10[.]10[.]10[.].+"'
EXPECTED_UNDERLAY_SESSIONS = 8  # each spine sees 2 leaves, each leaf sees 2 spines
EXPECTED_OVERLAY_SESSIONS = 8  # same shape: leaves peer with both route reflectors
# One MAC-VRF, one host per leaf: each leaf originates an IMET (type 3) route
# and a MAC (type 2) route for its host. So every overlay session carries 2:
# a spine receives a leaf's own 2, a leaf gets the other leaf's 2 reflected.
EVPN_ROUTES_PER_OVERLAY_SESSION = 2
# Remote VTEP (the other leaf's system0) each leaf should have a tunnel to.
EXPECTED_VTEPS = {"leaf1": {"10.10.10.22"}, "leaf2": {"10.10.10.21"}}
EVPN_RECEIVED = (
    "gnmic_evpn_network_instance_protocols_bgp_neighbor_afi_safi_received_routes"
    '{afi_safi_afi_safi_name=~"(.+:)?evpn",' + OVERLAY + "}"
)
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

    def sessions_up(selector: str, expected: int) -> bool:
        metric = "gnmic_bgp_network_instance_protocols_bgp_neighbor_session_state"
        r = query(prom, f"sum({metric}{{{selector}}})")
        return bool(r) and float(r[0]["value"][1]) == expected

    def underlay_established() -> bool:
        return sessions_up(UNDERLAY, EXPECTED_UNDERLAY_SESSIONS)

    def overlay_established() -> bool:
        return sessions_up(OVERLAY, EXPECTED_OVERLAY_SESSIONS)

    def evpn_route_counts() -> bool:
        # Refresh the hosts' MACs first so the type-2 routes are present even if
        # they aged out; the counters show it on a later pass of the loop.
        host_ping(count=1)
        r = query(prom, EVPN_RECEIVED)
        counts = {float(s["value"][1]) for s in r}
        return len(r) == EXPECTED_OVERLAY_SESSIONS and counts == {EVPN_ROUTES_PER_OVERLAY_SESSION}

    def vxlan_tunnels() -> bool:
        r = query(prom, 'count by (source, vtep_address) ({__name__=~"gnmic_vxlan_tunnel_vxlan_tunnel_vtep_.+"})')
        seen: dict[str, set[str]] = {}
        for s in r:
            seen.setdefault(s["metric"].get("source", ""), set()).add(s["metric"].get("vtep_address", ""))
        return seen == EXPECTED_VTEPS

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

    def series_exist(metric: str, sources: set[str]) -> bool:
        r = query(prom, f"count by (source) ({metric})")
        return {s["metric"].get("source") for s in r} >= sources

    def macvrf_counts() -> bool:
        # The dashboard's MAC table panel reads this exact series and label.
        r = query(prom, "gnmic_macvrf_network_instance_bridge_table_statistics_mac_type_active_entries")
        return {s["metric"].get("source") for s in r} >= set(EXPECTED_VTEPS) and all(
            s["metric"].get("mac_type_type") for s in r
        )

    def cpu_streaming() -> bool:
        return series_exist("gnmic_platform_platform_control_cpu_total_instant", DEVICES)

    def healthy_fabric_alert_free() -> bool:
        # Once the overlay is up and carrying routes, nothing but Watchdog may be pending
        # or firing. This is what catches a rule (e.g. EvpnPeerNoRoutes) that misfires
        # against real SR Linux telemetry rather than the unit test's synthetic series.
        if not (overlay_established() and query(prom, EVPN_RECEIVED)):
            return False
        return not query(prom, 'ALERTS{alertname!="Watchdog"}')

    def ping_across_fabric() -> bool:
        cmd = ["docker", "exec", "clab-telemetry-client1", "ping", "-c", "3", "-W", "1", "192.168.2.10"]
        return subprocess.run(cmd, capture_output=True).returncode == 0

    def host_ping(count: int = 3) -> bool:
        # host1 and host2 share 172.16.10.0/24 on different leaves: layer 2 over VXLAN.
        cmd = ["docker", "exec", "clab-telemetry-host1", "ping", "-c", str(count), "-W", "1", "172.16.10.12"]
        return subprocess.run(cmd, capture_output=True).returncode == 0

    checks = {
        "interface counters from every device": every_device_streaming,
        "interface oper-state mapped to 1/0": oper_state_numeric,
        "interface admin-state mapped to 1/0": admin_state_numeric,
        f"{EXPECTED_UNDERLAY_SESSIONS} underlay eBGP sessions established": underlay_established,
        f"{EXPECTED_OVERLAY_SESSIONS} overlay iBGP EVPN sessions established": overlay_established,
        "each leaf has a VXLAN tunnel to the other leaf's VTEP": vxlan_tunnels,
        "alert rules loaded": rules_loaded,
        "Watchdog alert reaches Alertmanager": watchdog_in_alertmanager,
        "MAC-VRF MAC counts by learn type from both leaves": macvrf_counts,
        "control-plane CPU from every device": cpu_streaming,
        "no alert pending or firing except Watchdog once the overlay is up": healthy_fabric_alert_free,
    }
    if ping:
        checks["client1 -> client2 ping across the fabric"] = ping_across_fabric
        checks["host1 -> host2 ping over EVPN-VXLAN"] = host_ping
        checks[
            f"{EVPN_ROUTES_PER_OVERLAY_SESSION} EVPN routes (IMET + MAC) on each of {EXPECTED_OVERLAY_SESSIONS} overlay sessions"
        ] = evpn_route_counts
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
        # The EVPN/VXLAN paths are the newest; show their labels so a mismatch is easy to fix.
        r = query(args.prometheus, '{__name__=~"gnmic_(evpn|vxlan|macvrf)_.+"}')
        for s in r[:40]:
            print("  ", s["metric"], s["value"][1])
    except Exception as exc:
        print("could not reach Prometheus:", exc)
    return 1


if __name__ == "__main__":
    sys.exit(main())
