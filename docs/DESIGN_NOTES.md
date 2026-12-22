# Design notes

## What it does

A simulated conveyor + 6-axis robot pick cell and the plant IT around it,
run as Docker containers on one PC. An OpenPLC soft PLC runs a Structured
Text program that sequences a Python plant model (conveyor, feeder, photo
eyes, vision) and a UR5e in the URSim simulator. The conveyor drive is a
simulated EtherNet/IP adapter (OpENer stack) whose cyclic Class 1 I/O is
owned by a scanner beside the PLC. On top sit an OPC UA
server, a PostgreSQL historian, an ISA-95-style MES that computes OEE, a
DNP3 SCADA poll, a Modbus allow-list gateway and Docker-network zones. Every
part, signal and stop is simulated; nothing here was run against physical
equipment. The figures in `results/` are single runs on one desktop host.

## How it works

```mermaid
flowchart LR
  ERP["user / ERP<br/>(curl)"] -->|HTTP| MES["MES<br/>cell/mes/app.py"]
  MES -->|"recipe, Modbus :5020"| GW["allow-list gateway<br/>cell/security/modbus_gw.py"]
  GW -->|Modbus :502| PLC["OpenPLC soft PLC<br/>plc/st/*.st"]
  UA["OPC UA server<br/>cell/opcua/server.py"] -->|Modbus poll| PLC
  MES -->|OPC UA subscribe| UA
  HIS["historian logger<br/>cell/historian/logger.py"] -->|OPC UA subscribe| UA
  HIS -->|COPY| PG[("PostgreSQL<br/>cell/historian/schema.sql")]
  MES --> PG
  DM["DNP3 master<br/>cell/dnp3/master.py"] -->|class 0 poll| PLC
  PLC -->|Modbus master| PLANT["plant model<br/>cell/plant/model.py"]
  PLC -->|"GP registers, DO0"| UR["URSim UR5e<br/>robot/cell_program.script"]
  SC["EtherNet/IP scanner<br/>cell/enip/scanner.py"] <-->|"%MW40-47, localhost Modbus"| PLC
  SC <-->|"Class 1 I/O UDP 2222, RPI 10 ms"| DRV["drive M1 adapter<br/>enip/conveyor_drive.c"]
  DRV -->|motor shaft speed| PLANT
  FAT["FAT harness<br/>tests/system"] -.->|measures| PLANT
  FAT -.->|RTDE| UR
```

1. **I/O map** ([`cell/iomap.py`](../cell/iomap.py)): one table of every
   PLC address, Modbus register, URScript register and DNP3 point. Unit tests
   ([`tests/unit/test_iomap.py`](../tests/unit/test_iomap.py)) check it
   against the ST declarations, the OpenPLC Modbus master config and the
   robot program, so a renamed or moved signal fails CI.
2. **PLC program** ([`plc/st/10_prg_pick_cell.st`](../plc/st/10_prg_pick_cell.st)):
   state machine (IDLE, STARTING, RUNNING, STOPPING/COMPLETE, FAULTED,
   ESTOP), conveyor sequence, sequence-numbered robot handshake, 13 alarm
   bits, interlocks (conveyor run and start also need the EtherNet/IP link
   up and the drive ready) and recipe checks; 10 ms task.
3. **Plant model** ([`cell/plant/model.py`](../cell/plant/model.py),
   served by [`cell/plant/server.py`](../cell/plant/server.py)): steps the
   belt, feeder and parts, exposes them as Modbus remote I/O and records
   release/place events that the benchmarks read. The belt follows the
   drive's simulated motor shaft (a UDP datagram every 5 ms).
4. **EtherNet/IP drive and scanner** ([`enip/conveyor_drive.c`](../enip/conveyor_drive.c),
   [`cell/enip/scanner.py`](../cell/enip/scanner.py),
   [`cell/enip/codec.py`](../cell/enip/codec.py),
   [`cell/enip/pcap.py`](../cell/enip/pcap.py)): the drive is an OpENer
   adapter with its own application layer (assemblies 100 / 150 / 151); the
   scanner does ListIdentity, Forward Open with RPI 10 ms both ways, a
   producer thread on an absolute 10 ms schedule, a consumer that times the
   connection out, Forward Close, and bridges the I/O to the PLC over
   %MW40-47. The pcap decoder recomputes intervals and sequence gaps from
   tcpdump captures.
