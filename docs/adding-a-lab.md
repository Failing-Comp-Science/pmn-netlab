# Adding a New Lab

NetLab labs are 100% data-driven. Adding a new lab requires only a new directory and `lab.yaml` file under `labs/` — no frontend or backend code changes are needed.

## 1. Create the Lab Directory

Create `labs/<lab-slug>/lab.yaml` where `<lab-slug>` uses lowercase letters, numbers, and hyphens:

```text
labs/
└── ospf-single-area/
    └── lab.yaml
```

## 2. `lab.yaml` Schema Reference

```yaml
schema_version: 1

metadata:
  id: ospf-single-area              # Must match slug pattern ^[a-z0-9]+(?:-[a-z0-9]+)*$
  title: Single-Area OSPFv2
  category: network
  course: ccna-200-301
  difficulty: intermediate          # beginner | intermediate | advanced
  estimated_minutes: 30
  objective: Configure OSPFv2 area 0 adjacency between R1 and R2.
  key_term: OSPFv2
  key_term_tooltip: Link-state interior gateway protocol for IPv4 networks.
  figure_caption: Figure 1 - Single-Area OSPF Lab Topology
  scenario_description: Detailed scenario shown in Help -> Topology info.
  hints:
    - Configure matching subnet masks and area 0 network statements.

groups:                             # Optional colored bounding boxes in SVG & Sandbox
  - id: backbone
    label: Area 0
    color: blue                     # blue | green | slate | amber
    nodes: [R1, R2]

nodes:
  - name: R1                        # Unique alphanumeric/_/- identifier
    type: router                    # iosvl2 | iosv | switch | router | firewall | vpcs | server
    image: cisco-iosv
    group: backbone
    x: 240                          # Optional SVG/Sandbox coordinates
    y: 140
  - name: R2
    type: router
    image: cisco-iosv
    group: backbone
    x: 520
    y: 140

links:
  - id: link-r1-r2
    endpoints:
      - node: R1
        interface: Gi0/1
      - node: R2
        interface: Gi0/1
    # port_channel: Po1             # Optional EtherChannel bundle pill

startup_configs:
  R1: |
    hostname R1
    no ip domain-lookup
  R2: |
    hostname R2
    no ip domain-lookup

tasks:
  - id: task-1
    title: Form OSPF FULL adjacency between R1 and R2
    checks:
      - device: R1
        command: show ip ospf neighbor
        regex: "FULL/"
        flags: [MULTILINE]          # IGNORECASE | MULTILINE | DOTALL
        # expected: "FULL"          # Optional substring match (at least one of regex/expected required)

flag:
  template: "NETLAB{ospf_{hmac}}"   # Must include {hmac}
  hmac_length: 12                   # 8..64 hex chars

solution:
  summary: Enable OSPF process 1 on both routers in area 0.
  configs:
    R1: |
      router ospf 1
       network 0.0.0.0 255.255.255.255 area 0
```

## 3. Validate Your Lab

Run the backend test suite to validate every `labs/*/lab.yaml`:

```bash
cd backend
.venv/bin/pytest tests/test_labs.py -v
```

Or query the API directly:

```bash
curl -s http://localhost:8000/api/labs | jq
```

Your new lab immediately appears in the Lab Catalog drawer, renders its topology SVG automatically, and runs debounced verification checks per session.
