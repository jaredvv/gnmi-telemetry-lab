# gnmi-telemetry-lab

A spine-leaf network lab with a complete **model-driven streaming telemetry** pipeline: gNMI from the routers, through a collector, into Prometheus, Grafana and Alertmanager. One command brings up everything, and CI deploys it, checks it end to end, and breaks a link to prove the alerts reach Alertmanager.

![lab](https://github.com/jaredvv/gnmi-telemetry-lab/actions/workflows/lab.yml/badge.svg)

```mermaid
flowchart LR
  subgraph Fabric["Fabric (eBGP underlay)"]
    S1[spine1<br/>AS 65100]
    L1[leaf1<br/>AS 65001]
    L2[leaf2<br/>AS 65002]
    S1 --- L1
    S1 --- L2
  end
  C1[client1] --- L1
  C2[client2] --- L2

  S1 & L1 & L2 -- "gNMI subscribe<br/>(sample, 5-15s)" --> G[gnmic]
  G -- "/metrics" --> P[Prometheus]
  P --> GF[Grafana]
  P -- alerts --> AM[Alertmanager]
  AM -. webhook .-> T[alarm-to-ticket]
```

## What it shows

| Area | Details |
|---|---|
| **Streaming telemetry** | gNMI `stream`/`sample` subscriptions to interface counters, oper-state, BGP neighbor state and control-plane CPU/memory on Nokia SR Linux |
| **Collector pipeline** | [gnmic](https://gnmic.openconfig.net) event processors that strip YANG module prefixes and turn state strings (`up`, `enable`, `established`) into numbers Prometheus can store and alert on |
| **Alerting** | Rules for interface down (oper-down while admin-up, so a planned shutdown doesn't page), BGP session down, input errors, **collector down** and **per-device collection gaps** (a device that silently stops streaming) |
| **Dashboards** | Provisioned Grafana dashboard: BGP and interface health, throughput, oper-state timeline, CPU |
| **Testing** | CI validates configs with `promtool`/`amtool`, deploys the whole lab on a GitHub runner, runs an end-to-end smoke test, then shuts spine1's end of a link and checks in Alertmanager's API that `InterfaceDown` (for leaf2's port, which is oper-down but admin-up) and `BgpSessionDown` arrive, and that spine1's deliberately shut port raises no `InterfaceDown` |

## Run it

Needs Linux (or WSL2) with Docker and [containerlab](https://containerlab.dev/install/). All images are free and need no license.

```bash
sudo containerlab deploy -t topology.clab.yml
python3 scripts/smoke_test.py          # waits until telemetry, BGP and ping all check out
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
topology.clab.yml                 lab definition: 3 routers, 2 hosts, telemetry stack
configs/*.cli                     SR Linux startup configs (interfaces, eBGP underlay)
telemetry/gnmic.yml               targets, subscriptions, processors, Prometheus output
telemetry/prometheus/rules.yml    alert rules
telemetry/grafana/                datasource + dashboard provisioning
scripts/                          smoke test, traffic generator, failure injection
```

## Design notes

- **Sample rather than on-change for state.** Prometheus needs a value on every scrape, so oper-state and BGP state are sampled every 10s. A production setup would use on-change into a TSDB that keeps the last value, or gnmic's cache.
- **Collection gaps are their own alert.** A device that stops streaming looks "healthy" on most dashboards because its series just vanish. `TelemetryCollectionGap` compares the devices reporting now with those reporting 5 minutes ago, and `expiration: 60s` in gnmic makes stale series drop out.
- **Alertmanager is the hand-off point.** Its webhook receiver can point at [alarm-to-ticket](https://github.com/jaredvv/alarm-to-ticket) to turn alerts into tracked, deduplicated tickets.

## License

MIT
