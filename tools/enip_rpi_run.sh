#!/usr/bin/env bash
# EtherNet/IP I/O timing over a long run: the scanner is restarted (fresh
# statistics, new Forward Open), tcpdump records UDP 2222 / 44818 in the PLC's
# network namespace for ENIP_RUN_S seconds while a 120-part MES work order
# runs, then the capture is decoded with cell/enip/pcap.py. The capture starts
# after the Forward Open, so the O->T connection id and the RPI come from the
# scanner's stats file.
#   bash tools/enip_rpi_run.sh     -> results/enip/rpi_run.json, results/order_run/*
# The raw capture (about 10 MB for 10 minutes) stays in results/enip/raw/ and
# is not committed.
set -euo pipefail
cd "$(dirname "$0")/.."
DUR="${ENIP_RUN_S:-600}"
RAW="$PWD/results/enip/raw"
docker run --rm -v "$PWD/results:/w" industrial-cell-it/python:dev sh -c "mkdir -p /w/enip/raw && chmod 777 /w/enip /w/enip/raw"
docker compose restart enip-scanner >/dev/null
sleep 3
ENIP_PCAP_DIR="$RAW" ENIP_PCAP=enip_run.pcap CAPTURE_S="$DUR" docker compose --profile capture up -d capture-enip
t0=$(date +%s)
docker compose --profile test run --rm -T --entrypoint python fat -m bench.order_run --qty 120 --ideal-cycle-s 3.6
cap="$(docker compose --profile capture ps -a -q capture-enip)"
echo "order finished after $(( $(date +%s) - t0 )) s; waiting for the ${DUR} s capture"
docker wait "$cap" >/dev/null || true
docker compose --profile capture rm -sf capture-enip >/dev/null
docker compose --profile test run --rm -T --entrypoint sh -v "$RAW:/raw:ro" fat -c \
    "cp /audit/enip_stats.json results/enip/rpi_run_scanner_stats.json \
     && python -m cell.enip.pcap /raw/enip_run.pcap --scanner-stats results/enip/rpi_run_scanner_stats.json \
          --json results/enip/rpi_run_pcap.json > /dev/null"
python3 - <<'PY'
import json
p = json.load(open("results/enip/rpi_run_pcap.json"))
s = json.load(open("results/enip/rpi_run_scanner_stats.json"))
out = {
    "what": "Class 1 I/O between the scanner (PLC namespace) and the drive during a 120-part order; "
            "wire timing from tcpdump timestamps in the PLC namespace, application timing from the scanner",
    "capture_s": p["io"] and max(v["duration_s"] for v in p["io"].values()),
    "rpi_ms": p["rpi_ms"],
    "wire": {k: {kk: vv for kk, vv in v.items() if not kk.startswith("hist")} for k, v in p["io"].items()},
    "scanner": {"state": s["state"], "counters": s["counters"], "t_o_interval": s["t_o_interval"],
                "o_t_interval": s["o_t_interval"], "timeout_ms": s["timeout_ms"]},
}
json.dump(out, open("results/enip/rpi_run.json", "w"), indent=1)
print(json.dumps(out, indent=1))
PY
