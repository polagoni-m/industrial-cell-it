# Zones and conduits (IEC 62443-3-2 style)

This is a zone model for a simulated cell running in Docker on one PC. It
follows the IEC 62443 vocabulary (zones, conduits, security levels as
targets) but it is not an IEC 62443 assessment and nothing here is certified.

## Zones

| Zone | Purdue level | Subnet | Assets | Target SL (stated, not assessed) |
|---|---|---|---|---|
| ent | L4 enterprise | 172.30.40.0/24 | users / ERP side (the host, `probe-ent`) | SL1 |
| ops | L3 site operations | 172.30.30.0/24 | MES, historian logger, PostgreSQL | SL2 |
| ctl | L2 cell control | 172.30.20.0/24 | soft PLC (control side), OPC UA server, Modbus gateway, DNP3 master | SL2 |
| fld | L1/L0 field | 172.30.10.0/24 | plant remote I/O node, robot controller (URSim simulator), conveyor drive M1 with an EtherNet/IP adapter (OpENer), PLC (field side) with its EtherNet/IP scanner | SL2 |

`ops`, `ctl` and `fld` are Docker networks with `internal: true`: no default
route, nothing leaves the host. Only the MES API is published (to 127.0.0.1).

```mermaid
flowchart LR
  subgraph ENT["ent - L4 enterprise"]
    U[user / ERP]
  end
  subgraph OPS["ops - L3 operations"]
    MES[MES REST]
    HIS[historian logger]
    PG[(PostgreSQL)]
  end
  subgraph CTL["ctl - L2 control"]
    UA[OPC UA server<br/>Basic256Sha256]
    GW[Modbus allow-list<br/>gateway]
    PLC1[PLC Modbus :502<br/>DNP3 :20000]
    DM[DNP3 master]
  end
  subgraph FLD["fld - L1/L0 field"]
    PLC2[PLC Modbus master]
    IO[plant remote I/O]
    RB[URSim robot<br/>Modbus / RTDE]
    SC[EtherNet/IP scanner<br/>in the PLC namespace]
    DRV[conveyor drive M1<br/>EtherNet/IP adapter]
  end
  U -- "C1 HTTP :8000" --> MES
  MES -- "C2 Modbus :5020<br/>allow-list" --> GW
  MES -- "C3 OPC UA :4840" --> UA
  HIS -- "C3 OPC UA :4840" --> UA
  HIS --> PG
  MES --> PG
  GW -- "C4 Modbus :502" --> PLC1
  UA -- "C4 Modbus :502" --> PLC1
  DM -- "C5 DNP3 :20000" --> PLC1
  PLC2 -- "C6 Modbus master" --> IO
  PLC2 -- "C6 Modbus master" --> RB
  SC -- "C7 EtherNet/IP<br/>TCP 44818, UDP 2222" --> DRV
```

PLC1 and PLC2 are the same container (`plc`) with one leg in each zone. SC
runs in that container's network namespace (`network_mode: service:plc`),
like a communication module in the PLC rack: its traffic leaves from the
PLC's field-side address 172.30.10.2.

## Conduits

| Conduit | From -> to | Protocol | Controls |
|---|---|---|---|
| C1 | ent -> MES :8000 | HTTP REST | only MES is dual-homed into ent; MES host firewall accepts :8000 from ent only |
| C2 | ops -> gateway :5020 | Modbus TCP | deep packet inspection allow-list per client IP: FC 3 on %MW0..37, FC 6/16 on %MW20 and %MW30..37 only; everything else gets a Modbus exception; write rate limit; hash-chained audit log |
| C3 | ops -> OPC UA :4840 | OPC UA | only endpoint is Basic256Sha256 SignAndEncrypt; client certificates pinned; username/password token; all variables read-only |
| C4 | ctl -> PLC :502 | Modbus TCP | PLC host firewall: :502 accepted from the ctl subnet only |
| C5 | ctl -> PLC :20000 | DNP3 | same firewall; outstation answers master address 1 only |
| C6 | PLC (fld leg) -> I/O node, robot | Modbus TCP | field zone is internal; only the PLC, plant and robot live there |
| C7 | PLC scanner (172.30.10.2) <-> drive 172.30.10.40 | EtherNet/IP: TCP 44818 explicit, UDP 2222 Class 1 I/O, UDP 44818 ListIdentity | drive host firewall accepts these ports only from 172.30.10.2 and the commissioning laptop 172.30.10.99 (FAT profile); other field hosts are dropped; the drive refuses explicit writes to its assembly data, accepts one exclusive owner, and its comm-loss fault stops the motor |

## Enforcement, as built

1. **Layer 3**: one Docker bridge network per zone; a container reaches only
   the networks it is attached to (Docker's isolation rules between bridges).
   Only boundary services are dual-homed: `mes` (ent|ops), `gw` and `opcua`
   (ops|ctl), `plc` (ctl|fld). The FAT harness container joins all four zones
   but only exists in the `test` profile, like a commissioning laptop.
2. **Layer 4 host firewall**: dual-homed services run nftables in their own
   network namespace (`docker/fw.sh`, `CAP_NET_ADMIN` on the container only,
   no host changes): their listening port accepts only the subnet in
   `config/zones.yaml` `listen_from`. The EtherNet/IP drive, though in one
   zone only, runs the same firewall with host-level rules (`listen_hosts`)
   for TCP 44818 and UDP 44818/2222. This closes the gap that every service
   binds 0.0.0.0, e.g. the PLC's Modbus server would otherwise be open on its
   field-side address.
3. **Layer 7**: the Modbus gateway and OPC UA security described above.

## Verification

`tools/run_reachability.sh` starts one probe container per zone, each
attached to that zone only, which tries every service IP and port in the IP
plan (including other zones' addresses). The merged matrix is in
`results/security/reachability_matrix.md`; a unit test checks that the
compose file, the IP plan and the firewall rules agree. UDP 44818 is probed
with an EtherNet/IP ListIdentity request (a reply means open). UDP 2222 never
replies by design, so the field-zone probe sends datagrams to it and the
script reads the drive's nftables drop counter before and after. The allowed
side of C7 (the scanner) is checked by the FAT: the I/O connection runs.

## Known gaps (honest)

* Docker network isolation and an in-container nftables ruleset stand in for
  a real industrial firewall; there is no deep inspection on C3/C4/C5.
* Modbus and DNP3 are unauthenticated (no DNP3 Secure Authentication, no
  Modbus/TCP Security); the gateway identifies clients by source IP.
* Certificates are self-signed and pinned, no CA, no revocation, one-year
  validity; keys live in a Docker volume, not an HSM.
* The audit log is tamper-evident (hash chain), not tamper-proof.
* EtherNet/IP is unauthenticated (no CIP Security, no TLS/DTLS); the drive
  trusts the source address. Anyone who can spoof 172.30.10.2 in the field
  zone could send I/O to it. The simulated motor shaft (UDP 2300 to the
  plant simulator) is simulation plumbing and not firewalled.
