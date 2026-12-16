from __future__ import annotations

import ipaddress
import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

NodeType = Literal[
    "iosvl2",
    "iosv",
    "cisco_switch",
    "switch",
    "router",
    "firewall",
    "lab_pc",
    "vpcs",
    "server",
]

GroupColor = Literal["blue", "green", "slate", "amber"]
RegexFlagName = Literal["IGNORECASE", "MULTILINE", "DOTALL"]

SWITCH_NODE_TYPES = frozenset({"iosvl2", "cisco_switch", "switch"})
PC_NODE_TYPES = frozenset({"lab_pc", "vpcs"})


def is_switch_node_type(node_type: str) -> bool:
    return node_type in SWITCH_NODE_TYPES


def is_pc_node_type(node_type: str) -> bool:
    return node_type in PC_NODE_TYPES


class LabMetadata(BaseModel):
    """Descriptive metadata for a lab definition."""

    id: str = Field(..., min_length=1, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    title: str = Field(..., min_length=1)
    category: str = Field(default="network", min_length=1)
    course: str = Field(default="ccna-200-301", min_length=1)
    difficulty: Literal["beginner", "intermediate", "advanced"] = "intermediate"
    estimated_minutes: int = Field(default=60, ge=1, le=480)
    objective: str = Field(..., min_length=1)
    key_term: Optional[str] = None
    key_term_tooltip: Optional[str] = None
    figure_caption: Optional[str] = None
    scenario_description: Optional[str] = None
    hints: list[str] = Field(default_factory=list)


class LabSolution(BaseModel):
    """Internal reference solution notes (never exposed by public lab APIs)."""

    summary: Optional[str] = None
    configs: dict[str, str] = Field(default_factory=dict)
    explanations: dict[str, str] = Field(default_factory=dict)
    verification: Optional[str] = None
    verification_explanation: Optional[str] = None


class FlagReleaseConfig(BaseModel):
    """Flag release trigger policy configured per lab."""

    mode: Literal["cross_switch_same_vlan_ping", "all_tasks"] = (
        "cross_switch_same_vlan_ping"
    )
    require_all_tasks: bool = False


class TopologyGroup(BaseModel):
    """Visual grouping box (e.g. VLAN 10 / VLAN 20) for topology diagrams."""

    id: str = Field(..., min_length=1)
    label: str = Field(..., min_length=1)
    color: GroupColor = "slate"
    nodes: list[str] = Field(default_factory=list)


class PcAddressing(BaseModel):
    """Static IPv4 configuration assigned to a Lab PC endpoint."""

    ip: str = Field(..., min_length=1)
    prefix_len: int = Field(default=24, ge=1, le=30)
    gateway: str = Field(..., min_length=1)
    target_vlan: int = Field(..., ge=1, le=4094)

    @model_validator(mode="after")
    def validate_ip_and_gateway_subnet(self) -> PcAddressing:
        try:
            ip_addr = ipaddress.IPv4Address(self.ip)
        except ValueError as exc:
            raise ValueError(f"Invalid IPv4 address {self.ip!r}: {exc}") from exc

        try:
            gw_addr = ipaddress.IPv4Address(self.gateway)
        except ValueError as exc:
            raise ValueError(f"Invalid gateway IPv4 {self.gateway!r}: {exc}") from exc

        network = ipaddress.IPv4Network(
            f"{self.ip}/{self.prefix_len}", strict=False
        )
        if ip_addr == network.network_address or ip_addr == network.broadcast_address:
            raise ValueError(
                f"PC IP {self.ip} cannot be network or broadcast address of {network}"
            )
        if gw_addr not in network:
            raise ValueError(
                f"Gateway {self.gateway} is not in subnet {network} for PC IP {self.ip}"
            )
        if gw_addr == ip_addr:
            raise ValueError(
                f"Gateway {self.gateway} cannot equal PC IP {self.ip}"
            )
        return self

    def netmask(self) -> str:
        return str(ipaddress.IPv4Network(f"0.0.0.0/{self.prefix_len}").netmask)


class LabNode(BaseModel):
    """Emulated device node in a lab topology."""

    name: str = Field(..., min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    type: NodeType
    image: str = Field(..., min_length=1)
    role: Optional[str] = None
    group: Optional[str] = None
    logical_ports: list[str] = Field(default_factory=list)
    addressing: Optional[PcAddressing] = None
    x: Optional[float] = None
    y: Optional[float] = None


class LinkEndpoint(BaseModel):
    """One side of a point-to-point network link using logical port names."""

    node: str = Field(..., min_length=1)
    port: Optional[str] = Field(default=None, min_length=1)
    interface: Optional[str] = Field(default=None, min_length=1)
    display_label: Optional[str] = None

    @model_validator(mode="after")
    def ensure_port_present(self) -> LinkEndpoint:
        if not self.port and self.interface:
            self.port = self.interface
        if not self.port:
            raise ValueError("LinkEndpoint must specify 'port'")
        return self

    @property
    def effective_label(self) -> str:
        return self.display_label or self.interface or self.port or ""


class LabLink(BaseModel):
    """Point-to-point link between two node logical ports."""

    id: Optional[str] = None
    endpoints: tuple[LinkEndpoint, LinkEndpoint]
    port_channel: Optional[str] = None
    label: Optional[str] = None

    @model_validator(mode="after")
    def validate_distinct_endpoints(self) -> LabLink:
        a, b = self.endpoints
        if a.node == b.node:
            raise ValueError(
                f"Self-link not allowed: {a.node}:{a.port} -> {b.node}:{b.port}"
            )
        return self


class TargetVlan(BaseModel):
    id: int = Field(..., ge=1, le=4094)
    name: str = Field(..., min_length=1)


class TargetEtherChannel(BaseModel):
    id: int = Field(..., ge=1, le=64)
    protocol: Literal["LACP"] = "LACP"
    mode: Literal["active", "passive"] = "active"
    members: list[str] = Field(default_factory=list)
    allowed_vlans: list[int] = Field(default_factory=list)


class TargetSvi(BaseModel):
    vlan: int = Field(..., ge=1, le=4094)
    ip: str = Field(..., min_length=1)
    prefix_len: int = Field(default=24, ge=1, le=30)

    @field_validator("ip")
    @classmethod
    def validate_svi_ip(cls, value: str) -> str:
        try:
            ipaddress.IPv4Address(value)
        except ValueError as exc:
            raise ValueError(f"Invalid SVI IPv4 {value!r}: {exc}") from exc
        return value


class TargetRouting(BaseModel):
    router_node: str = Field(..., min_length=1)
    ip_routing: bool = True
    svis: list[TargetSvi] = Field(default_factory=list)


class LabTargets(BaseModel):
    """Declarative target network goals for verification (separate from bootstrap)."""

    vlans: list[TargetVlan] = Field(default_factory=list)
    access_ports: dict[str, int] = Field(default_factory=dict)
    etherchannel: Optional[TargetEtherChannel] = None
    routing: Optional[TargetRouting] = None


class TaskCheck(BaseModel):
    """Verification command and expected match rule run against a node."""

    device: str = Field(..., min_length=1)
    command: str = Field(..., min_length=1)
    regex: Optional[str] = None
    expected: Optional[str] = None
    flags: list[RegexFlagName] = Field(default_factory=lambda: ["MULTILINE"])

    @field_validator("regex")
    @classmethod
    def validate_regex_compiles(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"Invalid regex pattern {value!r}: {exc}") from exc
        return value

    @model_validator(mode="after")
    def validate_match_rule(self) -> TaskCheck:
        if not self.regex and not self.expected:
            raise ValueError(
                "TaskCheck must specify at least one of 'regex' or 'expected'"
            )
        return self


class LabTask(BaseModel):
    """Ordered lab task displayed in the checklist and verified by checks."""

    id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    description: Optional[str] = None
    checks: list[TaskCheck] = Field(..., min_length=1)


class FlagConfig(BaseModel):
    """Per-session HMAC flag template configuration."""

    template: str = Field(..., min_length=1)
    hmac_length: int = Field(default=12, ge=8, le=64)

    @field_validator("template")
    @classmethod
    def validate_hmac_placeholder(cls, value: str) -> str:
        if "{hmac}" not in value:
            raise ValueError("Flag template must contain '{hmac}' placeholder")
        return value

    def rendered_length(self) -> int:
        sample = self.template.replace("{hmac}", "0" * self.hmac_length)
        return len(sample)

    def placeholder_pattern(self) -> str:
        sample = self.template.replace("{hmac}", "_" * self.hmac_length)
        return re.sub(r"[A-Za-z0-9]", "_", sample)


class LabDefinition(BaseModel):
    """Root validated schema for a lab YAML file."""

    schema_version: int = Field(default=2, ge=1)
    metadata: LabMetadata
    active_duration_seconds: int = Field(default=3600, ge=60, le=14400)
    provisioning_timeout_seconds: int = Field(default=300, ge=30, le=1800)
    expected_inter_switch_links: Optional[int] = Field(default=None, ge=0)
    groups: list[TopologyGroup] = Field(default_factory=list)
    nodes: list[LabNode] = Field(..., min_length=1)
    links: list[LabLink] = Field(default_factory=list)
    runtime_port_mappings: dict[str, dict[str, str]] = Field(default_factory=dict)
    bootstrap_configs: dict[str, str] = Field(default_factory=dict)
    startup_configs: dict[str, str] = Field(default_factory=dict)
    targets: Optional[LabTargets] = None
    tasks: list[LabTask] = Field(..., min_length=1)
    flag: FlagConfig
    flag_release: FlagReleaseConfig = Field(default_factory=FlagReleaseConfig)
    solution: Optional[LabSolution] = None

    def unresolved_runtime_ports(self) -> list[str]:
        """Return '<node>.<port>' entries referenced in links lacking a verified appliance mapping."""
        unresolved: list[str] = []
        for link in self.links:
            for ep in link.endpoints:
                assert ep.port is not None
                node_map = self.runtime_port_mappings.get(ep.node, {})
                mapped = node_map.get(ep.port)
                if not mapped or not mapped.strip():
                    unresolved.append(f"{ep.node}.{ep.port}")
        return unresolved

    @model_validator(mode="after")
    def validate_cross_references(self) -> LabDefinition:
        node_map: dict[str, LabNode] = {}
        seen_pc_ips: dict[str, str] = {}

        for node in self.nodes:
            if node.name in node_map:
                raise ValueError(f"Duplicate node name: {node.name!r}")
            node_map[node.name] = node

            if len(node.logical_ports) != len(set(node.logical_ports)):
                raise ValueError(
                    f"Node {node.name!r} has duplicate logical_ports"
                )

            if is_pc_node_type(node.type) and node.addressing is not None:
                ip = node.addressing.ip
                if ip in seen_pc_ips:
                    raise ValueError(
                        f"Duplicate PC IP {ip!r} on {node.name!r} and {seen_pc_ips[ip]!r}"
                    )
                seen_pc_ips[ip] = node.name

        group_ids: set[str] = set()
        for group in self.groups:
            if group.id in group_ids:
                raise ValueError(f"Duplicate group id: {group.id!r}")
            group_ids.add(group.id)
            for member in group.nodes:
                if member not in node_map:
                    raise ValueError(
                        f"Group {group.id!r} references unknown node {member!r}"
                    )

        for node in self.nodes:
            if node.group is not None and node.group not in group_ids:
                raise ValueError(
                    f"Node {node.name!r} references unknown group {node.group!r}"
                )

        used_ports: set[tuple[str, str]] = set()
        inter_switch_link_count = 0

        for idx, link in enumerate(self.links):
            ep_a, ep_b = link.endpoints
            for ep in (ep_a, ep_b):
                if ep.node not in node_map:
                    raise ValueError(
                        f"Link[{idx}] references unknown node {ep.node!r}"
                    )
                target_node = node_map[ep.node]
                assert ep.port is not None
                if target_node.logical_ports and ep.port not in target_node.logical_ports:
                    raise ValueError(
                        f"Link[{idx}] references undeclared port {ep.port!r} on node {ep.node!r}"
                    )
                port_key = (ep.node, ep.port)
                if port_key in used_ports:
                    raise ValueError(
                        f"Port {ep.node}.{ep.port} is reused by multiple links"
                    )
                used_ports.add(port_key)

            if is_switch_node_type(node_map[ep_a.node].type) and is_switch_node_type(
                node_map[ep_b.node].type
            ):
                inter_switch_link_count += 1

        if (
            self.expected_inter_switch_links is not None
            and inter_switch_link_count != self.expected_inter_switch_links
        ):
            raise ValueError(
                f"Expected {self.expected_inter_switch_links} inter-switch links, found {inter_switch_link_count}"
            )

        for cfg_map_name, cfg_map in (
            ("bootstrap_configs", self.bootstrap_configs),
            ("startup_configs", self.startup_configs),
        ):
            for device_name in cfg_map:
                if device_name not in node_map:
                    raise ValueError(
                        f"{cfg_map_name} references unknown node {device_name!r}"
                    )

        if self.targets is not None:
            vlan_ids = {v.id for v in self.targets.vlans}
            for port_ref, vid in self.targets.access_ports.items():
                if "." not in port_ref:
                    raise ValueError(
                        f"Target access port {port_ref!r} must use '<node>.<port>' format"
                    )
                n_name, p_name = port_ref.split(".", 1)
                if n_name not in node_map:
                    raise ValueError(
                        f"Target access port {port_ref!r} references unknown node"
                    )
                if (
                    node_map[n_name].logical_ports
                    and p_name not in node_map[n_name].logical_ports
                ):
                    raise ValueError(
                        f"Target access port {port_ref!r} references undeclared port"
                    )
                if vlan_ids and vid not in vlan_ids:
                    raise ValueError(
                        f"Target access port {port_ref!r} references unknown VLAN {vid}"
                    )

            if self.targets.etherchannel is not None:
                for port_ref in self.targets.etherchannel.members:
                    if "." not in port_ref:
                        raise ValueError(
                            f"Target EtherChannel member {port_ref!r} must use '<node>.<port>'"
                        )
                    n_name, p_name = port_ref.split(".", 1)
                    if n_name not in node_map:
                        raise ValueError(
                            f"Target EtherChannel member {port_ref!r} references unknown node"
                        )
                    if (
                        node_map[n_name].logical_ports
                        and p_name not in node_map[n_name].logical_ports
                    ):
                        raise ValueError(
                            f"Target EtherChannel member {port_ref!r} references undeclared port"
                        )

            if self.targets.routing is not None:
                r_node = self.targets.routing.router_node
                if r_node not in node_map:
                    raise ValueError(
                        f"Target routing router_node {r_node!r} references unknown node"
                    )
                for svi in self.targets.routing.svis:
                    if vlan_ids and svi.vlan not in vlan_ids:
                        raise ValueError(
                            f"Target SVI VLAN {svi.vlan} is not in targets.vlans"
                        )

        task_ids: set[str] = set()
        for task in self.tasks:
            if task.id in task_ids:
                raise ValueError(f"Duplicate task id: {task.id!r}")
            task_ids.add(task.id)
            for check in task.checks:
                if check.device not in node_map:
                    raise ValueError(
                        f"Task {task.id!r} check references unknown device {check.device!r}"
                    )

        if self.solution is not None:
            for device_name in self.solution.configs:
                if device_name not in node_map:
                    raise ValueError(
                        f"Solution configs reference unknown node {device_name!r}"
                    )
            for device_name in self.solution.explanations:
                if device_name not in node_map:
                    raise ValueError(
                        f"Solution explanations reference unknown node {device_name!r}"
                    )

        return self


class LabSummary(BaseModel):
    """Public summary returned by GET /api/labs."""

    id: str
    title: str
    category: str
    course: str
    difficulty: Literal["beginner", "intermediate", "advanced"]
    estimated_minutes: int
    objective: str
    node_count: int
    task_count: int
    active_duration_seconds: int = 3600


class LabTaskPublic(BaseModel):
    """Public task view without internal checker regexes."""

    id: str
    title: str
    description: Optional[str] = None
    check_count: int


class LinkEndpointPublic(BaseModel):
    """Public endpoint view for UI diagram rendering."""

    node: str
    port: str
    interface: str


class LabLinkPublic(BaseModel):
    id: Optional[str] = None
    endpoints: tuple[LinkEndpointPublic, LinkEndpointPublic]
    port_channel: Optional[str] = None
    label: Optional[str] = None


class TargetSviPublic(BaseModel):
    """Public SVI target reference for displaying planned gateway addresses."""

    device: str
    vlan: int
    ip: str
    prefix_len: int


class LabDetail(BaseModel):
    """Public lab detail returned by GET /api/labs/{id} (never includes solution)."""

    schema_version: int
    metadata: LabMetadata
    active_duration_seconds: int
    groups: list[TopologyGroup]
    nodes: list[LabNode]
    links: list[LabLinkPublic]
    target_svis: list[TargetSviPublic] = Field(default_factory=list)
    tasks: list[LabTaskPublic]
    flag_length: int
    flag_placeholder: str

    @classmethod
    def from_definition(cls, lab: LabDefinition) -> LabDetail:
        public_links = [
            LabLinkPublic(
                id=link.id,
                endpoints=(
                    LinkEndpointPublic(
                        node=link.endpoints[0].node,
                        port=link.endpoints[0].port or "",
                        interface=link.endpoints[0].effective_label,
                    ),
                    LinkEndpointPublic(
                        node=link.endpoints[1].node,
                        port=link.endpoints[1].port or "",
                        interface=link.endpoints[1].effective_label,
                    ),
                ),
                port_channel=link.port_channel,
                label=link.label,
            )
            for link in lab.links
        ]
        target_svis: list[TargetSviPublic] = []
        if lab.targets is not None and lab.targets.routing is not None:
            r_node = lab.targets.routing.router_node
            for svi in lab.targets.routing.svis:
                target_svis.append(
                    TargetSviPublic(
                        device=r_node,
                        vlan=svi.vlan,
                        ip=svi.ip,
                        prefix_len=svi.prefix_len,
                    )
                )
        return cls(
            schema_version=lab.schema_version,
            metadata=lab.metadata,
            active_duration_seconds=lab.active_duration_seconds,
            groups=lab.groups,
            nodes=lab.nodes,
            links=public_links,
            target_svis=target_svis,
            tasks=[
                LabTaskPublic(
                    id=task.id,
                    title=task.title,
                    description=task.description,
                    check_count=len(task.checks),
                )
                for task in lab.tasks
            ],
            flag_length=lab.flag.rendered_length(),
            flag_placeholder=lab.flag.placeholder_pattern(),
        )
