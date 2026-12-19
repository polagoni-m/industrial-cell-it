#!/bin/bash
# Start the OpenPLC runtime core headless (no web UI):
#   1. write mbconfig.cfg so the runtime polls the plant I/O node and the
#      robot controller as Modbus slave devices
#   2. start the runtime; the PLC program starts scanning immediately
#   3. over the runtime's local command socket (port 43628) start the Modbus
#      TCP server (Level-2 side) and the DNP3 outstation - the same commands
#      the OpenPLC web UI sends
set -euo pipefail

PLANT_HOST="${PLANT_HOST:-plant}"
PLANT_PORT="${PLANT_PORT:-502}"
ROBOT_HOST="${ROBOT_HOST:-ursim}"
ROBOT_PORT="${ROBOT_PORT:-502}"
IO_POLL_MS="${IO_POLL_MS:-20}"
IO_TIMEOUT_MS="${IO_TIMEOUT_MS:-200}"
MODBUS_PORT="${MODBUS_PORT:-502}"
DNP3_PORT="${DNP3_PORT:-20000}"

cd /opt/openplc

# libmodbus' modbus_new_tcp() wants a dotted IPv4 address, not a host name
resolve() {
    local ip=""
    for _ in $(seq 1 300); do
        ip="$(getent ahostsv4 "$1" | awk 'NR==1 {print $1}')" || true
        [ -n "${ip}" ] && { echo "${ip}"; return 0; }
        sleep 0.2
    done
    echo "entrypoint: cannot resolve host '$1'" >&2
    return 1
}
PLANT_IP="$(resolve "${PLANT_HOST}")"
ROBOT_IP="$(resolve "${ROBOT_HOST}")"

sed -e "s/@PLANT_IP@/${PLANT_IP}/" -e "s/@PLANT_PORT@/${PLANT_PORT}/" \
    -e "s/@ROBOT_IP@/${ROBOT_IP}/" -e "s/@ROBOT_PORT@/${ROBOT_PORT}/" \
    -e "s/@POLL_MS@/${IO_POLL_MS}/" -e "s/@TIMEOUT_MS@/${IO_TIMEOUT_MS}/" \
    mbconfig.cfg.in > mbconfig.cfg
echo "entrypoint: plant ${PLANT_IP}:${PLANT_PORT}, robot ${ROBOT_IP}:${ROBOT_PORT}, poll ${IO_POLL_MS} ms"

./openplc &
PLC_PID=$!
trap 'kill -TERM ${PLC_PID} 2>/dev/null; wait ${PLC_PID}' TERM INT

send_cmd() {
    for _ in $(seq 1 100); do
        if exec 3<>/dev/tcp/127.0.0.1/43628 2>/dev/null; then
            printf '%s\n' "$1" >&3
            read -r -t 2 reply <&3 || reply="(no reply)"
            exec 3>&-
            echo "entrypoint: $1 -> ${reply}"
            return 0
        fi
        sleep 0.1
    done
    echo "entrypoint: runtime command socket did not come up" >&2
    kill -TERM "${PLC_PID}" || true
    exit 1
}
send_cmd "start_modbus(${MODBUS_PORT})"
if [ "${DNP3_PORT}" != "0" ]; then
    send_cmd "start_dnp3(${DNP3_PORT})"
fi

wait "${PLC_PID}"
