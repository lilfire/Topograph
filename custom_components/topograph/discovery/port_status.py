"""Optional read-only port and default route data from managed SSH sources."""

from __future__ import annotations

import re

from ..models import DriverResult
from ..oui import normalize_mac

LINKS = "ip -o link show"
DEFAULT4 = "ip -4 route show default"
DEFAULT6 = "ip -6 route show default"
NEIGHBORS = "ip neigh show"
LINUX_COMMANDS = (LINKS, DEFAULT4, DEFAULT6, NEIGHBORS)


def linux_ports(result: DriverResult, output: dict[str, str]) -> DriverResult:
    aliases = {}
    for line in output.get(LINKS, "").splitlines():
        match = re.match(r"^\d+:\s+([^:@\s]+)(?:@([^:\s]+))?:\s+<([^>]*)>", line)
        if not match:
            continue
        name, parent, flags = match.groups()
        if parent and "." in name and name.rsplit(".", 1)[1].isdigit():
            aliases[name] = (parent, int(name.rsplit(".", 1)[1]))
        elif re.fullmatch(r"(?:eth|en[opsx]|lan|wan|sfp)[\w-]*", name, re.I):
            result.port(name, up="LOWER_UP" in flags.split(","))
    # This is the managed router's table read over the existing SSH session.
    neighbors = {}
    for line in output.get(NEIGHBORS, "").splitlines():
        row = re.match(r"^(\S+) dev (\S+) lladdr (\S+)", line)
        if row and not re.search(r"\b(FAILED|INCOMPLETE)\b", line):
            neighbors[row[1], row[2]] = normalize_mac(row[3])
    for cmd in (DEFAULT4, DEFAULT6):
        for line in output.get(cmd, "").splitlines():
            match = re.search(r"^default\b.*?\bdev\s+(\S+)", line)
            if match and "linkdown" not in line:
                port, vlan = aliases.get(match[1], (match[1], None))
                if port in result.ports:
                    result.port(port, route=True, vlan=vlan)
                    via = re.search(r"\bvia\s+(\S+)", line)
                    if via and (mac := neighbors.get((via[1], match[1]))):
                        result.gateway_macs[port] = mac
    return result


def switch_ports(
    result: DriverResult, output: dict[str, str], status: str, route: str
) -> DriverResult:
    for line in output.get(status, "").splitlines():
        parts = line.split()
        if not parts or not re.fullmatch(
            r"(?:\d+/\d+/\d+|(?:Gi|Te|Eth|Fa|Hu|Twe)[\d/]+)", parts[0], re.I
        ):
            continue
        states = [
            p.lower()
            for p in parts[1:]
            if p.lower() in ("connected", "notconnect", "disabled", "up", "down")
        ]
        if states:
            result.port(parts[0], up=states[-1] in ("connected", "up"))
    # IOS can spell the same port differently in the route and status tables.
    text = output.get(route, "")
    if "0.0.0.0/0" not in text:
        return result
    for long, short in (
        ("TenGigabitEthernet", "Te"),
        ("GigabitEthernet", "Gi"),
        ("FastEthernet", "Fa"),
        ("Ethernet", "Eth"),
    ):
        text = text.replace(long, short)
    for line in text.splitlines():
        if "0.0.0.0/0" in line or "via " in line:
            for port in result.ports:
                if port in line.replace(",", " ").split() and result.ports[port].get(
                    "up"
                ):
                    result.port(port, route=True)
    return result
