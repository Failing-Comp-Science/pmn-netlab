"""Operational derivation from switch configuration.

Pure functions that compute link states, L2 compatibility, EtherChannel
bundling, per-VLAN L2 domains, and SVI operational states from `LabSimState`.
Derived values are never stored inside `LabSimState`.

Lab Rules (stricter than default Cisco IOS):
- Host access ports forward ONLY when explicitly configured with BOTH
  `switchport mode access` and `switchport access vlan <N>` for an existing
  VLAN `N` while administratively up.
- Inter-switch uplinks (Gi0/1-2) forward ONLY as bundled members `(P)` of an
  operational Port-channel whose trunk mode is configured on both switches.
  Ungrouped links, lone trunks without channel-group, passive/passive, or
  mismatched groups forward nothing. A single surviving bundled member keeps
  the Port-channel forwarding.
- LACP is instantaneous (no timers, no PDU exchange).
- On a trunk link with a native VLAN mismatch, untagged traffic for either
  side's native VLAN is dropped; tagged non-native VLANs still traverse if
  allowed and active on both switches.
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.simulation.state import (
    InterfaceMode,
    LabSimState,
    PhysicalInterface,
    PortChannel,
)

MemberStatus = Literal["none", "admin_down", "suspended", "waiting", "bundled"]


class InterfaceDerivation(BaseModel):
    interface: str
    status: MemberStatus
    channel_group: Optional[int] = None
    effective_mode: Optional[InterfaceMode] = None
    access_vlan: Optional[int] = None
    allowed_vlans: list[int] = Field(default_factory=list)
    native_vlan: int = 1
    admin_up: bool = True
    forwards_on_channel: bool = False


class PortChannelDerivation(BaseModel):
    id: int
    admin_up: bool = True
    operational_up: bool = False
    bundled_members: list[str] = Field(default_factory=list)
    all_members: list[str] = Field(default_factory=list)
    effective_mode: Optional[InterfaceMode] = None
    access_vlan: Optional[int] = None
    allowed_vlans: Optional[list[int]] = None
    native_vlan: int = 1


class LinkDerivation(BaseModel):
    link_id: str
    kind: Literal["pc", "isl"]
    a_node: str
    a_port: str
    b_node: str
    b_port: str
    up: bool
    compatible: bool
    bundled_channel_id: Optional[int] = None
    native_vlan_mismatch: bool = False
    reason: str


class L2Domain(BaseModel):
    vlan_id: int
    pcs: list[str] = Field(default_factory=list)
    svis: list[tuple[str, int]] = Field(default_factory=list)
    switch_ports: list[tuple[str, str]] = Field(default_factory=list)


class SviDerivation(BaseModel):
    vlan_id: int
    admin_up: bool
    line_protocol_up: bool
    ipv4: Optional[str] = None
    prefix_len: Optional[int] = None
    up_up: bool = False


class OperationalState(BaseModel):
    links: dict[str, LinkDerivation] = Field(default_factory=dict)
    interfaces: dict[str, dict[str, InterfaceDerivation]] = Field(default_factory=dict)
    port_channels: dict[str, dict[int, PortChannelDerivation]] = Field(default_factory=dict)
    svis: dict[str, dict[int, SviDerivation]] = Field(default_factory=dict)
    pc_vlans: dict[str, Optional[int]] = Field(default_factory=dict)
    pc_links_up: dict[str, bool] = Field(default_factory=dict)
    l2_domains: dict[int, list[L2Domain]] = Field(default_factory=dict)


def l2_key(obj: PhysicalInterface | PortChannel) -> tuple:
    allowed = None if obj.allowed_vlans is None else tuple(sorted(set(obj.allowed_vlans)))
    return (
        obj.mode,
        obj.access_vlan,
        allowed,
        obj.native_vlan,
        obj.trunk_encapsulation_dot1q,
    )


def l2_equal(a: PhysicalInterface | PortChannel, b: PhysicalInterface | PortChannel) -> bool:
    return l2_key(a) == l2_key(b)


def copy_l2(src: PhysicalInterface | PortChannel, dst: PhysicalInterface | PortChannel) -> None:
    dst.mode = src.mode
    dst.access_vlan = src.access_vlan
    dst.allowed_vlans = None if src.allowed_vlans is None else list(src.allowed_vlans)
    dst.native_vlan = src.native_vlan
    dst.trunk_encapsulation_dot1q = src.trunk_encapsulation_dot1q
    dst.l2_customized = src.l2_customized


def peer_of(state: LabSimState, node_id: str, interface: str) -> Optional[tuple[str, str]]:
    for link in state.links:
        if link.a_node == node_id and link.a_port == interface:
            return link.b_node, link.b_port
        if link.b_node == node_id and link.b_port == interface:
            return link.a_node, link.a_port
    return None


def member_status(state: LabSimState, node_id: str, interface: str) -> MemberStatus:
    """Derive one physical member's LACP view from both switches."""
    sw = state.switches[node_id]
    intf = sw.interfaces[interface]
    if intf.channel_group is None:
        return "none"
    po = sw.port_channels.get(intf.channel_group)
    if not intf.admin_up or po is None or not po.admin_up:
        return "admin_down"
    if not l2_equal(intf, po):
        return "suspended"
    peer = peer_of(state, node_id, interface)
    if peer is None or peer[0] not in state.switches:
        return "waiting"
    peer_sw = state.switches[peer[0]]
    peer_intf = peer_sw.interfaces.get(peer[1])
    if peer_intf is None or peer_intf.channel_group is None:
        return "waiting"
    peer_po = peer_sw.port_channels.get(peer_intf.channel_group)
    if (
        not peer_intf.admin_up
        or peer_po is None
        or peer_intf.channel_group != intf.channel_group
        or not peer_po.admin_up
        or not l2_equal(peer_intf, peer_po)
    ):
        return "waiting"
    if intf.lacp_mode == "passive" and peer_intf.lacp_mode == "passive":
        return "waiting"
    if intf.lacp_mode not in ("active", "passive") or peer_intf.lacp_mode not in (
        "active",
        "passive",
    ):
        return "waiting"
    if "active" not in (intf.lacp_mode, peer_intf.lacp_mode):
        return "waiting"
    # Ensure members of the same local Port-channel connect to the same peer switch and group.
    for other_name, other_intf in sw.interfaces.items():
        if other_name == interface or other_intf.channel_group != intf.channel_group:
            continue
        other_peer = peer_of(state, node_id, other_name)
        if other_peer is not None and other_peer[0] in state.switches:
            other_peer_intf = state.switches[other_peer[0]].interfaces.get(other_peer[1])
            if other_peer_intf is not None and other_peer_intf.channel_group is not None:
                if other_peer[0] != peer[0] or other_peer_intf.channel_group != peer_intf.channel_group:
                    return "suspended"
    return "bundled"


