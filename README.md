# industrial-cell-it

A conveyor + 6-axis robot pick cell and the plant IT around it, built as one
simulated system on one PC: an OpenPLC soft PLC (IEC 61131-3 Structured Text)
runs the cell, a UR5e in the **URSim simulator** (Universal Robots' official
simulator) runs a URScript program with an I/O handshake to the PLC, the
conveyor drive is an **EtherNet/IP adapter** (OpENer stack) that exchanges
cyclic Class 1 I/O with a scanner beside the PLC, and the
IT side adds an OPC UA server (Basic256Sha256), a PostgreSQL historian, an
ISA-95-style MES with OEE, a DNP3 SCADA link, IEC 62443-style zones and
conduits enforced with Docker networks and per-service firewalls, and an
automated FAT that writes its own report.

Everything is software. There is no physical equipment; numbers below come
from runs on one desktop and are committed under `results/`.

![Top view of the URSim UR5e TCP during the order run (RTDE log)](results/order_run/robot_topview.gif)

## Results (measured, committed)

Each figure is from a single run on one desktop host (Docker Engine in WSL 2),
measured on that host. The FAT, the order run, the zone matrix and the
EtherNet/IP measurements are from the run with the EtherNet/IP drive in the
loop; the historian figures are from the earlier run (that code is unchanged).
An earlier repeat of the 26-item FAT (before EtherNet/IP) on the same PC while
other heavy jobs were running (load average about 30 on 12 threads) passed
again but gave slower numbers: 3.96 s median place-to-place, OEE 0.6741 (two
missed grips under load), E-stop to robot stop 208.6 ms median, `DISTINCT ON`
1193.66 ms vs LATERAL 0.66 ms. Those repeat files are not committed; treat the
table as one sample, not a distribution. All times are in the clock of the WSL 2
VM, and that clock ran 10 % slow: checked by hand after the EtherNet/IP run
(60.0 s in the VM = 66.8 s on the host) and again later over 121 s and over
4001 s (`results/enip/vm_clock_check.json`). The VM kernel's tick was 9000
instead of 10000 (adjtimex), so CLOCK_MONOTONIC and CLOCK_REALTIME ran at
0.900 of real time while the unadjusted CLOCK_MONOTONIC_RAW agreed with the
Windows clock. The scanner, OpENer and tcpdump all use the slowed clocks, so
the 10 ms RPI below is 10 ms of VM time: in host time the I/O ran at 90.0
datagrams/s (one per 11.1 ms) and the 160 ms timeout is about 178 ms. Divide
a time in this table by 0.90 for host time; packet counts, losses and jitter
relative to the RPI do not depend on it.