5. **Robot** ([`robot/cell_program.script`](../robot/cell_program.script),
   [`cell/robot/ursim.py`](../cell/robot/ursim.py)): URScript with a
   heartbeat thread, a motion thread and a permit watchdog; uploaded on the
   secondary interface, powered over the Dashboard server.
6. **OPC UA** ([`cell/opcua/server.py`](../cell/opcua/server.py),
   [`cell/security/pki.py`](../cell/security/pki.py)): a gateway that polls
   the PLC over Modbus and serves read-only variables on one
   Basic256Sha256 SignAndEncrypt endpoint with pinned client certificates.
7. **Historian** ([`cell/historian/`](../cell/historian/)): subscribes to the
   tags in [`config/historian_tags.yaml`](../config/historian_tags.yaml),
   applies an exception deadband per tag
   ([`deadband.py`](../cell/historian/deadband.py)), writes batches with COPY
   and answers range, bucket, latest-value and time-weighted queries
   ([`queries.py`](../cell/historian/queries.py)).
8. **MES** ([`cell/mes/app.py`](../cell/mes/app.py),
   [`isa95.py`](../cell/mes/isa95.py), [`oee.py`](../cell/mes/oee.py)):
   products and work orders, release = recipe download through the gateway,
   follows the PLC state over OPC UA and closes the order with OEE.
9. **Security** ([`cell/security/`](../cell/security/)): the Modbus gateway
   parses every frame and checks it against
   [`config/modbus_allowlist.yaml`](../config/modbus_allowlist.yaml); every
   decision goes to a hash-chained audit log
   ([`audit.py`](../cell/security/audit.py)); the zone model
   ([`config/zones.yaml`](../config/zones.yaml)) is checked from outside by
   probes ([`reachability.py`](../cell/security/reachability.py)), TCP
   connects plus EtherNet/IP ListIdentity over UDP. See
   [`zones_conduits.md`](zones_conduits.md).
10. **DNP3** ([`cell/dnp3/codec.py`](../cell/dnp3/codec.py),
   [`master.py`](../cell/dnp3/master.py)): own link/transport/application
   codec and a class 0 poll of the OpenPLC outstation.
11. **FAT and reports** ([`tests/system/`](../tests/system/),
    [`tools/fat_report.py`](../tools/fat_report.py),
    [`tools/reachability_report.py`](../tools/reachability_report.py)):
    pytest checklist run in a container that reaches every zone; the reports
    are rebuilt from the junit file and the probe files.

## Key equations

**OEE** ([`cell/mes/oee.py`](../cell/mes/oee.py), `compute`):

$$A = \frac{t_{run}}{t_{planned}}, \qquad P = \frac{t_{ideal}\,N_{total}}{t_{run}}, \qquad Q = \frac{N_{good}}{N_{total}}, \qquad OEE = A \cdot P \cdot Q$$

$t_{planned}$ is the order window (start command to order complete),
$t_{run}$ the time the PLC reported RUNNING or STOPPING inside it
(`state_durations`), $t_{ideal}$ the stated nameplate cycle time from the
product definition (3.6 s in the order run, not measured), $N_{good}$ and
$N_{total}$ the MES counts. $P$ is not capped at 1.

**Deadband (exception) test** ([`cell/historian/deadband.py`](../cell/historian/deadband.py), `DeadbandFilter.offer`):
a value $v_t$ with quality $q_t$ is stored when

$$v_{last} = \varnothing \;\lor\; q_t \ne q_{last} \;\lor\; |v_t - v_{last}| > d \;\lor\; t - t_{last} \ge T_{max}$$

with $d$ the absolute deadband of the tag (for $d = 0$: any change) and
$T_{max}$ its max interval. The reported reduction is $1 - n_{stored}/n_{received}$.

**Time-weighted average of a step signal** ([`cell/historian/queries.py`](../cell/historian/queries.py), `TIME_WEIGHTED`):

$$\bar v = \frac{\sum_i v_i\,(t_{i+1} - t_i)}{\sum_i (t_{i+1} - t_i)}$$

over the good-quality samples in $[t_0, t_1)$; the last sample holds until $t_1$.

**Recipe checksum** ([`cell/iomap.py`](../cell/iomap.py), `recipe_checksum`; same formula in the ST program):

$$c = \Big(\sum_{k=30}^{35} w_k \bmod 2^{16}\Big) \oplus \mathtt{0xA5A5}$$