def derive_interface(
    state: LabSimState, node_id: str, interface: str
) -> InterfaceDerivation:
    sw = state.switches[node_id]
    intf = sw.interfaces[interface]
    status = member_status(state, node_id, interface)
    source: PhysicalInterface | PortChannel = intf
    if status == "bundled" and intf.channel_group is not None:
        po = sw.port_channels.get(intf.channel_group)
        if po is not None:
            source = po
    vlan_ids = sorted(sw.vlans)
    if source.allowed_vlans is None:
        allowed = vlan_ids
    else:
        allowed = sorted(set(source.allowed_vlans))
    return InterfaceDerivation(
        interface=interface,
        status=status,
        channel_group=intf.channel_group,
        effective_mode=source.mode,
        access_vlan=source.access_vlan,
        allowed_vlans=allowed,
        native_vlan=source.native_vlan,
        admin_up=intf.admin_up and (status != "admin_down"),
        forwards_on_channel=status == "bundled",
    )


def channel_is_up(state: LabSimState, node_id: str, channel_id: int) -> bool:
    sw = state.switches[node_id]
    po = sw.port_channels.get(channel_id)
    if po is None or not po.admin_up:
        return False
    for name, intf in sw.interfaces.items():
        if intf.channel_group == channel_id and member_status(state, node_id, name) == "bundled":
            return True
    return False


