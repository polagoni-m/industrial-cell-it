# Zone reachability matrix (measured)

Measured 2026-12-19 13:12:47 UTC by one probe container per zone. `OPEN` = TCP connect succeeded; `drop` = timeout (host firewall), `no-route` = network unreachable (different Docker network), `refused` = nothing listening. A `!` marks a result that differs from the zone model.

Flows tested: 76; open: 12 (expected 12); violations: 0.

| target | zone | port | protocol | from ent | from ops | from ctl | from fld |
|---|---|---|---|---|---|---|---|
| plant 172.30.10.10 | fld | 502/tcp | Modbus TCP remote I/O | drop | no-route | no-route | OPEN |
| plant 172.30.10.10 | fld | 8000/tcp | plant sim control API (test only) | drop | no-route | no-route | OPEN |
| plc 172.30.10.2 | fld | 502/tcp | Modbus TCP server (%MW) | drop | no-route | no-route | drop |
| plc 172.30.10.2 | fld | 20000/tcp | DNP3 outstation | drop | no-route | no-route | drop |
| ursim 172.30.10.20 | fld | 502/tcp | robot Modbus server | drop | no-route | no-route | OPEN |
| ursim 172.30.10.20 | fld | 29999/tcp | robot dashboard server | drop | no-route | no-route | OPEN |
| ursim 172.30.10.20 | fld | 30002/tcp | robot secondary interface | drop | no-route | no-route | OPEN |
| ursim 172.30.10.20 | fld | 30004/tcp | robot RTDE | drop | no-route | no-route | OPEN |
| enip-drive 172.30.10.40 | fld | 44818/tcp | EtherNet/IP explicit messaging | drop | no-route | no-route | drop |
| enip-drive 172.30.10.40 | fld | 44818/udp | EtherNet/IP ListIdentity | drop | no-route | no-route | drop |
| opcua 172.30.20.10 | ctl | 4840/tcp | OPC UA Basic256Sha256 | drop | no-route | drop | no-route |
| gw 172.30.20.11 | ctl | 5020/tcp | Modbus TCP via allow-list gateway | drop | no-route | drop | no-route |
| plc 172.30.20.2 | ctl | 502/tcp | Modbus TCP server (%MW) | drop | no-route | OPEN | no-route |
| plc 172.30.20.2 | ctl | 20000/tcp | DNP3 outstation | drop | no-route | OPEN | no-route |
| opcua 172.30.30.10 | ops | 4840/tcp | OPC UA Basic256Sha256 | drop | OPEN | no-route | no-route |
| gw 172.30.30.11 | ops | 5020/tcp | Modbus TCP via allow-list gateway | drop | OPEN | no-route | no-route |
| postgres 172.30.30.20 | ops | 5432/tcp | PostgreSQL (historian + MES DB) | drop | OPEN | no-route | no-route |
| mes 172.30.30.30 | ops | 8000/tcp | HTTP REST (MES API) | drop | drop | no-route | no-route |
| mes 172.30.40.30 | ent | 8000/tcp | HTTP REST (MES API) | OPEN | no-route | no-route | no-route |

UDP ports that never reply by design (Class 1 I/O, simulated motor shaft): each probe in the same subnet sent 20 datagrams; the target's nftables drop counter before and after the probes:

| target | port | sent from fld probe | firewall drops counted |
|---|---|---|---|
| enip-drive 172.30.10.40 | udp 44818,2222 | 21 | 21 |