| What | Result | Source |
|---|---|---|
| Automated FAT | **30 / 30** items passed | `results/fat/FAT_report.md`, `fat_summary.json` |
| 120-part work order (MES → PLC → robot, conveyor on the EtherNet/IP drive) | 109 good, 11 scrap, OEE **0.7358** (A 0.9524 × P 0.8506 × Q 0.9083) | `results/order_run/run_summary.json` |
| Place-to-place interval, steady state | median **3.79 s**, 950.3 parts/h; 808.7 parts/h over the whole order incl. a 20 s guard stop | same |
| Part cycle (feeder release → placed) | median 5.62 s | same |
| E-stop → PLC drops conveyor run output (5 repeats) | median 35.1 ms, max 39.8 ms | `results/fat/measurements.json` FAT-ES-03 |
| E-stop → robot TCP stopped (RTDE, 5 repeats) | median 185.3 ms, max 188.7 ms | FAT-ES-01 |
| Field input → PLC input image | median 21.0 ms | FAT-IO-01 |
| Robot pick timeout (5 % speed slider) | trips after 4.97 s (recipe 5.0 s) | FAT-RB-02 |
| Robot program stopped → heartbeat alarm | 1.14 s (1 s watchdog) | FAT-RB-03 |
| Zone reachability matrix (4 single-zone probes, TCP + UDP) | 76 flows, 12 open (all expected), 64 blocked, **0 violations**; UDP 44818/2222 to the drive from the field probe: 21 datagrams sent, 21 counted by the drive's nftables drop rule | `results/security/reachability_matrix.md`, `udp_drop_counters.json` |
| Modbus allow-list gateway | 6 forbidden request types refused with Modbus exceptions; audit log hash-chain verified (12 denied requests in the log, accumulated over all runs on that volume) | FAT-SEC-01 |
| Historian, live cell | 13476 rows for 20 tags; heartbeat deadband keeps 1.8 % of samples (98.2% reduction) | `results/historian/historian_bench.json` |
| Historian, 1,728,000-row backfill (20 tags × 24 h × 1 Hz) | COPY at 52,619 rows/s; 1 tag × 24 h → 1-min buckets in 65.34 ms (median) | same |
| "Latest value of every tag" on 1.73 M rows | 1.1 ms with a LATERAL index probe vs 1127.47 ms with `DISTINCT ON` (same table, same 40 result rows, median of 10 warm-cache runs each) | same |
| DNP3 master ↔ OpenPLC outstation | 96 points per poll, round trip 0.33 ms | FAT-COM-01 |
| EtherNet/IP Class 1 I/O, scanner ↔ drive, RPI 10 ms, ~10 min during the 120-part order (wire, tcpdump) | O→T 59,898 datagrams, T→O 59,897; **0 lost** by sequence number in both directions; interval p50 / p99 / max: O→T 10.0 / 10.086 / 13.348 ms, T→O 10.0 / 10.807 / 13.801 ms (19 VM clock steps left out, see below) | `results/enip/rpi_run.json` |
| Same run, scanner's own view (monotonic clock) | 60,445 T→O packets, 0 lost, 0 timeouts; T→O interval std 0.205 ms, max 13.812 ms | same |
| Drive adapter killed while the conveyor runs (5 repeats) | scanner timeout median 153.8 ms after the kill (limit 160 ms = RPI × 16; T→O silence when it fired 162.75-163.42 ms, the clock starts at the last packet, a few ms before Docker records the kill); PLC FAULTED with ENIP_COMM_LOST median 167.5 ms; conveyor run output off median 174.3 ms, max 180.0 ms; drive restart → new Forward Open median 799.8 ms | `results/enip/kill_test.json` |
| EtherNet/IP FAT items | Forward Open round trip 0.32 ms; speed reference 450 mm/s → drive actual 450 mm/s → belt 449.9 mm/s; 5 wrong Forward Opens / writes rejected with the expected CIP status | FAT-EIP-01..04 |

Every number in this README that comes from a result file is listed in
`tools/readme_numbers.yaml`; `tests/unit/test_readme_numbers.py` (run in CI)
fails if the README and the committed file disagree.

![RTDE log: TCP height, TCP speed and gripper output over 60 s](results/order_run/robot_tcp.png)
![Per-part cycle time; the tall bar is the part held during the guard stop](results/order_run/part_cycles.png)
![EtherNet/IP Class 1 I/O interval histogram over the 10-minute run](results/enip/rpi_intervals.png)

## Protocols

