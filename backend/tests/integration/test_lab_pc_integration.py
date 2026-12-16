from __future__ import annotations

import asyncio
import ipaddress
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from app.runtime.pc_transport import SubprocessEndpointTransport
from app.services.pc_commands import parse_pc_command

RUN_INTEGRATION = os.environ.get("NETLAB_RUN_LAB_PC_INTEGRATION") == "1"
IMAGE_TAG = os.environ.get("NETLAB_LAB_PC_IMAGE", "netlab-lab-pc:0.1.0")
TEST_CIDR = os.environ.get("NETLAB_TEST_CIDR", "192.0.2.0/24")


def _docker_available() -> tuple[bool, str]:
    if not RUN_INTEGRATION:
        return False, "Set NETLAB_RUN_LAB_PC_INTEGRATION=1 to run Docker integration harness"
    if shutil.which("docker") is None:
        return False, "docker CLI not installed on this host"
    res = subprocess.run(
        ["docker", "info"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    if res.returncode != 0:
        return False, f"docker daemon unavailable: {res.stderr.strip()}"
    return True, ""


def _run_docker(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )


@pytest.mark.integration
@pytest.mark.anyio
async def test_real_lab_pc_endpoints_end_to_end() -> None:
    """
    Opt-in real container harness for netlab-lab-pc.

    Connects two isolated netlab-lab-pc containers over a temporary internal-only
    Docker test bridge (never connected to LAN/internet and not a production lab).
    """
    ok, reason = _docker_available()
    if not ok:
        pytest.skip(reason)

    net = ipaddress.IPv4Network(TEST_CIDR, strict=False)
    hosts = list(net.hosts())
    ip_gw = str(hosts[0])  # e.g. 192.0.2.1
    ip_a = str(hosts[10])  # e.g. 192.0.2.11
    ip_b = str(hosts[11])  # e.g. 192.0.2.12
    ip_unused = str(hosts[98])  # e.g. 192.0.2.99

    suffix = uuid.uuid4().hex[:8]
    net_name = f"netlab-pc-test-{suffix}"
    cname_a = f"netlab-pc-a-{suffix}"
    cname_b = f"netlab-pc-b-{suffix}"

    # Build image if not present
    inspect_img = subprocess.run(
        ["docker", "image", "inspect", IMAGE_TAG],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if inspect_img.returncode != 0:
        lab_pc_dir = Path(__file__).resolve().parents[3] / "runtime" / "lab-pc"
        _run_docker(["build", "-t", IMAGE_TAG, str(lab_pc_dir)])

    transport = SubprocessEndpointTransport(
        lambda cname: ["docker", "exec", "-i", cname, "/usr/local/bin/netlab-pc-ctl", "exec"]
    )

    try:
        # Internal-only isolated bridge (no default gateway to LAN/WAN)
        _run_docker(
            [
                "network",
                "create",
                "--driver",
                "bridge",
                "--internal",
                "--subnet",
                str(net),
                net_name,
            ]
        )

        for cname, node_id, ip_val in [
            (cname_a, "PC-A", ip_a),
            (cname_b, "PC-B", ip_b),
        ]:
            _run_docker(
                [
                    "run",
                    "-d",
                    "--name",
                    cname,
                    "--network",
                    net_name,
                    "--cap-drop=ALL",
                    "--cap-add=NET_ADMIN",
                    "--cap-add=NET_RAW",
                    "-e",
                    f"NETLAB_PC_NODE_ID={node_id}",
                    "-e",
                    "NETLAB_PC_INTERFACE=eth0",
                    "-e",
                    f"NETLAB_PC_IP_CIDR={ip_val}/{net.prefixlen}",
                    "-e",
                    f"NETLAB_PC_GATEWAY={ip_gw}",
                    "-e",
                    f"NETLAB_PC_PERMITTED_CIDRS={net}",
                    IMAGE_TAG,
                ]
            )

        await asyncio.sleep(0.5)

        # 1. Each endpoint reports its own actual address and MAC
        info_a = await transport.execute(cname_a, parse_pc_command("ipconfig /all"))
        info_b = await transport.execute(cname_b, parse_pc_command("ipconfig /all"))
        assert info_a.success and info_a.ip_address == ip_a and info_a.mac_address
        assert info_b.success and info_b.ip_address == ip_b and info_b.mac_address
        assert info_a.mac_address != info_b.mac_address

        # 2 & 3. A pings B and B pings A with real packet statistics
        ping_ab = await transport.execute(
            cname_a, parse_pc_command(f"ping {ip_b} -n 2", permitted_cidrs=[str(net)])
        )
        assert ping_ab.success is True
        assert ping_ab.ping_stats is not None
        assert ping_ab.ping_stats.transmitted == 2
        assert ping_ab.ping_stats.received == 2

        ping_ba = await transport.execute(
            cname_b, parse_pc_command(f"ping {ip_a} -n 2", permitted_cidrs=[str(net)])
        )
        assert ping_ba.success is True
        assert ping_ba.ping_stats is not None
        assert ping_ba.ping_stats.received == 2

        # 4. Unused permitted test address produces a real failure
        ping_unused = await transport.execute(
            cname_a, parse_pc_command(f"ping {ip_unused} -n 2", permitted_cidrs=[str(net)])
        )
        assert ping_unused.success is False
        assert ping_unused.ping_stats is not None
        assert ping_unused.ping_stats.received == 0

        # 5. Link-down on B causes A's ping to fail
        _run_docker(["exec", cname_b, "ip", "link", "set", "dev", "eth0", "down"])
        ping_down = await transport.execute(
            cname_a, parse_pc_command(f"ping {ip_b} -n 2", permitted_cidrs=[str(net)])
        )
        assert ping_down.success is False
        assert ping_down.ping_stats is not None
        assert ping_down.ping_stats.received == 0

        # 6. Restoring B's link restores connectivity
        _run_docker(["exec", cname_b, "ip", "link", "set", "dev", "eth0", "up"])
        # Reapply B's IP/route after link flap
        await transport.execute(cname_b, parse_pc_command("refresh"))
        ping_restored = await transport.execute(
            cname_a, parse_pc_command(f"ping {ip_b} -n 2", permitted_cidrs=[str(net)])
        )
        assert ping_restored.success is True

        # 7 & 8. Refresh restores deliberately altered static config and is idempotent
        _run_docker(["exec", cname_a, "ip", "addr", "flush", "dev", "eth0"])
        ref1 = await transport.execute(cname_a, parse_pc_command("refresh"))
        ref2 = await transport.execute(cname_a, parse_pc_command("refresh"))
        assert ref1.success and ref2.success
        info_a_after = await transport.execute(cname_a, parse_pc_command("ipconfig"))
        assert info_a_after.ip_address == ip_a
        assert info_a_after.gateway == ip_gw

        # 9. Static /renew does not alter the address
        renew = await transport.execute(cname_a, parse_pc_command("ipconfig /renew"))
        assert renew.success and renew.ip_address == ip_a

        # 10. Timeout cleans up ping process inside endpoint
        op_timed = parse_pc_command(f"ping {ip_unused} -n 5", permitted_cidrs=[str(net)])
        op_timed.timeout_seconds = 0.5
        timed_res = await transport.execute(cname_a, op_timed, timeout_seconds=0.8)
        assert timed_res.success is False
        pgrep = subprocess.run(
            ["docker", "exec", cname_a, "pgrep", "-x", "ping"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert pgrep.returncode != 0  # Zero lingering ping processes
    finally:
        for cname in (cname_a, cname_b):
            subprocess.run(
                ["docker", "rm", "-f", cname],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        subprocess.run(
            ["docker", "network", "rm", net_name],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
