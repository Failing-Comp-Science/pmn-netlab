from __future__ import annotations

import ipaddress
import re
from typing import Literal, Optional

from pydantic import BaseModel, Field

PcCommandKind = Literal[
    "help",
    "ipconfig",
    "ipconfig_all",
    "ifconfig",
    "ping",
    "arp",
    "route_print",
    "refresh",
    "ipconfig_renew",
    "clear",
    "unsupported",
]

DEFAULT_LAB_PERMITTED_CIDRS: tuple[str, ...] = (
    "192.168.10.0/24",
    "192.168.20.0/24",
)

_SHELL_METACHAR_RE = re.compile(r"[;|&$`><\n\r\\()\{\}\[\]'\"]")


class PingStats(BaseModel):
    """Real ICMP packet execution statistics."""

    transmitted: int
    received: int
    packet_loss_pct: float
    rtt_min_ms: Optional[float] = None
    rtt_avg_ms: Optional[float] = None
    rtt_max_ms: Optional[float] = None


class PcEndpointOperation(BaseModel):
    """Typed operation dispatched to an isolated Lab PC endpoint."""

    kind: PcCommandKind
    target_ip: Optional[str] = None
    count: int = Field(default=4, ge=1, le=10)
    timeout_seconds: float = Field(default=5.0, ge=0.5, le=15.0)
    permitted_cidrs: Optional[list[str]] = None
    operation_id: Optional[str] = None
    raw_command: str = ""
    parse_error: Optional[str] = None


class PcOperationResult(BaseModel):
    """Structured result returned by an endpoint operation before output formatting."""

    node_id: str
    kind: PcCommandKind
    success: bool
    is_real_emulation: bool = True
    error_code: Optional[str] = None
    error: Optional[str] = None
    duration_ms: Optional[float] = None
    clear_screen: bool = False

    # Actual endpoint state fields (populated from endpoint or static assignment)
    ip_address: Optional[str] = None
    netmask: Optional[str] = None
    gateway: Optional[str] = None
    interface_name: Optional[str] = None
    mac_address: Optional[str] = None
    link_up: Optional[bool] = None
    addressing_mode: Literal["Static", "DHCP"] = "Static"
    dns_servers: list[str] = Field(default_factory=list)
    arp_entries: list[dict[str, str]] = Field(default_factory=list)
    routes: list[dict[str, str]] = Field(default_factory=list)
    ping_stats: Optional[PingStats] = None
    ping_lines: list[str] = Field(default_factory=list)
    raw_ifconfig: Optional[str] = None
    note: Optional[str] = None


# ---------------------------------------------------------------------------
# 1. Command parsing (explicit dispatcher — no host shell interpolation)
# ---------------------------------------------------------------------------


def _validate_ping_destination(
    target: str, permitted_cidrs: list[str]
) -> tuple[bool, Optional[str]]:
    try:
        addr = ipaddress.IPv4Address(target)
    except ValueError:
        return False, f"Invalid IPv4 address '{target}'. Hostnames are not supported."

    if (
        addr.is_multicast
        or addr.is_loopback
        or addr.is_unspecified
        or str(addr) == "255.255.255.255"
    ):
        return False, f"Destination '{target}' is not a permitted unicast IPv4 target."

    for cidr in permitted_cidrs:
        net = ipaddress.IPv4Network(cidr, strict=False)
        if addr in net:
            if addr == net.network_address or addr == net.broadcast_address:
                return (
                    False,
                    f"Destination '{target}' is a network/broadcast address of {net}.",
                )
            return True, None

    return (
        False,
        f"Destination '{target}' is outside permitted lab ranges ({', '.join(permitted_cidrs)}).",
    )