| Protocol | Used for | Implementation here | Protection here |
|---|---|---|---|
| **OPC UA** | PLC data to the MES and the historian | asyncua server (gateway over the PLC's Modbus), Basic256Sha256 SignAndEncrypt | pinned client certificates, username token, read-only variables |
| **EtherNet/IP (CIP)** | PLC ↔ conveyor drive M1: cyclic Class 1 I/O at a 10 ms RPI, explicit messages | drive = OpENer adapter (C) with my application layer; scanner = my own Python originator; pycomm3 for explicit reads in the FAT | field-zone firewall (TCP 44818, UDP 2222/44818 only from the scanner and the FAT laptop), exclusive owner, explicit writes to the output assembly refused; no CIP Security |
| **Modbus TCP** | PLC ↔ plant I/O node and URSim; MES recipe download | OpenPLC master/server, pymodbus | allow-list gateway with audit log |
| **DNP3** | SCADA class 0 poll | OpenPLC's OpenDNP3 outstation, my own master codec | zone firewall only (no Secure Authentication) |
| UR interfaces | robot program, power, logging | secondary 30002, Dashboard 29999, RTDE (ur_rtde) | field zone |

## Architecture

```mermaid
flowchart TB
  subgraph ENT["ent (L4)"]
    USER["user / ERP<br/>(host, curl)"]
  end
  subgraph OPS["ops (L3)"]
    MES["MES (FastAPI)<br/>ISA-95 work orders, OEE"]
    HIS["historian logger<br/>deadband + COPY"]
    PG[("PostgreSQL 16<br/>historian + MES")]
  end
  subgraph CTL["ctl (L2)"]
    UA["OPC UA server (asyncua)<br/>Basic256Sha256, pinned certs"]
    GW["Modbus allow-list gateway<br/>DPI + audit log"]
    PLC["OpenPLC soft PLC<br/>ST program, 10 ms task<br/>Modbus server :502, DNP3 :20000"]
    DM["DNP3 master<br/>(own codec)"]
    SC["EtherNet/IP scanner (Python)<br/>in the PLC's network namespace"]
  end
  subgraph FLD["fld (L1/L0)"]
    IO["plant simulator<br/>conveyor, feeder, eyes, vision<br/>Modbus remote I/O"]
    UR["URSim simulator UR5e<br/>URScript program"]
    DRV["conveyor drive M1<br/>EtherNet/IP adapter (OpENer)"]
  end
  USER -->|"HTTP :8000"| MES
  MES -->|"recipe download<br/>Modbus :5020"| GW
  MES -->|"OPC UA subscribe"| UA
  HIS -->|"OPC UA subscribe"| UA
  HIS --> PG
  MES --> PG
  GW -->|"Modbus :502"| PLC
  UA -->|"Modbus poll"| PLC
  DM -->|"DNP3 class 0 poll"| PLC
  PLC -->|"Modbus master: DI/coils/IR/HR"| IO
  PLC -->|"Modbus master: GP registers 128-135, DO0"| UR
  SC <-->|"%MW40-47 over Modbus, localhost"| PLC
  SC <-->|"Class 1 I/O UDP 2222, RPI 10 ms<br/>explicit TCP 44818"| DRV
  DRV -->|"motor shaft speed (UDP)"| IO
```

The zones and conduits (IEC 62443-3-2 vocabulary, not an assessment) are in
[`docs/zones_conduits.md`](docs/zones_conduits.md), with the conduit table,
how each one is enforced and the known gaps.

### The cell

* **PLC program** (`plc/st/`): state machine IDLE → STARTING → RUNNING →
  STOPPING/COMPLETE, FAULTED, ESTOP; conveyor sequence (feeder release,
  transport, stop at the pick eye); robot sequence with a sequence-numbered
  command/ack handshake (`cmd_seq`, `cmd_code`, `permit` → robot; `status`,
  `ack`, `heartbeat`, `step`, `done_count` ← robot); 13 alarms (latched trips
  with "reset only when the cause is gone", plus warnings); interlocks
  (conveyor never runs while the robot is in the pick zone; robot permit needs
  E-stop OK and guard closed; conveyor run and start need the EtherNet/IP
  drive link up and the drive ready); recipe download with range and checksum checks;
  counters, cycle time and a DNP3 summary block.
* **Robot program** (`robot/cell_program.script`, URScript): heartbeat thread,
  motion thread, permit watchdog that kills the motion thread and `stopj`s,
  pick/place with the gripper on DO0, a recovery command that drops a held
  part in the reject bin. Uploaded on the secondary interface (30002), robot
  powered via the Dashboard server (29999), logged over RTDE (ur_rtde).
* **I/O map** (`cell/iomap.py`) is the single source of truth; unit tests
  check it against the ST declarations, the OpenPLC Modbus master config, the
  URScript register constants and the DNP3 point map.

### EtherNet/IP: the conveyor drive

The conveyor motor M1 is driven by a simulated drive that is an EtherNet/IP
**adapter** (target); a **scanner** (originator) next to the PLC owns its I/O.
The plant simulator's belt follows the drive's simulated motor shaft (a UDP
datagram every 5 ms; no datagram for 50 ms = no torque), so the conveyor in
the cell only moves when the EtherNet/IP link carries a run command.

* **Adapter** (`enip/`): OpENer (open-source EtherNet/IP stack in C) fetched
  at a pinned commit and built in a two-stage Docker image (121 MB); my
  application layer `enip/conveyor_drive.c` replaces OpENer's sample
  application. Identity: vendor id 0 (no ODVA vendor id), device type 0x2B
  (generic keyable), product code 1, "icit conveyor drive M1 (sim)".

  | Assembly | Instance | Size | Content |
  |---|---|---|---|
  | T→O status (drive produces) | 100 | 12 B | status word (ready, running, at speed, fault, connected), actual speed mm/s, update counter, PLC heartbeat echo, fault code, rx counter |
  | O→T command (drive consumes) | 150 | 8 B | control word (run, fault reset), speed reference mm/s, PLC heartbeat, reserved |
  | Configuration | 151 | 4 B | acceleration, max speed (sent in the Forward Open data segment; zero or > 2000 mm/s rejected) |
  | Heartbeat (input-only / listen-only) | 152 / 153 | 0 B | |

  Drive behaviour: speed ramps to the reference only in run mode (run/idle
  header bit 0), with the run bit set and no fault; on a connection timeout
  it latches fault 1 (communication loss) and ramps to zero; the fault clears
  on a rising fault-reset bit. Explicit Set_Attribute_Single to the command
  assembly is refused (CIP status 0x0E), so only the connection owner moves
  the drive.
* **Scanner** (`cell/enip/scanner.py`, my own code): ListIdentity and an
  identity check (device type and product code) before every Forward Open;
  Forward Open with RPI 10 ms both ways, point-to-point, scheduled priority,
  fixed 14-byte connections (O→T = 2 B sequence count + 4 B run/idle header
  + 8 B data; T→O = 2 B + 12 B, modeless), timeout multiplier ×16, path
  `config 151 → O→T 150 → T→O 100` followed by the configuration data
  segment; a producer thread on an absolute 10 ms schedule, a consumer thread
  that times the connection out after RPI × 16 = 160 ms of T→O silence,
  Forward Close on stop, and a new connection attempt every second while down. It runs in the PLC
  container's network namespace (like a communication module in the PLC
  rack, source address 172.30.10.2) and bridges the I/O to the PLC through
  %MW40-47 on the PLC's own Modbus server at 127.0.0.1.
