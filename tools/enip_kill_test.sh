#!/usr/bin/env bash
# EtherNet/IP connection-loss test: kill the drive adapter container while the
# conveyor runs, N times, and measure detection and safe state (bench/enip_kill.py
# runs in the fat container; this script does the killing and restarting).
#   bash tools/enip_kill_test.sh [N]      -> results/enip/kill_test.json
set -euo pipefail
cd "$(dirname "$0")/.."
N="${1:-5}"
sync=results/enip/.sync
docker run --rm -v "$PWD/results:/w" industrial-cell-it/python:dev sh -c "rm -rf /w/enip/.sync; mkdir -p /w/enip/.sync; chmod 777 /w/enip /w/enip/.sync"
cid="$(docker compose ps -q enip-drive)"
docker compose --profile test run -d --name icit-enip-kill --entrypoint python fat -m bench.enip_kill --repeats "$N" >/dev/null
wait_for() { for _ in $(seq 1 30000); do [ -e "$1" ] && return 0; sleep 0.002; done; echo "timeout waiting for $1" >&2; exit 1; }
for i in $(seq 1 "$N"); do
    wait_for "$sync/ready_$i"
    docker kill -s KILL "$cid" >/dev/null
    docker inspect -f '{{.State.FinishedAt}}' "$cid" > "$sync/.tmp" && mv "$sync/.tmp" "$sync/killed_$i"
    wait_for "$sync/faulted_$i"
    sleep 1
    docker compose start enip-drive >/dev/null 2>&1
    docker inspect -f '{{.State.StartedAt}}' "$cid" > "$sync/.tmp" && mv "$sync/.tmp" "$sync/restarted_$i"
    echo "repeat $i: killed $(cat "$sync/killed_$i"), restarted $(cat "$sync/restarted_$i")"
done
docker wait icit-enip-kill >/dev/null
docker logs icit-enip-kill 2>&1 | tail -n 30
docker rm icit-enip-kill >/dev/null
docker run --rm -v "$PWD/results:/w" industrial-cell-it/python:dev sh -c "rm -rf /w/enip/.sync; chown -R $(id -u):$(id -g) /w/enip"
