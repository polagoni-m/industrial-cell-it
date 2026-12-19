#!/usr/bin/env bash
# Measure the zone reachability matrix: one probe container per zone (each
# attached to that zone's network only) tries every service IP:port in
# config/zones.yaml; then merge into results/security/reachability_matrix.*
set -euo pipefail
cd "$(dirname "$0")/.."
docker run --rm -v "$PWD:/w" industrial-cell-it/python:dev chown -R "$(id -u):$(id -g)" /w/results 2>/dev/null || true
mkdir -p results/security
for z in ent ops ctl fld; do
    docker compose --profile probe run --rm -T "probe-$z"
done
docker compose --profile probe run --rm -T --entrypoint python -v "$PWD/results:/app/results" probe-ops \
    tools/reachability_report.py
