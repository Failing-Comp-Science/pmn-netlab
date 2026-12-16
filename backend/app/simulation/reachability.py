"""Pure, deterministic L2/L3 reachability engine for the simulated lab.

All checks derive fresh operational state via `derive_operational_state` and
never mutate inputs, inspect command history, or read wall-clock time.
"""

from __future__ import annotations

import hashlib
import ipaddress
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.simulation.derive import OperationalState, derive_operational_state
from app.simulation.state import LabSimState

ReachabilityReason = Literal[
    "OK",
    "LOOPBACK",
    "NOT_CONFIGURED",
    "NO_LINK",
    "NO_GATEWAY",
    "BAD_GATEWAY",
    "NO_GATEWAY_PATH",
    "ROUTING_DISABLED",
    "NO_ROUTE",
    "ARP_FAIL",
    "UNKNOWN_HOST",
]

# Authoritative mapping from reachability failure reason codes to Windows-style output.
FAILURE_OUTPUT_MAP: dict[ReachabilityReason, str] = {
    "NOT_CONFIGURED": "PING: transmit failed. General failure.",
    "NO_LINK": "Request timed out.",
    "ARP_FAIL": "Request timed out.",
    "UNKNOWN_HOST": "Request timed out.",
    "NO_GATEWAY_PATH": "Destination host unreachable.",
    "ROUTING_DISABLED": "Destination host unreachable.",
    "NO_ROUTE": "Destination host unreachable.",
    "NO_GATEWAY": "PING: transmit failed. General failure.",
    "BAD_GATEWAY": "PING: transmit failed. General failure.",
}


class ReachabilityResult(BaseModel):
    reachable: bool
    reason_code: ReachabilityReason
    path_summary: str
    ttl: int = 128
    hops: list[str] = Field(default_factory=list)
    next_hop_ip: Optional[str] = None
    next_hop_mac: Optional[str] = None
    target_kind: Optional[Literal["self", "pc", "svi"]] = None
    target_node: Optional[str] = None


def pc_mac(pc_name: str) -> str:
    """Return deterministic simulated MAC `00:50:79:66:68:NN` for a Lab PC."""
    if pc_name.upper().startswith("PC") and pc_name[2:].isdigit():
        num = int(pc_name[2:]) & 0xFF
        return f"00:50:79:66:68:{num:02x}"
    digest = hashlib.sha256(pc_name.encode("utf-8")).digest()
    return f"00:50:79:66:68:{digest[0]:02x}"


def svi_mac(vlan_id: int) -> str:
    """Return deterministic simulated MAC `00:1b:54:aa:bb:NN` for an SVI."""
    return f"00:1b:54:aa:bb:{vlan_id & 0xff:02x}"


def deterministic_rtt_ms(src_node: str, dst_ip: str, seq: int) -> int:
    """Deterministic simulated RTT in 1..4 ms from hash of (src, dst, seq)."""
    digest = hashlib.sha256(f"{src_node}:{dst_ip}:{seq}".encode("utf-8")).digest()
    return 1 + (digest[0] % 4)


def failure_text_for_reason(reason: ReachabilityReason) -> str:
    return FAILURE_OUTPUT_MAP.get(reason, "Request timed out.")


def is_cross_switch_same_vlan_pc_ping(
    lab_state: LabSimState,
    src_pc: str,
    reach: ReachabilityResult,
) -> tuple[bool, Optional[int]]:
    """True when `reach` is a successful direct L2 PC->PC ping across SW1 and SW2."""
    if (
        not reach.reachable
        or reach.reason_code != "OK"
        or reach.target_kind != "pc"
        or not reach.target_node
        or reach.target_node == src_pc
        or reach.ttl != 128
    ):
        return (False, None)

    src_attach = _pc_switch_port(lab_state, src_pc)
    dst_attach = _pc_switch_port(lab_state, reach.target_node)
    if src_attach is None or dst_attach is None:
        return (False, None)
    if src_attach[0] == dst_attach[0]:
        return (False, None)

    op = derive_operational_state(lab_state)
    src_vlan = op.pc_vlans.get(src_pc)
    dst_vlan = op.pc_vlans.get(reach.target_node)
    # Require configured target VLAN 20 connectivity (default VLAN 1 in initial state must not qualify)
    if src_vlan != 20 or dst_vlan != 20:
        return (False, None)
    return (True, src_vlan)