* **PLC side** (`plc/st/10_prg_pick_cell.st`): `EipLost` = connection not
  running, or the scanner heartbeat or the drive update counter frozen for
  500 ms; `EipReady` = link up and the drive ready. Conveyor run and the start
  permissive need `EipReady`; alarm 12 ENIP_COMM_LOST is a latched trip while
  the cell runs (warning when idle), and reset is refused while the link is
  down. The run bit and the recipe speed go to the drive; a fault reset is
  passed on as a 500 ms pulse.
* **Who does what**: OpENer = the adapter stack; pycomm3 = explicit messages
  in the FAT (Identity Get_Attributes_All); Forward Open / Forward Close,
  Class 1 I/O, connection timeouts, ListIdentity and the pcap decoder
  (`cell/enip/codec.py`, `pcap.py`) are my own code, because pycomm3 has no
  Class 1 originator (cpppo was not used). tshark is in the capture image
  only and was used as a cross-check of my decoder (`results/pcap/enip_tshark.md`).
* **Rejections the FAT checks** (FAT-EIP-04):

  | Request | Drive's answer |
  |---|---|
  | O->T assembly 199 | 0x01 connection failure, ext 0x012F inconsistent application path combination |
  | Set_Attribute_Single on assembly 150 | 0x0E attribute not settable |
  | T->O assembly 199 | 0x01 connection failure, ext 0x012F inconsistent application path combination |
  | input-only, T->O size 12 (drive produces 14) | 0x01 connection failure, ext 0x0128 invalid T->O network connection size (target expects 14 bytes) |
  | second exclusive owner | 0x01 connection failure, ext 0x0106 ownership conflict |

