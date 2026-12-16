"""Pure, Windows cmd-style Lab PC command engine for the educational simulator.

Never executes shell commands, never spawns subprocesses, and uses only
serializable `LabSimState` and `can_reach()`.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Optional

from pydantic import BaseModel, Field

from app.simulation.derive import derive_operational_state
from app.simulation.reachability import (
    can_reach,
    deterministic_rtt_ms,
    failure_text_for_reason,
    is_cross_switch_same_vlan_pc_ping,
    pc_mac,
)
from app.simulation.state import LabSimState, PcState

PC_PROMPT = "C:\\>"
_SHELL_METACHAR_RE = re.compile(r"[;|&$`><\n\r\\()\{\}\[\]']")


class OutputLine(BaseModel):
    text: str
    delay_ms: int = 0


class PcCommandResult(BaseModel):
    updated_state: LabSimState
    output: str
    output_lines: list[OutputLine] = Field(default_factory=list)
    prompt: str = PC_PROMPT
    clear_screen: bool = False
    state_changed: bool = False
    success: bool = True
    qualifying_cross_switch_ping: bool = False
    qualifying_vlan_id: Optional[int] = None


def _lines(texts: list[str], delay_ms: int = 0) -> list[OutputLine]:
    return [OutputLine(text=t, delay_ms=delay_ms) for t in texts]


def _validate_ping_target(raw_target: str, src_network: Optional[ipaddress.IPv4Network]) -> Optional[str]:
    """Return error string if target is invalid/disallowed, or None if valid unicast IPv4."""
    if "/" in raw_target:
        return f"Ping request could not find host {raw_target}. Please check the name and try again."
    try:
        addr = ipaddress.IPv4Address(raw_target)
    except ValueError:
        return f"Ping request could not find host {raw_target}. Please check the name and try again."

    if addr.is_unspecified or str(addr) == "255.255.255.255":
        return f"PING: transmit failed. General failure."
    if addr.is_multicast:
        return f"Destination '{raw_target}' is a multicast address and cannot be pinged here."
    if addr.is_loopback:
        return f"Loopback range '{raw_target}' is not permitted; ping your own interface IP instead."
    # Reject common subnet mask forms (e.g. 255.255.255.0)
    if str(addr).startswith("255."):
        return f"Ping request could not find host {raw_target}. Please check the name and try again."
    if src_network is not None and addr in src_network:
        if addr == src_network.network_address or addr == src_network.broadcast_address:
            return f"Destination '{raw_target}' is a network or broadcast address."
    return None


def _contains_disallowed_shell_syntax(raw: str) -> bool:
    """Reject shell metacharacters while permitting `name=\"Ethernet\"` inside netsh."""
    if _SHELL_METACHAR_RE.search(raw):
        return True
    stripped_quotes = re.sub(
        r'\bname="[^"]*"', "", raw, flags=re.IGNORECASE
    )
    return '"' in stripped_quotes


def _validate_and_assign_pc_ip(
    state: LabSimState,
    node_id: str,
    ip_str: str,
    mask_str: str,
    gw_str: Optional[str] = None,
) -> Optional[str]:
    """Validate and apply static IPv4 configuration to `node_id`.

    Returns `None` on success (mutating `state.pcs[node_id]`), or an error string
    on validation failure (leaving `state` untouched).
    """
    if "/" in ip_str or "/" in mask_str or (gw_str is not None and "/" in gw_str):
        return "Invalid IPv4 address or subnet mask syntax."

    try:
        ip_addr = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return f"Invalid IPv4 address '{ip_str}'."

    if (
        ip_addr.is_unspecified
        or str(ip_addr) == "255.255.255.255"
        or ip_addr.is_loopback
        or ip_addr.is_multicast
    ):
        return f"IPv4 address '{ip_str}' is reserved or invalid for host assignment."

    try:
        # Strict dotted-quad contiguous netmask validation
        mask_addr = ipaddress.IPv4Address(mask_str)
        net_from_mask = ipaddress.IPv4Network(f"0.0.0.0/{mask_addr}")
        prefix_len = net_from_mask.prefixlen
    except ValueError:
        return f"Invalid subnet mask '{mask_str}'."

    if not (1 <= prefix_len <= 30):
        return f"Unsupported subnet mask '{mask_str}' (/{prefix_len}); host masks /31, /32, and /0 are rejected."

    subnet = ipaddress.IPv4Network(f"{ip_addr}/{prefix_len}", strict=False)
    if ip_addr == subnet.network_address:
        return f"IPv4 address '{ip_str}' cannot be the network address of {subnet}."
    if ip_addr == subnet.broadcast_address:
        return f"IPv4 address '{ip_str}' cannot be the broadcast address of {subnet}."

    gw_val: Optional[str] = None
    if gw_str is not None:
        try:
            gw_addr = ipaddress.IPv4Address(gw_str)
        except ValueError:
            return f"Invalid default gateway '{gw_str}'."
        if (
            gw_addr.is_unspecified
            or str(gw_addr) == "255.255.255.255"
            or gw_addr.is_loopback
            or gw_addr.is_multicast
        ):
            return f"Default gateway '{gw_str}' is invalid."
        if gw_addr not in subnet:
            return f"Default gateway '{gw_str}' is outside the configured subnet {subnet}."
        if gw_addr == subnet.network_address or gw_addr == subnet.broadcast_address:
            return f"Default gateway '{gw_str}' cannot be the network or broadcast address."
        if gw_addr == ip_addr:
            return f"Default gateway '{gw_str}' cannot match the host IPv4 address."
        gw_val = str(gw_addr)

    ip_norm = str(ip_addr)
    for other_name, other_pc in state.pcs.items():
        if other_name != node_id and other_pc.ipv4 == ip_norm:
            return "The specified address is already in use by another device."
    for sw in state.switches.values():
        for svi in sw.svis.values():
            if svi.ipv4 == ip_norm:
                return "The specified address is already in use by another device."

    pc: PcState = state.pcs[node_id]
    pc.ipv4 = ip_norm
    pc.prefix_len = prefix_len
    pc.gateway = gw_val
    pc.arp_table = {}
    state.revision += 1
    return None


def _format_netmask(prefix_len: Optional[int]) -> Optional[str]:
    if prefix_len is None:
        return None
    return str(ipaddress.IPv4Network(f"0.0.0.0/{prefix_len}").netmask)


def _cmd_help() -> list[str]:
    return [
        "NetLab Simulated PC — supported commands:",
        "  help                 Show this command list",
        '  netsh interface ip set address name="Ethernet" static <IPv4> <mask> [<gw>]',
        "                       Configure static IPv4 address, mask, and optional gateway",
        "  ip <IPv4> <mask> [<gw>]  Short command to configure static IPv4 settings",
        "  netsh interface ip show config   Show interface IPv4 configuration",
        "  ipconfig             Display IPv4 address, subnet mask, and default gateway",
        "  ipconfig /all        Display simulated adapter, MAC, DHCP status, and link state",
        "  ipconfig /renew      Static adapter notice (does not change IP)",
        "  ipconfig /release    Static adapter notice (does not change IP)",
        "  ipconfig /flushdns   Flush simulated DNS resolver cache",
        "  ifconfig             Display Linux-style interface details",
        "  ping <IPv4> [-n N]   Simulate ICMP echo requests (N=1..10, default 4)",
        "  arp -a               Display ARP cache entries from simulated resolutions",
        "  arp -d *             Clear this PC's ARP cache",
        "  route print          Display IPv4 route table from PC state",
        "  refresh              Clear ARP cache and re-evaluate link (never invents an IP)",
        "  cls / clear          Clear terminal screen",
        "  exit                 No-op (session remains active)",
    ]


def execute_pc_command(
    lab_state: LabSimState,
    node_id: str,
    raw_command: str,
) -> PcCommandResult:
    """Execute one simulated Lab PC command purely against `lab_state`."""
    if node_id not in lab_state.pcs:
        raise KeyError(f"Unknown PC node {node_id!r}")

    if _contains_disallowed_shell_syntax(raw_command):
        msg = (
            f"'{raw_command.strip()}' is not recognized as an internal or external command,\n"
            "operable program or batch file."
        )
        return PcCommandResult(
            updated_state=lab_state,
            output=msg,
            output_lines=_lines(msg.splitlines()),
            success=False,
        )

    cleaned = " ".join(raw_command.strip().split())
    if not cleaned:
        return PcCommandResult(updated_state=lab_state, output="", output_lines=[])

    lower = cleaned.lower()
    state = lab_state.model_copy(deep=True)
    pc = state.pcs[node_id]
    netmask = _format_netmask(pc.prefix_len)
    mac_addr = pc_mac(node_id)
    op = derive_operational_state(state)
    link_up = op.pc_links_up.get(node_id, False)

    # Static IP configuration commands:
    # - netsh interface ip set address name="Ethernet" static <ip> <mask> [<gateway>]
    # - netsh interface ipv4 set address name="Ethernet" static <ip> <mask> [<gateway>]
    # - ip <ip> <mask> [<gateway>]
    tokens = cleaned.split()
    lower_tokens = [t.lower() for t in tokens]
    if lower in {"netsh interface ip show config", "netsh interface ipv4 show config"}:
        lines = [
            "",
            'Configuration for interface "Ethernet"',
            "    DHCP enabled:                         No",
            f"    IP Address:                           {pc.ipv4 or '(not configured)'}",
            (
                f"    Subnet Prefix:                        {pc.ipv4}/{pc.prefix_len} (mask {netmask})"
                if pc.ipv4 and pc.prefix_len and netmask
                else "    Subnet Prefix:                        (not configured)"
            ),
            f"    Default Gateway:                      {pc.gateway or 'None'}",
            "    Interface Metric:                     25",
        ]
        return PcCommandResult(
            updated_state=lab_state,
            output="\n".join(lines),
            output_lines=_lines(lines),
        )

    is_netsh_set = (
        len(lower_tokens) >= 4
        and lower_tokens[0] == "netsh"
        and lower_tokens[1] == "interface"
        and lower_tokens[2] in {"ip", "ipv4"}
        and lower_tokens[3] == "set"
    )
    if is_netsh_set:
        if (
            len(tokens) not in {9, 10}
            or lower_tokens[4] != "address"
            or lower_tokens[5] not in {'name="ethernet"', "name=ethernet"}
            or lower_tokens[6] != "static"
        ):
            err = (
                'Usage: netsh interface ip set address name="Ethernet" static '
                "<IPv4> <SubnetMask> [<Gateway>]"
            )
            return PcCommandResult(
                updated_state=lab_state,
                output=err,
                output_lines=[OutputLine(text=err)],
                success=False,
            )
        gw_arg = tokens[9] if len(tokens) == 10 else None
        err = _validate_and_assign_pc_ip(state, node_id, tokens[7], tokens[8], gw_arg)
        if err is not None:
            return PcCommandResult(
                updated_state=lab_state,
                output=err,
                output_lines=[OutputLine(text=err)],
                success=False,
            )
        new_mask = _format_netmask(pc.prefix_len)
        msg_lines = [
            f"Configured {node_id} static IPv4: {pc.ipv4} mask {new_mask}"
            + (f" gateway {pc.gateway}" if pc.gateway else ""),
        ]
        return PcCommandResult(
            updated_state=state,
            output="\n".join(msg_lines),
            output_lines=_lines(msg_lines),
            state_changed=True,
            success=True,
        )

    if lower_tokens[0] == "ip":
        if len(tokens) not in {3, 4}:
            err = "Usage: ip <IPv4> <SubnetMask> [<Gateway>]"
            return PcCommandResult(
                updated_state=lab_state,
                output=err,
                output_lines=[OutputLine(text=err)],
                success=False,
            )
        gw_arg = tokens[3] if len(tokens) == 4 else None
        err = _validate_and_assign_pc_ip(state, node_id, tokens[1], tokens[2], gw_arg)
        if err is not None:
            return PcCommandResult(
                updated_state=lab_state,
                output=err,
                output_lines=[OutputLine(text=err)],
                success=False,
            )
        new_mask = _format_netmask(pc.prefix_len)
        msg_lines = [
            f"Configured {node_id} static IPv4: {pc.ipv4} mask {new_mask}"
            + (f" gateway {pc.gateway}" if pc.gateway else ""),
        ]
        return PcCommandResult(
            updated_state=state,
            output="\n".join(msg_lines),
            output_lines=_lines(msg_lines),
            state_changed=True,
            success=True,
        )


    if lower in {"help", "?"}:
        lines = _cmd_help()
        return PcCommandResult(
            updated_state=lab_state,
            output="\n".join(lines),
            output_lines=_lines(lines),
        )

    if lower in {"cls", "clear"}:
        return PcCommandResult(
            updated_state=lab_state,
            output="",
            output_lines=[],
            clear_screen=True,
        )

    if lower == "exit":
        msg = "Use the device tabs above to switch consoles; your lab session remains active."
        return PcCommandResult(
            updated_state=lab_state,
            output=msg,
            output_lines=[OutputLine(text=msg)],
        )

    if lower == "ipconfig":
        if pc.ipv4 and netmask:
            lines = [
                "",
                "Simulated Ethernet Configuration",
                "",
                f"Ethernet adapter Ethernet ({node_id} nic0):",
                "",
                f"   IPv4 Address. . . . . . . . . . . : {pc.ipv4}",
                f"   Subnet Mask . . . . . . . . . . . : {netmask}",
                f"   Default Gateway . . . . . . . . . : {pc.gateway or ''}",
            ]
        else:
            lines = [
                "",
                "Simulated Ethernet Configuration",
                "",
                f"Ethernet adapter Ethernet ({node_id} nic0):",
                "",
                "   Connection-specific DNS Suffix  . : ",
                "   IPv4 Address. . . . . . . . . . . : (not configured)",
                "   Subnet Mask . . . . . . . . . . . : (not configured)",
                "   Default Gateway . . . . . . . . . : ",
            ]
        return PcCommandResult(
            updated_state=lab_state,
            output="\n".join(lines),
            output_lines=_lines(lines),
        )

    if lower == "ipconfig /all":
        media_state = "Connected" if link_up else "Media disconnected"
        lines = [
            "",
            "Simulated Ethernet Configuration",
            "",
            f"Ethernet adapter Ethernet ({node_id} nic0):",
            "",
            f"   Description . . . . . . . . . . . : NetLab Simulated Ethernet Adapter",
            f"   Physical Address. . . . . . . . . : {mac_addr}",
            f"   Media State . . . . . . . . . . . : {media_state}",
            f"   DHCP Enabled. . . . . . . . . . . : No",
            f"   IPv4 Address. . . . . . . . . . . : {pc.ipv4 or '(not configured)'}",
            f"   Subnet Mask . . . . . . . . . . . : {netmask or '(not configured)'}",
            f"   Default Gateway . . . . . . . . . : {pc.gateway or ''}",
        ]
        return PcCommandResult(
            updated_state=lab_state,
            output="\n".join(lines),
            output_lines=_lines(lines),
        )

    if lower in {"ipconfig /renew", "ipconfig /release"}:
        if pc.ipv4:
            msg = "The requested operation requires DHCP. This adapter is statically configured."
        else:
            msg = (
                "The requested operation requires DHCP. This adapter is not configured; "
                'assign static IPv4 settings with "netsh interface ip set address" or "ip".'
            )
        return PcCommandResult(
            updated_state=lab_state,
            output=msg,
            output_lines=[OutputLine(text=msg)],
            success=True,
        )

    if lower == "ipconfig /flushdns":
        lines = [
            "",
            "Simulated IP Configuration",
            "",
            "Successfully flushed the DNS Resolver Cache.",
        ]
        return PcCommandResult(
            updated_state=lab_state,
            output="\n".join(lines),
            output_lines=_lines(lines),
        )

    if lower == "ifconfig":
        flags = "UP,BROADCAST,RUNNING,MULTICAST" if link_up else "BROADCAST,MULTICAST"
        lines = [f"eth0: flags=<{flags}>  mtu 1500"]
        if pc.ipv4 and netmask:
            lines.append(f"        inet {pc.ipv4}  netmask {netmask}")
            lines.append(f"        ether {mac_addr}  txqueuelen 1000  (Simulated Ethernet)")
            lines.append(f"        gateway {pc.gateway or 'none'}  mode Static")
        else:
            lines.append(f"        ether {mac_addr}  txqueuelen 1000  (Simulated Ethernet)")
            lines.append("        (no IPv4 address configured)")
        return PcCommandResult(
            updated_state=lab_state,
            output="\n".join(lines),
            output_lines=_lines(lines),
        )

    if lower == "arp -a":
        if not pc.arp_table:
            msg = "No ARP Entries Found."
            return PcCommandResult(
                updated_state=lab_state,
                output=msg,
                output_lines=[OutputLine(text=msg)],
            )
        lines = [
            "",
            f"Interface: {pc.ipv4 or 'unconfigured'} --- 0x2",
            "  Internet Address      Physical Address      Type",
        ]
        for ip_k in sorted(pc.arp_table):
            lines.append(f"  {ip_k:<21} {pc.arp_table[ip_k]:<21} dynamic")
        return PcCommandResult(
            updated_state=lab_state,
            output="\n".join(lines),
            output_lines=_lines(lines),
        )

    if lower == "arp -d *":
        changed = len(pc.arp_table) > 0
        if changed:
            pc.arp_table = {}
            state.revision += 1
        msg = "ARP cache cleared."
        return PcCommandResult(
            updated_state=state if changed else lab_state,
            output=msg,
            output_lines=[OutputLine(text=msg)],
            state_changed=changed,
        )

    if lower == "route print":
        lines = [
            "===========================================================================",
            "IPv4 Route Table",
            "===========================================================================",
            "Active Routes:",
            "Network Destination        Netmask          Gateway       Interface  Metric",
        ]
        if pc.ipv4 and pc.prefix_len and netmask:
            net_obj = ipaddress.IPv4Network(f"{pc.ipv4}/{pc.prefix_len}", strict=False)
            if pc.gateway:
                lines.append(
                    f"{'0.0.0.0':<26} {'0.0.0.0':<16} {pc.gateway:<13} {pc.ipv4:<14} 25"
                )
            lines.append(
                f"{'127.0.0.0':<26} {'255.0.0.0':<16} {'On-link':<13} {'127.0.0.1':<14} 331"
            )
            lines.append(
                f"{str(net_obj.network_address):<26} {netmask:<16} {'On-link':<13} {pc.ipv4:<14} 281"
            )
            lines.append(
                f"{pc.ipv4:<26} {'255.255.255.255':<16} {'On-link':<13} {pc.ipv4:<14} 281"
            )
        else:
            lines.append(
                f"{'127.0.0.0':<26} {'255.0.0.0':<16} {'On-link':<13} {'127.0.0.1':<14} 331"
            )
        lines.append(
            "==========================================================================="
        )
        return PcCommandResult(
            updated_state=lab_state,
            output="\n".join(lines),
            output_lines=_lines(lines),
        )

    if lower == "refresh":
        changed = len(pc.arp_table) > 0
        if changed:
            pc.arp_table = {}
            state.revision += 1
        link_word = "up" if link_up else "down"
        if pc.ipv4 and netmask:
            msg = (
                f"Simulated Lab PC [{node_id}] ARP cache cleared (link {link_word}); "
                f"address remains {pc.ipv4}/{netmask}"
                + (f" gateway {pc.gateway}." if pc.gateway else " (no default gateway).")
            )
        else:
            msg = (
                f"Simulated Lab PC [{node_id}] ARP cache cleared (link {link_word}); "
                "adapter has no IPv4 configuration."
            )
        return PcCommandResult(
            updated_state=state if changed else lab_state,
            output=msg,
            output_lines=[OutputLine(text=msg)],
            state_changed=changed,
        )

    if lower == "ping" or lower.startswith("ping "):
        tokens = cleaned.split()[1:]
        target: Optional[str] = None
        count = 4
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok.lower() == "-n":
                if i + 1 >= len(tokens):
                    err = "Missing value for option -n."
                    return PcCommandResult(
                        updated_state=lab_state,
                        output=err,
                        output_lines=[OutputLine(text=err)],
                        success=False,
                    )
                cnt_raw = tokens[i + 1]
                if not cnt_raw.isdigit() or not (1 <= int(cnt_raw) <= 10):
                    err = f"Bad value for option -n, valid range is from 1 to 10."
                    return PcCommandResult(
                        updated_state=lab_state,
                        output=err,
                        output_lines=[OutputLine(text=err)],
                        success=False,
                    )
                count = int(cnt_raw)
                i += 2
            elif tok.startswith("-"):
                err = f"Bad option {tok}."
                return PcCommandResult(
                    updated_state=lab_state,
                    output=err,
                    output_lines=[OutputLine(text=err)],
                    success=False,
                )
            elif target is None:
                target = tok
                i += 1
            else:
                err = f"Bad parameter {tok}."
                return PcCommandResult(
                    updated_state=lab_state,
                    output=err,
                    output_lines=[OutputLine(text=err)],
                    success=False,
                )

        if target is None:
            err = "Usage: ping <IPv4 address> [-n <1-10>]"
            return PcCommandResult(
                updated_state=lab_state,
                output=err,
                output_lines=[OutputLine(text=err)],
                success=False,
            )

        try:
            src_net = (
                ipaddress.IPv4Network(f"{pc.ipv4}/{pc.prefix_len}", strict=False)
                if pc.ipv4 and pc.prefix_len
                else None
            )
        except ValueError:
            src_net = None

        val_err = _validate_ping_target(target, src_net)
        if val_err is not None:
            return PcCommandResult(
                updated_state=lab_state,
                output=val_err,
                output_lines=[OutputLine(text=val_err)],
                success=False,
            )

        reach = can_reach(state, node_id, target)
        out_lines: list[OutputLine] = [
            OutputLine(text="", delay_ms=0),
            OutputLine(text=f"Pinging {target} with 32 bytes of data:", delay_ms=0),
        ]

        rtts: list[int] = []
        if reach.reachable:
            for seq in range(1, count + 1):
                rtt = deterministic_rtt_ms(node_id, target, seq)
                rtts.append(rtt)
                out_lines.append(
                    OutputLine(
                        text=f"Reply from {target}: bytes=32 time={rtt}ms TTL={reach.ttl}",
                        delay_ms=350,
                    )
                )
            recv = count
            lost = 0
            loss_pct = 0
        else:
            fail_line = failure_text_for_reason(reach.reason_code)
            for _ in range(count):
                out_lines.append(OutputLine(text=fail_line, delay_ms=350))
            recv = 0
            lost = count
            loss_pct = 100

        out_lines.append(OutputLine(text="", delay_ms=0))
        out_lines.append(
            OutputLine(text=f"Ping statistics for {target}:", delay_ms=0)
        )
        out_lines.append(
            OutputLine(
                text=f"    Packets: Sent = {count}, Received = {recv}, Lost = {lost} ({loss_pct}% loss),",
                delay_ms=0,
            )
        )
        if rtts:
            avg = round(sum(rtts) / len(rtts))
            out_lines.append(
                OutputLine(
                    text="Approximate round trip times in milli-seconds:",
                    delay_ms=0,
                )
            )
            out_lines.append(
                OutputLine(
                    text=f"    Minimum = {min(rtts)}ms, Maximum = {max(rtts)}ms, Average = {avg}ms",
                    delay_ms=0,
                )
            )

        qualifying_ping, qualifying_vid = (
            is_cross_switch_same_vlan_pc_ping(state, node_id, reach)
            if recv >= 1
            else (False, None)
        )

        # Update ARP cache and latched cross-switch objective in ONE revision bump
        arp_changed = (
            reach.reachable
            and reach.next_hop_ip is not None
            and reach.next_hop_mac is not None
            and pc.arp_table.get(reach.next_hop_ip) != reach.next_hop_mac
        )
        obj_changed = qualifying_ping and not state.objectives.cross_switch_ping
        changed = arp_changed or obj_changed
        if changed:
            state.revision += 1
            if arp_changed and reach.next_hop_ip and reach.next_hop_mac:
                pc.arp_table[reach.next_hop_ip] = reach.next_hop_mac
            if obj_changed:
                state.objectives.cross_switch_ping = True
                state.objectives.cross_switch_ping_revision = state.revision

        return PcCommandResult(
            updated_state=state if changed else lab_state,
            output="\n".join(line.text for line in out_lines),
            output_lines=out_lines,
            state_changed=changed,
            success=reach.reachable,
            qualifying_cross_switch_ping=qualifying_ping,
            qualifying_vlan_id=qualifying_vid,
        )

    msg = (
        f"'{cleaned}' is not recognized as an internal or external command,\n"
        "operable program or batch file."
    )
    return PcCommandResult(
        updated_state=lab_state,
        output=msg,
        output_lines=_lines(msg.splitlines()),
        success=False,
    )