def parse_pc_command(
    raw_input: str,
    permitted_cidrs: Optional[list[str]] = None,
) -> PcEndpointOperation:
    """Parse restricted Windows-style Lab PC command text into a typed operation."""
    if _SHELL_METACHAR_RE.search(raw_input):
        return PcEndpointOperation(
            kind="unsupported",
            raw_command=raw_input.strip(),
            parse_error="Unsupported characters detected. Shell metacharacters are not allowed.",
        )

    trimmed = " ".join(raw_input.strip().split())
    if not trimmed:
        return PcEndpointOperation(kind="help", raw_command="")

    lower = trimmed.lower()

    if lower in {"help", "?"}:
        return PcEndpointOperation(kind="help", raw_command=trimmed)

    if lower in {"cls", "clear"}:
        return PcEndpointOperation(kind="clear", raw_command=trimmed)

    if lower == "ipconfig":
        return PcEndpointOperation(kind="ipconfig", raw_command=trimmed)

    if lower == "ipconfig /all":
        return PcEndpointOperation(kind="ipconfig_all", raw_command=trimmed)

    if lower == "ipconfig /renew":
        return PcEndpointOperation(kind="ipconfig_renew", raw_command=trimmed)

    if lower == "ifconfig":
        return PcEndpointOperation(kind="ifconfig", raw_command=trimmed)

    if lower == "arp -a":
        return PcEndpointOperation(kind="arp", raw_command=trimmed)

    if lower == "route print":
        return PcEndpointOperation(kind="route_print", raw_command=trimmed)

    if lower == "refresh":
        return PcEndpointOperation(kind="refresh", raw_command=trimmed)

    if lower == "ping" or lower.startswith("ping "):
        tokens = trimmed.split()[1:]
        allowed_ranges = (
            list(permitted_cidrs)
            if permitted_cidrs is not None
            else list(DEFAULT_LAB_PERMITTED_CIDRS)
        )
        target: Optional[str] = None
        count = 4
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok.lower() == "-n":
                if i + 1 >= len(tokens):
                    return PcEndpointOperation(
                        kind="unsupported",
                        raw_command=trimmed,
                        parse_error="Missing count after '-n'. Usage: ping <IPv4> [-n <1-10>]",
                    )
                count_raw = tokens[i + 1]
                if not count_raw.isdigit():
                    return PcEndpointOperation(
                        kind="unsupported",
                        raw_command=trimmed,
                        parse_error=f"Invalid ping count '{count_raw}'. Allowed range is 1-10.",
                    )
                count = int(count_raw)
                if not (1 <= count <= 10):
                    return PcEndpointOperation(
                        kind="unsupported",
                        raw_command=trimmed,
                        parse_error=f"Ping count {count} out of range. Allowed range is 1-10.",
                    )
                i += 2
            elif tok.startswith("-"):
                return PcEndpointOperation(
                    kind="unsupported",
                    raw_command=trimmed,
                    parse_error=f"Unsupported flag '{tok}'. Usage: ping <IPv4> [-n <1-10>]",
                )
            elif target is None:
                target = tok
                i += 1
            else:
                return PcEndpointOperation(
                    kind="unsupported",
                    raw_command=trimmed,
                    parse_error="Too many arguments. Usage: ping <IPv4> [-n <1-10>]",
                )

        if target is None:
            return PcEndpointOperation(
                kind="unsupported",
                raw_command=trimmed,
                parse_error="Usage: ping <IPv4 address> [-n <1-10>]",
            )

        ok, err_msg = _validate_ping_destination(target, allowed_ranges)
        if not ok:
            return PcEndpointOperation(
                kind="unsupported",
                raw_command=trimmed,
                parse_error=err_msg,
            )

        timeout_sec = min(15.0, max(2.0, float(count) * 1.2 + 1.0))
        return PcEndpointOperation(
            kind="ping",
            target_ip=target,
            count=count,
            timeout_seconds=timeout_sec,
            permitted_cidrs=allowed_ranges,
            raw_command=trimmed,
        )

    return PcEndpointOperation(
        kind="unsupported",
        raw_command=trimmed,
        parse_error=f"Unsupported command '{trimmed}'. Type 'help' for allowed Lab PC commands.",
    )


# ---------------------------------------------------------------------------
# 2. Output formatting (strictly separate from parsing and execution)
# ---------------------------------------------------------------------------