def _pc_switch_port(lab_state: LabSimState, pc_name: str) -> Optional[tuple[str, str]]:
    for link in lab_state.links:
        if link.a_node == pc_name and link.b_node in lab_state.switches:
            return link.b_node, link.b_port
        if link.b_node == pc_name and link.a_node in lab_state.switches:
            return link.a_node, link.a_port
    return None


def _short_port(port: str) -> str:
    if port.startswith("FastEthernet"):
        return "Fa" + port[len("FastEthernet") :]
    if port.startswith("GigabitEthernet"):
        return "Gi" + port[len("GigabitEthernet") :]
    return port


def _find_domain_for_pc(
    op: OperationalState, pc_name: str
) -> Optional[tuple[int, object]]:
    vlan_id = op.pc_vlans.get(pc_name)
    if vlan_id is None:
        return None
    for dom in op.l2_domains.get(vlan_id, []):
        if pc_name in dom.pcs:
            return vlan_id, dom
    return None


def _l2_hops_between_nodes(
    lab_state: LabSimState,
    op: OperationalState,
    src_sw: str,
    dst_sw: str,
) -> list[str]:
    if src_sw == dst_sw:
        return []
    # Describe inter-switch traversal (Port-channel1 if bundled, otherwise active ISL port)
    for link_deriv in op.links.values():
        if link_deriv.kind == "isl" and link_deriv.up and link_deriv.compatible:
            if link_deriv.bundled_channel_id is not None:
                po_label = f"Po{link_deriv.bundled_channel_id}"
                return [f"{src_sw}:{po_label}", f"{dst_sw}:{po_label}"]
            if link_deriv.a_node == src_sw and link_deriv.b_node == dst_sw:
                return [
                    f"{src_sw}:{_short_port(link_deriv.a_port)}",
                    f"{dst_sw}:{_short_port(link_deriv.b_port)}",
                ]
            if link_deriv.b_node == src_sw and link_deriv.a_node == dst_sw:
                return [
                    f"{src_sw}:{_short_port(link_deriv.b_port)}",
                    f"{dst_sw}:{_short_port(link_deriv.a_port)}",
                ]
    return []