over the six recipe words %MW30..%MW35.

**DNP3 link CRC** ([`cell/dnp3/codec.py`](../cell/dnp3/codec.py), `crc16`):
CRC-16/DNP, generator $x^{16}+x^{13}+x^{12}+x^{11}+x^{10}+x^8+x^6+x^5+x^2+1$
(0x3D65, processed bit-reflected as 0xA6BC), initial value 0, result
complemented; one CRC per 8-byte header and per 16-byte data block.

**Audit hash chain** ([`cell/security/audit.py`](../cell/security/audit.py), `_digest`):

$$h_i = \mathrm{SHA256}(h_{i-1} \,\|\, \mathrm{canon}(r_i)), \qquad h_0 = 0^{64}$$

where $\mathrm{canon}(r_i)$ is the record body as sorted-key compact JSON
(including $h_{i-1}$ as `prev`). Changing, removing or reordering a line
breaks every later hash.

**EtherNet/IP connection timeout** ([`cell/enip/scanner.py`](../cell/enip/scanner.py), `Scanner.__init__`):

$$T_{timeout} = RPI \times m = 10\,\mathrm{ms} \times 16 = 160\,\mathrm{ms}$$

with $RPI$ the requested packet interval and $m$ the timeout multiplier
sent in the Forward Open; no T→O datagram for $T_{timeout}$ closes the
connection.

**Lost datagrams by sequence number** ([`cell/enip/codec.py`](../cell/enip/codec.py) `seq_gap`, [`cell/enip/pcap.py`](../cell/enip/pcap.py) `io_timing`):

$$g(s_{i-1}, s_i) = \big((s_i - s_{i-1}) \bmod 2^{32}\big) - 1, \qquad N_{lost} = \sum_i \max\big(0, g(s_{i-1}, s_i)\big)$$

over the encapsulation sequence numbers $s_i$ of one connection id in
capture order. A gap of more than 1 s with $g = 0$ is counted as a clock
step of the capturing host and left out of the interval statistics.

**Throughput** ([`bench/order_run.py`](../bench/order_run.py)): steady-state
parts/h $= 3600 / \overline{\Delta t}$ over place-to-place intervals
$\Delta t$ shorter than three times their median (this drops the interval
that spans the guard stop); overall parts/h $= 3600\,N / t_{wall}$.

## Design choices

* **Structured Text over ladder** for the PLC program, because a state
  machine with a handshake and latched alarms is easier to diff and review
  as text and matiec compiles it for OpenPLC.
* **Sequence-numbered robot handshake over level bits**, because a stale
  "done" or "aborted" from an earlier command could otherwise be taken for
  the current one; the FAT found exactly that case after a recovery.
* **One I/O map module checked against every consumer** over hand-kept
  copies in each language, because the ST, URScript, OpenPLC config and
  DNP3 map then cannot drift without a unit test failing.
* **Narrow tag/sample table with a `(tag_id, ts)` index plus a per-tag
  LATERAL probe for "latest value"** over `DISTINCT ON`, because the
  `DISTINCT ON` form scanned the whole table (both are timed in
  `results/historian/historian_bench.json`).
* **Exception deadband with a max interval** over storing every
  notification, because the heartbeat changes every 100 ms; the keep-alive
  row keeps flat signals visible in range queries.
* **Docker networks plus nftables inside the dual-homed containers'
  namespaces** over host firewall rules, because the host could not be
  changed; the result is measured by probes from every zone rather than
  trusted from configuration.
* **EtherNet/IP scanner beside the PLC, own Class 1 code** over a library,
  because OpenPLC has no scanner and pycomm3 covers explicit messaging only;
  writing Forward Open and the I/O datagrams by hand (with byte-level unit
  tests) keeps the connection sizes, RPI and timeout visible. The PLC still
  watches the scanner heartbeat and the drive's update counter itself.
* **Own DNP3 master codec** over Python bindings, because the bindings
  would not build here; Wireshark's dissector was used as a cross-check
  (`results/pcap/decode.md`).
* **Measurements taken from outside the PLC** (plant I/O node, RTDE) over
  the PLC's own view of its timing, so the PLC cannot grade itself.

## Limits and assumptions

* Everything is simulated on one PC: soft PLC, plant model, URSim. The
  E-stop is a software input and a URScript stop, not a safety function;
  the stop times are not stopping distances.
