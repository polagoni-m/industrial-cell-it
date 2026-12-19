# Zone reachability matrix (measured)

Measured 2026-12-19 03:06:14 UTC by one probe container per zone. `OPEN` = TCP connect succeeded; `drop` = timeout (host firewall), `no-route` = network unreachable (different Docker network), `refused` = nothing listening. A `!` marks a result that differs from the zone model.

Flows tested: 68; open: 12 (expected 12); violations: 0.

| target | zone | port | protocol | from ent | from ops | from ctl | from fld |
|---|---|---|---|---|---|---|---|
| plant 172.30.10.10 | fld | 502 | Modbus TCP remote I/O | drop | no-route | no-route | OPEN |
| plant 172.30.10.10 | fld | 8000 | plant sim control API (test only) | drop | no-route | no-route | OPEN |
| plc 172.30.10.2 | fld | 502 | Modbus TCP server (%MW) | drop | no-route | no-route | drop |
| plc 172.30.10.2 | fld | 20000 | DNP3 outstation | drop | no-route | no-route | drop |
| ursim 172.30.10.20 | fld | 502 | robot Modbus server | drop | no-route | no-route | OPEN |
| ursim 172.30.10.20 | fld | 29999 | robot dashboard server | drop | no-route | no-route | OPEN |
| ursim 172.30.10.20 | fld | 30002 | robot secondary interface | drop | no-route | no-route | OPEN |
| ursim 172.30.10.20 | fld | 30004 | robot RTDE | drop | no-route | no-route | OPEN |
| opcua 172.30.20.10 | ctl | 4840 | OPC UA Basic256Sha256 | drop | no-route | drop | no-route |
| gw 172.30.20.11 | ctl | 5020 | Modbus TCP via allow-list gateway | drop | no-route | drop | no-route |
| plc 172.30.20.2 | ctl | 502 | Modbus TCP server (%MW) | drop | no-route | OPEN | no-route |
| plc 172.30.20.2 | ctl | 20000 | DNP3 outstation | drop | no-route | OPEN | no-route |
| opcua 172.30.30.10 | ops | 4840 | OPC UA Basic256Sha256 | drop | OPEN | no-route | no-route |
| gw 172.30.30.11 | ops | 5020 | Modbus TCP via allow-list gateway | drop | OPEN | no-route | no-route |
| postgres 172.30.30.20 | ops | 5432 | PostgreSQL (historian + MES DB) | drop | OPEN | no-route | no-route |
| mes 172.30.30.30 | ops | 8000 | HTTP REST (MES API) | drop | drop | no-route | no-route |
| mes 172.30.40.30 | ent | 8000 | HTTP REST (MES API) | OPEN | no-route | no-route | no-route |
