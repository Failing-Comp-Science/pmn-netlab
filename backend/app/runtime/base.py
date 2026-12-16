from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.lab import LabDefinition
from app.services.pc_commands import PcEndpointOperation, PcOperationResult

NodeStatus = Literal["booting", "running", "stopped", "error"]
ConsoleTransport = Literal["telnet", "tcp", "serial", "dev_stub", "simulator"]


class RuntimeErrorBase(Exception):
    """Base exception for lab runtime operations."""


class RuntimeConfigurationError(RuntimeErrorBase):
    """Raised when runtime driver configuration is invalid (e.g. dev_stub in prod)."""


class UnresolvedPortMappingError(RuntimeErrorBase):
    """Raised when real provisioning is attempted with unresolved logical ports."""


class RuntimeUnavailableError(RuntimeErrorBase):
    """Raised when the configured emulator runtime or appliances are unavailable."""


class LabNotFoundError(RuntimeErrorBase):
    """Raised when a requested lab ID does not exist."""


class SessionNotFoundError(RuntimeErrorBase):
    """Raised when a requested session ID does not exist."""


class SessionExpiredError(RuntimeErrorBase):
    """Raised when an operation targets an expired or terminated session."""


class SessionOwnershipError(RuntimeErrorBase):
    """Raised when an anonymous client accesses a session it does not own."""


class NodeNotFoundError(RuntimeErrorBase):
    """Raised when a requested device node does not exist in the session."""


class MaxSessionsExceededError(RuntimeErrorBase):
    """Raised when active concurrent sessions reach the configured limit."""


class AdapterExecutionError(RuntimeErrorBase):
    """Raised when the underlying emulator/runtime adapter fails."""


class ConsoleEndpoint(BaseModel):
    """Console connection target for a provisioned node."""

    node_name: str
    transport: ConsoleTransport
    host: str
    port: int
    status: NodeStatus = "running"
    is_real_emulation: bool = True


class NodeRuntimeInfo(BaseModel):
    """Runtime status and console endpoint for a single node."""

    name: str
    type: str
    status: NodeStatus = "running"
    console: ConsoleEndpoint


class ReadinessReport(BaseModel):
    """Result of checking whether the host & runtime provider are ready."""

    provider: str
    ready: bool
    is_real_emulation: bool
    missing_prerequisites: list[str] = Field(default_factory=list)
    details: Optional[str] = None


class ApplianceValidationReport(BaseModel):
    """Result of validating required Cisco switch and Lab PC appliances."""

    provider: str
    valid: bool
    unresolved_ports: list[str] = Field(default_factory=list)
    missing_appliances: list[str] = Field(default_factory=list)
    details: Optional[str] = None


class ProvisionSessionSpec(BaseModel):
    """Input specification passed to NetworkRuntimeProvider.provision_session."""

    session_id: str
    lab: LabDefinition
    timeout_seconds: int = 300


class RuntimeProvisionResult(BaseModel):
    """Structured outcome returned by provision_session and reset_session."""

    session_id: str
    lab_id: str
    provider: str
    runtime_reference: str
    is_real_emulation: bool
    nodes: dict[str, NodeRuntimeInfo] = Field(default_factory=dict)
    workdir: Optional[str] = None


class RuntimeInspectionResult(BaseModel):
    """Live runtime status returned by inspect_session."""

    runtime_reference: str
    provider: str
    exists: bool
    all_nodes_ready: bool
    nodes: dict[str, NodeRuntimeInfo] = Field(default_factory=dict)
    details: Optional[str] = None


class CleanupResult(BaseModel):
    """Result returned by destroy_session."""

    runtime_reference: Optional[str] = None
    provider: str
    destroyed: bool
    details: Optional[str] = None


class CleanupInspectionResult(BaseModel):
    """Verification result confirming whether per-session resources remain."""

    runtime_reference: str
    provider: str
    clean: bool
    remaining_resources: list[str] = Field(default_factory=list)


class NetworkRuntimeProvider(ABC):
    """Application-level runtime abstraction for Cisco switches and Lab PCs."""

    provider_name: str
    is_real_emulation: bool = True

    @abstractmethod
    async def check_host_readiness(self) -> ReadinessReport:
        """Check whether the host, hypervisor/runtime server, and driver are ready."""

    @abstractmethod
    async def validate_appliances(
        self, spec: LabDefinition
    ) -> ApplianceValidationReport:
        """Validate required appliances and logical-to-physical port mappings."""

    @abstractmethod
    async def provision_session(
        self, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        """Provision isolated switches, Lab PCs, and L2 links for one session."""

    @abstractmethod
    async def inspect_session(
        self, runtime_reference: str
    ) -> RuntimeInspectionResult:
        """Inspect current node states for an existing provisioned runtime."""

    @abstractmethod
    async def open_device_console(
        self, session_id: str, node_id: str
    ) -> ConsoleEndpoint:
        """Return the console connection endpoint for a node in this session."""

    @abstractmethod
    async def execute_pc_operation(
        self,
        session_id: str,
        node_id: str,
        operation: PcEndpointOperation,
    ) -> PcOperationResult:
        """Execute a typed operation inside an isolated Lab PC endpoint."""

    async def cancel_pc_operation(
        self,
        session_id: str,
        node_id: str,
        operation_id: str,
    ) -> bool:
        """Cancel an in-flight Lab PC operation if supported by the runtime."""
        return False

    @abstractmethod
    async def reset_session(
        self, session_id: str, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        """Restore bootstrap state for the session without extending expiry."""

    @abstractmethod
    async def destroy_session(
        self, session_id: str, runtime_reference: Optional[str]
    ) -> CleanupResult:
        """Tear down all runtime nodes and isolated links for the session."""

    @abstractmethod
    async def inspect_cleanup(
        self, runtime_reference: str
    ) -> CleanupInspectionResult:
        """Verify zero leftover runtime nodes, networks, or projects remain."""
