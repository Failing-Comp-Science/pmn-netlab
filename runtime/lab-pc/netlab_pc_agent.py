#!/usr/bin/env python3
"""
NetLab isolated Lab PC endpoint agent (`netlab-pc-ctl`).

Runs INSIDE the `netlab-lab-pc` endpoint network namespace.
Uses stdlib only and argument-array subprocess invocations (never shell=True).
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

CONFIG_STATE_PATH = Path("/run/netlab-pc/config.json")
DEFAULT_DISALLOWED = frozenset({"lo", "docker0"})


class EndpointConfigError(ValueError):
    """Raised when endpoint network configuration fails validation."""


@dataclass(frozen=True)
class EndpointConfig:
    node_id: str
    lab_interface: str
    ip_cidr: str
    gateway: str
    addressing_mode: str = "static"
    disallowed_interfaces: tuple[str, ...] = ()

    @property
    def ip_address(self) -> str:
        return str(ipaddress.IPv4Interface(self.ip_cidr).ip)

    @property
    def prefix_len(self) -> int:
        return int(ipaddress.IPv4Interface(self.ip_cidr).network.prefixlen)

    @property
    def netmask(self) -> str:
        return str(ipaddress.IPv4Interface(self.ip_cidr).netmask)

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.IPv4Interface(self.ip_cidr).network


def validate_endpoint_config(
    *,
    node_id: str,
    lab_interface: str,
    ip_cidr: str,
    gateway: str,
    addressing_mode: str = "static",
    available_interfaces: Optional[set[str]] = None,
    disallowed_interfaces: Optional[set[str]] = None,
) -> EndpointConfig:
    """Validate explicit Lab PC endpoint interface, IPv4/prefix, and gateway."""
    if not node_id or not re.match(r"^[A-Za-z0-9_-]+$", node_id):
        raise EndpointConfigError(f"Invalid node_id {node_id!r}")

    if addressing_mode != "static":
        raise EndpointConfigError(
            f"Unsupported addressing_mode {addressing_mode!r}; only 'static' is allowed"
        )

    iface = lab_interface.strip()
    if not iface or not re.match(r"^[A-Za-z0-9_.-]+$", iface):
        raise EndpointConfigError("lab_interface must be explicitly specified")

    if iface == "lo":
        raise EndpointConfigError("Loopback interface 'lo' cannot be selected as lab_interface")

    forbidden = set(DEFAULT_DISALLOWED)
    if disallowed_interfaces:
        forbidden.update(x.strip() for x in disallowed_interfaces if x.strip())
    if iface in forbidden:
        raise EndpointConfigError(
            f"Interface {iface!r} is disallowed (management/reserved interface)"
        )

    if available_interfaces is not None and iface not in available_interfaces:
        raise EndpointConfigError(
            f"Assigned lab_interface {iface!r} not found in endpoint interfaces: {sorted(available_interfaces)}"
        )

    try:
        parsed_iface = ipaddress.IPv4Interface(ip_cidr)
    except ValueError as exc:
        raise EndpointConfigError(f"Invalid IPv4/prefix {ip_cidr!r}: {exc}") from exc

    net = parsed_iface.network
    ip_addr = parsed_iface.ip
    if net.prefixlen < 1 or net.prefixlen > 30:
        raise EndpointConfigError(f"Prefix length /{net.prefixlen} out of supported range 1..30")
    if ip_addr == net.network_address or ip_addr == net.broadcast_address:
        raise EndpointConfigError(f"IP {ip_addr} cannot be network or broadcast address")

    try:
        gw_addr = ipaddress.IPv4Address(gateway)
    except ValueError as exc:
        raise EndpointConfigError(f"Invalid gateway IPv4 {gateway!r}: {exc}") from exc

    if gw_addr not in net:
        raise EndpointConfigError(
            f"Gateway {gateway} is outside subnet {net} for {ip_cidr}"
        )
    if gw_addr == ip_addr:
        raise EndpointConfigError(f"Gateway {gateway} cannot equal endpoint IP {ip_addr}")

    return EndpointConfig(
        node_id=node_id,
        lab_interface=iface,
        ip_cidr=f"{ip_addr}/{net.prefixlen}",
        gateway=str(gw_addr),
        addressing_mode="static",
        disallowed_interfaces=tuple(sorted(forbidden)),
    )


def _default_cmd_runner(
    args: list[str], timeout: float = 5.0
) -> tuple[int, str, str]:
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        shell=False,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return proc.returncode, stdout, stderr
    except subprocess.TimeoutExpired:
        _terminate_process_group(proc.pid)
        proc.communicate()
        raise


def _terminate_process_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _is_permission_error(rc: int, stderr: str) -> bool:
    lower = stderr.lower()
    return rc != 0 and (
        "operation not permitted" in lower
        or "permission denied" in lower
        or "not permitted" in lower
    )


def _discover_interfaces(
    runner: Callable[[list[str], float], tuple[int, str, str]],
) -> set[str]:
    rc, stdout, stderr = runner(["ip", "-j", "link", "show"], 3.0)
    if rc != 0:
        raise RuntimeError(f"Failed to list interfaces: {stderr.strip()}")
    data = json.loads(stdout or "[]")
    return {entry["ifname"] for entry in data if "ifname" in entry}


def _read_dns_servers(resolv_path: Path = Path("/etc/resolv.conf")) -> list[str]:
    if not resolv_path.is_file():
        return []
    servers: list[str] = []
    for raw in resolv_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line.startswith("nameserver "):
            candidate = line.split()[1]
            try:
                ipaddress.IPv4Address(candidate)
                servers.append(candidate)
            except ValueError:
                continue
    return servers


def apply_static_config(
    cfg: EndpointConfig,
    *,
    runner: Callable[[list[str], float], tuple[int, str, str]] = _default_cmd_runner,
    state_path: Path = CONFIG_STATE_PATH,
) -> dict[str, Any]:
    """Bring up lab_interface, assign static IP/prefix, and install gateway route."""
    available = _discover_interfaces(runner)
    validated = validate_endpoint_config(
        node_id=cfg.node_id,
        lab_interface=cfg.lab_interface,
        ip_cidr=cfg.ip_cidr,
        gateway=cfg.gateway,
        addressing_mode=cfg.addressing_mode,
        available_interfaces=available,
        disallowed_interfaces=set(cfg.disallowed_interfaces),
    )

    # 1. Bring interface up
    rc, _out, err = runner(["ip", "link", "set", "dev", validated.lab_interface, "up"], 3.0)
    if rc != 0:
        code = "PERMISSION_DENIED" if _is_permission_error(rc, err) else "CONFIG_FAILED"
        return {
            "success": False,
            "error_code": code,
            "error": f"Failed to bring up {validated.lab_interface}: {err.strip()}",
        }

    # 2. Remove stale non-matching IPv4s ONLY on lab_interface, then replace target IP
    rc_addr, out_addr, _ = runner(
        ["ip", "-j", "addr", "show", "dev", validated.lab_interface], 3.0
    )
    if rc_addr == 0 and out_addr.strip():
        addr_entries = json.loads(out_addr)
        for iface_obj in addr_entries:
            for info in iface_obj.get("addr_info", []):
                if info.get("family") == "inet":
                    existing = f"{info.get('local')}/{info.get('prefixlen')}"
                    if existing != validated.ip_cidr:
                        runner(
                            ["ip", "addr", "del", existing, "dev", validated.lab_interface],
                            3.0,
                        )

    rc, _out, err = runner(
        ["ip", "addr", "replace", validated.ip_cidr, "dev", validated.lab_interface], 3.0
    )
    if rc != 0:
        code = "PERMISSION_DENIED" if _is_permission_error(rc, err) else "CONFIG_FAILED"
        return {
            "success": False,
            "error_code": code,
            "error": f"Failed to assign {validated.ip_cidr} on {validated.lab_interface}: {err.strip()}",
        }

    # 3. Install default gateway route via lab_interface
    rc, _out, err = runner(
        ["ip", "route", "replace", "default", "via", validated.gateway, "dev", validated.lab_interface],
        3.0,
    )
    if rc != 0:
        code = "PERMISSION_DENIED" if _is_permission_error(rc, err) else "CONFIG_FAILED"
        return {
            "success": False,
            "error_code": code,
            "error": f"Failed to install default route via {validated.gateway}: {err.strip()}",
        }

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "node_id": validated.node_id,
                "lab_interface": validated.lab_interface,
                "ip_cidr": validated.ip_cidr,
                "gateway": validated.gateway,
                "addressing_mode": validated.addressing_mode,
                "disallowed_interfaces": list(validated.disallowed_interfaces),
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    return {
        "success": True,
        "node_id": validated.node_id,
        "interface_name": validated.lab_interface,
        "ip_address": validated.ip_address,
        "netmask": validated.netmask,
        "gateway": validated.gateway,
    }


def load_saved_config(state_path: Path = CONFIG_STATE_PATH) -> EndpointConfig:
    if not state_path.is_file():
        raise EndpointConfigError(
            f"Endpoint static config not initialized ({state_path} missing)"
        )
    raw = json.loads(state_path.read_text(encoding="utf-8"))
    return validate_endpoint_config(
        node_id=raw["node_id"],
        lab_interface=raw["lab_interface"],
        ip_cidr=raw["ip_cidr"],
        gateway=raw["gateway"],
        addressing_mode=raw.get("addressing_mode", "static"),
        disallowed_interfaces=set(raw.get("disallowed_interfaces", [])),
    )


def _read_interface_state(
    iface_name: str,
    runner: Callable[[list[str], float], tuple[int, str, str]],
) -> dict[str, Any]:
    rc, stdout, stderr = runner(["ip", "-j", "addr", "show", "dev", iface_name], 3.0)
    if rc != 0:
        raise RuntimeError(f"Interface {iface_name!r} lookup failed: {stderr.strip()}")
    entries = json.loads(stdout or "[]")
    if not entries:
        raise RuntimeError(f"Interface {iface_name!r} not found")

    info = entries[0]
    flags = info.get("flags", [])
    operstate = str(info.get("operstate", "")).upper()
    link_up = ("UP" in flags or operstate == "UP") and "NO-CARRIER" not in flags

    ip_address: Optional[str] = None
    netmask: Optional[str] = None
    for addr in info.get("addr_info", []):
        if addr.get("family") == "inet":
            ip_address = addr.get("local")
            prefixlen = addr.get("prefixlen")
            if prefixlen is not None:
                netmask = str(ipaddress.IPv4Network(f"0.0.0.0/{prefixlen}").netmask)
            break

    return {
        "interface_name": info.get("ifname", iface_name),
        "mac_address": info.get("address"),
        "link_up": link_up,
        "ip_address": ip_address,
        "netmask": netmask,
    }


def _read_routes(
    runner: Callable[[list[str], float], tuple[int, str, str]],
) -> tuple[Optional[str], list[dict[str, str]]]:
    rc, stdout, _stderr = runner(["ip", "-j", "route", "show"], 3.0)
    if rc != 0 or not stdout.strip():
        return None, []
    raw_routes = json.loads(stdout)
    routes: list[dict[str, str]] = []
    default_gw: Optional[str] = None

    for item in raw_routes:
        dst = item.get("dst", "")
        gw = item.get("gateway")
        dev = item.get("dev", "")
        if dst == "default":
            if gw:
                default_gw = gw
            routes.append(
                {
                    "destination": "0.0.0.0",
                    "netmask": "0.0.0.0",
                    "gateway": gw or "On-link",
                    "interface": dev,
                }
            )
        else:
            try:
                net = ipaddress.IPv4Network(dst, strict=False)
                routes.append(
                    {
                        "destination": str(net.network_address),
                        "netmask": str(net.netmask),
                        "gateway": gw or "On-link",
                        "interface": dev,
                    }
                )
            except ValueError:
                continue

    return default_gw, routes


def _read_arp(
    iface_name: str,
    runner: Callable[[list[str], float], tuple[int, str, str]],
) -> list[dict[str, str]]:
    rc, stdout, _stderr = runner(["ip", "-j", "neigh", "show", "dev", iface_name], 3.0)
    if rc != 0 or not stdout.strip():
        return []
    raw_neigh = json.loads(stdout)
    entries: list[dict[str, str]] = []
    for item in raw_neigh:
        dst = item.get("dst")
        lladdr = item.get("lladdr")
        state_list = item.get("state", [])
        if dst and lladdr:
            entries.append(
                {
                    "ip": dst,
                    "mac": lladdr,
                    "type": ",".join(state_list) if state_list else "dynamic",
                }
            )
    return entries


def _validate_ping_target(
    target_ip: str, permitted_cidrs: Optional[list[str]]
) -> ipaddress.IPv4Address:
    try:
        addr = ipaddress.IPv4Address(target_ip)
    except ValueError as exc:
        raise ValueError(f"Invalid IPv4 destination {target_ip!r}") from exc

    if addr.is_multicast or addr.is_loopback or addr.is_unspecified or str(addr) == "255.255.255.255":
        raise ValueError(f"Destination {target_ip} is not a permitted unicast IPv4 target")

    if permitted_cidrs:
        allowed = False
        for cidr in permitted_cidrs:
            net = ipaddress.IPv4Network(cidr, strict=False)
            if addr in net:
                if addr == net.network_address or addr == net.broadcast_address:
                    raise ValueError(
                        f"Destination {target_ip} is a network/broadcast address of {net}"
                    )
                allowed = True
                break
        if not allowed:
            raise ValueError(
                f"Destination {target_ip} is outside permitted lab CIDRs {permitted_cidrs}"
            )
    return addr


def _parse_ping_output(stdout: str, count: int) -> tuple[dict[str, Any], list[str]]:
    lines = [line.rstrip() for line in stdout.splitlines() if line.strip()]
    tx = count
    rx = 0
    loss = 100.0
    m_pkt = re.search(
        r"(\d+)\s+packets transmitted,\s+(\d+)\s+(?:packets\s+)?received",
        stdout,
    )
    if m_pkt:
        tx = int(m_pkt.group(1))
        rx = int(m_pkt.group(2))
        loss = round(((tx - rx) / tx) * 100.0, 1) if tx > 0 else 100.0

    rtt_min = rtt_avg = rtt_max = None
    m_rtt = re.search(
        r"(?:rtt|round-trip)\s+min/avg/max(?:/\w+)?\s*=\s*([\d.]+)/([\d.]+)/([\d.]+)",
        stdout,
    )
    if m_rtt:
        rtt_min = float(m_rtt.group(1))
        rtt_avg = float(m_rtt.group(2))
        rtt_max = float(m_rtt.group(3))

    return (
        {
            "transmitted": tx,
            "received": rx,
            "packet_loss_pct": loss,
            "rtt_min_ms": rtt_min,
            "rtt_avg_ms": rtt_avg,
            "rtt_max_ms": rtt_max,
        },
        lines,
    )


def execute_ping_process(
    *,
    lab_interface: str,
    target_ip: str,
    count: int = 4,
    timeout_seconds: float = 5.0,
    permitted_cidrs: Optional[list[str]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """Execute bounded ICMP ping inside the endpoint with process-group cleanup."""
    if not (1 <= count <= 10):
        return {
            "success": False,
            "error_code": "INVALID_COUNT",
            "error": "Ping count must be between 1 and 10.",
        }
    if not (0.5 <= timeout_seconds <= 15.0):
        return {
            "success": False,
            "error_code": "INVALID_TIMEOUT",
            "error": "Ping timeout must be between 0.5 and 15.0 seconds.",
        }

    try:
        _validate_ping_target(target_ip, permitted_cidrs)
    except ValueError as exc:
        return {
            "success": False,
            "error_code": "TARGET_REJECTED",
            "error": str(exc),
        }

    args = [
        "ping",
        "-n",
        "-c",
        str(count),
        "-W",
        "1",
        "-I",
        lab_interface,
        target_ip,
    ]
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        shell=False,
        start_new_session=True,
    )

    deadline = time.monotonic() + timeout_seconds
    try:
        while proc.poll() is None:
            if cancel_check is not None and cancel_check():
                _terminate_process_group(proc.pid)
                proc.communicate()
                return {
                    "success": False,
                    "error_code": "CANCELLED",
                    "error": "Ping cancelled; process terminated.",
                }
            if time.monotonic() >= deadline:
                _terminate_process_group(proc.pid)
                proc.communicate()
                return {
                    "success": False,
                    "error_code": "TIMEOUT",
                    "error": f"Ping to {target_ip} timed out after {timeout_seconds}s.",
                }
            time.sleep(0.05)

        stdout, stderr = proc.communicate()
    finally:
        if proc.poll() is None:
            _terminate_process_group(proc.pid)
            proc.communicate()

    if _is_permission_error(proc.returncode, stderr):
        return {
            "success": False,
            "error_code": "PERMISSION_DENIED",
            "error": f"ICMP permission denied inside endpoint: {stderr.strip()}",
        }

    stats, lines = _parse_ping_output(stdout, count)
    ok = proc.returncode == 0 and stats["received"] > 0
    return {
        "success": ok,
        "error_code": None if ok else "PING_FAILED",
        "error": None if ok else (stderr.strip() or f"Destination {target_ip} unreachable (0/{stats['transmitted']} received)."),
        "ping_stats": stats,
        "ping_lines": lines,
    }


def execute_endpoint_request(
    request: dict[str, Any],
    *,
    runner: Callable[[list[str], float], tuple[int, str, str]] = _default_cmd_runner,
    state_path: Path = CONFIG_STATE_PATH,
    resolv_path: Path = Path("/etc/resolv.conf"),
) -> dict[str, Any]:
    """Execute a structured endpoint operation and return a structured JSON dict."""
    started = time.monotonic()
    op = str(request.get("kind") or "")

    def finish(payload: dict[str, Any], node_id: str = "") -> dict[str, Any]:
        payload.setdefault("operation", op)
        payload.setdefault("kind", op)
        payload.setdefault("node_id", node_id)
        payload.setdefault("is_real_emulation", True)
        payload["duration_ms"] = round((time.monotonic() - started) * 1000.0, 2)
        return payload

    try:
        cfg = load_saved_config(state_path)
    except EndpointConfigError as exc:
        return finish(
            {"success": False, "error_code": "CONFIG_MISSING", "error": str(exc)},
            node_id=str(request.get("node_id") or ""),
        )

    if op == "help":
        return finish({"success": True}, node_id=cfg.node_id)

    if op == "clear":
        return finish({"success": True, "clear_screen": True}, node_id=cfg.node_id)

    if op == "unsupported":
        return finish(
            {
                "success": False,
                "error_code": "UNSUPPORTED_COMMAND",
                "error": request.get("parse_error") or "Unsupported command.",
            },
            node_id=cfg.node_id,
        )

    if op == "refresh":
        res = apply_static_config(cfg, runner=runner, state_path=state_path)
        return finish(res, node_id=cfg.node_id)

    if op == "ipconfig_renew":
        try:
            iface_state = _read_interface_state(cfg.lab_interface, runner)
            gw, _ = _read_routes(runner)
        except Exception as exc:
            return finish(
                {"success": False, "error_code": "INSPECT_FAILED", "error": str(exc)},
                node_id=cfg.node_id,
            )
        return finish(
            {
                "success": True,
                "ip_address": iface_state["ip_address"],
                "netmask": iface_state["netmask"],
                "gateway": gw,
                "addressing_mode": "Static",
            },
            node_id=cfg.node_id,
        )

    if op in {"ipconfig", "ipconfig_all"}:
        try:
            iface_state = _read_interface_state(cfg.lab_interface, runner)
            gw, _ = _read_routes(runner)
        except Exception as exc:
            return finish(
                {"success": False, "error_code": "INSPECT_FAILED", "error": str(exc)},
                node_id=cfg.node_id,
            )
        dns_servers = _read_dns_servers(resolv_path) if op == "ipconfig_all" else []
        return finish(
            {
                "success": True,
                "interface_name": iface_state["interface_name"],
                "mac_address": iface_state["mac_address"],
                "link_up": iface_state["link_up"],
                "ip_address": iface_state["ip_address"],
                "netmask": iface_state["netmask"],
                "gateway": gw,
                "addressing_mode": "Static",
                "dns_servers": dns_servers,
            },
            node_id=cfg.node_id,
        )

    if op == "ifconfig":
        rc, stdout, stderr = runner(["ifconfig", cfg.lab_interface], 3.0)
        if rc != 0:
            code = "PERMISSION_DENIED" if _is_permission_error(rc, stderr) else "IFCONFIG_FAILED"
            return finish(
                {
                    "success": False,
                    "error_code": code,
                    "error": f"ifconfig failed on {cfg.lab_interface}: {stderr.strip()}",
                },
                node_id=cfg.node_id,
            )
        return finish(
            {
                "success": True,
                "interface_name": cfg.lab_interface,
                "raw_ifconfig": stdout.rstrip(),
            },
            node_id=cfg.node_id,
        )

    if op == "arp":
        try:
            iface_state = _read_interface_state(cfg.lab_interface, runner)
            entries = _read_arp(cfg.lab_interface, runner)
        except Exception as exc:
            return finish(
                {"success": False, "error_code": "ARP_FAILED", "error": str(exc)},
                node_id=cfg.node_id,
            )
        return finish(
            {
                "success": True,
                "ip_address": iface_state["ip_address"],
                "arp_entries": entries,
            },
            node_id=cfg.node_id,
        )

    if op == "route_print":
        try:
            gw, routes = _read_routes(runner)
        except Exception as exc:
            return finish(
                {"success": False, "error_code": "ROUTE_FAILED", "error": str(exc)},
                node_id=cfg.node_id,
            )
        return finish(
            {
                "success": True,
                "gateway": gw,
                "routes": routes,
            },
            node_id=cfg.node_id,
        )

    if op == "ping":
        permitted = request.get("permitted_cidrs")
        if permitted is None and os.environ.get("NETLAB_PC_PERMITTED_CIDRS"):
            permitted = [
                c.strip()
                for c in os.environ["NETLAB_PC_PERMITTED_CIDRS"].split(",")
                if c.strip()
            ]
        res = execute_ping_process(
            lab_interface=cfg.lab_interface,
            target_ip=str(request.get("target_ip") or ""),
            count=int(request.get("count") or 4),
            timeout_seconds=float(request.get("timeout_seconds") or 5.0),
            permitted_cidrs=permitted,
        )
        return finish(res, node_id=cfg.node_id)

    return finish(
        {
            "success": False,
            "error_code": "UNSUPPORTED_OPERATION",
            "error": f"Unknown operation {op!r}",
        },
        node_id=cfg.node_id,
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="netlab-pc-ctl")
    sub = parser.add_subparsers(dest="subcmd", required=True)

    cfg_p = sub.add_parser("configure", help="Validate and apply static Lab PC networking")
    cfg_p.add_argument("--node-id", required=True)
    cfg_p.add_argument("--interface", required=True)
    cfg_p.add_argument("--ip-cidr", required=True)
    cfg_p.add_argument("--gateway", required=True)
    cfg_p.add_argument("--disallow-interfaces", default="")

    exec_p = sub.add_parser("exec", help="Execute structured JSON endpoint operation")
    exec_p.add_argument("--request-json", default="")

    args = parser.parse_args(argv)

    if args.subcmd == "configure":
        disallowed = {x.strip() for x in args.disallow_interfaces.split(",") if x.strip()}
        try:
            available = _discover_interfaces(_default_cmd_runner)
            cfg = validate_endpoint_config(
                node_id=args.node_id,
                lab_interface=args.interface,
                ip_cidr=args.ip_cidr,
                gateway=args.gateway,
                available_interfaces=available,
                disallowed_interfaces=disallowed,
            )
            res = apply_static_config(cfg)
        except Exception as exc:
            print(json.dumps({"success": False, "error_code": "CONFIG_INVALID", "error": str(exc)}))
            return 2
        print(json.dumps(res))
        return 0 if res.get("success") else 1

    raw_json = args.request_json or sys.stdin.read()
    try:
        req = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        print(json.dumps({"success": False, "error_code": "INVALID_JSON", "error": str(exc)}))
        return 2

    res = execute_endpoint_request(req)
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