def physical_link_up(state: LabSimState, node_id: str, interface: str) -> bool:
    """Return True when a physical switch port is administratively up and its peer link is up."""
    sw = state.switches[node_id]
    intf = sw.interfaces[interface]
    if not intf.admin_up:
        return False
    if intf.channel_group is not None:
        return member_status(state, node_id, interface) == "bundled"
    peer = peer_of(state, node_id, interface)
    if peer is None:
        return False
    peer_node, peer_port = peer
    if peer_node in state.switches:
        peer_intf = state.switches[peer_node].interfaces.get(peer_port)
        return peer_intf is not None and peer_intf.admin_up
    return peer_node in state.pcs


def is_physical_trunk_operational(
    state: LabSimState, node_id: str, interface: str
) -> bool:
    """Inter-switch links in this lab forward only inside a bundled Port-channel."""
    return False


def is_port_channel_trunk_operational(
    state: LabSimState, node_id: str, channel_id: int
) -> bool:
    """True only when Port-channel is admin up, configured as trunk, and has >=1 bundled member."""
    sw = state.switches[node_id]
    po = sw.port_channels.get(channel_id)
    return (
        po is not None
        and po.admin_up
        and po.mode == "trunk"
        and channel_is_up(state, node_id, channel_id)
    )


def svi_status(state: LabSimState, node_id: str, vlan_id: int) -> tuple[str, str]:
    """Derive Cisco-style (status, protocol) for an SVI on `node_id`."""
    sw = state.switches[node_id]
    svi = sw.svis.get(vlan_id)
    if svi is None or not svi.admin_up:
        return ("administratively down", "down")
    if vlan_id not in sw.vlans:
        return ("up", "down")

    for name, intf in sw.interfaces.items():
        if intf.channel_group is not None:
            continue
        if not physical_link_up(state, node_id, name):
            continue
        if intf.mode == "access" and intf.access_vlan is not None and intf.access_vlan == vlan_id:
            return ("up", "up")

    for po_id, po in sw.port_channels.items():
        if not channel_is_up(state, node_id, po_id):
            continue
        if po.mode == "trunk" and (
            po.allowed_vlans is None or vlan_id in po.allowed_vlans
        ):
            return ("up", "up")

    return ("up", "down")


def _link_carries_vlan(
    state: LabSimState,
    link_a_node: str,
    link_a_port: str,
    link_b_node: str,
    link_b_port: str,
    vlan_id: int,
) -> tuple[bool, bool, bool, Optional[int], str]:
    """Evaluate an inter-switch link for VLAN forwarding.

    Returns `(up, compatible, carries_vlan, bundled_channel_id, reason)`.
    """
    sw_a = state.switches[link_a_node]
    sw_b = state.switches[link_b_node]
    intf_a = sw_a.interfaces[link_a_port]
    intf_b = sw_b.interfaces[link_b_port]

    if not intf_a.admin_up or not intf_b.admin_up:
        return False, False, False, None, "admin_down"

    st_a = member_status(state, link_a_node, link_a_port)
    st_b = member_status(state, link_b_node, link_b_port)

    # Inter-switch links forward ONLY when both ends are actively bundled `(P)` in Po.
    if st_a != "bundled" or st_b != "bundled":
        return False, False, False, None, "not_bundled"

    assert intf_a.channel_group is not None and intf_b.channel_group is not None
    src_a: PhysicalInterface | PortChannel = sw_a.port_channels[intf_a.channel_group]
    src_b: PhysicalInterface | PortChannel = sw_b.port_channels[intf_b.channel_group]
    bundled_id: Optional[int] = intf_a.channel_group

    # Port-channel must be operationally trunking on both ends to carry VLANs across switches.
    if src_a.mode != "trunk" or src_b.mode != "trunk":
        return True, False, False, bundled_id, "po_not_trunking"

    if vlan_id not in sw_a.vlans or vlan_id not in sw_b.vlans:
        return True, True, False, bundled_id, "vlan_not_active_both_ends"

    allowed_a = src_a.allowed_vlans is None or vlan_id in src_a.allowed_vlans
    allowed_b = src_b.allowed_vlans is None or vlan_id in src_b.allowed_vlans
    if not (allowed_a and allowed_b):
        return True, True, False, bundled_id, "vlan_not_allowed"

    # Native VLAN mismatch rule: untagged traffic (either side's native VLAN) is dropped.
    if src_a.native_vlan != src_b.native_vlan and vlan_id in {
        src_a.native_vlan,
        src_b.native_vlan,
    }:
        return True, True, False, bundled_id, "native_vlan_mismatch_dropped"

    return True, True, True, bundled_id, "ok"


