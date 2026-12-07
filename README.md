# gnmi-telemetry-lab

A spine-leaf **EVPN-VXLAN** fabric with a complete **model-driven streaming telemetry** pipeline: gNMI from the routers, through a collector, into Prometheus, Grafana and Alertmanager. One command brings up everything, and CI deploys it, checks the underlay, the EVPN control plane and the VXLAN data plane end to end, and breaks a link to prove the alerts reach Alertmanager and the overlay survives.

![lab](https://github.com/jaredvv/gnmi-telemetry-lab/actions/workflows/lab.yml/badge.svg)

```mermaid
flowchart LR
  subgraph Fabric["Fabric: eBGP underlay, iBGP EVPN overlay (AS 65500)"]
    S1[spine1<br/>AS 65100<br/>EVPN RR]
    S2[spine2<br/>AS 65100<br/>EVPN RR]
    L1[leaf1<br/>AS 65001<br/>VTEP 10.10.10.21]
    L2[leaf2<br/>AS 65002<br/>VTEP 10.10.10.22]
    S1 --- L1
    S1 --- L2
    S2 --- L1
    S2 --- L2
    L1 <-. "VXLAN VNI 10010" .-> L2
  end
  C1[client1<br/>192.168.1.10] --- L1
  C2[client2<br/>192.168.2.10] --- L2
  H1[host1<br/>172.16.10.11] --- L1
  H2[host2<br/>172.16.10.12] --- L2

  S1 & S2 & L1 & L2 -- "gNMI subscribe<br/>(sample, 5-15s)" --> G[gnmic]
  G -- "/metrics" --> P[Prometheus]
  P --> GF[Grafana]
  P -- alerts --> AM[Alertmanager]
  AM -. webhook .-> T[alarm-to-ticket]
```

## What it shows

| Area | Details |
|---|---|
| **EVPN-VXLAN fabric** | eBGP underlay (one AS per leaf) carrying the loopbacks, point-to-point links and client subnets; iBGP EVPN overlay in AS 65500 between loopbacks, with **both spines as route reflectors**; on each leaf a MAC-VRF (`mac-vrf-10`, EVI 10) bound to VXLAN VNI 10010 with the system loopback as VTEP. host1 and host2 sit in the same /24 on different leaves and reach each other only through the overlay |
| **Streaming telemetry** | gNMI `stream`/`sample` subscriptions to interface counters, oper-state, BGP neighbor state, **EVPN routes received per overlay peer**, **VXLAN tunnel endpoints**, MAC-VRF MAC counts (local vs EVPN-learned) and control-plane CPU/memory on Nokia SR Linux. Leaf-only paths are subscribed on leaves only |
| **Collector pipeline** | [gnmic](https://gnmic.openconfig.net) event processors that strip YANG module prefixes and turn state strings (`up`, `enable`, `established`) into numbers Prometheus can store and alert on |
| **Alerting** | Rules for interface down (oper-down while admin-up, so a planned shutdown doesn't page), BGP session down (underlay and overlay), **EVPN peer established but sending no routes**, input errors, **collector down** and **per-device collection gaps** (a device that silently stops streaming) |
| **Dashboards** | Provisioned Grafana dashboard: BGP and interface health, throughput, oper-state timeline, CPU, and an EVPN-VXLAN row (overlay sessions, remote VTEPs per leaf, EVPN routes per peer, MACs by learn type) |
| **Testing** | CI checks the Prometheus and Alertmanager configs with `promtool`/`amtool`, unit-tests `BgpSessionDown` and `EvpnPeerNoRoutes` with `promtool test rules`, checks the dashboard is valid JSON, deploys the whole lab on a GitHub runner, and runs an end-to-end smoke test: 8 underlay and 8 overlay sessions up, host1 → host2 ping over VXLAN, exactly 2 EVPN routes (IMET + MAC) on every overlay session, each leaf's VXLAN tunnel pointing at the other leaf's VTEP, MAC-VRF and CPU series present under the names the dashboard uses, and no alert but Watchdog pending or firing once the overlay is up, all read back from gNMI telemetry in Prometheus. It then shuts spine1's end of a link, checks in Alertmanager's API that `InterfaceDown` (for leaf2's port, which is oper-down but admin-up) and spine1's `BgpSessionDown` for leaf2 arrive and that spine1's deliberately shut port raises no `InterfaceDown`, and checks the VXLAN ping still works through spine2 |

## Run it

Needs Linux (or WSL2) with Docker and [containerlab](https://containerlab.dev/install/). All images are free and need no license.

```bash
sudo containerlab deploy -t topology.clab.yml
python3 scripts/smoke_test.py          # waits until telemetry, underlay, EVPN overlay and pings all check out
docker exec clab-telemetry-host1 ping 172.16.10.12             # layer 2 over VXLAN
docker exec clab-telemetry-leaf1 sr_cli "show network-instance default protocols bgp routes evpn route-type summary"
./scripts/traffic.sh 120 50M           # iperf3 across the fabric
./scripts/break_link.sh 90             # fail leaf2's uplink from the far end and watch the alerts
sudo containerlab destroy -t topology.clab.yml --cleanup
```

| UI | URL |
|---|---|
| Grafana (anonymous read-only; admin/admin to edit) | http://localhost:3000 → *Network / Fabric Overview* |
| Prometheus | http://localhost:9090 |
| Alertmanager | http://localhost:9093 |
| Raw collector metrics | http://localhost:9804/metrics |

## Layout

```
topology.clab.yml                 lab definition: 4 routers, 4 hosts, telemetry stack
configs/*.cli                     SR Linux startup configs (eBGP underlay, iBGP EVPN overlay, MAC-VRF + VXLAN)
telemetry/gnmic.yml               targets, subscriptions, processors, Prometheus output
telemetry/prometheus/rules.yml    alert rules
telemetry/prometheus/rules_test.yml  promtool unit tests for the rules
telemetry/alertmanager/           Alertmanager routing (webhook receiver commented out)
telemetry/grafana/                datasource + dashboard provisioning
scripts/                          smoke test, alert check, traffic generator, failure injection
.github/workflows/lab.yml         lint, then deploy the lab and run the checks above on every push
```

## Design notes

- **eBGP underlay, iBGP overlay.** The underlay only has to carry loopbacks, and eBGP with one AS per leaf keeps it simple and loop-free. The overlay runs iBGP in its own AS (`local-as 65500`) so EVPN routes keep their original next hop (the remote VTEP) and the spines can reflect them without being in the data path for tenant traffic. Two route reflectors mean losing a spine or a spine link costs no EVPN routes.
- **Explicit route targets.** SR Linux would derive the route target from the BGP AS, and each leaf has a different underlay AS, so auto-derived targets would never match. Both leaves set `target:65500:10`.
- **Two copies of every route is expected.** Each leaf gets the other leaf's routes from both reflectors, which is why the smoke test expects 2 routes per overlay session rather than per leaf.
- **`EvpnPeerNoRoutes` covers the quiet failure.** A route-target or EVI mistake leaves every BGP session established and every interface up, yet hosts can't reach each other. The rule fires when an overlay session is up but receives no EVPN routes.
- **Sample rather than on-change for state.** Prometheus needs a value on every scrape, so oper-state and BGP state are sampled every 10s. A production setup would use on-change into a TSDB that keeps the last value, or gnmic's cache.
- **Collection gaps are their own alert.** A device that stops streaming looks "healthy" on most dashboards because its series just vanish. `TelemetryCollectionGap` compares the devices reporting now with those reporting 5 minutes ago, and `expiration: 60s` in gnmic makes stale series drop out.
- **Alertmanager is the hand-off point.** Its webhook receiver can point at [alarm-to-ticket](https://github.com/jaredvv/alarm-to-ticket) to turn alerts into tracked, deduplicated tickets.

## What has been verified

Everything in the **Testing** row runs in the `lab` workflow on every push, on a GitHub-hosted runner with the real SR Linux images. The EVPN-VXLAN fabric (8 + 8 sessions, 2 EVPN routes per overlay session, VTEPs, host ping over VXLAN, ping still up through spine2 after the spine1 link break) has passed there since the commit that added it. The configs were written against SR Linux 24.10 documentation and have not been run on hardware.

## License

MIT
