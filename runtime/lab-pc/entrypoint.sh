#!/bin/sh
set -eu

# Optional initial configuration from explicit environment variables:
#   NETLAB_PC_NODE_ID
#   NETLAB_PC_INTERFACE
#   NETLAB_PC_IP_CIDR
#   NETLAB_PC_GATEWAY
#   NETLAB_PC_DISALLOW_INTERFACES (comma-separated, optional)
if [ -n "${NETLAB_PC_NODE_ID:-}" ] && [ -n "${NETLAB_PC_INTERFACE:-}" ] && [ -n "${NETLAB_PC_IP_CIDR:-}" ] && [ -n "${NETLAB_PC_GATEWAY:-}" ]; then
    /usr/local/bin/netlab-pc-ctl configure \
        --node-id "${NETLAB_PC_NODE_ID}" \
        --interface "${NETLAB_PC_INTERFACE}" \
        --ip-cidr "${NETLAB_PC_IP_CIDR}" \
        --gateway "${NETLAB_PC_GATEWAY}" \
        --disallow-interfaces "${NETLAB_PC_DISALLOW_INTERFACES:-}"
fi

# Keep endpoint alive cleanly without requiring an interactive learner terminal.
exec sleep infinity