* **Capture**: `results/pcap/enip_ns.pcap` (tcpdump in the PLC namespace)
  holds a scanner restart: Forward Close and its reply, UnRegisterSession,
  RegisterSession, Identity read, Forward Open with the configuration data
  and its reply, then I/O on the new connection ids; decoded by
  `cell/enip/pcap.py` in `results/pcap/enip_decode.md` and by tshark in
  `results/pcap/enip_tshark.md` (no malformed packets reported).
* **Clock steps in the long capture**: the WSL 2 VM's clock ran slow and its
  wall clock was stepped forward about every 36 s; the 10-minute capture has
  19 intervals of 3.47-3.63 s in both directions at the
  same instant with consecutive sequence numbers (no datagram missing, no
  scanner timeout). The decoder reports those as `clock_steps` and leaves them
  out of the interval statistics.

### Plant IT and OT security

* **OPC UA** (`cell/opcua/`): one endpoint only, Basic256Sha256
  SignAndEncrypt; server and client certificates are generated at first start
  into a Docker volume (nothing is committed); client certificates are pinned;
  username token; all variables read-only. A capture shows no OPC UA service
  id in clear in 498 MSG frames (`results/pcap/decode.md`).
* **Historian** (`cell/historian/`): narrow tag/sample schema, per-tag
  absolute deadband with a max-interval heartbeat, COPY batches, downsampling
  with `date_bin`, time-weighted average, latest-per-tag query.
* **MES** (`cell/mes/`): products, work orders (CREATED → RELEASED → RUNNING
  → COMPLETED/ABORTED), release = recipe download through the gateway, start,
  abort, reset/resume; follows the cell over OPC UA and closes the order with
  the counts; OEE = availability × performance × quality.
* **Modbus gateway** (`cell/security/modbus_gw.py`): parses every frame,
  allow-list per client IP (function code + register range), Modbus exception
  for everything else, write rate limit, hash-chained JSON-lines audit log.
* **Segmentation**: one Docker network per zone (three are `internal`), only
  boundary services dual-homed, and nftables inside the dual-homed containers'
  own network namespaces (no host changes) so a service only accepts its
  conduit's subnet. `tools/run_reachability.sh` measures every service from
  every zone and compares with `config/zones.yaml`.
* **DNP3**: the OpenPLC runtime's built-in OpenDNP3 outstation; the master is
  my own codec (`cell/dnp3/`: link-layer CRC, transport reassembly, class 0
  read, g1/g10/g30/g40 parsing) because the Python DNP3 bindings would not
  build here. Wireshark's dissector agrees with the frames (all 456 link and
  data-chunk CRCs it checked were correct, `results/pcap/decode.md`).

### FAT

`tests/system/` is the FAT checklist as pytest: I/O checkout (inputs,
outputs, robot interface, analog), interlocks, E-stop chain, alarm trips and
resets, robot handshake / timeout / heartbeat loss / guard open with a part
in the gripper, comms and security (gateway, firewall, OPC UA, zone matrix,
DNP3, historian, malformed frame), EtherNet/IP (connection and identity,
cyclic I/O exchange into the PLC and the belt, adapter frozen → timeout →
PLC safe state → reset and reconnect, wrong assembly / size / second owner /
explicit write rejected) and an end-to-end MES order.
`tools/fat_report.py` turns the junit file and the recorded measurements into
`results/fat/FAT_report.md` with a blank sign-off block. What a site test
would add is listed in [`docs/sat_checklist.md`](docs/sat_checklist.md)
(template, not executed).

## How to run

Needs Docker with Compose v2 (no root or host changes beyond that) and about
4 GB of images (URSim image 2.75 GB).

