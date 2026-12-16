# NetLab Simulator Architecture & Supported Command Specification

## 1. Product Model: Fixed Educational Simulator

NetLab is a **purpose-specific educational simulator** ("Simulated networking lab") for the **EtherChannel + VLANs + Inter-VLAN Routing** lab (`SW1`, `SW2`, `PC1`–`PC8`).

- **No virtualization or proprietary images required**: Does not run real Cisco IOS images, Windows VMs, GNS3, CML, or Docker networking. Legacy real-runtime providers (`cml`, `gns3`, `containerlab`) remain inactive in the codebase.
- **Pure simulation engine (`backend/app/simulation/`)**: Deterministic, stateless-process functions accepting serializable `LabSimState` + connection-scoped `TerminalContext` + input command and returning updated state + output. No dependency on a background subprocess or a single server instance's RAM.
- **Persistence & transport separation**: `LabSimState` is serialized as JSON (`sim_state_json` in the repository layer) with optimistic concurrency (`revision`), while `TerminalContext` is scoped per browser terminal tab and sent with each stateless HTTPS command request.

---

## 2. Initial State & Strict Educational Forwarding Rules

- **Switches start unconfigured**: Hostnames `SW1` and `SW2`, only VLAN `1` (`default`) exists, no `Port-channel`, no SVIs, `ip routing` disabled, and no reference solution preloaded.
- **Host ports start unassigned**: All physical interfaces start administratively up with **no switchport mode (`None`)** and **no access VLAN (`None`)** (shown as `unassigned` in `show interfaces status` and absent from `show vlan brief`).
- **Stricter-than-IOS host forwarding rule**: A host access port forwards ONLY when explicitly configured with BOTH `switchport mode access` AND `switchport access vlan <N>` for an **existing** VLAN `N` while administratively up. Assigning a missing VLAN does not auto-create it (`% Access VLAN N does not exist; the port stays inactive until it is created.`), leaving the port `inactive` until `vlan N` is created.
- **PCs start preconfigured**: All eight PCs (`PC1`–`PC8`) start with their planned static IPv4 addresses (`192.168.10.11–13/24` gw `192.168.10.1`, `192.168.20.14–18/24` gw `192.168.20.1`) and empty ARP tables. No initial ping works because switch host ports and uplinks are unconfigured. Learners can inspect/re-assign addresses via `ipconfig`, `netsh interface ip set address name="Ethernet" static <ip> <mask> [<gw>]`, or `ip <ip> <mask> [<gw>]`.
- Newly created SVIs (`interface vlan <id>`) start **administratively down** (`shutdown`) and require `no shutdown` to come up.
- `switchport trunk encapsulation dot1q` is explicitly supported; `switchport mode trunk` also sets 802.1Q encapsulation automatically.

---

## 3. Supported Switch CLI Subset

### Modes & Navigation
- Modes: User EXEC (`SW1>`), Privileged EXEC (`SW1#`), Global Config (`SW1(config)#`), VLAN Config (`SW1(config-vlan)#`), Interface (`SW1(config-if)#`), Interface Range (`SW1(config-if-range)#`).
- Navigation & control: `enable` (`en`), `disable` (`dis`), `configure terminal` (`conf t`), `exit` (`ex`), `quit`, `end`, `hostname <name>`, `do <show/save command>`.

### VLAN, Interface, EtherChannel & SVI Commands
- VLANs: `vlan <id>`, `name <name>`, `no vlan <id>` (rejects VLAN 1 and reserved VLANs 1002–1005), `no name`.
- Interfaces: `interface FastEthernet0/1` (`fa0/1`, `f0/1`), `interface GigabitEthernet0/1` (`gi0/1`, `g0/1`), `interface range fa0/1 - 3`, `interface range gi0/1 - 2` (comma-separated physical ranges supported), `interface port-channel 1` (`po1`), `interface vlan <id>` (`vl <id>`), `no interface port-channel <id>`, `no interface vlan <id>`.
- L2 switchport: `switchport mode access`, `switchport mode trunk`, `no switchport mode` (clears mode), `switchport access vlan <id>`, `no switchport access vlan` (clears assignment to unassigned), `switchport trunk encapsulation dot1q`, `no switchport trunk encapsulation`, `switchport trunk allowed vlan <list|all|none|add <list>|remove <list>>`, `no switchport trunk allowed vlan` (restores default `all`), `switchport trunk native vlan <id>`, `no switchport trunk native vlan`, `spanning-tree portfast`, `no spanning-tree portfast`.
- EtherChannel (LACP): `channel-group <id> mode active`, `channel-group <id> mode passive`, `no channel-group [<id>]`.
- Admin & L3: `shutdown`, `no shutdown`, `ip address <ipv4> <mask>` (SVI only; rejected on Layer-2 physical switchports and Port-channels), `no ip address`, `ip routing`, `no ip routing`.

