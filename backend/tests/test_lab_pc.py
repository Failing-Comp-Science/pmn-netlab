from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

from app.runtime.pc_transport import SubprocessEndpointTransport
from app.services.pc_commands import (
    PcOperationResult,
    PingStats,
    format_pc_output,
    parse_pc_command,
)

# Load runtime/lab-pc/netlab_pc_agent.py for unit testing without Docker
_AGENT_PATH = (
    Path(__file__).resolve().parents[2] / "runtime" / "lab-pc" / "netlab_pc_agent.py"
)
_SPEC = importlib.util.spec_from_file_location("netlab_pc_agent", _AGENT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
pc_agent = importlib.util.module_from_spec(_SPEC)
sys.modules["netlab_pc_agent"] = pc_agent
_SPEC.loader.exec_module(pc_agent)


# ---------------------------------------------------------------------------
# 1. Command Parsing, Case/Whitespace, Validation & Injection Rejection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected_kind"),
    [
        ("help", "help"),
        ("  HELP  ", "help"),
        ("ipconfig", "ipconfig"),
        ("  IPConfig  ", "ipconfig"),
        ("ipconfig /all", "ipconfig_all"),
        ("  IPCONFIG   /ALL ", "ipconfig_all"),
        ("ifconfig", "ifconfig"),
        ("arp -a", "arp"),
        ("  ARP   -A ", "arp"),
        ("route print", "route_print"),
        ("  Route   Print ", "route_print"),
        ("refresh", "refresh"),
        ("ipconfig /renew", "ipconfig_renew"),
        ("cls", "clear"),
        ("CLEAR", "clear"),
    ],
)
def test_supported_command_parsing_case_and_whitespace(
    raw: str, expected_kind: str
) -> None:
    op = parse_pc_command(raw)
    assert op.kind == expected_kind
    assert op.parse_error is None


def test_ping_parsing_defaults_and_bounded_count() -> None:
    op_default = parse_pc_command("ping 192.168.20.14")
    assert op_default.kind == "ping"
    assert op_default.target_ip == "192.168.20.14"
    assert op_default.count == 4
    assert 2.0 <= op_default.timeout_seconds <= 15.0

    op_custom = parse_pc_command("  PING  192.168.10.12   -N   2 ")
    assert op_custom.kind == "ping"
    assert op_custom.target_ip == "192.168.10.12"
    assert op_custom.count == 2

    op_prefix_flag = parse_pc_command("ping -n 10 192.168.10.1")
    assert op_prefix_flag.kind == "ping"
    assert op_prefix_flag.count == 10


@pytest.mark.parametrize(
    "bad_cmd",
    [
        "ping",
        "ping google.com",
        "ping 999.1.1.1",
        "ping 224.0.0.1",
        "ping 255.255.255.255",
        "ping 127.0.0.1",
        "ping 192.168.10.255",
        "ping 192.168.10.0",
        "ping 8.8.8.8",
        "ping 192.168.20.14 -t",
        "ping 192.168.20.14 -f",
        "ping 192.168.20.14 -n 0",
        "ping 192.168.20.14 -n 11",
        "ping 192.168.20.14 -n abc",
        "bash",
        "/bin/sh",
        "cat /etc/passwd",
        "ping 192.168.20.14; id",
        "ipconfig && whoami",
        "ipconfig | grep IP",
        "ping $(id)",
        "ping `id`",
        "echo hello > /tmp/x",
    ],
)
def test_rejects_invalid_targets_flags_and_injections(bad_cmd: str) -> None:
    op = parse_pc_command(bad_cmd)
    assert op.kind == "unsupported"
    assert op.parse_error is not None


# ---------------------------------------------------------------------------
# 2. Structured Formatting (No Invented Windows/DNS Fields)
# ---------------------------------------------------------------------------


def test_formatting_does_not_invent_dns_or_windows_fields() -> None:
    res = PcOperationResult(
        node_id="PC1",
        kind="ipconfig_all",
        success=True,
        interface_name="eth1",
        mac_address="02:aa:bb:cc:dd:ee",
        link_up=True,
        addressing_mode="Static",
        ip_address="192.168.10.11",
        netmask="255.255.255.0",
        gateway="192.168.10.1",
        dns_servers=[],
    )
    txt = format_pc_output(res)
    assert "eth1" in txt
    assert "02:aa:bb:cc:dd:ee" in txt
    assert "Link State" in txt and "Up" in txt
    assert "Static" in txt
    assert "DNS Servers" not in txt
    assert "Windows IP Configuration" not in txt
    assert "Lease Obtained" not in txt

    res_dns = res.model_copy(update={"dns_servers": ["192.0.2.53"]})
    assert "DNS Servers" in format_pc_output(res_dns)


