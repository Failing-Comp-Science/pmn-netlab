"""Serializable lab state for the fixed educational simulator.

Terminal editing context is intentionally not part of this model. Each
console connection keeps its own TerminalContext so two browsers cannot
overwrite each other's CLI mode.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

SIM_SCHEMA_VERSION = 1

InterfaceMode = Literal["access", "trunk"]
LacpMode = Literal["active", "passive"]
CliMode = Literal[
    "user",
    "priv",
    "config",
    "config_vlan",
    "config_if",
    "config_if_range",
]
InterfaceKind = Literal["physical", "port_channel", "svi"]


class PhysicalInterface(BaseModel):
    name: str
    admin_up: bool = True
    mode: Optional[InterfaceMode] = None
    access_vlan: Optional[int] = None
    allowed_vlans: Optional[list[int]] = None  # None means the default "all"
    native_vlan: int = 1
    trunk_encapsulation_dot1q: bool = False
    channel_group: Optional[int] = None
    lacp_mode: Optional[LacpMode] = None
    portfast: bool = False
    # True after an explicit switchport/encapsulation command on this interface.
    l2_customized: bool = False


class PortChannel(BaseModel):
    id: int
    admin_up: bool = True
    members: list[str] = Field(default_factory=list)
    mode: Optional[InterfaceMode] = None
    access_vlan: Optional[int] = None
    allowed_vlans: Optional[list[int]] = None
    native_vlan: int = 1
    trunk_encapsulation_dot1q: bool = False
    l2_customized: bool = False


class Svi(BaseModel):
    vlan_id: int
    ipv4: Optional[str] = None
    prefix_len: Optional[int] = None
    admin_up: bool = False


class VlanRecord(BaseModel):
    id: int
    name: str


class SwitchState(BaseModel):
    hostname: str
    vlans: dict[int, VlanRecord]
    interfaces: dict[str, PhysicalInterface]
    port_channels: dict[int, PortChannel] = Field(default_factory=dict)
    svis: dict[int, Svi] = Field(default_factory=dict)
    ip_routing: bool = False


class PcState(BaseModel):
    name: str
    ipv4: Optional[str] = None
    prefix_len: Optional[int] = None
    gateway: Optional[str] = None
    target_vlan: int
    arp_table: dict[str, str] = Field(default_factory=dict)


class SimLink(BaseModel):
    id: str
    a_node: str
    a_port: str
    b_node: str
    b_port: str


class LabObjectives(BaseModel):
    """Latched learner objective milestones set by simulated events."""

    cross_switch_ping: bool = False
    cross_switch_ping_revision: Optional[int] = None


class LabSimState(BaseModel):
    """Versioned lab snapshot. `revision` is the concurrency token."""

    schema_version: int = SIM_SCHEMA_VERSION
    revision: int = 1
    switches: dict[str, SwitchState]
    pcs: dict[str, PcState]
    links: list[SimLink]
    startup_configs: dict[str, str] = Field(default_factory=dict)
    objectives: LabObjectives = Field(default_factory=LabObjectives)

    @field_validator("schema_version")
    @classmethod
    def _supported_schema(cls, value: int) -> int:
        if value != SIM_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported simulator schema version {value}; expected {SIM_SCHEMA_VERSION}"
            )
        return value


class TerminalContext(BaseModel):
    """Per-connection CLI editing context. Never stored inside LabSimState."""

    mode: CliMode = "user"
    interfaces: list[str] = Field(default_factory=list)
    interface_kind: Optional[InterfaceKind] = None
    vlan_id: Optional[int] = None


# Authoritative simulated port map. These names are the lab's interfaces.
SW1_INTERFACES: tuple[str, ...] = (
    "FastEthernet0/1",
    "FastEthernet0/2",
    "FastEthernet0/3",
    "FastEthernet0/4",
    "FastEthernet0/5",
    "GigabitEthernet0/1",
    "GigabitEthernet0/2",
)
SW2_INTERFACES: tuple[str, ...] = (
    "FastEthernet0/1",
    "FastEthernet0/2",
    "FastEthernet0/3",
    "GigabitEthernet0/1",
    "GigabitEthernet0/2",
)

PC_TABLE: tuple[tuple[str, str, str, int], ...] = (
    ("PC1", "192.168.10.11", "192.168.10.1", 10),
    ("PC2", "192.168.10.12", "192.168.10.1", 10),
    ("PC3", "192.168.10.13", "192.168.10.1", 10),
    ("PC4", "192.168.20.14", "192.168.20.1", 20),
    ("PC5", "192.168.20.15", "192.168.20.1", 20),
    ("PC6", "192.168.20.16", "192.168.20.1", 20),
    ("PC7", "192.168.20.17", "192.168.20.1", 20),
    ("PC8", "192.168.20.18", "192.168.20.1", 20),
)


def _blank_switch(hostname: str, interfaces: tuple[str, ...]) -> SwitchState:
    """Only VLAN 1 exists; ports start unconfigured (no mode/access VLAN, no EtherChannel), routing off."""
    return SwitchState(
        hostname=hostname,
        vlans={1: VlanRecord(id=1, name="default")},
        interfaces={
            name: PhysicalInterface(name=name) for name in interfaces
        },
    )


def initial_lab_state() -> LabSimState:
    """Fixed lab initial state. No reference solution is preloaded."""
    links = [
        SimLink(id="link-sw1-pc1", a_node="SW1", a_port="FastEthernet0/1", b_node="PC1", b_port="nic0"),
        SimLink(id="link-sw1-pc2", a_node="SW1", a_port="FastEthernet0/2", b_node="PC2", b_port="nic0"),
        SimLink(id="link-sw1-pc3", a_node="SW1", a_port="FastEthernet0/3", b_node="PC3", b_port="nic0"),
        SimLink(id="link-sw1-pc7", a_node="SW1", a_port="FastEthernet0/4", b_node="PC7", b_port="nic0"),
        SimLink(id="link-sw1-pc8", a_node="SW1", a_port="FastEthernet0/5", b_node="PC8", b_port="nic0"),
        SimLink(id="link-sw2-pc4", a_node="SW2", a_port="FastEthernet0/1", b_node="PC4", b_port="nic0"),
        SimLink(id="link-sw2-pc5", a_node="SW2", a_port="FastEthernet0/2", b_node="PC5", b_port="nic0"),
        SimLink(id="link-sw2-pc6", a_node="SW2", a_port="FastEthernet0/3", b_node="PC6", b_port="nic0"),
        SimLink(
            id="link-uplink-a",
            a_node="SW1",
            a_port="GigabitEthernet0/1",
            b_node="SW2",
            b_port="GigabitEthernet0/1",
        ),
        SimLink(
            id="link-uplink-b",
            a_node="SW1",
            a_port="GigabitEthernet0/2",
            b_node="SW2",
            b_port="GigabitEthernet0/2",
        ),
    ]
    pcs = {
        name: PcState(
            name=name,
            ipv4=ip,
            prefix_len=24,
            gateway=gateway,
            target_vlan=vlan,
        )
        for name, ip, gateway, vlan in PC_TABLE
    }
    return LabSimState(
        switches={
            "SW1": _blank_switch("SW1", SW1_INTERFACES),
            "SW2": _blank_switch("SW2", SW2_INTERFACES),
        },
        pcs=pcs,
        links=links,
    )


def dump_state(state: LabSimState) -> str:
    return state.model_dump_json()


def load_state(payload: str) -> LabSimState:
    return LabSimState.model_validate_json(payload)