### Show & Save Commands
- `show running-config` (`sh run`) and `show running-config interface <name>` (`sh run int gi0/1`) — Privileged EXEC / `do`
- `show startup-config` (`sh start`) — Privileged EXEC / `do`
- `show vlan brief` (`sh vl br`)
- `show interfaces status` (`sh int st`)
- `show interfaces trunk` (`sh int tr`)
- `show interfaces <name> switchport` (`sh int f0/1 sw`, `sh int po1 sw`)
- `show interfaces port-channel <id>` (`sh int po1`, `sh int po 1`)
- `show etherchannel summary` (`sh eth sum`)
- `show ip interface brief` (`sh ip int br`)
- `show ip route` (`sh ip ro`)
- `show mac address-table` (`sh mac a`)
- `show version` (`sh ver`)
- `write memory` (`wr`), `copy running-config startup-config` (`cop r s`)
- Any unique IOS keyword prefix is accepted via the switch CLI grammar tree (`backend/app/simulation/grammar.py`). Ambiguous prefixes fail with `% Ambiguous command`, missing arguments with `% Incomplete command`, and unrecognized tokens with a caret (`^`) aligned under the offending token.

---

## 4. EtherChannel Propagation, Native VLAN, Flag Release & Verification

1. **Supported workflows & Port-channel inheritance**:
   - Group members first (`channel-group 1 mode active`), then configure Layer-2 settings (mode, encapsulation, allowed VLANs including `add`/`remove`, native VLAN) on `interface port-channel 1`: all Layer-2 settings applied to `Port-channel N` are **propagated to every member** of `channel-group N`.
   - Or configure compatible member interfaces first, then apply `channel-group 1 mode <active|passive>`: the first member creates `Port-channel N` inheriting its Layer-2 configuration. If `Port-channel N` already exists when a physical interface joins `channel-group N`, the member **inherits `Port-channel N`'s current Layer-2 settings** (overwriting prior member-level settings with an informational notice).
   - Once an interface belongs to `channel-group N`, direct Layer-2 changes on that physical member that differ from `Port-channel N` are **rejected** (`% Layer-2 settings on a channel-group member are inherited from Port-channel N. Configure Port-channel N instead.`). Configure `Port-channel N` instead.
2. **Contradiction & failure rules**:
   - `passive` + `passive` remains `waiting` (`w`) and never bundles; at least one side must be `active`.
   - Inter-switch links (`Gi0/1`–`0/2`) forward **only** as bundled members `(P)` of an operational `Port-channel` whose trunk mode is configured on both switches. Ungrouped links, lone trunks without `channel-group`, `passive`/`passive`, mismatched group IDs, or shutdown/unbundled ends forward nothing.
   - If one member is shut down or unbundled while the other remains bundled (`P`), traffic continues forwarding over the surviving member, though Task 3 requires both members bundled (`P`).
3. **Operational status & native VLAN mismatch**:
   - `Port-channel1` reports `Po1(SU)` and operational trunking only when `Port-channel1` is administratively up, configured as `trunk`, and at least one member is `bundled` (`P`).
   - A VLAN crosses `Po1` only if it exists on both switches, is allowed on `Po1` on both ends, and is not dropped by a native VLAN mismatch.
   - On a trunk with a native VLAN mismatch between switches, untagged traffic for either side's native VLAN is dropped; tagged non-native VLANs still traverse if allowed and active on both ends.
4. **Task verification (6 tasks) & cross-switch ping flag release (`objectives.cross_switch_ping`)**:
   - Tasks 1–5 verify switch configuration purely from `derive_operational_state` (saving running-config to startup-config with `write memory` is **not** required, and `"verify with ..."` wording in task descriptions is learner guidance only).
   - **Task 6 & Flag Release**: Task 6 completes **only** after a learner-executed `ping` succeeds from a VLAN 20 host on one switch to a VLAN 20 host on the other switch (`PC7`/`PC8` ↔ `PC4`/`PC5`/`PC6`) over an operational `Port-channel1` trunk, which latches `objectives.cross_switch_ping = true` in `LabSimState` inside the same CAS revision update as the ping's ARP resolution.
   - The flag depends strictly on `objectives.cross_switch_ping` and is HMAC-derived from `(lab_id, session_id, reset_count)`. Once set, Task 6 and the flag stay valid across subsequent breakages until **Reset**.
   - **Trade-off**: Because a single surviving bundled `Gi0/1` member still forwards `Po1`, Task 6 / the flag can succeed with 1 member up; **Task 3** explicitly verifies both `Gi0/1` and `Gi0/2` are bundled (`P`) on both switches.
   - **Reset**: Restores preconfigured PC IPv4 addresses, clears PC ARP tables, restores unconfigured switch ports, clears `objectives.cross_switch_ping` and `flag_released_at = NULL`, and increments `sessions.reset_count` so pre-reset flags are rejected while preserving `expires_at`.

---

## 5. Session Lifecycle & Security

- Session ownership (`X-Session-Token` / `netlab_anon_id`), explicit CORS allow-list, and an immutable **1-hour (`3600`-second)** session lifetime are enforced on every request. Reset, refresh, reconnect, and polling never extend `expires_at`.
