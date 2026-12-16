from __future__ import annotations

from typing import Optional

from app.runtime.base import (
    ApplianceValidationReport,
    CleanupInspectionResult,
    CleanupResult,
    ConsoleEndpoint,
    NetworkRuntimeProvider,
    ProvisionSessionSpec,
    ReadinessReport,
    RuntimeInspectionResult,
    RuntimeProvisionResult,
    RuntimeUnavailableError,
    UnresolvedPortMappingError,
)
from app.schemas.lab import LabDefinition
from app.services.pc_commands import PcEndpointOperation, PcOperationResult


class BaseRealRuntimeAdapter(NetworkRuntimeProvider):
    """Shared validation and port-mapping guard for real Cisco runtime providers."""

    is_real_emulation = True

    def _ensure_resolved_ports(self, lab: LabDefinition) -> None:
        unresolved = lab.unresolved_runtime_ports()
        if unresolved:
            raise UnresolvedPortMappingError(
                "Cannot provision real topology with unresolved runtime port mappings: "
                + ", ".join(unresolved)
            )

    async def validate_appliances(
        self, spec: LabDefinition
    ) -> ApplianceValidationReport:
        unresolved = spec.unresolved_runtime_ports()
        readiness = await self.check_host_readiness()
        return ApplianceValidationReport(
            provider=self.provider_name,
            valid=readiness.ready and len(unresolved) == 0,
            unresolved_ports=unresolved,
            missing_appliances=readiness.missing_prerequisites,
            details=readiness.details,
        )


class CmlRuntimeAdapter(BaseRealRuntimeAdapter):
    """Cisco Modeling Labs (CML) runtime provider (pending host/license setup)."""

    provider_name = "cml"

    async def check_host_readiness(self) -> ReadinessReport:
        return ReadinessReport(
            provider=self.provider_name,
            ready=False,
            is_real_emulation=True,
            missing_prerequisites=[
                "CML controller URL and service credentials not configured",
                "Verified CML Cisco L2 switch appliance definition required",
            ],
            details="CML runtime integration is ready for Milestone 2/3 once prerequisites are supplied.",
        )

    async def provision_session(
        self, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        self._ensure_resolved_ports(spec.lab)
        raise RuntimeUnavailableError(
            "CML controller is not configured on this host."
        )

    async def inspect_session(
        self, runtime_reference: str
    ) -> RuntimeInspectionResult:
        raise RuntimeUnavailableError("CML controller is not configured on this host.")

    async def open_device_console(
        self, session_id: str, node_id: str
    ) -> ConsoleEndpoint:
        raise RuntimeUnavailableError("CML controller is not configured on this host.")

    async def execute_pc_operation(
        self,
        session_id: str,
        node_id: str,
        operation: PcEndpointOperation,
    ) -> PcOperationResult:
        raise RuntimeUnavailableError("CML controller is not configured on this host.")

    async def reset_session(
        self, session_id: str, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        self._ensure_resolved_ports(spec.lab)
        raise RuntimeUnavailableError("CML controller is not configured on this host.")

    async def destroy_session(
        self, session_id: str, runtime_reference: Optional[str]
    ) -> CleanupResult:
        return CleanupResult(
            runtime_reference=runtime_reference,
            provider=self.provider_name,
            destroyed=True,
            details="No CML project provisioned.",
        )

    async def inspect_cleanup(
        self, runtime_reference: str
    ) -> CleanupInspectionResult:
        return CleanupInspectionResult(
            runtime_reference=runtime_reference,
            provider=self.provider_name,
            clean=True,
        )


class Gns3RuntimeAdapter(BaseRealRuntimeAdapter):
    """GNS3 server runtime provider (pending licensed appliance verification)."""

    provider_name = "gns3"

    async def check_host_readiness(self) -> ReadinessReport:
        return ReadinessReport(
            provider=self.provider_name,
            ready=False,
            is_real_emulation=True,
            missing_prerequisites=[
                "GNS3 server endpoint and licensed Cisco switch template not configured",
                "Linux host KVM (/dev/kvm) verification required",
            ],
            details="GNS3 runtime integration is ready for Milestone 2/3 once prerequisites are supplied.",
        )

    async def provision_session(
        self, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        self._ensure_resolved_ports(spec.lab)
        raise RuntimeUnavailableError(
            "GNS3 server is not configured on this host."
        )

    async def inspect_session(
        self, runtime_reference: str
    ) -> RuntimeInspectionResult:
        raise RuntimeUnavailableError("GNS3 server is not configured on this host.")

    async def open_device_console(
        self, session_id: str, node_id: str
    ) -> ConsoleEndpoint:
        raise RuntimeUnavailableError("GNS3 server is not configured on this host.")

    async def execute_pc_operation(
        self,
        session_id: str,
        node_id: str,
        operation: PcEndpointOperation,
    ) -> PcOperationResult:
        raise RuntimeUnavailableError("GNS3 server is not configured on this host.")

    async def reset_session(
        self, session_id: str, spec: ProvisionSessionSpec
    ) -> RuntimeProvisionResult:
        self._ensure_resolved_ports(spec.lab)
        raise RuntimeUnavailableError("GNS3 server is not configured on this host.")

    async def destroy_session(
        self, session_id: str, runtime_reference: Optional[str]
    ) -> CleanupResult:
        return CleanupResult(
            runtime_reference=runtime_reference,
            provider=self.provider_name,
            destroyed=True,
            details="No GNS3 project provisioned.",
        )

    async def inspect_cleanup(
        self, runtime_reference: str
    ) -> CleanupInspectionResult:
        return CleanupInspectionResult(
            runtime_reference=runtime_reference,
            provider=self.provider_name,
            clean=True,
        )
