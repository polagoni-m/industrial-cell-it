#!/usr/bin/env bash
# Measure the zone reachability matrix: one probe container per zone (each
# attached to that zone's network only) tries every service IP:port in
# config/zones.yaml; then merge into results/security/reachability_matrix.*
set -euo pipefail
cd "$(dirname "$0")/.."
docker run --rm -v "$PWD:/w" industrial-cell-it/python:dev chown -R "$(id -u):$(id -g)" /w/results 2>/dev/null || true
mkdir -p results/security
# nftables drop counter of the drive's UDP rule (Class 1 I/O + ListIdentity)
udp_drops() {
    docker compose exec -T enip-drive nft list table inet hostfw \
        | awk '/udp dport/ && /counter/ {for (i = 1; i <= NF; i++) if ($i == "packets") print $(i + 1)}' | head -1
}
d0=$(udp_drops)
for z in ent ops ctl fld; do
    docker compose --profile probe run --rm -T "probe-$z"
done
d1=$(udp_drops)
# the fld probe sends 20 datagrams to UDP 2222 of the drive (the other probes
# cannot route there), and the ListIdentity request to UDP 44818 is one more
printf '{"enip-drive 172.30.10.40": {"ports": "udp 44818,2222", "sent_from_fld": 21, "dropped": %d}}\n' \
    "$((d1 - d0))" > results/security/udp_drop_counters.json
cat results/security/udp_drop_counters.json
docker compose --profile probe run --rm -T --entrypoint python -v "$PWD/results:/app/results" probe-ops \
    tools/reachability_report.py