def format_pc_output(result: PcOperationResult) -> str:
    """Format a structured PcOperationResult for the NetLab networking console."""
    if result.kind == "clear":
        return ""

    if result.kind == "help":
        return "\r\n".join(
            [
                f"NetLab Networking Console — Lab PC [{result.node_id}]",
                "Supported commands:",
                "  help                 Show this command list",
                "  ipconfig             Display IPv4 address, subnet mask, and gateway",
                "  ipconfig /all        Display interface, MAC, link state, and addressing mode",
                "  ifconfig             Display endpoint interface configuration",
                "  ping <IPv4> [-n N]   Send bounded ICMP echo requests (N=1..10, default 4)",
                "  arp -a               Display endpoint ARP neighbor table",
                "  route print          Display endpoint IPv4 routing table",
                "  refresh              Reapply this Lab PC's assigned static IP and gateway",
                "  ipconfig /renew      Attempt DHCP lease renewal (static mode reports unavailable)",
                "  cls / clear          Clear terminal display",
            ]
        )

    if result.kind == "unsupported":
        return result.error or "Unsupported command. Type 'help' for available commands."

    if not result.success and result.error and result.kind != "ping":
        return result.error

    if result.kind == "ipconfig":
        return "\r\n".join(
            [
                f"Lab PC [{result.node_id}] IP Configuration",
                "",
                f"   IPv4 Address. . . . . . . . . . . : {result.ip_address or 'unassigned'}",
                f"   Subnet Mask . . . . . . . . . . . : {result.netmask or 'unassigned'}",
                f"   Default Gateway . . . . . . . . . : {result.gateway or 'none'}",
                *([f"   Status. . . . . . . . . . . . . . : {result.note}"] if result.note else []),
            ]
        )

    if result.kind == "ipconfig_all":
        link_txt = (
            "Up"
            if result.link_up is True
            else "Down"
            if result.link_up is False
            else "Unknown (not provisioned)"
        )
        lines = [
            f"Lab PC [{result.node_id}] IP Configuration (Detailed)",
            "",
            f"   Interface . . . . . . . . . . . . : {result.interface_name or 'unassigned'}",
            f"   Physical Address (MAC). . . . . . : {result.mac_address or 'unavailable'}",
            f"   Link State. . . . . . . . . . . . : {link_txt}",
            f"   Addressing Mode . . . . . . . . . : {result.addressing_mode}",
            f"   IPv4 Address. . . . . . . . . . . : {result.ip_address or 'unassigned'}",
            f"   Subnet Mask . . . . . . . . . . . : {result.netmask or 'unassigned'}",
            f"   Default Gateway . . . . . . . . . : {result.gateway or 'none'}",
        ]
        if result.dns_servers:
            lines.append(
                f"   DNS Servers . . . . . . . . . . . : {', '.join(result.dns_servers)}"
            )
        if result.note:
            lines.append(f"   Note. . . . . . . . . . . . . . . : {result.note}")
        return "\r\n".join(lines)

    if result.kind == "ifconfig":
        if result.raw_ifconfig:
            return result.raw_ifconfig.replace("\n", "\r\n")
        link_txt = "UP" if result.link_up else "DOWN/UNPROVISIONED"
        return "\r\n".join(
            [
                f"{result.interface_name or 'nic0'}: flags=<{link_txt}>",
                f"        inet {result.ip_address or '0.0.0.0'}  netmask {result.netmask or '0.0.0.0'}",
                f"        ether {result.mac_address or '00:00:00:00:00:00'}",
                f"        gateway {result.gateway or 'none'}  mode {result.addressing_mode}",
                *([f"        note: {result.note}"] if result.note else []),
            ]
        )

    if result.kind == "arp":
        if not result.arp_entries:
            return result.note or "No ARP Entries Found."
        lines = [
            f"Interface: {result.ip_address or 'unknown'}",
            "  Internet Address      Physical Address      Type",
        ]
        for entry in result.arp_entries:
            lines.append(
                f"  {entry.get('ip', ''):<21} {entry.get('mac', ''):<21} {entry.get('type', 'dynamic')}"
            )
        return "\r\n".join(lines)

    if result.kind == "route_print":
        if not result.routes:
            return result.note or "No routes present."
        lines = [
            "IPv4 Route Table",
            "Network Destination        Netmask          Gateway       Interface",
        ]
        for route in result.routes:
            lines.append(
                f"{route.get('destination', ''):<26} {route.get('netmask', ''):<16} "
                f"{route.get('gateway', ''):<13} {route.get('interface', 'nic0')}"
            )
        if result.note:
            lines.append(f"Note: {result.note}")
        return "\r\n".join(lines)

    if result.kind == "refresh":
        return (
            f"Lab PC [{result.node_id}] static configuration reapplied: "
            f"{result.ip_address}/{result.netmask} gw {result.gateway}."
            + (f" ({result.note})" if result.note else "")
        )

    if result.kind == "ipconfig_renew":
        return (
            f"Lab PC [{result.node_id}] uses Static addressing; no DHCP lease is available to renew. "
            f"Retained {result.ip_address or 'unassigned'} / {result.gateway or 'none'}."
        )

    if result.kind == "ping":
        if result.ping_lines:
            out_lines = list(result.ping_lines)
            if not result.success and result.error:
                out_lines.append(result.error)
            return "\r\n".join(out_lines)
        return result.error or result.note or ""

    return result.note or ""