def test_formatting_static_renew_arp_route_and_ping() -> None:
    renew = PcOperationResult(
        node_id="PC1",
        kind="ipconfig_renew",
        success=True,
        ip_address="192.168.10.11",
        netmask="255.255.255.0",
        gateway="192.168.10.1",
    )
    renew_txt = format_pc_output(renew)
    assert "no DHCP lease is available to renew" in renew_txt
    assert "192.168.10.11" in renew_txt

    arp_empty = PcOperationResult(node_id="PC1", kind="arp", success=True, arp_entries=[])
    assert "No ARP Entries Found" in format_pc_output(arp_empty)

    arp_full = PcOperationResult(
        node_id="PC1",
        kind="arp",
        success=True,
        ip_address="192.168.10.11",
        arp_entries=[{"ip": "192.168.10.1", "mac": "aa:bb:cc:dd:ee:ff", "type": "REACHABLE"}],
    )
    assert "192.168.10.1" in format_pc_output(arp_full)

    ping_fail = PcOperationResult(
        node_id="PC1",
        kind="ping",
        success=False,
        error="Destination 192.168.20.14 unreachable (0/4 received).",
        ping_stats=PingStats(transmitted=4, received=0, packet_loss_pct=100.0),
        ping_lines=["4 packets transmitted, 0 received, 100% packet loss"],
    )
    fail_txt = format_pc_output(ping_fail)
    assert "100% packet loss" in fail_txt
    assert "unreachable" in fail_txt


# ---------------------------------------------------------------------------
# 3. Endpoint Agent Config Validation, Inspection Fixtures & Permission Errors
# ---------------------------------------------------------------------------


def test_agent_config_validation_rejects_bad_interfaces_and_subnets() -> None:
    with pytest.raises(pc_agent.EndpointConfigError, match="Loopback"):
        pc_agent.validate_endpoint_config(
            node_id="PC1",
            lab_interface="lo",
            ip_cidr="192.168.10.11/24",
            gateway="192.168.10.1",
            available_interfaces={"lo", "eth1"},
        )

    with pytest.raises(pc_agent.EndpointConfigError, match="not found"):
        pc_agent.validate_endpoint_config(
            node_id="PC1",
            lab_interface="eth9",
            ip_cidr="192.168.10.11/24",
            gateway="192.168.10.1",
            available_interfaces={"lo", "eth1"},
        )

    with pytest.raises(pc_agent.EndpointConfigError, match="disallowed"):
        pc_agent.validate_endpoint_config(
            node_id="PC1",
            lab_interface="eth0",
            ip_cidr="192.168.10.11/24",
            gateway="192.168.10.1",
            available_interfaces={"lo", "eth0", "eth1"},
            disallowed_interfaces={"eth0"},
        )

    with pytest.raises(pc_agent.EndpointConfigError, match="outside subnet"):
        pc_agent.validate_endpoint_config(
            node_id="PC1",
            lab_interface="eth1",
            ip_cidr="192.168.10.11/24",
            gateway="192.168.20.1",
            available_interfaces={"lo", "eth1"},
        )