```bash
docker compose up -d --wait              # PLC, plant, URSim, EtherNet/IP drive + scanner, OPC UA, gateway, DNP3, PostgreSQL, historian, MES
docker compose run --rm robot-start      # power on URSim, release brakes, start the URScript program

curl -s localhost:8000/cell | python3 -m json.tool
# product + work order, then release (recipe download to the PLC) and start
curl -s -XPOST localhost:8000/products -H 'content-type: application/json' \
     -d '{"name":"widget-B","recipe_id":205,"speed_mm_s":500,"pick_timeout_ds":50,"reject_bad":1,"ideal_cycle_s":3.6}'
WO=$(curl -s -XPOST localhost:8000/work-orders -H 'content-type: application/json' \
     -d '{"product":"widget-B","qty":10}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
curl -s -XPOST localhost:8000/work-orders/$WO/release && curl -s -XPOST localhost:8000/work-orders/$WO/start
curl -s localhost:8000/work-orders/$WO          # state, good, scrap, OEE once COMPLETED

bash tools/run_reachability.sh           # zone matrix -> results/security/
docker compose --profile test run --rm fat          # FAT -> results/fat/junit.xml, measurements.json
python tools/fat_report.py                          # -> results/fat/FAT_report.md
docker compose --profile test run --rm --entrypoint python fat -m bench.order_run --qty 120 --ideal-cycle-s 3.6
docker compose --profile test run --rm --entrypoint python fat -m bench.historian_bench
bash tools/capture.sh                    # tcpdump in the PLC / OPC UA namespaces + tshark decode
bash tools/enip_kill_test.sh 5           # kill the drive adapter 5 times -> results/enip/kill_test.json
bash tools/enip_rpi_run.sh               # 10-min Class 1 timing during a 120-part order -> results/enip/rpi_run.json
bash tools/enip_capture.sh               # Forward Close/Open + I/O capture, own and tshark decode
python tools/enip_plots.py               # -> results/enip/rpi_intervals.png
pip install -r requirements-plots.txt && python tools/plots.py

docker compose down -v                   # stop and remove containers, volumes (certs, DB)
```

Demo credentials (database, OPC UA user) default to obvious placeholders and
are read from environment variables (`HISTORIAN_DB_PASSWORD`,
`OPCUA_PASSWORD`); set your own in `.env`.

