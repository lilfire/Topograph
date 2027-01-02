"""Join physical ports and internet exits without changing the device tree."""

from __future__ import annotations

from collections import defaultdict

from .models import DriverResult, Node


def attach_ports(root: Node, results: list[DriverResult], placements: dict) -> None:
    """Keep route evidence separate from the jack carrying the provider cable."""
    nodes = {n.id: n for n in root.walk() if n is not root}
    drivers = {r.device_id: r for r in results if r.device_id in nodes}
    transit = set(root.uplinks)
    for node in nodes.values():
        if node.peer_port:
            transit.add((node.id, node.peer_port))
        if node.parent in nodes and node.id in drivers and node.port:
            transit.add((node.parent, node.port))

    learned = defaultdict(set)
    for key, driver in drivers.items():
        node = nodes[key]
        for port, facts in driver.ports.items():
            node.ports[port] = dict(facts)
        for host in driver.hosts:
            if host.port in node.ports:
                node.ports[host.port]["learned"] = True
            if (key, host.port) not in transit and host.mac not in root.source_macs:
                learned[host.mac].add((key, host.port))

    # A management default route (particularly on a switch or AP) is not
    # evidence of an ISP handoff. Only follow a route on a known gateway.
    for key, driver in drivers.items():
        node = nodes[key]
        router = (
            node.device_type == "router" if node.device_type else node.role == "Router"
        )
        for port, facts in driver.ports.items():
            rule = placements.get(key, {}).get("wan_ports", {}).get(port, {})
            if rule.get("mode") in ("wan", "lan"):
                continue
            explicit = facts.get("wan_role") or (
                facts.get("wan_list")
                and (
                    router
                    or (
                        not node.role
                        and not node.device_type
                        and node.parent == root.id
                    )
                )
            )
            if not explicit and not (facts.get("route") and router):
                continue
            origin = node.ports[port]
            origin["egress"] = True
            mac = driver.gateway_macs.get(port)
            if mac and mac in root.source_macs:
                continue
            if (key, port) not in transit and not facts.get("logical"):
                if (
                    facts.get("vlan")
                    and not explicit
                    and any(h.port == port and h.mac != mac for h in driver.hosts)
                ):
                    continue
                origin["wan"] = "explicit" if explicit else "route"
                continue
            # A VLAN can traverse a trunk. Only trace the gateway MAC in
            # that branch, and only accept a single non-transit port.
            branch = {
                n.id
                for child in node.children
                if child.port == port or facts.get("logical")
                for n in child.walk()
            }
            matches = [(sid, p) for sid, p in learned.get(mac, ()) if sid in branch]
            if len(matches) == 1:
                sid, jack = matches[0]
                if any(h.port == jack and h.mac != mac for h in drivers[sid].hosts):
                    continue
                target = nodes[sid].ports.setdefault(jack, {})
                target.update(wan="gateway", via=key)
                if facts.get("vlan"):
                    target["vlan"] = facts["vlan"]

    for key, node in nodes.items():
        saved = placements.get(key, {})
        for port, rule in saved.get("wan_ports", {}).items():
            facts = node.ports.setdefault(port, {})
            facts["mode"] = rule["mode"]
            if rule["mode"] == "wan":
                facts["wan"] = "manual"
            else:
                facts.pop("wan", None)
            if rule.get("name"):
                facts["name"] = rule["name"]
        driver = drivers.get(key)
        for port, facts in node.ports.items():
            if driver and port in driver.port_media:
                facts["medium"] = driver.port_media[port]
            if port in saved.get("cable_media", {}):
                facts["medium_override"] = saved["cable_media"][port]
            if not driver or not driver.reachable:
                facts.pop("up", None)
                facts.pop("route", None)
                facts.pop("speed", None)
                facts.pop("poe", None)
                facts.pop("poe_watts", None)

    for node in nodes.values():
        if node.parent in drivers and node.port and node.link_type in ("eth", "fiber"):
            node.poe = nodes[node.parent].ports.get(node.port, {}).get("poe")
