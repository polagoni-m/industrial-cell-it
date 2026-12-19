#!/usr/bin/env bash
# Capture DNP3 / Modbus (PLC namespace) and OPC UA (server namespace) traffic
# for CAPTURE_S seconds while a short order runs, then decode with tshark.
set -euo pipefail
cd "$(dirname "$0")/.."
export CAPTURE_S="${CAPTURE_S:-20}"
mkdir -p results/pcap
docker compose --profile capture build capture >/dev/null
docker compose --profile capture up -d capture capture-opcua
sleep 2
# new OPC UA session during the capture (historian reconnect) + some cell activity
docker compose restart historian >/dev/null
docker compose --profile test run --rm -T --entrypoint python fat -m bench.production_run --qty 3 --stop-at 0 \
    --out /tmp/capture_run >/dev/null 2>&1 || true
sleep "$((CAPTURE_S))"
docker compose --profile capture rm -sf capture capture-opcua >/dev/null
docker compose --profile capture run --rm -T --entrypoint bash -v "$PWD/tools:/tools:ro" capture /tools/decode_pcap.sh