Unit tests and lint, no Docker needed:

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
ruff check . && python -m pytest tests/unit
```

CI (`.github/workflows/ci.yml`, ubuntu-24.04) runs ruff, the unit tests
(I/O map consistency, plant model, gateway parser and policy, audit chain,
DNP3 codec, EtherNet/IP codec / Forward Open fields / assembly map / pcap
decoder, OEE and ISA-95 transitions, deadband, zone model vs compose file,
README numbers) and `docker compose config`. The FAT and benchmarks are not
run in CI: they need the 2.75 GB URSim image, the OpenPLC and OpENer builds and about
5 minutes of wall time; their committed outputs are what the README checks
read.

## Design decisions and trade-offs

* **Soft PLC in ST, not ladder**: the state machine, handshake and alarm
  logic are easier to diff and review in Structured Text; OpenPLC compiles it
  with matiec. Two matiec quirks cost time and are documented in the source
  (`TIME_TO_DINT` returns seconds, `DINT_TO_TIME` takes seconds).
* **Sequence-numbered robot handshake** instead of level bits: a stale "done"
  or "aborted" from an earlier command can't be mistaken for the current one
  (this was a real bug found by the FAT: a stale abort right after recovery).
* **Robot waits above the pick point** after placing instead of going home,
  so the next pick starts from close by (3.83 s median place-to-place). The ideal cycle for OEE performance is a stated nameplate of
  3.6 s (1000 parts/h), not a measured value.
* **Deadband historian**: the heartbeat changes every 100 ms; an absolute
  deadband plus a max interval stores a small fraction of it while keeping
  the signal reconstructable. Downsampling and the latest-value query run on
  the raw narrow table with one `(tag_id, ts)` index; the first
  `DISTINCT ON` version of "latest value per tag" scanned the whole table
  and was replaced with a per-tag LATERAL index probe (both timed above).
* **Firewalling without root**: the host firewall can't be touched, so
  isolation is Docker networks plus nftables inside each dual-homed
  container's namespace (`CAP_NET_ADMIN` on that container only), verified
  from outside by probes rather than trusted from config.
* **EtherNet/IP scanner beside the PLC, not in it**: OpenPLC has no
  EtherNet/IP scanner, so the scanner runs in the PLC container's network
  namespace and talks to the PLC over localhost Modbus, like a communication
  module. The PLC still decides: it watches the scanner heartbeat and the
  drive's update counter itself and goes to a safe state if either freezes.
* **Own Class 1 code**: pycomm3 covers explicit messaging only; writing the
  Forward Open and the I/O datagrams by hand (with byte-level unit tests)
  made the connection parameters, sizes and timeouts visible instead of
  hidden in a library.
* **FAT measurements come from the outside**: latencies are measured at the
  plant I/O node or over RTDE, not read back from the PLC's own view.

## Limits (honest)

* All simulated on one PC: soft PLC, plant model, URSim simulator. No
  physical I/O, drives, safety relays or robot. The E-stop is a software
  input to a soft PLC and a URScript stop; it is not a safety function and
  the stop times are not stopping-distance measurements.
* URSim is run headless with a fixed Polyscope version; the pick/place poses
  are arbitrary points, not a taught cell layout, and there is no collision
  model.
* PostgreSQL was used instead of SQL Server / Oracle (no licence acceptance
  step, small image); nothing was tested on SQL Server. The SQL is standard
  apart from `date_bin`, `DISTINCT ON` and `LATERAL` syntax details.
* DNP3 master is my own minimal codec (class 0 read only, no events, no
  Secure Authentication); the outstation reports IIN "event buffer overflow"
  because events are never polled. No IEC 61850.
* Zone enforcement is Docker isolation + container nftables, not an
  industrial firewall; Modbus and DNP3 remain unauthenticated; certificates
  are self-signed and pinned, no CA or revocation; the audit log is
  tamper-evident, not tamper-proof.
* One OPC UA server polls the PLC over Modbus (it is a gateway, not the
  PLC's own OPC UA); the MES is single-cell and single-user.
* EtherNet/IP: simulated drive on one PC, no real drive or motor; OpENer is
  not ODVA-conformance-tested in this build and the device has no EDS file,
  vendor id 0 and no CIP drive profile objects; point-to-point connections
  only (no multicast, no DLR, no QoS/DSCP tuning); no CIP Security, so the
  link is unauthenticated and protected only by the zone firewall. The
  scanner is a Python program on a general-purpose OS, not a hard real-time
  controller; its jitter figures say nothing about a real PLC's I/O module.
  Kill times are measured from Docker's container `FinishedAt` timestamp.
* All times are in the WSL 2 VM's clock, which ran 10 % slow against the
  host clock (kernel tick 9000; see the results note): the "10 ms" RPI was
  about 11.1 ms and the 160 ms timeout about 178 ms of host time.
* Timing numbers depend on the host load (Docker Engine in WSL 2 on a
  desktop) and come from single runs, not long-term distributions.
* There is no HMI in this repo; the operator panel is the plant simulator's
  API.

## Next steps

* DNP3 event (class 1-3) polling and unsolicited responses; IEC 61850 MMS
  with libiec61850 if it can be built without root.
* An HMI screen on the OPC UA server; alarm shelving and acknowledgement in
  the MES.
* Historian partitioning by day and a retention job; compare with a TimescaleDB
  hypertable.
* Replace the source-IP identity at the gateway with mutual TLS.
* EtherNet/IP: an EDS file and an electronic key in the Forward Open path,
  a listen-only HMI connection with multicast T→O, the scanner in C with a
  real-time scheduling class, and CIP Security (TLS/DTLS) if a stack is
  available.

## Licences and credits

MIT for this repository (`LICENSE`). Third-party software is fetched at build
or run time and not redistributed here: OpenPLC Runtime v3 and matiec (GPL-3.0,
built from source in `plc/Dockerfile` at a pinned commit, including its
OpenDNP3 outstation, Apache-2.0); URSim e-series image (Universal Robots
licence, pulled from Docker Hub); OpENer (EIPStackGroup, adapted BSD-style
licence, fetched at a pinned commit and built in `enip/Dockerfile`, not
vendored); pycomm3 (MIT); asyncua (LGPL-3.0); pymodbus (BSD); ur_rtde
(MIT); FastAPI, uvicorn, httpx, psycopg, PyYAML, matplotlib (permissive);
PostgreSQL (PostgreSQL licence); tcpdump/tshark (BSD/GPL) in the capture
image only.