def test_agent_executes_inspection_and_handles_permission_errors(
    tmp_path: Path,
) -> None:
    state_file = tmp_path / "config.json"
    resolv_file = tmp_path / "resolv.conf"
    resolv_file.write_text("# empty resolv\n", encoding="utf-8")

    cfg = pc_agent.validate_endpoint_config(
        node_id="PC1",
        lab_interface="eth1",
        ip_cidr="192.168.10.11/24",
        gateway="192.168.10.1",
        available_interfaces={"lo", "eth1"},
    )

    def fake_runner(args: list[str], _timeout: float) -> tuple[int, str, str]:
        if args[:3] == ["ip", "-j", "link"]:
            return 0, json.dumps([{"ifname": "lo"}, {"ifname": "eth1"}]), ""
        if args[:4] == ["ip", "-j", "addr", "show"]:
            return (
                0,
                json.dumps(
                    [
                        {
                            "ifname": "eth1",
                            "flags": ["BROADCAST", "MULTICAST", "UP", "LOWER_UP"],
                            "operstate": "UP",
                            "address": "02:11:22:33:44:55",
                            "addr_info": [
                                {"family": "inet", "local": "192.168.10.11", "prefixlen": 24}
                            ],
                        }
                    ]
                ),
                "",
            )
        if args[:3] == ["ip", "-j", "route"]:
            return (
                0,
                json.dumps(
                    [
                        {"dst": "default", "gateway": "192.168.10.1", "dev": "eth1"},
                        {"dst": "192.168.10.0/24", "dev": "eth1"},
                    ]
                ),
                "",
            )
        if args[:3] == ["ip", "-j", "neigh"]:
            return (
                0,
                json.dumps(
                    [
                        {
                            "dst": "192.168.10.1",
                            "lladdr": "00:11:22:33:44:55",
                            "state": ["REACHABLE"],
                        }
                    ]
                ),
                "",
            )
        if args[0] == "ifconfig":
            return 0, "eth1: flags=4163<UP,BROADCAST,RUNNING,MULTICAST>\n        inet 192.168.10.11", ""
        return 0, "", ""

    applied = pc_agent.apply_static_config(cfg, runner=fake_runner, state_path=state_file)
    assert applied["success"] is True

    ip_all = pc_agent.execute_endpoint_request(
        {"kind": "ipconfig_all"},
        runner=fake_runner,
        state_path=state_file,
        resolv_path=resolv_file,
    )
    assert ip_all["success"] is True
    assert ip_all["mac_address"] == "02:11:22:33:44:55"
    assert ip_all["dns_servers"] == []

    routes = pc_agent.execute_endpoint_request(
        {"kind": "route_print"}, runner=fake_runner, state_path=state_file
    )
    assert len(routes["routes"]) == 2
    assert routes["gateway"] == "192.168.10.1"

    arp = pc_agent.execute_endpoint_request(
        {"kind": "arp"}, runner=fake_runner, state_path=state_file
    )
    assert arp["arp_entries"][0]["ip"] == "192.168.10.1"

    ifc = pc_agent.execute_endpoint_request(
        {"kind": "ifconfig"}, runner=fake_runner, state_path=state_file
    )
    assert "eth1:" in ifc["raw_ifconfig"]

    # Permission error on refresh returns PERMISSION_DENIED
    def perm_denied_runner(args: list[str], _timeout: float) -> tuple[int, str, str]:
        if args[:3] == ["ip", "-j", "link"]:
            return 0, json.dumps([{"ifname": "eth1"}]), ""
        return 2, "", "RTNETLINK answers: Operation not permitted"

    denied = pc_agent.execute_endpoint_request(
        {"kind": "refresh"}, runner=perm_denied_runner, state_path=state_file
    )
    assert denied["success"] is False
    assert denied["error_code"] == "PERMISSION_DENIED"


# ---------------------------------------------------------------------------
# 4. Process-Group Timeout & Cancellation Cleanup (Real Child Process)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_subprocess_transport_kills_child_process_on_timeout_and_cancel(
    tmp_path: Path,
) -> None:
    pid_file_timeout = tmp_path / "timeout_child.pid"
    pid_file_cancel = tmp_path / "cancel_child.pid"

    def make_sleeper_cmd(pid_file: Path) -> list[str]:
        script = (
            "import os, time, pathlib; "
            f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
            "time.sleep(30)"
        )
        return [sys.executable, "-c", script]

    # 1. Timeout cleanup
    transport_t = SubprocessEndpointTransport(lambda _target: make_sleeper_cmd(pid_file_timeout))
    op_t = parse_pc_command("ping 192.168.20.14 -n 1")
    op_t.timeout_seconds = 0.5
    res_t = await transport_t.execute("PC1", op_t, timeout_seconds=0.35)
    assert res_t.success is False
    assert res_t.error_code == "TIMEOUT"
    child_pid_t = int(pid_file_timeout.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid_t, 0)

    # 2. Explicit cancellation cleanup
    transport_c = SubprocessEndpointTransport(lambda _target: make_sleeper_cmd(pid_file_cancel))
    op_c = parse_pc_command("ping 192.168.20.14 -n 1")
    op_c.operation_id = "op-cancel-1"
    task = asyncio.create_task(
        transport_c.execute("PC1", op_c, timeout_seconds=10.0)
    )
    # Wait until child writes its PID
    for _ in range(40):
        if pid_file_cancel.exists() and pid_file_cancel.read_text().strip():
            break
        await asyncio.sleep(0.05)
    assert pid_file_cancel.exists()
    child_pid_c = int(pid_file_cancel.read_text())

    cancelled = await transport_c.cancel("op-cancel-1")
    assert cancelled is True
    await task
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid_c, 0)
