# NetLab `netlab-lab-pc` Endpoint Image

Lightweight, isolated Linux network endpoint providing a restricted Windows-style networking console (**Lab PC**, not a Windows VM) with real kernel networking, `iproute2`, `net-tools` (`ifconfig`), and `iputils` (`ping`).

## Base Image Choice

- **Base**: `alpine:3.21` (pinned release, ~8 MB base, maintained security updates, minimal attack surface).
- **No unauthenticated services**: No SSH server, no HTTP server, no remote shell, no embedded credentials, no secrets, and no hardcoded `PC1` IP addresses.
- **Process lifecycle**: `tini` PID 1 runs `/usr/local/bin/netlab-pc-entrypoint`, optionally applies validated initial static config from environment variables, and keeps the endpoint alive with `sleep infinity` without requiring an interactive learner terminal.

## Privilege Boundaries

Operations inside `/usr/local/bin/netlab-pc-ctl` are strictly separated:

| Operation Category | Commands | Minimum Capability |
| --- | --- | --- |
| Read-only inspection | `ipconfig`, `ipconfig /all`, `ifconfig`, `arp -a`, `route print` | None |
| Bounded ICMP execution | `ping <IPv4> [-n <1-10>]` | `CAP_NET_RAW` (or `net.ipv4.ping_group_range`) |
| Interface/route config | `configure`, `refresh` | `CAP_NET_ADMIN` (scoped strictly to this container's netns) |

- Containers **must never** run with `--privileged`, `--network host`, or a mounted Docker socket.
- `lab_interface` must be explicitly specified; `lo` and declared management interfaces are rejected.

## Runtime Attachment & Execution Contract

- **Production lab attachment**: Each Lab PC endpoint connects ONLY to its assigned switch access port (e.g. `SW1.host_pc1`..`SW1.host_pc8`, `SW2.host_pc4`..`SW2.host_pc6`) via point-to-point L2 links — never a shared Docker bridge, host routing shortcut, or management NAT path.
- **Adapter invocation**: Future runtime adapters invoke `PcEndpointTransport.execute(...)` (for example `SubprocessEndpointTransport` calling `docker exec -i <container> /usr/local/bin/netlab-pc-ctl exec` or an equivalent GNS3/CML endpoint execution transport). Raw learner text is parsed on the backend first (`parse_pc_command`), validated against permitted lab CIDRs, passed as structured JSON over stdin, and formatted separately (`format_pc_output`).
- **Transport assumptions unresolved**: CML/GNS3 exact non-Docker endpoint execution mechanism (e.g., serial/VNC/API vs container exec) will be selected when Milestone 3 integrates the chosen Cisco runtime provider.

## Building & Testing on a Docker-Capable Linux Host

1. Build the `netlab-lab-pc:0.1.0` image:

```bash
docker build -t netlab-lab-pc:0.1.0 runtime/lab-pc
```

2. Run backend unit tests (no Docker required):

```bash
cd backend
.venv/bin/pytest -m "not integration" -v
```

3. Run the opt-in real container integration harness (isolated `--internal` test bridge `192.0.2.0/24` — **test-only**, never used as the production lab topology):

```bash
cd backend
NETLAB_RUN_LAB_PC_INTEGRATION=1 .venv/bin/pytest -m integration -v
```

Optional custom permitted test CIDR:

```bash
NETLAB_RUN_LAB_PC_INTEGRATION=1 NETLAB_TEST_CIDR=198.51.100.0/24 .venv/bin/pytest -m integration -v
```

## Implemented vs Unverified

- **Implemented & unit-tested**: `Dockerfile`, `entrypoint.sh`, `netlab-pc-ctl` (`netlab_pc_agent.py`), `PcEndpointOperation`/`PcOperationResult`, `parse_pc_command`, `format_pc_output`, `SubprocessEndpointTransport` with process-group timeout & cancellation cleanup, and fixture tests for `ip -j` / `ifconfig` / permission errors.
- **Not yet executed locally (Docker unavailable on this macOS host)**: Actual `docker build` of `netlab-lab-pc:0.1.0` and the 10 real-container integration tests in `backend/tests/integration/test_lab_pc_integration.py`.
