# NetLab — Simulated Networking Lab

A purpose-specific **Simulated networking lab** for the CCNA-style **EtherChannel + VLANs + Inter-VLAN Routing** topology (`SW1`, `SW2`, `PC1`–`PC8`).

> **Honesty & Scope Notice**
> This application is a deterministic educational simulator, **not** an actual Cisco IOS emulator, Windows VM host, or real ICMP packet network. Only the documented lab command subset is implemented, with genuine stateful configuration and derived L2/L3 operational state. Legacy real-runtime providers (`cml`, `gns3`, `containerlab`) are inactive and not required.

## Fixed Lab Topology

- **SW1** (Simulated L3 Distribution Switch):
  - `FastEthernet0/1` (`Fa0/1`) → `PC1` (`192.168.10.11/24`, gw `192.168.10.1`, VLAN 10)
  - `FastEthernet0/2` (`Fa0/2`) → `PC2` (`192.168.10.12/24`, gw `192.168.10.1`, VLAN 10)
  - `FastEthernet0/3` (`Fa0/3`) → `PC3` (`192.168.10.13/24`, gw `192.168.10.1`, VLAN 10)
  - `FastEthernet0/4` (`Fa0/4`) → `PC7` (`192.168.20.17/24`, gw `192.168.20.1`, VLAN 20)
  - `FastEthernet0/5` (`Fa0/5`) → `PC8` (`192.168.20.18/24`, gw `192.168.20.1`, VLAN 20)
  - `GigabitEthernet0/1` (`Gi0/1`) ↔ `SW2 GigabitEthernet0/1`
  - `GigabitEthernet0/2` (`Gi0/2`) ↔ `SW2 GigabitEthernet0/2`
- **SW2** (Simulated L2 Access Switch):
  - `FastEthernet0/1` (`Fa0/1`) → `PC4` (`192.168.20.14/24`, gw `192.168.20.1`, VLAN 20)
  - `FastEthernet0/2` (`Fa0/2`) → `PC5` (`192.168.20.15/24`, gw `192.168.20.1`, VLAN 20)
  - `FastEthernet0/3` (`Fa0/3`) → `PC6` (`192.168.20.16/24`, gw `192.168.20.1`, VLAN 20)
  - `GigabitEthernet0/1` (`Gi0/1`) ↔ `SW1 GigabitEthernet0/1`
  - `GigabitEthernet0/2` (`Gi0/2`) ↔ `SW1 GigabitEthernet0/2`

## Architecture

- `frontend/` — React + TypeScript + Vite + Tailwind CSS (`xterm.js` consoles executing stateless HTTPS requests, polling `GET /state`, and streaming precomputed ping delays with Ctrl+C abort)
- `backend/app/simulation/` — Pure, deterministic, transport-independent simulation engine (`state.py`, `derive.py`, `switch_cli.py`, `reachability.py`, `pc_cli.py`, `tasks.py`) operating on serializable `LabSimState` and browser-held `TerminalContext`
- `backend/app/db/` — Dual SQLite (local dev/tests) & Postgres (Neon production via `NullPool`) persistence with atomic `version` CAS, durable `rate_limits`, and standalone `python -m scripts.migrate`
- `backend/labs/etherchannel-vlan-routing/lab.yaml` — Fixed lab definition bundled for Vercel backend root deployment
- `docs/` — Architecture and Vercel deployment guide ([vercel-and-backend-deployment.md](docs/vercel-and-backend-deployment.md))

## Local Development

### Backend

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```

By default, `NETLAB_RUNTIME_DRIVER=simulator` runs the fixed educational simulator with zero external appliances or Docker networking, using local SQLite (`backend/netlab.db`). For production Postgres deployments, run standalone migrations before serving traffic:

```bash
cd backend
python -m scripts.migrate
```

Run backend tests:

```bash
cd backend
.venv/bin/pytest -v
```

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Build frontend:

```bash
cd frontend
npm run build
```
