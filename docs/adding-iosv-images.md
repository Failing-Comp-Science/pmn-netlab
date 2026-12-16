# Adding Your Own Cisco IOSv & VPCS Images

NetLab does not bundle proprietary Cisco OS images. You supply your own licensed images (for example Cisco IOSv-L2 / IOSv) and package them as `vrnetlab` containers for `containerlab`.

## Prerequisites (Linux VPS)

- Linux x86_64 host with KVM nested virtualization enabled (`/dev/kvm` readable by Docker)
- Docker Engine & Docker Compose plugin
- `containerlab` installed on the host (or inside the backend container)

Verify KVM on your VPS:

```bash
ls -l /dev/kvm
```

## 1. Place Raw Images in `docker/images/`

Copy your licensed IOSv-L2 `.qcow2` (or `.vmdk`) image into `docker/images/` (ignored by git):

```text
docker/images/vios_l2-adventerprisek9-m.SSA.high_iron_20200929.qcow2
```

If you have a `.vmdk` file, convert it to `.qcow2` first:

```bash
qemu-img convert -f vmdk -O qcow2 vios_l2.vmdk vios_l2-adventerprisek9-m.qcow2
```

## 2. Build the `vrnetlab` Container Image

Clone `vrnetlab` and build the Cisco IOSv-L2 image so its tag matches the `image:` field in your `lab.yaml` (e.g. `cisco-iosvl2` or `vrnetlab/cisco_iosvl2`):

```bash
git clone https://github.com/vrnetlab/vrnetlab.git
cp docker/images/vios_l2-*.qcow2 vrnetlab/iosvl2/
cd vrnetlab/iosvl2
make
```

Tag the built image to match `lab.yaml` (or update `image:` in `lab.yaml`):

```bash
docker tag vrnetlab/vr-iosvl2:<tag> cisco-iosvl2:latest
```

For VPCS host nodes (`type: vpcs`), build or pull a lightweight VPCS/Linux container image tagged as `vpcs:latest` (or set `image:` in `lab.yaml` to your preferred VPCS/Alpine image).

## 3. Enable the Containerlab Runtime

In `.env` (copied from `.env.example`):

```env
NETLAB_RUNTIME_DRIVER=containerlab
NETLAB_CONTAINER_CPU_LIMIT_SWITCH=1.0
NETLAB_CONTAINER_MEMORY_LIMIT_SWITCH=1024m
NETLAB_CONTAINER_CPU_LIMIT_HOST=0.25
NETLAB_CONTAINER_MEMORY_LIMIT_HOST=128m
```

Restart the production stack:

```bash
docker compose -f docker-compose.prod.yml up -d --build
```

Each browser session will spin up an isolated `containerlab` topology with its own `mgmt` Docker bridge (`172.30.<octet>.0/24`), `external-access: false`, and per-container CPU/memory limits.
