FROM alpine:3.21

RUN apk add --no-cache \
    python3 \
    iproute2 \
    net-tools \
    iputils \
    tini

COPY netlab_pc_agent.py /usr/local/lib/netlab_pc_agent.py
COPY entrypoint.sh /usr/local/bin/netlab-pc-entrypoint

RUN chmod 0755 /usr/local/lib/netlab_pc_agent.py /usr/local/bin/netlab-pc-entrypoint && \
    ln -sf /usr/local/lib/netlab_pc_agent.py /usr/local/bin/netlab-pc-ctl && \
    mkdir -p /run/netlab-pc

ENTRYPOINT ["/sbin/tini", "--", "/usr/local/bin/netlab-pc-entrypoint"]
