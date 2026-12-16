"""Pure, transport-independent switch CLI engine for the fixed educational simulator.

This module never executes shell commands, never spawns subprocesses, and never
stores mutable per-connection state globally. Every call accepts serializable
`LabSimState` and `TerminalContext` inputs and returns updated copies.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Optional

from pydantic import BaseModel

from app.simulation.derive import (
    channel_is_up,
    copy_l2,
    derive_interface,
    derive_operational_state,
    is_physical_trunk_operational,
    is_port_channel_trunk_operational,
    l2_equal,
    member_status,
    physical_link_up,
    svi_status,
)
from app.simulation.grammar import (
    format_caret_error,
    parse_switch_command,
    tokenize_with_spans,
)
from app.simulation.reachability import (
    can_switch_reach,
    deterministic_rtt_ms,
    pc_mac,
)
from app.simulation.state import (
    CliMode,
    InterfaceKind,
    LabSimState,
    PhysicalInterface,
    PortChannel,
    Svi,
    SwitchState,
    TerminalContext,
    VlanRecord,
)

MAX_VLAN_ID = 4094
RESERVED_VLANS = frozenset({1002, 1003, 1004, 1005})
MAX_CHANNEL_GROUP = 64

_HOSTNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,62}$")
_VLAN_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
_PHYS_IF_RE = re.compile(
    r"^(fastethernet|fa|f|gigabitethernet|gi|g)\s*(\d+)/(\d+)$", re.IGNORECASE
)
_PHYS_RANGE_RE = re.compile(
    r"^(fastethernet|fa|f|gigabitethernet|gi|g)\s*(\d+)/(\d+)\s*-\s*"
    r"(?:(fastethernet|fa|f|gigabitethernet|gi|g)\s*(\d+)/)?(\d+)$",
    re.IGNORECASE,
)
_PO_RE = re.compile(r"^(?:port-channel|po)\s*(\d+)$", re.IGNORECASE)
_SVI_RE = re.compile(r"^(?:vlan|vl)\s*(\d+)$", re.IGNORECASE)


class CliError(Exception):
    """Cisco-style command validation or syntax error (never mutates state)."""


class SwitchCommandResult(BaseModel):
    """Structured result returned by `execute_switch_command`."""

    updated_state: LabSimState
    updated_terminal_context: TerminalContext
    output: str
    prompt: str
    configuration_changed: bool


def format_prompt(hostname: str, mode: CliMode) -> str:
    """Return the Cisco-style CLI prompt for a switch hostname and terminal mode."""
    if mode == "user":
        return f"{hostname}>"
    if mode == "priv":
        return f"{hostname}#"
    if mode == "config":
        return f"{hostname}(config)#"
    if mode == "config_vlan":
        return f"{hostname}(config-vlan)#"
    if mode == "config_if":
        return f"{hostname}(config-if)#"
    if mode == "config_if_range":
        return f"{hostname}(config-if-range)#"
    return f"{hostname}>"


def _short_if_name(name: str) -> str:
    if name.startswith("FastEthernet"):
        return "Fa" + name[len("FastEthernet") :]
    if name.startswith("GigabitEthernet"):
        return "Gi" + name[len("GigabitEthernet") :]
    if name.startswith("Port-channel"):
        return "Po" + name[len("Port-channel") :]
    return name


def _canonical_phys_prefix(alias: str) -> str:
    low = alias.lower()
    if low in {"fastethernet", "fa", "f"}:
        return "FastEthernet"
    if low in {"gigabitethernet", "gi", "g"}:
        return "GigabitEthernet"
    raise CliError(f"% Invalid interface prefix '{alias}'.")


def _parse_single_interface(
    sw: SwitchState, raw_tokens: list[str]
) -> tuple[InterfaceKind, str]:
    joined = " ".join(raw_tokens).strip()
    if not joined:
        raise CliError("% Incomplete command.")

    m_phys = _PHYS_IF_RE.match(joined)
    if m_phys:
        prefix = _canonical_phys_prefix(m_phys.group(1))
        canonical = f"{prefix}{int(m_phys.group(2))}/{int(m_phys.group(3))}"
        if canonical not in sw.interfaces:
            raise CliError(f"% Invalid interface '{joined}': not present on {sw.hostname}.")
        return "physical", canonical

    m_po = _PO_RE.match(joined)
    if m_po:
        po_id = int(m_po.group(1))
        if not (1 <= po_id <= MAX_CHANNEL_GROUP):
            raise CliError(
                f"% Invalid Port-channel ID {po_id}. Valid range is 1-{MAX_CHANNEL_GROUP}."
            )
        return "port_channel", f"Port-channel{po_id}"

    m_svi = _SVI_RE.match(joined)
    if m_svi:
        vid = int(m_svi.group(1))
        if not (1 <= vid <= MAX_VLAN_ID):
            raise CliError(f"% Invalid VLAN ID {vid}. Valid range is 1-{MAX_VLAN_ID}.")
        return "svi", f"Vlan{vid}"

    raise CliError(f"% Invalid interface '{joined}'.")


def _parse_interface_range(sw: SwitchState, raw_tokens: list[str]) -> list[str]:
    joined = " ".join(raw_tokens).strip()
    if not joined:
        raise CliError("% Incomplete command.")

    parts = [p.strip() for p in joined.split(",")]
    if any(not p for p in parts):
        raise CliError(f"% Invalid interface range '{joined}'.")

    expanded: list[str] = []
    seen: set[str] = set()

    for part in parts:
        m_range = _PHYS_RANGE_RE.match(part)
        if m_range:
            prefix = _canonical_phys_prefix(m_range.group(1))
            slot = int(m_range.group(2))
            start_num = int(m_range.group(3))
            end_prefix_raw = m_range.group(4)
            end_slot_raw = m_range.group(5)
            end_num = int(m_range.group(6))

            if end_prefix_raw is not None:
                end_prefix = _canonical_phys_prefix(end_prefix_raw)
                if end_prefix != prefix:
                    raise CliError(
                        f"% Invalid interface range '{part}': mismatched interface types."
                    )
            if end_slot_raw is not None and int(end_slot_raw) != slot:
                raise CliError(
                    f"% Invalid interface range '{part}': mismatched slots."
                )
            if start_num > end_num:
                raise CliError(
                    f"% Invalid interface range '{part}': start port exceeds end port."
                )

            for idx in range(start_num, end_num + 1):
                iface_name = f"{prefix}{slot}/{idx}"
                if iface_name not in sw.interfaces:
                    raise CliError(
                        f"% Invalid interface range '{part}': '{iface_name}' does not exist."
                    )
                if iface_name not in seen:
                    seen.add(iface_name)
                    expanded.append(iface_name)
            continue

        m_phys = _PHYS_IF_RE.match(part)
        if m_phys:
            prefix = _canonical_phys_prefix(m_phys.group(1))
            iface_name = f"{prefix}{int(m_phys.group(2))}/{int(m_phys.group(3))}"
            if iface_name not in sw.interfaces:
                raise CliError(
                    f"% Invalid interface range '{part}': '{iface_name}' does not exist."
                )
            if iface_name not in seen:
                seen.add(iface_name)
                expanded.append(iface_name)
            continue

        raise CliError(
            f"% Invalid interface range '{part}'. Only physical switchports are supported in ranges."
        )

    if not expanded:
        raise CliError("% Empty interface range.")
    return expanded


def _parse_vlan_id(raw: str, *, allow_one: bool = True, allow_reserved: bool = False) -> int:
    if not raw.isdigit():
        raise CliError(f"% Invalid VLAN ID '{raw}'.")
    vid = int(raw)
    if not (1 <= vid <= MAX_VLAN_ID):
        raise CliError(f"% Invalid VLAN ID {vid}. Valid range is 1-{MAX_VLAN_ID}.")
    if not allow_one and vid == 1:
        raise CliError("% Default VLAN 1 cannot be deleted or renamed.")
    if not allow_reserved and vid in RESERVED_VLANS:
        raise CliError(f"% VLAN {vid} is reserved and cannot be modified.")
    return vid


def _parse_vlan_list(raw_tokens: list[str]) -> list[int]:
    joined = "".join(raw_tokens).strip()
    if not joined:
        raise CliError("% Incomplete VLAN list.")
    parts = joined.split(",")
    if any(not p for p in parts):
        raise CliError(f"% Invalid VLAN list '{joined}'.")

    vlans: set[int] = set()
    for part in parts:
        if "-" in part:
            bounds = part.split("-")
            if len(bounds) != 2 or not bounds[0].isdigit() or not bounds[1].isdigit():
                raise CliError(f"% Invalid VLAN range '{part}'.")
            start = int(bounds[0])
            end = int(bounds[1])
            if not (1 <= start <= MAX_VLAN_ID and 1 <= end <= MAX_VLAN_ID) or start > end:
                raise CliError(f"% Invalid VLAN range '{part}'. Valid range is 1-{MAX_VLAN_ID}.")
            vlans.update(range(start, end + 1))
        else:
            if not part.isdigit():
                raise CliError(f"% Invalid VLAN ID '{part}'.")
            vid = int(part)
            if not (1 <= vid <= MAX_VLAN_ID):
                raise CliError(f"% Invalid VLAN ID {vid}. Valid range is 1-{MAX_VLAN_ID}.")
            vlans.add(vid)
    return sorted(vlans)


def format_vlan_list(vlans: Optional[list[int]]) -> str:
    """Compress sorted VLAN IDs into Cisco range syntax (e.g. '10,20' or '1-4094')."""
    if vlans is None:
        return "1-4094"
    unique = sorted(set(vlans))
    if not unique:
        return "none"
    ranges: list[str] = []
    start = prev = unique[0]
    for vid in unique[1:]:
        if vid == prev + 1:
            prev = vid
        else:
            ranges.append(str(start) if start == prev else f"{start}-{prev}")
            start = prev = vid
    ranges.append(str(start) if start == prev else f"{start}-{prev}")
    return ",".join(ranges)


def _validate_svi_ip_and_mask(
    sw: SwitchState, svi_vlan_id: int, ip_str: str, mask_str: str
) -> tuple[str, int]:
    try:
        ip_addr = ipaddress.IPv4Address(ip_str)
    except ValueError as exc:
        raise CliError(f"% Bad IP address '{ip_str}'.") from exc

    try:
        ipaddress.IPv4Address(mask_str)
        net_mask_check = ipaddress.IPv4Network(f"0.0.0.0/{mask_str}")
    except ValueError as exc:
        raise CliError(f"% Bad mask '{mask_str}' for address {ip_str}.") from exc

    prefix_len = net_mask_check.prefixlen
    if not (1 <= prefix_len <= 30):
        raise CliError(f"% Bad mask '{mask_str}' (prefix /{prefix_len} not supported for SVI).")

    if (
        ip_addr.is_multicast
        or ip_addr.is_loopback
        or ip_addr.is_unspecified
        or str(ip_addr) == "255.255.255.255"
    ):
        raise CliError(f"% Invalid unicast IPv4 host address '{ip_str}'.")

    network = ipaddress.IPv4Network(f"{ip_addr}/{prefix_len}", strict=False)
    if ip_addr == network.network_address or ip_addr == network.broadcast_address:
        raise CliError(
            f"% Bad mask /{prefix_len} for address {ip_str} (network or broadcast address)."
        )

    for other_vid, other_svi in sw.svis.items():
        if other_vid == svi_vlan_id or not other_svi.ipv4 or not other_svi.prefix_len:
            continue
        other_net = ipaddress.IPv4Network(
            f"{other_svi.ipv4}/{other_svi.prefix_len}", strict=False
        )
        if network.overlaps(other_net):
            raise CliError(
                f"% {network.network_address} overlaps with Vlan{other_vid}."
            )

    return str(ip_addr), prefix_len


def _format_l2_block(obj: PhysicalInterface | PortChannel) -> list[str]:
    lines: list[str] = []
    if obj.trunk_encapsulation_dot1q:
        lines.append(" switchport trunk encapsulation dot1q")
    if obj.mode == "trunk":
        lines.append(" switchport mode trunk")
    elif obj.mode == "access":
        lines.append(" switchport mode access")
    if obj.access_vlan is not None:
        lines.append(f" switchport access vlan {obj.access_vlan}")
    if obj.allowed_vlans is not None:
        lines.append(
            f" switchport trunk allowed vlan {format_vlan_list(obj.allowed_vlans)}"
        )
    if obj.native_vlan != 1:
        lines.append(f" switchport trunk native vlan {obj.native_vlan}")
    return lines


def _render_l2_and_admin_section(sw: SwitchState, kind: InterfaceKind, canonical: str) -> list[str]:
    lines: list[str] = [f"interface {canonical}"]
    if kind == "port_channel":
        po_id = int(canonical.replace("Port-channel", ""))
        po = sw.port_channels[po_id]
        lines.extend(_format_l2_block(po))
        if not po.admin_up:
            lines.append(" shutdown")
        return lines
    if kind == "svi":
        vid = int(canonical.replace("Vlan", ""))
        svi = sw.svis[vid]
        if svi.ipv4 and svi.prefix_len:
            mask = str(ipaddress.IPv4Network(f"0.0.0.0/{svi.prefix_len}").netmask)
            lines.append(f" ip address {svi.ipv4} {mask}")
        else:
            lines.append(" no ip address")
        if not svi.admin_up:
            lines.append(" shutdown")
        return lines
    intf = sw.interfaces[canonical]
    lines.extend(_format_l2_block(intf))
    if intf.portfast:
        lines.append(" spanning-tree portfast")
    if intf.channel_group is not None and intf.lacp_mode is not None:
        lines.append(f" channel-group {intf.channel_group} mode {intf.lacp_mode}")
    if not intf.admin_up:
        lines.append(" shutdown")
    return lines


def render_running_config(sw: SwitchState) -> str:
    """Render deterministic Cisco-style running configuration in IOS section order."""
    lines: list[str] = [
        "Building configuration...",
        "",
        "!",
        "version 15.2",
        "!",
        f"hostname {sw.hostname}",
        "!",
    ]

    for vid in sorted(sw.vlans):
        if vid == 1:
            continue
        rec = sw.vlans[vid]
        lines.append(f"vlan {vid}")
        lines.append(f" name {rec.name}")
        lines.append("!")

    for po_id in sorted(sw.port_channels):
        lines.extend(_render_l2_and_admin_section(sw, "port_channel", f"Port-channel{po_id}"))
        lines.append("!")

    ordered_phys = sorted(
        sw.interfaces.keys(),
        key=lambda n: (0 if n.startswith("GigabitEthernet") else 1, n),
    )
    for name in ordered_phys:
        lines.extend(_render_l2_and_admin_section(sw, "physical", name))
        lines.append("!")

    for vid in sorted(sw.svis):
        lines.extend(_render_l2_and_admin_section(sw, "svi", f"Vlan{vid}"))
        lines.append("!")

    if sw.ip_routing:
        lines.append("ip routing")
    else:
        lines.append("no ip routing")
    lines.append("!")
    lines.append("end")
    return "\n".join(lines)


def _render_running_config_interface(sw: SwitchState, raw_iface: str) -> str:
    kind, canonical = _parse_single_interface(sw, raw_iface.split())
    if kind == "port_channel":
        po_id = int(canonical.replace("Port-channel", ""))
        if po_id not in sw.port_channels:
            raise CliError(f"% Interface {canonical} does not exist.")
    elif kind == "svi":
        vid = int(canonical.replace("Vlan", ""))
        if vid not in sw.svis:
            raise CliError(f"% Interface {canonical} does not exist.")

    body = _render_l2_and_admin_section(sw, kind, canonical)
    return "\n".join(
        [
            "Building configuration...",
            "",
            f"Current configuration : {sum(len(l) + 1 for l in body)} bytes",
            "!",
            *body,
            "end",
        ]
    )


def _render_vlan_brief(state: LabSimState, node_id: str) -> str:
    sw = state.switches[node_id]
    lines = [
        "VLAN Name                             Status    Ports",
        "---- -------------------------------- --------- -------------------------------",
    ]
    for vid in sorted(sw.vlans):
        rec = sw.vlans[vid]
        ports: list[str] = []
        for name, intf in sw.interfaces.items():
            if intf.channel_group is not None:
                continue
            if intf.mode == "access" and intf.access_vlan is not None and intf.access_vlan == vid:
                ports.append(_short_if_name(name))
        for po_id in sorted(sw.port_channels):
            po = sw.port_channels[po_id]
            if po.mode == "access" and po.access_vlan is not None and po.access_vlan == vid:
                ports.append(f"Po{po_id}")

        if not ports:
            lines.append(f"{vid:<4} {rec.name:<32} {'active':<9}")
        else:
            chunk = ", ".join(ports)
            lines.append(f"{vid:<4} {rec.name:<32} {'active':<9} {chunk}")
    return "\n".join(lines)


def _render_interfaces_status(state: LabSimState, node_id: str) -> str:
    sw = state.switches[node_id]
    lines = [
        "Port      Name               Status       Vlan       Duplex  Speed Type",
    ]
    for name, intf in sw.interfaces.items():
        short = _short_if_name(name)
        deriv = derive_interface(state, node_id, name)
        st = deriv.status
        if not intf.admin_up:
            status = "disabled"
        elif intf.channel_group is not None:
            if st == "admin_down":
                status = "disabled"
            elif st == "suspended":
                status = "suspended"
            elif st == "bundled":
                status = "connected"
            else:
                status = "notconnect"
        elif physical_link_up(state, node_id, name):
            status = "connected"
        else:
            status = "notconnect"

        if intf.channel_group is not None and st == "bundled":
            vlan_col = f"in Po{intf.channel_group}"
        elif deriv.effective_mode == "trunk":
            vlan_col = "trunk"
        elif deriv.access_vlan is None:
            vlan_col = "unassigned"
        elif deriv.effective_mode != "access" or deriv.access_vlan not in sw.vlans:
            vlan_col = "inactive"
        else:
            vlan_col = str(deriv.access_vlan)

        is_gi = name.startswith("GigabitEthernet")
        speed = "a-1000" if is_gi else "a-100"
        hw_type = "10/100/1000BaseTX" if is_gi else "10/100BaseTX"
        lines.append(
            f"{short:<9} {'':<18} {status:<12} {vlan_col:<10} {'a-full':<7} {speed:<5} {hw_type}"
        )

    for po_id in sorted(sw.port_channels):
        po = sw.port_channels[po_id]
        short = f"Po{po_id}"
        if not po.admin_up:
            status = "disabled"
        elif channel_is_up(state, node_id, po_id):
            status = "connected"
        else:
            status = "notconnect"

        if po.mode == "trunk":
            vlan_col = "trunk"
        elif po.access_vlan is None:
            vlan_col = "unassigned"
        elif po.mode != "access" or po.access_vlan not in sw.vlans:
            vlan_col = "inactive"
        else:
            vlan_col = str(po.access_vlan)
        lines.append(
            f"{short:<9} {'':<18} {status:<12} {vlan_col:<10} {'a-full':<7} {'a-1000':<5} EtherChannel"
        )
    return "\n".join(lines)


def _render_interfaces_trunk(state: LabSimState, node_id: str) -> str:
    sw = state.switches[node_id]
    trunks: list[tuple[str, int, Optional[list[int]]]] = []

    for name, intf in sw.interfaces.items():
        if is_physical_trunk_operational(state, node_id, name):
            trunks.append((_short_if_name(name), intf.native_vlan, intf.allowed_vlans))

    for po_id in sorted(sw.port_channels):
        po = sw.port_channels[po_id]
        if is_port_channel_trunk_operational(state, node_id, po_id):
            trunks.append((f"Po{po_id}", po.native_vlan, po.allowed_vlans))

    if not trunks:
        return ""

    lines: list[str] = [
        "Port        Mode             Encapsulation  Status        Native vlan",
    ]
    for port_label, native_vlan, _ in trunks:
        lines.append(
            f"{port_label:<11} {'on':<16} {'802.1q':<14} {'trunking':<13} {native_vlan}"
        )

    lines.append("")
    lines.append("Port        Vlans allowed on trunk")
    for port_label, _, allowed in trunks:
        lines.append(f"{port_label:<11} {format_vlan_list(allowed)}")

    lines.append("")
    lines.append("Port        Vlans allowed and active in management domain")
    for port_label, _, allowed in trunks:
        if allowed is None:
            active = sorted(sw.vlans.keys())
        else:
            active = sorted(v for v in set(allowed) if v in sw.vlans)
        lines.append(f"{port_label:<11} {format_vlan_list(active)}")

    lines.append("")
    lines.append("Port        Vlans in spanning tree forwarding state and not pruned")
    for port_label, _, allowed in trunks:
        if allowed is None:
            active = sorted(sw.vlans.keys())
        else:
            active = sorted(v for v in set(allowed) if v in sw.vlans)
        lines.append(f"{port_label:<11} {format_vlan_list(active)}")

    return "\n".join(lines)


def _render_etherchannel_summary(state: LabSimState, node_id: str) -> str:
    sw = state.switches[node_id]
    count = len(sw.port_channels)
    active_aggs = sum(
        1 for po_id in sw.port_channels if channel_is_up(state, node_id, po_id)
    )
    lines = [
        "Flags:  D - down        P - bundled in port-channel",
        "        I - stand-alone s - suspended",
        "        H - Hot-standby (LACP only)",
        "        R - Layer3      S - Layer2",
        "        U - in use      f - failed to allocate aggregator",
        "",
        "        M - not in use, minimum links not met",
        "        u - unsuitable for bundling",
        "        w - waiting to be aggregated",
        "        d - default port",
        "",
        f"Number of channel-groups in use: {count}",
        f"Number of aggregators:           {active_aggs}",
    ]
    if count == 0:
        return "\n".join(lines)

    lines.extend(
        [
            "",
            "Group  Port-channel  Protocol    Ports",
            "------+-------------+-----------+-----------------------------------------------",
        ]
    )
    flag_map = {
        "bundled": "P",
        "admin_down": "D",
        "suspended": "s",
        "waiting": "w",
        "none": "I",
    }
    for po_id in sorted(sw.port_channels):
        po = sw.port_channels[po_id]
        members = [
            (name, member_status(state, node_id, name))
            for name, intf in sw.interfaces.items()
            if intf.channel_group == po_id
        ]
        po_up = po.admin_up and any(st == "bundled" for _, st in members)
        po_flag = "SU" if po_up else "SD"
        po_col = f"Po{po_id}({po_flag})"
        proto = "LACP" if members else "-"
        ports_str = "   ".join(
            f"{_short_if_name(name)}({flag_map[st]})" for name, st in members
        )
        lines.append(f"{po_id:<6} {po_col:<13} {proto:<11} {ports_str}".rstrip())
    return "\n".join(lines)


def _render_ip_interface_brief(state: LabSimState, node_id: str) -> str:
    sw = state.switches[node_id]
    lines = [
        "Interface              IP-Address      OK? Method Status                Protocol",
    ]
    for name, intf in sw.interfaces.items():
        status = "up" if intf.admin_up else "administratively down"
        protocol = "up" if physical_link_up(state, node_id, name) else "down"
        lines.append(
            f"{name:<22} {'unassigned':<15} {'YES':<3} {'unset':<6} {status:<21} {protocol}"
        )

    for po_id in sorted(sw.port_channels):
        po = sw.port_channels[po_id]
        status = "up" if po.admin_up else "administratively down"
        protocol = "up" if channel_is_up(state, node_id, po_id) else "down"
        lines.append(
            f"{f'Port-channel{po_id}':<22} {'unassigned':<15} {'YES':<3} {'unset':<6} {status:<21} {protocol}"
        )

    for vid in sorted(sw.svis):
        svi = sw.svis[vid]
        ip_col = svi.ipv4 or "unassigned"
        method = "manual" if svi.ipv4 else "unset"
        status, protocol = svi_status(state, node_id, vid)
        lines.append(
            f"{f'Vlan{vid}':<22} {ip_col:<15} {'YES':<3} {method:<6} {status:<21} {protocol}"
        )
    return "\n".join(lines)


def _render_ip_route(state: LabSimState, node_id: str) -> str:
    sw = state.switches[node_id]
    if not sw.ip_routing:
        return "% IP routing not enabled"

    op = derive_operational_state(state)
    connected_svis: list[tuple[int, str, int, ipaddress.IPv4Network]] = []
    for vid in sorted(op.svis[node_id]):
        svi_info = op.svis[node_id][vid]
        if svi_info.up_up and svi_info.ipv4 and svi_info.prefix_len:
            net = ipaddress.IPv4Network(
                f"{svi_info.ipv4}/{svi_info.prefix_len}", strict=False
            )
            connected_svis.append((vid, svi_info.ipv4, svi_info.prefix_len, net))

    lines = [
        "Codes: L - local, C - connected, S - static, R - RIP, M - mobile, B - BGP",
        "       D - EIGRP, EX - EIGRP external, O - OSPF, IA - OSPF inter area",
        "       N1 - OSPF NSSA external type 1, N2 - OSPF NSSA external type 2",
        "       E1 - OSPF external type 1, E2 - OSPF external type 2",
        "       i - IS-IS, su - IS-IS summary, L1 - IS-IS level-1, L2 - IS-IS level-2",
        "       ia - IS-IS inter area, * - candidate default, U - per-user static route",
        "       o - ODR, P - periodic downloaded static route, H - NHRP, l - LISP",
        "       + - replicated route, % - next hop override",
        "",
        "Gateway of last resort is not set",
        "",
    ]
    for vid, ipv4, _prefix_len, net in connected_svis:
        lines.append(f"      {net} is variably subnetted, 2 subnets, 2 masks")
        lines.append(f"C        {net} is directly connected, Vlan{vid}")
        lines.append(f"L        {ipv4}/32 is directly connected, Vlan{vid}")
    return "\n".join(lines)


def _render_mac_address_table(state: LabSimState, node_id: str) -> str:
    """Return MAC entries only for PCs that have resolved ARP entries in the lab."""
    op = derive_operational_state(state)
    resolved_macs: set[str] = set()
    for pc in state.pcs.values():
        if pc.arp_table:
            resolved_macs.add(pc_mac(pc.name))
        for mac_val in pc.arp_table.values():
            resolved_macs.add(mac_val)

    entries: list[tuple[int, str, str]] = []
    # Direct PC ports on this switch
    for link in state.links:
        if link.a_node == node_id and link.b_node in state.pcs:
            pc_name, sw_port = link.b_node, link.a_port
        elif link.b_node == node_id and link.a_node in state.pcs:
            pc_name, sw_port = link.a_node, link.b_port
        else:
            continue
        vlan_id = op.pc_vlans.get(pc_name)
        mac = pc_mac(pc_name)
        if vlan_id is not None and mac in resolved_macs:
            entries.append((vlan_id, mac, _short_if_name(sw_port)))

    # Remote PCs learned across operational trunks/ISL links
    for vid, domains in op.l2_domains.items():
        for dom in domains:
            if not any(sw == node_id for sw, _ in dom.switch_ports) and not any(
                sw == node_id for sw, _ in dom.svis
            ):
                continue
            for pc_name in dom.pcs:
                mac = pc_mac(pc_name)
                if mac not in resolved_macs:
                    continue
                if any(
                    (link.a_node == node_id and link.b_node == pc_name)
                    or (link.b_node == node_id and link.a_node == pc_name)
                    for link in state.links
                ):
                    continue
                for po_id, po_info in op.port_channels[node_id].items():
                    if po_info.operational_up:
                        entries.append((vid, mac, f"Po{po_id}"))
                        break

    lines = [
        "          Mac Address Table",
        "-------------------------------------------",
        "",
        "Vlan    Mac Address       Type        Ports",
        "----    -----------       --------    -----",
    ]
    for vid, mac, port in sorted(set(entries)):
        lines.append(f"{vid:>4}    {mac:<17} DYNAMIC     {port}")
    return "\n".join(lines)


def _execute_switch_ping(state: LabSimState, node_id: str, raw_target: str) -> str:
    tokens = raw_target.strip().split()
    if len(tokens) != 1:
        raise CliError("% Incomplete or invalid 'ping <ipv4>' command.")
    target = tokens[0]
    try:
        ipaddress.IPv4Address(target)
    except ValueError as exc:
        raise CliError(f"% Unrecognized host or address '{target}'.") from exc

    reach = can_switch_reach(state, node_id, target)
    header = [
        "Type escape sequence to abort.",
        f"Sending 5, 100-byte ICMP Echos to {target}, timeout is 2 seconds:",
    ]
    if reach.reachable:
        rtts = [deterministic_rtt_ms(node_id, target, seq) for seq in range(1, 6)]
        header.append("!!!!!")
        avg = round(sum(rtts) / len(rtts))
        header.append(
            f"Success rate is 100 percent (5/5), round-trip min/avg/max = {min(rtts)}/{avg}/{max(rtts)} ms"
        )
    else:
        header.append(".....")
        header.append("Success rate is 0 percent (0/5)")
    return "\n".join(header)


def _render_interfaces_switchport(
    state: LabSimState, node_id: str, raw_target: str
) -> str:
    sw = state.switches[node_id]
    cleaned = raw_target.strip()
    if cleaned.isdigit():
        kind: InterfaceKind = "port_channel"
        canonical = f"Port-channel{int(cleaned)}"
    else:
        kind, canonical = _parse_single_interface(sw, cleaned.split())

    if kind == "svi":
        raise CliError(f"% {canonical} is not a switchable interface.")

    if kind == "port_channel":
        po_id = int(canonical.replace("Port-channel", ""))
        po = sw.port_channels.get(po_id)
        if po is None:
            raise CliError(f"% Interface {canonical} does not exist.")
        admin_mode = (
            "trunk"
            if po.mode == "trunk"
            else ("static access" if po.mode == "access" else "unconfigured")
        )
        is_up = po.admin_up and channel_is_up(state, node_id, po_id) and po.mode is not None
        op_mode = (
            "down"
            if not is_up
            else ("trunk" if po.mode == "trunk" else "static access")
        )
        admin_encap = (
            "dot1q" if (po.trunk_encapsulation_dot1q or po.mode == "trunk") else "negotiate"
        )
        op_encap = "dot1q" if op_mode == "trunk" else "native"
        acc_vid = po.access_vlan
        nat_vid = po.native_vlan
        allowed = "ALL" if po.allowed_vlans is None else format_vlan_list(po.allowed_vlans)
        display_name = f"Po{po_id}"
    else:
        intf = sw.interfaces[canonical]
        deriv = derive_interface(state, node_id, canonical)
        admin_mode = (
            "trunk"
            if intf.mode == "trunk"
            else ("static access" if intf.mode == "access" else "unconfigured")
        )
        is_up = (
            (deriv.effective_mode == "trunk" and deriv.status == "bundled")
            or (
                intf.channel_group is None
                and intf.mode == "access"
                and intf.access_vlan is not None
                and intf.access_vlan in sw.vlans
                and physical_link_up(state, node_id, canonical)
            )
        )
        op_mode = (
            "down"
            if not is_up
            else ("trunk" if deriv.effective_mode == "trunk" else "static access")
        )
        admin_encap = (
            "dot1q"
            if (intf.trunk_encapsulation_dot1q or intf.mode == "trunk")
            else "negotiate"
        )
        op_encap = "dot1q" if op_mode == "trunk" else "native"
        acc_vid = deriv.access_vlan
        nat_vid = deriv.native_vlan
        po_src = sw.port_channels.get(intf.channel_group) if intf.channel_group else None
        raw_allowed = (
            po_src.allowed_vlans
            if (deriv.status == "bundled" and po_src is not None)
            else intf.allowed_vlans
        )
        allowed = "ALL" if raw_allowed is None else format_vlan_list(raw_allowed)
        display_name = _short_if_name(canonical)

    acc_display = (
        "unassigned"
        if acc_vid is None
        else f"{acc_vid} ({sw.vlans[acc_vid].name if acc_vid in sw.vlans else 'inactive'})"
    )
    nat_name = sw.vlans[nat_vid].name if nat_vid in sw.vlans else "inactive"
    return "\n".join(
        [
            f"Name: {display_name}",
            "Switchport: Enabled",
            f"Administrative Mode: {admin_mode}",
            f"Operational Mode: {op_mode}",
            f"Administrative Trunking Encapsulation: {admin_encap}",
            f"Operational Trunking Encapsulation: {op_encap}",
            "Negotiation of Trunking: Off",
            f"Access Mode VLAN: {acc_display}",
            f"Trunking Native Mode VLAN: {nat_vid} ({nat_name})",
            "Administrative Native VLAN tagging: enabled",
            f"Trunking VLANs Enabled: {allowed}",
        ]
    )


def _render_interfaces_port_channel(
    state: LabSimState, node_id: str, raw_id: str
) -> str:
    sw = state.switches[node_id]
    if not raw_id.isdigit():
        raise CliError(f"% Invalid Port-channel ID '{raw_id}'.")
    po_id = int(raw_id)
    po = sw.port_channels.get(po_id)
    if po is None:
        raise CliError(f"% Interface Port-channel{po_id} does not exist.")

    is_up = po.admin_up and channel_is_up(state, node_id, po_id)
    if not po.admin_up:
        line1 = f"Port-channel{po_id} is administratively down, line protocol is down (disabled)"
    elif is_up:
        line1 = f"Port-channel{po_id} is up, line protocol is up (connected)"
    else:
        line1 = f"Port-channel{po_id} is down, line protocol is down (notconnect)"

    flag_map = {
        "bundled": "P",
        "admin_down": "D",
        "suspended": "s",
        "waiting": "w",
        "none": "I",
    }
    members = [
        f"{_short_if_name(name)}({flag_map[member_status(state, node_id, name)]})"
        for name, intf in sw.interfaces.items()
        if intf.channel_group == po_id
    ]
    members_str = " ".join(members) if members else "none"
    return "\n".join(
        [
            line1,
            "  Hardware is EtherChannel, address is simulated",
            f"  Switchport mode: {po.mode or 'unconfigured'}, native VLAN: {po.native_vlan}, allowed VLANs: {format_vlan_list(po.allowed_vlans)}",
            f"  Members in this channel: {members_str}",
        ]
    )


def _render_version(sw: SwitchState) -> str:
    return "\n".join(
        [
            "NetLab Educational Switch Simulator",
            "Simulated Networking Lab Software, Version 2.5 (EtherChannel / VLAN / SVI Lab)",
            "Simulated networking lab -- not actual Cisco IOS software.",
            "",
            f"{sw.hostname} uptime is simulated (stateless session model)",
            "System hardware: Simulated Layer-2/Layer-3 Ethernet Switch",
        ]
    )


def _apply_pipe_filter(output: str, pipe_expr: str) -> str:
    tokens = pipe_expr.strip().split(None, 1)
    if len(tokens) < 2:
        raise CliError("% Incomplete pipe filter.")
    op = tokens[0].lower()
    pattern = tokens[1]
    if op in {"i", "in", "inc", "include"}:
        return "\n".join(line for line in output.splitlines() if pattern in line)
    if op in {"e", "ex", "exc", "exclude"}:
        return "\n".join(line for line in output.splitlines() if pattern not in line)
    if op in {"b", "be", "beg", "begin"}:
        lines = output.splitlines()
        for idx, line in enumerate(lines):
            if pattern in line:
                return "\n".join(lines[idx:])
        return ""
    raise CliError(f"% Unsupported output modifier '{op}'.")


def _dispatch_show_action(
    state: LabSimState,
    node_id: str,
    action: str,
    args: list[str],
    pipe_expr: Optional[str],
) -> str:
    sw = state.switches[node_id]
    if action == "show:running-config":
        out = render_running_config(sw)
    elif action == "show:running-config-interface":
        out = _render_running_config_interface(sw, " ".join(args))
    elif action == "show:startup-config":
        out = state.startup_configs.get(node_id) or "startup-config is not present"
    elif action == "show:version":
        out = _render_version(sw)
    elif action == "show:vlan-brief":
        out = _render_vlan_brief(state, node_id)
    elif action == "show:interfaces-status":
        out = _render_interfaces_status(state, node_id)
    elif action == "show:interfaces-trunk":
        out = _render_interfaces_trunk(state, node_id)
    elif action == "show:interfaces-switchport":
        if not args:
            raise CliError("% Incomplete command.")
        out = _render_interfaces_switchport(state, node_id, " ".join(args))
    elif action == "show:interfaces-port-channel":
        if not args:
            raise CliError("% Incomplete command.")
        out = _render_interfaces_port_channel(state, node_id, args[0])
    elif action == "show:etherchannel-summary":
        out = _render_etherchannel_summary(state, node_id)
    elif action == "show:ip-interface-brief":
        out = _render_ip_interface_brief(state, node_id)
    elif action == "show:ip-route":
        out = _render_ip_route(state, node_id)
    elif action == "show:mac-address-table":
        out = _render_mac_address_table(state, node_id)
    else:
        raise CliError("% Invalid input detected at '^' marker.")

    if pipe_expr is not None:
        out = _apply_pipe_filter(out, pipe_expr)
    return out


def _validate_and_prepare_l2_edit(
    tokens: list[str],
) -> tuple[str, object]:
    """Parse and validate a switchport command before touching any interface."""
    lowered = [t.lower() for t in tokens]

    if lowered == ["switchport", "mode", "access"]:
        return ("mode_access", None)
    if lowered == ["switchport", "mode", "trunk"]:
        return ("mode_trunk", None)
    if lowered == ["no", "switchport", "mode"]:
        return ("mode_clear", None)

    if lowered[:3] == ["switchport", "access", "vlan"]:
        if len(lowered) != 4:
            raise CliError("% Incomplete or invalid 'switchport access vlan' command.")
        vid = _parse_vlan_id(tokens[3], allow_one=True, allow_reserved=True)
        return ("access_vlan", vid)
    if lowered == ["no", "switchport", "access", "vlan"]:
        return ("access_vlan_clear", None)

    if lowered == ["switchport", "trunk", "encapsulation", "dot1q"]:
        return ("encap_dot1q", True)
    if lowered == ["no", "switchport", "trunk", "encapsulation"]:
        return ("encap_reset", False)

    if lowered[:3] == ["switchport", "trunk", "native"] and len(lowered) >= 4 and lowered[3] == "vlan":
        if len(lowered) != 5:
            raise CliError("% Invalid 'switchport trunk native vlan' command.")
        vid = _parse_vlan_id(tokens[4], allow_one=True, allow_reserved=True)
        return ("native_vlan", vid)
    if lowered == ["no", "switchport", "trunk", "native", "vlan"]:
        return ("native_vlan", 1)

    if lowered[:4] == ["switchport", "trunk", "allowed", "vlan"]:
        rest = tokens[4:]
        if not rest:
            raise CliError("% Incomplete command.")
        sub = rest[0].lower()
        if sub == "all":
            if len(rest) != 1:
                raise CliError("% Invalid input detected at '^' marker.")
            return ("allowed_all", None)
        if sub == "none":
            if len(rest) != 1:
                raise CliError("% Invalid input detected at '^' marker.")
            return ("allowed_none", None)
        if sub == "add":
            return ("allowed_add", _parse_vlan_list(rest[1:]))
        if sub == "remove":
            return ("allowed_remove", _parse_vlan_list(rest[1:]))
        return ("allowed_set", _parse_vlan_list(rest))

    if lowered == ["no", "switchport", "trunk", "allowed", "vlan"]:
        return ("allowed_all", None)

    raise CliError("% Invalid input detected at '^' marker.")


def _apply_l2_edit(
    sw: SwitchState, target: PhysicalInterface | PortChannel, action: str, value: object
) -> list[str]:
    """Apply a pre-validated L2 switchport action to a PhysicalInterface or PortChannel."""
    notes: list[str] = []
    if action == "mode_access":
        target.mode = "access"
        target.l2_customized = True
    elif action == "mode_trunk":
        target.mode = "trunk"
        target.trunk_encapsulation_dot1q = True
        target.l2_customized = True
    elif action == "mode_clear":
        target.mode = None
    elif action == "access_vlan_clear":
        target.access_vlan = None
    elif action == "access_vlan":
        vid = int(value)  # type: ignore[arg-type]
        target.access_vlan = vid
        target.l2_customized = True
        if vid not in sw.vlans:
            notes.append(
                f"% Access VLAN {vid} does not exist; the port stays inactive until it is created."
            )
    elif action == "encap_dot1q":
        target.trunk_encapsulation_dot1q = True
        target.l2_customized = True
    elif action == "encap_reset":
        if target.mode == "trunk":
            raise CliError(
                "% Cannot remove dot1q encapsulation while interface mode is trunk."
            )
        target.trunk_encapsulation_dot1q = False
    elif action == "native_vlan":
        target.native_vlan = int(value)  # type: ignore[arg-type]
        target.l2_customized = True
    elif action == "allowed_all":
        target.allowed_vlans = None
    elif action == "allowed_none":
        target.allowed_vlans = []
        target.l2_customized = True
    elif action == "allowed_set":
        target.allowed_vlans = list(value)  # type: ignore[arg-type]
        target.l2_customized = True
    elif action == "allowed_add":
        add_list: list[int] = list(value)  # type: ignore[arg-type]
        if target.allowed_vlans is not None:
            target.allowed_vlans = sorted(set(target.allowed_vlans) | set(add_list))
        target.l2_customized = True
    elif action == "allowed_remove":
        rem_set = set(value)  # type: ignore[arg-type]
        if target.allowed_vlans is None:
            target.allowed_vlans = [
                v for v in range(1, MAX_VLAN_ID + 1) if v not in rem_set
            ]
        else:
            target.allowed_vlans = [v for v in target.allowed_vlans if v not in rem_set]
        target.l2_customized = True
    return notes


def _sync_po_members(sw: SwitchState, po: PortChannel) -> None:
    """Propagate Port-channel L2 settings to every member of `channel-group po.id`."""
    for intf in sw.interfaces.values():
        if intf.channel_group == po.id:
            copy_l2(po, intf)


def _refresh_po_members_list(sw: SwitchState, po_id: int) -> None:
    po = sw.port_channels.get(po_id)
    if po is None:
        return
    po.members = [
        name for name, intf in sw.interfaces.items() if intf.channel_group == po_id
    ]


def _parse_channel_group_cmd(tokens: list[str]) -> tuple[str, int, Optional[str]]:
    lowered = [t.lower() for t in tokens]
    if lowered[0] == "channel-group":
        if len(lowered) != 4 or lowered[2] != "mode":
            raise CliError("% Incomplete or invalid 'channel-group' command.")
        if not lowered[1].isdigit():
            raise CliError(f"% Invalid channel-group ID '{tokens[1]}'.")
        cg_id = int(lowered[1])
        if not (1 <= cg_id <= MAX_CHANNEL_GROUP):
            raise CliError(
                f"% Invalid channel-group ID {cg_id}. Valid range is 1-{MAX_CHANNEL_GROUP}."
            )
        mode_val = lowered[3]
        if mode_val not in {"active", "passive"}:
            raise CliError(
                f"% Simulator supports LACP modes 'active' and 'passive' only (got '{tokens[3]}')."
            )
        return ("join", cg_id, mode_val)

    if lowered[:2] == ["no", "channel-group"]:
        if len(lowered) == 2:
            return ("leave", 0, None)
        if len(lowered) == 3 and lowered[2].isdigit():
            cg_id = int(lowered[2])
            if not (1 <= cg_id <= MAX_CHANNEL_GROUP):
                raise CliError(f"% Invalid channel-group ID {cg_id}.")
            return ("leave", cg_id, None)
        raise CliError("% Invalid 'no channel-group' command.")

    raise CliError("% Invalid input detected at '^' marker.")


def _execute_interface_command(
    sw: SwitchState,
    ctx: TerminalContext,
    tokens: list[str],
) -> tuple[str, bool]:
    norm_tokens = list(tokens)
    lowered = [t.lower() for t in norm_tokens]
    kind = ctx.interface_kind
    targets = ctx.interfaces

    if not kind or not targets:
        raise CliError("% No interface selected.")

    # 1. Shutdown / no shutdown (valid across physical, port_channel, svi)
    if lowered == ["shutdown"]:
        if kind == "physical":
            for name in targets:
                sw.interfaces[name].admin_up = False
        elif kind == "port_channel":
            po_id = int(targets[0].replace("Port-channel", ""))
            sw.port_channels[po_id].admin_up = False
        elif kind == "svi":
            vid = int(targets[0].replace("Vlan", ""))
            sw.svis[vid].admin_up = False
        return ("", True)

    if lowered == ["no", "shutdown"]:
        if kind == "physical":
            for name in targets:
                sw.interfaces[name].admin_up = True
        elif kind == "port_channel":
            po_id = int(targets[0].replace("Port-channel", ""))
            sw.port_channels[po_id].admin_up = True
        elif kind == "svi":
            vid = int(targets[0].replace("Vlan", ""))
            sw.svis[vid].admin_up = True
        return ("", True)

    # 2. IP addressing (valid ONLY on SVI)
    if lowered[:2] == ["ip", "address"] or lowered[:2] == ["ip", "addr"]:
        if kind != "svi":
            raise CliError(
                f"% Command rejected: IP address is only supported on SVI interfaces, not {targets[0]}."
            )
        if len(norm_tokens) != 4:
            raise CliError("% Incomplete or invalid 'ip address <address> <mask>' command.")
        vid = int(targets[0].replace("Vlan", ""))
        ip_val, prefix_len = _validate_svi_ip_and_mask(
            sw, vid, norm_tokens[2], norm_tokens[3]
        )
        svi = sw.svis[vid]
        svi.ipv4 = ip_val
        svi.prefix_len = prefix_len
        return ("", True)

    if tuple(lowered) in {("no", "ip", "address"), ("no", "ip", "addr")}:
        if kind != "svi":
            raise CliError(
                f"% Command rejected: 'no ip address' is only supported on SVI interfaces."
            )
        vid = int(targets[0].replace("Vlan", ""))
        sw.svis[vid].ipv4 = None
        sw.svis[vid].prefix_len = None
        return ("", True)

    # 3. Spanning-tree portfast (valid ONLY on physical interfaces)
    if lowered == ["spanning-tree", "portfast"]:
        if kind != "physical":
            raise CliError("% 'spanning-tree portfast' is only valid on physical switchports.")
        for name in targets:
            sw.interfaces[name].portfast = True
        return ("", True)

    if lowered == ["no", "spanning-tree", "portfast"]:
        if kind != "physical":
            raise CliError("% 'no spanning-tree portfast' is only valid on physical switchports.")
        for name in targets:
            sw.interfaces[name].portfast = False
        return ("", True)

    # 4. Channel-group (valid ONLY on physical interfaces)
    if lowered[0] == "channel-group" or lowered[:2] == ["no", "channel-group"]:
        if kind != "physical":
            raise CliError("% 'channel-group' is only valid on physical switchports.")
        cg_action, cg_id, lacp_mode = _parse_channel_group_cmd(norm_tokens)

        # Full pre-validation across all target interfaces before any mutation
        if cg_action == "join":
            for name in targets:
                intf = sw.interfaces[name]
                if intf.channel_group is not None and intf.channel_group != cg_id:
                    raise CliError(
                        f"% Interface {name} already belongs to channel-group {intf.channel_group}."
                    )
            notes: list[str] = []
            for name in targets:
                intf = sw.interfaces[name]
                intf.channel_group = cg_id
                intf.lacp_mode = lacp_mode  # type: ignore[assignment]
                po = sw.port_channels.get(cg_id)
                if po is None:
                    po = PortChannel(id=cg_id, admin_up=True)
                    copy_l2(intf, po)
                    sw.port_channels[cg_id] = po
                    notes.append(f"Creating a port-channel interface Port-channel {cg_id}")
                elif not l2_equal(intf, po):
                    copy_l2(po, intf)
                    notes.append(
                        f"% {_short_if_name(name)} inherited Layer-2 settings from Port-channel {cg_id}."
                    )
                _refresh_po_members_list(sw, cg_id)
            return ("\n".join(notes), True)

        # leave
        for name in targets:
            intf = sw.interfaces[name]
            if cg_id != 0 and intf.channel_group not in (None, cg_id):
                raise CliError(
                    f"% Interface {name} is in channel-group {intf.channel_group}, not {cg_id}."
                )
        for name in targets:
            intf = sw.interfaces[name]
            prev_cg = intf.channel_group
            intf.channel_group = None
            intf.lacp_mode = None
            if prev_cg is not None:
                _refresh_po_members_list(sw, prev_cg)
        return ("", True)

    # 5. Switchport L2 commands (valid on physical and port_channel, rejected on SVI)
    if lowered[0] == "switchport" or lowered[:2] == ["no", "switchport"]:
        if kind == "svi":
            raise CliError(f"% Command is not valid on SVI interface {targets[0]}.")

        action, value = _validate_and_prepare_l2_edit(norm_tokens)
        notes_out: list[str] = []

        if kind == "physical":
            # Reject direct member edits that contradict its Port-channel before mutating
            for name in targets:
                intf = sw.interfaces[name]
                if intf.channel_group is not None:
                    po = sw.port_channels.get(intf.channel_group)
                    if po is not None:
                        scratch_sw = sw.model_copy(deep=True)
                        scratch_intf = scratch_sw.interfaces[name]
                        _apply_l2_edit(scratch_sw, scratch_intf, action, value)
                        if not l2_equal(scratch_intf, po):
                            raise CliError(
                                f"% Layer-2 settings on a channel-group member are inherited from "
                                f"Port-channel {intf.channel_group}. "
                                f"Configure Port-channel {intf.channel_group} instead."
                            )

            # Pre-check encapsulation reset against all targets before modifying any
            if action == "encap_reset":
                for name in targets:
                    if sw.interfaces[name].mode == "trunk":
                        raise CliError(
                            f"% Cannot remove dot1q encapsulation while {name} mode is trunk."
                        )
            for name in targets:
                notes_out.extend(_apply_l2_edit(sw, sw.interfaces[name], action, value))
            return ("\n".join(dict.fromkeys(notes_out)), True)

        if kind == "port_channel":
            po_id = int(targets[0].replace("Port-channel", ""))
            po = sw.port_channels[po_id]
            notes_out.extend(_apply_l2_edit(sw, po, action, value))
            _sync_po_members(sw, po)
            return ("\n".join(dict.fromkeys(notes_out)), True)

    raise CliError("% Invalid input detected at '^' marker.")


def _enter_config_subcommand(
    sw: SwitchState, ctx: TerminalContext, tokens: list[str]
) -> tuple[str, bool]:
    """Handle global config statements (also reachable directly from submodes like IOS)."""
    cmd_tokens = list(tokens)
    if cmd_tokens[0].lower() == "int":
        cmd_tokens[0] = "interface"
    elif len(cmd_tokens) >= 2 and cmd_tokens[0].lower() == "no" and cmd_tokens[1].lower() == "int":
        cmd_tokens[1] = "interface"

    lowered = [t.lower() for t in cmd_tokens]

    if lowered[0] == "hostname":
        if len(cmd_tokens) != 2:
            raise CliError("% Incomplete or invalid 'hostname' command.")
        new_name = cmd_tokens[1]
        if not _HOSTNAME_RE.match(new_name):
            raise CliError(
                f"% Invalid hostname '{new_name}'. Use letters, digits, '-' or '_' starting with a letter."
            )
        sw.hostname = new_name
        return ("", True)

    if lowered == ["no", "hostname"]:
        raise CliError("% Cannot remove hostname without specifying default.")

    if lowered == ["ip", "routing"]:
        sw.ip_routing = True
        return ("", True)

    if lowered == ["no", "ip", "routing"]:
        sw.ip_routing = False
        return ("", True)

    if lowered[0] == "vlan":
        if len(cmd_tokens) != 2:
            raise CliError("% Incomplete or invalid 'vlan' command.")
        vid = _parse_vlan_id(cmd_tokens[1], allow_one=True, allow_reserved=False)
        changed = False
        if vid not in sw.vlans:
            sw.vlans[vid] = VlanRecord(id=vid, name=f"VLAN{vid:04d}")
            changed = True
        ctx.mode = "config_vlan"
        ctx.vlan_id = vid
        ctx.interfaces = []
        ctx.interface_kind = None
        return ("", changed)

    if lowered[:2] == ["no", "vlan"]:
        if len(cmd_tokens) != 3:
            raise CliError("% Incomplete or invalid 'no vlan' command.")
        vid = _parse_vlan_id(cmd_tokens[2], allow_one=False, allow_reserved=False)
        if vid not in sw.vlans:
            raise CliError(f"% VLAN {vid} does not exist.")
        del sw.vlans[vid]
        return ("", True)

    if lowered[:2] == ["interface", "range"]:
        if len(cmd_tokens) < 3:
            raise CliError("% Incomplete 'interface range' command.")
        ifaces = _parse_interface_range(sw, cmd_tokens[2:])
        ctx.mode = "config_if_range"
        ctx.interfaces = ifaces
        ctx.interface_kind = "physical"
        ctx.vlan_id = None
        return ("", False)

    if lowered[0] == "interface":
        if len(cmd_tokens) < 2:
            raise CliError("% Incomplete 'interface' command.")
        kind, canonical = _parse_single_interface(sw, cmd_tokens[1:])
        changed = False
        if kind == "port_channel":
            po_id = int(canonical.replace("Port-channel", ""))
            if po_id not in sw.port_channels:
                sw.port_channels[po_id] = PortChannel(id=po_id, admin_up=True)
                changed = True
        elif kind == "svi":
            vid = int(canonical.replace("Vlan", ""))
            if vid not in sw.svis:
                sw.svis[vid] = Svi(vlan_id=vid, admin_up=False)
                changed = True
        ctx.mode = "config_if"
        ctx.interfaces = [canonical]
        ctx.interface_kind = kind
        ctx.vlan_id = None
        return ("", changed)

    if lowered[:2] == ["no", "interface"]:
        if len(cmd_tokens) < 3:
            raise CliError("% Incomplete 'no interface' command.")
        kind, canonical = _parse_single_interface(sw, cmd_tokens[2:])
        if kind == "physical":
            raise CliError("% Physical interfaces cannot be deleted.")
        if kind == "port_channel":
            po_id = int(canonical.replace("Port-channel", ""))
            if po_id not in sw.port_channels:
                raise CliError(f"% Port-channel{po_id} does not exist.")
            del sw.port_channels[po_id]
            for intf in sw.interfaces.values():
                if intf.channel_group == po_id:
                    intf.channel_group = None
                    intf.lacp_mode = None
            return ("", True)
        if kind == "svi":
            vid = int(canonical.replace("Vlan", ""))
            if vid == 1:
                raise CliError("% Default Vlan1 interface cannot be deleted.")
            if vid not in sw.svis:
                raise CliError(f"% Interface Vlan{vid} does not exist.")
            del sw.svis[vid]
            return ("", True)

    raise CliError("% Invalid input detected at '^' marker.")


def _execute_if_action(
    sw: SwitchState,
    ctx: TerminalContext,
    action: str,
    args: list[str],
    prompt: str,
    raw_command: str,
) -> tuple[str, bool]:
    """Execute one grammar-verified interface submode action."""
    if action == "if:shutdown":
        return _execute_interface_command(sw, ctx, ["shutdown"])
    if action == "if:no-shutdown":
        return _execute_interface_command(sw, ctx, ["no", "shutdown"])
    if action == "if:ip-address":
        return _execute_interface_command(sw, ctx, ["ip", "address", *args])
    if action == "if:no-ip-address":
        return _execute_interface_command(sw, ctx, ["no", "ip", "address"])
    if action == "if:portfast":
        return _execute_interface_command(sw, ctx, ["spanning-tree", "portfast"])
    if action == "if:no-portfast":
        return _execute_interface_command(sw, ctx, ["no", "spanning-tree", "portfast"])
    if action == "if:cg-active":
        return _execute_interface_command(sw, ctx, ["channel-group", args[0], "mode", "active"])
    if action == "if:cg-passive":
        return _execute_interface_command(sw, ctx, ["channel-group", args[0], "mode", "passive"])
    if action == "if:no-cg":
        return _execute_interface_command(sw, ctx, ["no", "channel-group", *args])
    if action == "if:sw-mode-access":
        return _execute_interface_command(sw, ctx, ["switchport", "mode", "access"])
    if action == "if:sw-mode-trunk":
        return _execute_interface_command(sw, ctx, ["switchport", "mode", "trunk"])
    if action == "if:no-sw-mode":
        return _execute_interface_command(sw, ctx, ["no", "switchport", "mode"])
    if action == "if:sw-access-vlan":
        return _execute_interface_command(sw, ctx, ["switchport", "access", "vlan", args[0]])
    if action == "if:no-sw-access-vlan":
        return _execute_interface_command(sw, ctx, ["no", "switchport", "access", "vlan"])
    if action == "if:sw-trunk-encap-dot1q":
        return _execute_interface_command(sw, ctx, ["switchport", "trunk", "encapsulation", "dot1q"])
    if action == "if:no-sw-trunk-encap":
        return _execute_interface_command(sw, ctx, ["no", "switchport", "trunk", "encapsulation"])
    if action == "if:sw-trunk-native-vlan":
        return _execute_interface_command(sw, ctx, ["switchport", "trunk", "native", "vlan", args[0]])
    if action == "if:no-sw-trunk-native":
        return _execute_interface_command(sw, ctx, ["no", "switchport", "trunk", "native", "vlan"])
    if action == "if:sw-trunk-allowed-all":
        return _execute_interface_command(sw, ctx, ["switchport", "trunk", "allowed", "vlan", "all"])
    if action == "if:sw-trunk-allowed-none":
        return _execute_interface_command(sw, ctx, ["switchport", "trunk", "allowed", "vlan", "none"])
    if action == "if:sw-trunk-allowed-add":
        return _execute_interface_command(sw, ctx, ["switchport", "trunk", "allowed", "vlan", "add", *args])
    if action == "if:sw-trunk-allowed-remove":
        return _execute_interface_command(sw, ctx, ["switchport", "trunk", "allowed", "vlan", "remove", *args])
    if action == "if:sw-trunk-allowed-set":
        return _execute_interface_command(sw, ctx, ["switchport", "trunk", "allowed", "vlan", *args])
    if action == "if:no-sw-trunk-allowed":
        return _execute_interface_command(sw, ctx, ["no", "switchport", "trunk", "allowed", "vlan"])
    raise CliError("% Invalid input detected at '^' marker.")


def execute_switch_command(
    lab_state: LabSimState,
    node_id: str,
    terminal_context: TerminalContext,
    command: str,
) -> SwitchCommandResult:
    """Execute one switch CLI line against serializable `LabSimState` and `TerminalContext`."""
    if node_id not in lab_state.switches:
        raise KeyError(f"Unknown switch node {node_id!r}")

    orig_sw = lab_state.switches[node_id]
    prompt_before = format_prompt(orig_sw.hostname, terminal_context.mode)
    trimmed = command.strip()

    # Empty line or Cisco config comment ('!')
    if not trimmed or trimmed.startswith("!"):
        return SwitchCommandResult(
            updated_state=lab_state,
            updated_terminal_context=terminal_context,
            output="",
            prompt=prompt_before,
            configuration_changed=False,
        )

    state = lab_state.model_copy(deep=True)
    ctx = terminal_context.model_copy(deep=True)
    sw = state.switches[node_id]

    try:
        match = parse_switch_command(ctx.mode, prompt_before, command)
        if not match.ok or not match.action:
            raise CliError(match.error_message or "% Invalid input detected at '^' marker.")

        action = match.action
        args = match.args

        # Navigation
        if action == "nav:enable":
            ctx.mode = "priv"
            return SwitchCommandResult(
                updated_state=lab_state,
                updated_terminal_context=ctx,
                output="",
                prompt=format_prompt(sw.hostname, ctx.mode),
                configuration_changed=False,
            )

        if action == "nav:disable":
            ctx.mode = "user"
            return SwitchCommandResult(
                updated_state=lab_state,
                updated_terminal_context=ctx,
                output="",
                prompt=format_prompt(sw.hostname, ctx.mode),
                configuration_changed=False,
            )

        if action == "nav:conf-t":
            ctx.mode = "config"
            return SwitchCommandResult(
                updated_state=lab_state,
                updated_terminal_context=ctx,
                output="Enter configuration commands, one per line.  End with CNTL/Z.",
                prompt=format_prompt(sw.hostname, ctx.mode),
                configuration_changed=False,
            )

        if action == "nav:exit":
            if ctx.mode == "user":
                pass
            elif ctx.mode == "priv":
                ctx.mode = "user"
            elif ctx.mode == "config":
                ctx.mode = "priv"
            elif ctx.mode in {"config_vlan", "config_if", "config_if_range"}:
                ctx.mode = "config"
                ctx.interfaces = []
                ctx.interface_kind = None
                ctx.vlan_id = None
            return SwitchCommandResult(
                updated_state=lab_state,
                updated_terminal_context=ctx,
                output="",
                prompt=format_prompt(sw.hostname, ctx.mode),
                configuration_changed=False,
            )

        if action == "nav:end":
            if ctx.mode == "user":
                raise CliError(format_caret_error(prompt_before, 0))
            ctx.mode = "priv"
            ctx.interfaces = []
            ctx.interface_kind = None
            ctx.vlan_id = None
            return SwitchCommandResult(
                updated_state=lab_state,
                updated_terminal_context=ctx,
                output="",
                prompt=format_prompt(sw.hostname, ctx.mode),
                configuration_changed=False,
            )

        # Save / ping (Priv EXEC or `do ...`)
        if action in {"priv:write-memory", "priv:copy-run-start"}:
            state.startup_configs[node_id] = render_running_config(sw)
            state.revision += 1
            msg = (
                "Building configuration...\n[OK]"
                if action == "priv:write-memory"
                else "Destination filename [startup-config]?\nBuilding configuration...\n[OK]"
            )
            return SwitchCommandResult(
                updated_state=state,
                updated_terminal_context=ctx,
                output=msg,
                prompt=format_prompt(sw.hostname, ctx.mode),
                configuration_changed=True,
            )

        if action == "priv:ping":
            out = _execute_switch_ping(state, node_id, " ".join(args))
            return SwitchCommandResult(
                updated_state=lab_state,
                updated_terminal_context=ctx,
                output=out,
                prompt=format_prompt(sw.hostname, ctx.mode),
                configuration_changed=False,
            )

        # Show commands (User/Priv EXEC or `do show ...`)
        if action.startswith("show:"):
            out = _dispatch_show_action(state, node_id, action, args, match.pipe_expr)
            return SwitchCommandResult(
                updated_state=lab_state,
                updated_terminal_context=ctx,
                output=out,
                prompt=format_prompt(sw.hostname, ctx.mode),
                configuration_changed=False,
            )

        # Global configuration commands (and submode switching)
        if action == "cfg:hostname":
            out, changed = _enter_config_subcommand(sw, ctx, ["hostname", *args])
        elif action == "cfg:no-hostname":
            out, changed = _enter_config_subcommand(sw, ctx, ["no", "hostname"])
        elif action == "cfg:ip-routing":
            out, changed = _enter_config_subcommand(sw, ctx, ["ip", "routing"])
        elif action == "cfg:no-ip-routing":
            out, changed = _enter_config_subcommand(sw, ctx, ["no", "ip", "routing"])
        elif action == "cfg:vlan":
            out, changed = _enter_config_subcommand(sw, ctx, ["vlan", *args])
        elif action == "cfg:no-vlan":
            out, changed = _enter_config_subcommand(sw, ctx, ["no", "vlan", *args])
        elif action == "cfg:interface":
            out, changed = _enter_config_subcommand(sw, ctx, ["interface", *args])
        elif action == "cfg:interface-range":
            out, changed = _enter_config_subcommand(sw, ctx, ["interface", "range", *args])
        elif action == "cfg:no-interface":
            out, changed = _enter_config_subcommand(sw, ctx, ["no", "interface", *args])

        # VLAN configuration submode
        elif action == "vlan:name":
            vid = ctx.vlan_id
            if vid is None or vid not in sw.vlans:
                raise CliError("% Selected VLAN no longer exists.")
            if vid == 1:
                raise CliError("% Default VLAN 1 may not have its name changed.")
            vname = args[0]
            if not _VLAN_NAME_RE.match(vname):
                raise CliError(f"% Invalid VLAN name '{vname}'.")
            sw.vlans[vid].name = vname
            out, changed = ("", True)
        elif action == "vlan:no-name":
            vid = ctx.vlan_id
            if vid is None or vid not in sw.vlans:
                raise CliError("% Selected VLAN no longer exists.")
            if vid == 1:
                raise CliError("% Default VLAN 1 may not have its name changed.")
            sw.vlans[vid].name = f"VLAN{vid:04d}"
            out, changed = ("", True)

        # Interface / Interface-range submodes
        elif action.startswith("if:"):
            out, changed = _execute_if_action(
                sw, ctx, action, args, prompt_before, command
            )
        else:
            raise CliError(format_caret_error(prompt_before, 0))

        if changed:
            state.revision += 1
        return SwitchCommandResult(
            updated_state=state if changed else lab_state,
            updated_terminal_context=ctx,
            output=out,
            prompt=format_prompt(sw.hostname, ctx.mode),
            configuration_changed=changed,
        )

    except CliError as exc:
        # Leave lab_state and terminal_context completely unchanged on any error
        return SwitchCommandResult(
            updated_state=lab_state,
            updated_terminal_context=terminal_context,
            output=str(exc),
            prompt=format_prompt(orig_sw.hostname, terminal_context.mode),
            configuration_changed=False,
        )