* Each result is one run on one desktop (Docker Engine in WSL 2); timing
  depends on host load. The historian figures come from the run before the
  EtherNet/IP drive was added (that code is unchanged). A repeat under heavy load gave slower figures (see
  the README); those files are not committed.
* The OEE ideal cycle time is a stated value, not measured.
* URSim poses are arbitrary points; no collision model; the URSim image tag
  is not pinned.
* DNP3: class 0 reads only, no events, no Secure Authentication. Modbus and
  DNP3 are unauthenticated; the zone firewall is their only protection.
* Certificates are self-signed and pinned, no CA or revocation; the audit
  log is tamper-evident, not tamper-proof.
* PostgreSQL only; nothing was run on SQL Server or Oracle.
* EtherNet/IP: simulated drive, vendor id 0, no EDS file, not ODVA
  conformance-tested; point-to-point connections only; no CIP Security. The
  scanner is a Python program on a general-purpose OS; its jitter says
  nothing about a real PLC's I/O module. Kill times are measured from
  Docker's container `FinishedAt` timestamp.
* The MES is single-cell, single-user; there is no HMI.

## Where the numbers come from

| Result | Produced by | Output file |
|---|---|---|
| FAT 30 / 30 items passed | `docker compose --profile test run --rm fat` ([`tests/system/`](../tests/system/)), then [`tools/fat_report.py`](../tools/fat_report.py) | `results/fat/fat_summary.json`, `results/fat/FAT_report.md` |
| E-stop → conveyor output off 41.1 ms median, E-stop → robot stopped 189.6 ms median, input latency 21.0 ms, pick timeout 4.97 s, heartbeat alarm 1.122 s, DNP3 96 points / 0.36 ms, Forward Open round trip 0.311 ms | same FAT run | `results/fat/measurements.json` |
| 120-part order: 109 good, 11 scrap, OEE 0.8093, place-to-place median 3.825 s, 939.5 parts/h steady, 890.5 parts/h overall | [`bench/order_run.py`](../bench/order_run.py), run by [`tools/enip_rpi_run.sh`](../tools/enip_rpi_run.sh) during the Class 1 capture | `results/order_run/run_summary.json`, `part_cycles.csv`, `robot_rtde.csv` |
| Zone matrix: 76 flows (72 TCP, 4 UDP), 12 open, 64 blocked, 0 violations | [`tools/run_reachability.sh`](../tools/run_reachability.sh) ([`cell/security/reachability.py`](../cell/security/reachability.py)), then [`tools/reachability_report.py`](../tools/reachability_report.py) | `results/security/reachability_matrix.json`, `.md` |
| Historian: 13476 rows, 98.2% heartbeat reduction, COPY 52,619 rows/s, LATERAL 1.1 ms vs `DISTINCT ON` 1127.47 ms | [`bench/historian_bench.py`](../bench/historian_bench.py) | `results/historian/historian_bench.json` |
| OPC UA: 0 of 498 MSG frames with a service id in clear; DNP3: 456 CRCs correct | [`tools/capture.sh`](../tools/capture.sh), [`tools/decode_pcap.sh`](../tools/decode_pcap.sh) | `results/pcap/decode.md` |
| EtherNet/IP Class 1 I/O, ~10 min: O→T 59,895 / T→O 59,898 datagrams, 0 lost by sequence number | [`tools/enip_rpi_run.sh`](../tools/enip_rpi_run.sh), [`cell/enip/pcap.py`](../cell/enip/pcap.py) | `results/enip/rpi_run.json` |
| Drive adapter killed (5 repeats): scanner timeout median 154.2 ms, conveyor output off median 175.9 ms | [`tools/enip_kill_test.sh`](../tools/enip_kill_test.sh) | `results/enip/kill_test.json` |
| Plots | [`tools/plots.py`](../tools/plots.py), [`tools/enip_plots.py`](../tools/enip_plots.py) | `results/order_run/*.png`, `robot_topview.gif`, `results/enip/rpi_intervals.png` |

The README results numbers are listed in
[`tools/readme_numbers.yaml`](../tools/readme_numbers.yaml) and checked
against these files by
[`tests/unit/test_readme_numbers.py`](../tests/unit/test_readme_numbers.py);
[`tests/unit/test_report_tools.py`](../tests/unit/test_report_tools.py)
regenerates the FAT report and zone matrix from their committed inputs.
