# industrial-cell-it

A conveyor + 6-axis robot pick cell and the plant IT around it, built as one
simulated system on one PC: an OpenPLC soft PLC (IEC 61131-3 Structured Text)
runs the cell, a UR5e in the **URSim simulator** (Universal Robots' official
simulator) runs a URScript program with an I/O handshake to the PLC, and the
IT side adds an OPC UA server (Basic256Sha256), a PostgreSQL historian, an
ISA-95-style MES with OEE, a DNP3 SCADA link, IEC 62443-style zones and
conduits enforced with Docker networks and per-service firewalls, and an
automated FAT that writes its own report.

Everything is software. There is no physical equipment; numbers below come
from runs on one desktop and are committed under `results/`.

![Top view of the URSim UR5e TCP during the order run (RTDE log)](results/order_run/robot_topview.gif)

## Results (measured, committed)

Each figure is from a single run on one desktop host (Docker Engine in WSL 2),
measured on that host. A repeat run on the same PC while other heavy jobs were
running (load average about 30 on 12 threads) passed the FAT 26/26 again but
gave slower numbers: 3.96 s median place-to-place, OEE 0.6741 (two missed grips
under load), E-stop to robot stop 208.6 ms median, `DISTINCT ON` 1193.66 ms vs
LATERAL 0.66 ms. Those repeat files are not committed; treat the table as one
sample, not a distribution.

| What | Result | Source |
|---|---|---|
| Automated FAT | **26 / 26** items passed | `results/fat/FAT_report.md`, `fat_summary.json` |
| 120-part work order (MES → PLC → robot) | 109 good, 11 scrap, OEE **0.7643** (A 0.9538 × P 0.8823 × Q 0.9083) | `results/order_run/run_summary.json` |
| Place-to-place interval, steady state | median **3.83 s**, 936.5 parts/h; 840.8 parts/h over the whole order incl. a 20 s guard stop | same |
| Part cycle (feeder release → placed) | median 5.685 s | same |
| E-stop → PLC drops conveyor run output (5 repeats) | median 31.5 ms, max 37.3 ms | `results/fat/measurements.json` FAT-ES-03 |
| E-stop → robot TCP stopped (RTDE, 5 repeats) | median 192.6 ms, max 203.0 ms | FAT-ES-01 |
| Field input → PLC input image | median 16.4 ms | FAT-IO-01 |
| Robot pick timeout (5 % speed slider) | trips after 4.97 s (recipe 5.0 s) | FAT-RB-02 |
| Robot program stopped → heartbeat alarm | 1.106 s (1 s watchdog) | FAT-RB-03 |
| Zone reachability matrix (4 single-zone probes) | 68 flows, 12 open (all expected), 56 blocked, **0 violations** | `results/security/reachability_matrix.md` |
| Modbus allow-list gateway | 6 forbidden request types refused with Modbus exceptions; audit log hash-chain verified (25 denied requests in the log, accumulated over all runs on that volume) | FAT-SEC-01 |
| Historian, live cell | 13476 rows for 20 tags; heartbeat deadband keeps 1.8 % of samples (98.2% reduction) | `results/historian/historian_bench.json` |
| Historian, 1,728,000-row backfill (20 tags × 24 h × 1 Hz) | COPY at 52,619 rows/s; 1 tag × 24 h → 1-min buckets in 65.34 ms (median) | same |
| "Latest value of every tag" on 1.73 M rows | 1.1 ms with a LATERAL index probe vs 1127.47 ms with `DISTINCT ON` (same table, same 40 result rows, median of 10 warm-cache runs each) | same |
| DNP3 master ↔ OpenPLC outstation | 96 points per poll, round trip 0.68 ms | FAT-COM-01 |

Every number in this README that comes from a result file is listed in
`tools/readme_numbers.yaml`; `tests/unit/test_readme_numbers.py` (run in CI)
fails if the README and the committed file disagree.

![RTDE log: TCP height, TCP speed and gripper output over 60 s](results/order_run/robot_tcp.png)
![Per-part cycle time; the tall bar is the part held during the guard stop](results/order_run/part_cycles.png)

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
  end
  subgraph FLD["fld (L1/L0)"]
    IO["plant simulator<br/>conveyor, feeder, eyes, vision<br/>Modbus remote I/O"]
    UR["URSim simulator UR5e<br/>URScript program"]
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
```

The zones and conduits (IEC 62443-3-2 vocabulary, not an assessment) are in
[`docs/zones_conduits.md`](docs/zones_conduits.md), with the conduit table,
how each one is enforced and the known gaps.

### The cell

* **PLC program** (`plc/st/`): state machine IDLE → STARTING → RUNNING →
  STOPPING/COMPLETE, FAULTED, ESTOP; conveyor sequence (feeder release,
  transport, stop at the pick eye); robot sequence with a sequence-numbered
  command/ack handshake (`cmd_seq`, `cmd_code`, `permit` → robot; `status`,
  `ack`, `heartbeat`, `step`, `done_count` ← robot); 12 alarms (latched trips
  with "reset only when the cause is gone", plus warnings); interlocks
  (conveyor never runs while the robot is in the pick zone; robot permit needs
  E-stop OK and guard closed); recipe download with range and checksum checks;
  counters, cycle time and a DNP3 summary block.
* **Robot program** (`robot/cell_program.script`, URScript): heartbeat thread,
  motion thread, permit watchdog that kills the motion thread and `stopj`s,
  pick/place with the gripper on DO0, a recovery command that drops a held
  part in the reject bin. Uploaded on the secondary interface (30002), robot
  powered via the Dashboard server (29999), logged over RTDE (ur_rtde).
* **I/O map** (`cell/iomap.py`) is the single source of truth; unit tests
  check it against the ST declarations, the OpenPLC Modbus master config, the
  URScript register constants and the DNP3 point map.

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
DNP3, historian, malformed frame) and an end-to-end MES order.
`tools/fat_report.py` turns the junit file and the recorded measurements into
`results/fat/FAT_report.md` with a blank sign-off block. What a site test
would add is listed in [`docs/sat_checklist.md`](docs/sat_checklist.md)
(template, not executed).

## How to run

Needs Docker with Compose v2 (no root or host changes beyond that) and about
4 GB of images (URSim image 2.75 GB).

```bash
docker compose up -d --wait              # PLC, plant, URSim, OPC UA, gateway, DNP3, PostgreSQL, historian, MES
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
DNP3 codec, OEE and ISA-95 transitions, deadband, zone model vs compose file,
README numbers) and `docker compose config`. The FAT and benchmarks are not
run in CI: they need the 2.75 GB URSim image, the OpenPLC build and about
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

## Licences and credits

MIT for this repository (`LICENSE`). Third-party software is fetched at build
or run time and not redistributed here: OpenPLC Runtime v3 and matiec (GPL-3.0,
built from source in `plc/Dockerfile` at a pinned commit, including its
OpenDNP3 outstation, Apache-2.0); URSim e-series image (Universal Robots
licence, pulled from Docker Hub); asyncua (LGPL-3.0); pymodbus (BSD); ur_rtde
(MIT); FastAPI, uvicorn, httpx, psycopg, PyYAML, matplotlib (permissive);
PostgreSQL (PostgreSQL licence); tcpdump/tshark (BSD/GPL) in the capture
image only.
