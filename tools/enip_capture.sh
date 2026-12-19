#!/usr/bin/env bash
# Short EtherNet/IP capture in the PLC's network namespace that contains a
# full connection life cycle: the scanner is restarted during the capture, so
# it sends Forward_Close, then RegisterSession, an Identity read, a new
# Forward_Open and Class 1 I/O. Decoded twice: with cell/enip/pcap.py and,
# as a cross-check, with tshark's ENIP/CIP dissectors (capture image).
#   bash tools/enip_capture.sh   -> results/pcap/enip_ns.pcap, enip_decode.md, enip_tshark.md
set -euo pipefail
cd "$(dirname "$0")/.."
export CAPTURE_S="${CAPTURE_S:-6}"
docker compose --profile capture build capture >/dev/null
docker run --rm -v "$PWD/results:/w" industrial-cell-it/python:dev chown -R "$(id -u):$(id -g)" /w/pcap 2>/dev/null || true
docker compose --profile capture up -d capture-enip >/dev/null
sleep 1.5
docker compose restart enip-scanner >/dev/null
docker wait "$(docker compose --profile capture ps -a -q capture-enip)" >/dev/null || true
docker compose --profile capture rm -sf capture-enip >/dev/null
docker compose --profile test run --rm -T --entrypoint python fat -c \
    "from pathlib import Path; from cell.enip import pcap; p = Path('results/pcap/enip_ns.pcap'); \
     Path('results/pcap/enip_decode.md').write_text('# EtherNet/IP capture decode (own decoder)\n\n' + pcap.markdown(p))"
docker compose --profile capture run --rm -T --entrypoint bash -v "$PWD/tools:/tools:ro" capture /tools/decode_enip_tshark.sh
