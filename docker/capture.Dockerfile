# Packet capture / protocol decode tools (tcpdump, tshark) for results/pcap.
FROM debian:trixie-slim
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends tcpdump tshark \
 && rm -rf /var/lib/apt/lists/*