def can_reach(lab_state: LabSimState, src_pc: str, dst_ip: str) -> ReachabilityResult:
    """Evaluate deterministic simulated reachability from `src_pc` to `dst_ip`."""
    if src_pc not in lab_state.pcs:
        return ReachabilityResult(
            reachable=False,
            reason_code="UNKNOWN_HOST",
            path_summary=f"Unknown source PC {src_pc}",
        )

    pc = lab_state.pcs[src_pc]
    if not pc.ipv4 or pc.prefix_len is None:
        return ReachabilityResult(
            reachable=False,
            reason_code="NOT_CONFIGURED",
            path_summary=f"{src_pc} has no IPv4 configuration",
        )

    try:
        src_addr = ipaddress.IPv4Address(pc.ipv4)
        dst_addr = ipaddress.IPv4Address(dst_ip)
        if not (1 <= pc.prefix_len <= 30):
            raise ValueError("invalid prefix_len")
        src_net = ipaddress.IPv4Network(f"{pc.ipv4}/{pc.prefix_len}", strict=False)
    except ValueError:
        return ReachabilityResult(
            reachable=False,
            reason_code="NOT_CONFIGURED",
            path_summary=f"{src_pc} has invalid IPv4 configuration",
        )

    # Destination equal to PC's own IP always works (loopback)
    if dst_ip == pc.ipv4:
        return ReachabilityResult(
            reachable=True,
            reason_code="LOOPBACK",
            path_summary=f"{src_pc} local loopback ({pc.ipv4})",
            ttl=128,
            hops=[src_pc],
            target_kind="self",
            target_node=src_pc,
        )

    op = derive_operational_state(lab_state)
    src_attach = _pc_switch_port(lab_state, src_pc)
    if src_attach is None or not op.pc_links_up.get(src_pc, False):
        return ReachabilityResult(
            reachable=False,
            reason_code="NO_LINK",
            path_summary=f"{src_pc} switch link is down",
        )

    src_sw, src_sw_port = src_attach
    src_domain_info = _find_domain_for_pc(op, src_pc)
    if src_domain_info is None:
        return ReachabilityResult(
            reachable=False,
            reason_code="NO_LINK",
            path_summary=f"{src_pc} switch port VLAN is missing or inactive",
        )
    src_vlan, src_domain = src_domain_info

    # ------------------------------------------------------------------
    # Case 1: Same-subnet destination
    # ------------------------------------------------------------------
    if dst_addr in src_net:
        # Check PCs in the same L2 domain
        for cand_name, cand_pc in lab_state.pcs.items():
            if cand_pc.ipv4 == dst_ip:
                if cand_name in src_domain.pcs:
                    dst_attach = _pc_switch_port(lab_state, cand_name)
                    hops = [src_pc, f"{src_sw}:{_short_port(src_sw_port)}"]
                    if dst_attach is not None:
                        dst_sw, dst_sw_port = dst_attach
                        hops.extend(_l2_hops_between_nodes(lab_state, op, src_sw, dst_sw))
                        hops.append(f"{dst_sw}:{_short_port(dst_sw_port)}")
                    hops.append(cand_name)
                    return ReachabilityResult(
                        reachable=True,
                        reason_code="OK",
                        path_summary=f"L2 same-subnet VLAN {src_vlan} ({src_pc} -> {cand_name})",
                        ttl=128,
                        hops=hops,
                        next_hop_ip=dst_ip,
                        next_hop_mac=pc_mac(cand_name),
                        target_kind="pc",
                        target_node=cand_name,
                    )
                return ReachabilityResult(
                    reachable=False,
                    reason_code="ARP_FAIL",
                    path_summary=f"{cand_name} ({dst_ip}) is not in {src_pc}'s L2 VLAN {src_vlan} domain",
                )

        # Check up/up SVIs in the same L2 domain
        for sw_id, svi_vid in src_domain.svis:  # type: ignore[attr-defined]
            svi_info = op.svis[sw_id][svi_vid]
            if svi_info.up_up and svi_info.ipv4 == dst_ip:
                hops = [src_pc, f"{src_sw}:{_short_port(src_sw_port)}"]
                hops.extend(_l2_hops_between_nodes(lab_state, op, src_sw, sw_id))
                hops.append(f"{sw_id}:Vlan{svi_vid}")
                return ReachabilityResult(
                    reachable=True,
                    reason_code="OK",
                    path_summary=f"L2 same-subnet VLAN {src_vlan} ({src_pc} -> {sw_id} Vlan{svi_vid})",
                    ttl=128,
                    hops=hops,
                    next_hop_ip=dst_ip,
                    next_hop_mac=svi_mac(svi_vid),
                    target_kind="svi",
                    target_node=f"{sw_id}:Vlan{svi_vid}",
                )

        return ReachabilityResult(
            reachable=False,
            reason_code="ARP_FAIL",
            path_summary=f"No reachable host or SVI for {dst_ip} in VLAN {src_vlan}",
        )

    # ------------------------------------------------------------------
    # Case 2: Different-subnet destination (requires gateway + routing)
    # ------------------------------------------------------------------
    if not pc.gateway or not pc.gateway.strip():
        return ReachabilityResult(
            reachable=False,
            reason_code="NO_GATEWAY",
            path_summary=f"{src_pc} has no default gateway configured",
        )

    try:
        gw_addr = ipaddress.IPv4Address(pc.gateway)
    except ValueError:
        return ReachabilityResult(
            reachable=False,
            reason_code="BAD_GATEWAY",
            path_summary=f"{src_pc} default gateway '{pc.gateway}' is invalid",
        )

    if (
        gw_addr not in src_net
        or gw_addr == src_addr
        or gw_addr == src_net.network_address
        or gw_addr == src_net.broadcast_address
    ):
        return ReachabilityResult(
            reachable=False,
            reason_code="BAD_GATEWAY",
            path_summary=f"{src_pc} gateway {pc.gateway} is not on subnet {src_net}",
        )

    # Find up/up SVI in src_domain owning pc.gateway
    gw_sw_id: Optional[str] = None
    gw_vid: Optional[int] = None
    for sw_id, svi_vid in src_domain.svis:  # type: ignore[attr-defined]
        svi_info = op.svis[sw_id][svi_vid]
        if svi_info.up_up and svi_info.ipv4 == pc.gateway and svi_info.prefix_len:
            svi_net = ipaddress.IPv4Network(
                f"{svi_info.ipv4}/{svi_info.prefix_len}", strict=False
            )
            if src_addr in svi_net:
                gw_sw_id = sw_id
                gw_vid = svi_vid
                break

    if gw_sw_id is None or gw_vid is None:
        return ReachabilityResult(
            reachable=False,
            reason_code="NO_GATEWAY_PATH",
            path_summary=f"Default gateway {pc.gateway} is unreachable in VLAN {src_vlan}",
        )

    gw_switch = lab_state.switches[gw_sw_id]
    if not gw_switch.ip_routing:
        return ReachabilityResult(
            reachable=False,
            reason_code="ROUTING_DISABLED",
            path_summary=f"ip routing is disabled on {gw_sw_id}",
        )

    # Connected route on gw_switch for destination subnet
    dst_svi_vid: Optional[int] = None
    dst_svi_ipv4: Optional[str] = None
    for vid, svi_info in op.svis[gw_sw_id].items():
        if not svi_info.up_up or not svi_info.ipv4 or not svi_info.prefix_len:
            continue
        c_net = ipaddress.IPv4Network(
            f"{svi_info.ipv4}/{svi_info.prefix_len}", strict=False
        )
        if dst_addr in c_net:
            dst_svi_vid = vid
            dst_svi_ipv4 = svi_info.ipv4
            break

    if dst_svi_vid is None or dst_svi_ipv4 is None:
        return ReachabilityResult(
            reachable=False,
            reason_code="NO_ROUTE",
            path_summary=f"No connected up/up SVI route on {gw_sw_id} for {dst_ip}",
        )

    # Pinging the destination SVI IP itself
    if dst_ip == dst_svi_ipv4:
        hops = [src_pc, f"{src_sw}:{_short_port(src_sw_port)}"]
        hops.extend(_l2_hops_between_nodes(lab_state, op, src_sw, gw_sw_id))
        hops.append(f"{gw_sw_id}:Vlan{gw_vid}")
        if dst_svi_vid != gw_vid:
            hops.append(f"{gw_sw_id}:Vlan{dst_svi_vid}")
        return ReachabilityResult(
            reachable=True,
            reason_code="OK",
            path_summary=f"Routed via {gw_sw_id} Vlan{gw_vid} -> Vlan{dst_svi_vid}",
            ttl=127,
            hops=hops,
            next_hop_ip=pc.gateway,
            next_hop_mac=svi_mac(gw_vid),
            target_kind="svi",
            target_node=f"{gw_sw_id}:Vlan{dst_svi_vid}",
        )

    # Destination PC must be L2-reachable from (gw_sw_id, dst_svi_vid)
    dst_domain = None
    for dom in op.l2_domains.get(dst_svi_vid, []):
        if (gw_sw_id, dst_svi_vid) in dom.svis:
            dst_domain = dom
            break

    if dst_domain is None:
        return ReachabilityResult(
            reachable=False,
            reason_code="ARP_FAIL",
            path_summary=f"No active L2 domain on {gw_sw_id} for VLAN {dst_svi_vid}",
        )

    for cand_name, cand_pc in lab_state.pcs.items():
        if cand_pc.ipv4 == dst_ip:
            if cand_name in dst_domain.pcs:
                dst_attach = _pc_switch_port(lab_state, cand_name)
                hops = [src_pc, f"{src_sw}:{_short_port(src_sw_port)}"]
                hops.extend(_l2_hops_between_nodes(lab_state, op, src_sw, gw_sw_id))
                hops.append(f"{gw_sw_id}:Vlan{gw_vid}")
                hops.append(f"{gw_sw_id}:Vlan{dst_svi_vid}")
                if dst_attach is not None:
                    dst_sw, dst_sw_port = dst_attach
                    hops.extend(_l2_hops_between_nodes(lab_state, op, gw_sw_id, dst_sw))
                    hops.append(f"{dst_sw}:{_short_port(dst_sw_port)}")
                hops.append(cand_name)
                return ReachabilityResult(
                    reachable=True,
                    reason_code="OK",
                    path_summary=(
                        f"Routed {src_pc} (VLAN {src_vlan}) -> {gw_sw_id} "
                        f"-> {cand_name} (VLAN {dst_svi_vid})"
                    ),
                    ttl=127,
                    hops=hops,
                    next_hop_ip=pc.gateway,
                    next_hop_mac=svi_mac(gw_vid),
                    target_kind="pc",
                    target_node=cand_name,
                )
            return ReachabilityResult(
                reachable=False,
                reason_code="ARP_FAIL",
                path_summary=f"{cand_name} ({dst_ip}) is not L2-reachable in VLAN {dst_svi_vid}",
            )

    return ReachabilityResult(
        reachable=False,
        reason_code="ARP_FAIL",
        path_summary=f"No host at {dst_ip} responded in VLAN {dst_svi_vid}",
    )