def derive_operational_state(lab_state: LabSimState) -> OperationalState:
    """Recompute complete derived L2/L3 operational state from `lab_state`."""
    interfaces_out: dict[str, dict[str, InterfaceDerivation]] = {
        sw_id: {
            if_name: derive_interface(lab_state, sw_id, if_name)
            for if_name in sw.interfaces
        }
        for sw_id, sw in lab_state.switches.items()
    }

    port_channels_out: dict[str, dict[int, PortChannelDerivation]] = {}
    for sw_id, sw in lab_state.switches.items():
        po_map: dict[int, PortChannelDerivation] = {}
        for po_id, po in sw.port_channels.items():
            all_members = [
                name
                for name, intf in sw.interfaces.items()
                if intf.channel_group == po_id
            ]
            bundled_members = [
                name
                for name in all_members
                if member_status(lab_state, sw_id, name) == "bundled"
            ]
            po_map[po_id] = PortChannelDerivation(
                id=po_id,
                admin_up=po.admin_up,
                operational_up=po.admin_up and len(bundled_members) > 0,
                bundled_members=bundled_members,
                all_members=all_members,
                effective_mode=po.mode,
                access_vlan=po.access_vlan,
                allowed_vlans=None if po.allowed_vlans is None else list(po.allowed_vlans),
                native_vlan=po.native_vlan,
            )
        port_channels_out[sw_id] = po_map

    links_out: dict[str, LinkDerivation] = {}
    pc_vlans: dict[str, Optional[int]] = {pc_name: None for pc_name in lab_state.pcs}
    pc_links_up: dict[str, bool] = {pc_name: False for pc_name in lab_state.pcs}
    pc_attachment: dict[str, tuple[str, str]] = {}

    for link in lab_state.links:
        a_is_sw = link.a_node in lab_state.switches
        b_is_sw = link.b_node in lab_state.switches
        if a_is_sw and b_is_sw:
            up, compat, _, bundled_id, reason = _link_carries_vlan(
                lab_state, link.a_node, link.a_port, link.b_node, link.b_port, 1
            )
            sw_a = lab_state.switches[link.a_node]
            sw_b = lab_state.switches[link.b_node]
            src_a = (
                sw_a.port_channels[bundled_id]
                if bundled_id is not None
                else sw_a.interfaces[link.a_port]
            )
            src_b = (
                sw_b.port_channels[bundled_id]
                if bundled_id is not None
                else sw_b.interfaces[link.b_port]
            )
            native_mismatch = (
                src_a.mode == "trunk"
                and src_b.mode == "trunk"
                and src_a.native_vlan != src_b.native_vlan
            )
            links_out[link.id] = LinkDerivation(
                link_id=link.id,
                kind="isl",
                a_node=link.a_node,
                a_port=link.a_port,
                b_node=link.b_node,
                b_port=link.b_port,
                up=up,
                compatible=compat,
                bundled_channel_id=bundled_id,
                native_vlan_mismatch=native_mismatch,
                reason=reason,
            )
        else:
            sw_id, sw_port, pc_id = (
                (link.a_node, link.a_port, link.b_node)
                if a_is_sw
                else (link.b_node, link.b_port, link.a_node)
            )
            sw = lab_state.switches[sw_id]
            intf = sw.interfaces[sw_port]
            link_up = intf.admin_up and (intf.channel_group is None)
            pc_links_up[pc_id] = link_up
            pc_attachment[pc_id] = (sw_id, sw_port)
            # Host ports forward ONLY with explicit mode access AND explicit existing access VLAN
            if (
                link_up
                and intf.mode == "access"
                and intf.access_vlan is not None
                and intf.access_vlan in sw.vlans
            ):
                pc_vlans[pc_id] = intf.access_vlan
            links_out[link.id] = LinkDerivation(
                link_id=link.id,
                kind="pc",
                a_node=link.a_node,
                a_port=link.a_port,
                b_node=link.b_node,
                b_port=link.b_port,
                up=link_up,
                compatible=True,
                reason="ok" if link_up else "switch_port_admin_down",
            )

    svis_out: dict[str, dict[int, SviDerivation]] = {}
    for sw_id, sw in lab_state.switches.items():
        sw_svis: dict[int, SviDerivation] = {}
        for vid, svi in sw.svis.items():
            st, proto = svi_status(lab_state, sw_id, vid)
            sw_svis[vid] = SviDerivation(
                vlan_id=vid,
                admin_up=svi.admin_up,
                line_protocol_up=(proto == "up"),
                ipv4=svi.ipv4,
                prefix_len=svi.prefix_len,
                up_up=(st == "up" and proto == "up"),
            )
        svis_out[sw_id] = sw_svis

    # Collect all VLAN IDs mentioned anywhere in the lab
    all_vlans: set[int] = set()
    for sw in lab_state.switches.values():
        all_vlans.update(sw.vlans.keys())
        all_vlans.update(sw.svis.keys())

    l2_domains: dict[int, list[L2Domain]] = {}
    for vid in sorted(all_vlans):
        # Nodes in this VLAN graph are ("sw", sw_id) where vid is active on sw
        active_switches = [
            sw_id for sw_id, sw in lab_state.switches.items() if vid in sw.vlans
        ]
        if not active_switches:
            continue

        adj: dict[str, set[str]] = defaultdict(set)
        for sw_id in active_switches:
            adj[sw_id]  # ensure key exists

        for link in lab_state.links:
            if link.a_node in lab_state.switches and link.b_node in lab_state.switches:
                up, compat, carries, _, _ = _link_carries_vlan(
                    lab_state, link.a_node, link.a_port, link.b_node, link.b_port, vid
                )
                if up and compat and carries:
                    adj[link.a_node].add(link.b_node)
                    adj[link.b_node].add(link.a_node)

        # Connected components across switches for VLAN `vid`
        visited: set[str] = set()
        components: list[L2Domain] = []
        for start_sw in active_switches:
            if start_sw in visited:
                continue
            comp_switches: set[str] = set()
            q = deque([start_sw])
            visited.add(start_sw)
            while q:
                cur = q.popleft()
                comp_switches.add(cur)
                for nxt in adj[cur]:
                    if nxt not in visited:
                        visited.add(nxt)
                        q.append(nxt)

            comp_pcs = sorted(
                pc_id
                for pc_id, pc_vid in pc_vlans.items()
                if pc_vid == vid and pc_attachment.get(pc_id, ("", ""))[0] in comp_switches
            )
            comp_svis = sorted(
                (sw_id, vid)
                for sw_id in comp_switches
                if vid in svis_out[sw_id] and svis_out[sw_id][vid].up_up
            )
            comp_ports = sorted(
                (sw_id, sw_port)
                for pc_id, (sw_id, sw_port) in pc_attachment.items()
                if pc_id in comp_pcs
            )
            components.append(
                L2Domain(
                    vlan_id=vid,
                    pcs=comp_pcs,
                    svis=comp_svis,
                    switch_ports=comp_ports,
                )
            )
        l2_domains[vid] = components

    return OperationalState(
        links=links_out,
        interfaces=interfaces_out,
        port_channels=port_channels_out,
        svis=svis_out,
        pc_vlans=pc_vlans,
        pc_links_up=pc_links_up,
        l2_domains=l2_domains,
    )