def can_switch_reach(lab_state: LabSimState, src_switch: str, dst_ip: str) -> ReachabilityResult:
    """Evaluate whether a simulated switch can ping `dst_ip` from an up/up SVI."""
    if src_switch not in lab_state.switches:
        return ReachabilityResult(
            reachable=False,
            reason_code="UNKNOWN_HOST",
            path_summary=f"Unknown switch {src_switch}",
        )

    try:
        dst_addr = ipaddress.IPv4Address(dst_ip)
    except ValueError:
        return ReachabilityResult(
            reachable=False,
            reason_code="UNKNOWN_HOST",
            path_summary=f"Invalid IPv4 {dst_ip}",
        )

    op = derive_operational_state(lab_state)
    sw = lab_state.switches[src_switch]

    # Check if dst_ip is one of src_switch's own up/up SVIs
    for vid, svi_info in op.svis[src_switch].items():
        if svi_info.up_up and svi_info.ipv4 == dst_ip:
            return ReachabilityResult(
                reachable=True,
                reason_code="LOOPBACK",
                path_summary=f"{src_switch} local SVI Vlan{vid}",
                ttl=255,
                hops=[f"{src_switch}:Vlan{vid}"],
                target_kind="svi",
                target_node=f"{src_switch}:Vlan{vid}",
            )

    # Find an up/up SVI whose subnet matches dst_ip (or any up/up SVI if ip_routing is enabled)
    matching_vid: Optional[int] = None
    for vid, svi_info in op.svis[src_switch].items():
        if not svi_info.up_up or not svi_info.ipv4 or not svi_info.prefix_len:
            continue
        net = ipaddress.IPv4Network(f"{svi_info.ipv4}/{svi_info.prefix_len}", strict=False)
        if dst_addr in net:
            matching_vid = vid
            break

    if matching_vid is None:
        return ReachabilityResult(
            reachable=False,
            reason_code="NO_ROUTE" if sw.ip_routing else "NO_GATEWAY_PATH",
            path_summary=f"{src_switch} has no up/up SVI subnet for {dst_ip}",
        )

    for dom in op.l2_domains.get(matching_vid, []):
        if (src_switch, matching_vid) not in dom.svis:
            continue
        for pc_name in dom.pcs:
            if lab_state.pcs[pc_name].ipv4 == dst_ip:
                return ReachabilityResult(
                    reachable=True,
                    reason_code="OK",
                    path_summary=f"{src_switch} Vlan{matching_vid} -> {pc_name}",
                    ttl=255,
                    hops=[f"{src_switch}:Vlan{matching_vid}", pc_name],
                    target_kind="pc",
                    target_node=pc_name,
                )
        for peer_sw, peer_vid in dom.svis:
            if peer_sw != src_switch and op.svis[peer_sw][peer_vid].ipv4 == dst_ip:
                return ReachabilityResult(
                    reachable=True,
                    reason_code="OK",
                    path_summary=f"{src_switch} Vlan{matching_vid} -> {peer_sw} Vlan{peer_vid}",
                    ttl=255,
                    hops=[f"{src_switch}:Vlan{matching_vid}", f"{peer_sw}:Vlan{peer_vid}"],
                    target_kind="svi",
                    target_node=f"{peer_sw}:Vlan{peer_vid}",
                )

    return ReachabilityResult(
        reachable=False,
        reason_code="ARP_FAIL",
        path_summary=f"{dst_ip} not L2-reachable from {src_switch} Vlan{matching_vid}",
    )
