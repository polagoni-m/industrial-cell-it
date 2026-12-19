"""Reachability probe: from inside one zone, try every service IP and port.

Each probe container is attached to exactly one zone network. It attempts a
TCP connection to every (service, IP, port) in config/zones.yaml, including
IPs in other zones (an attacker who knows the IP plan), and records
open / refused / timeout. UDP ports that answer a request (EtherNet/IP
ListIdentity on 44818) are probed with that request; UDP ports that never
answer by design (`probe: false`: Class 1 I/O, the simulated motor shaft) get
a burst of datagrams so the target's firewall drop counter can be read
afterwards (tools/run_reachability.sh). `expected()` derives the intended
result from the zone model; tools/reachability_report.py merges the four
probes into the matrix and counts violations.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import socket
import time
from pathlib import Path

import yaml

ZONES_FILE = Path(__file__).resolve().parents[2] / "config" / "zones.yaml"


def load_zones(path: Path = ZONES_FILE) -> dict:
    return yaml.safe_load(path.read_text())


def targets(model: dict, blind: bool = False) -> list[dict]:
    """Probe targets; blind=True returns the UDP ports that never reply instead."""
    out = []
    for svc, spec in model["services"].items():
        for zone, ip in spec["ips"].items():
            ports = [("tcp", p, s) for p, s in (spec.get("ports") or {}).items()]
            ports += [("udp", p, s) for p, s in (spec.get("udp_ports") or {}).items()]
            for transport, port, pspec in ports:
                if (transport == "udp" and pspec.get("probe") is False) != blind:
                    continue
                out.append({"service": svc, "zone": zone, "ip": ip, "port": int(port), "transport": transport,
                            "proto": pspec["proto"], "listen_from": pspec["listen_from"],
                            "listen_hosts": pspec.get("listen_hosts")})
    return out


def probe_ip(model: dict, zone: str) -> str:
    net = ipaddress.ip_network(model["zones"][zone]["subnet"])
    return str(net.network_address + int(model["probe_ip"]))


def expected(model: dict, from_zone: str, t: dict, src_ip: str | None = None) -> bool:
    """A probe in from_zone (source address src_ip, default the zone's probe
    address) should reach t iff t's IP is in the probe's own subnet (layer 3:
    one network per probe), from_zone is allowed by the port's listen_from and,
    where the port names single hosts (listen_hosts), src_ip is one of them
    (layer 4 host firewall)."""
    net = ipaddress.ip_network(model["zones"][from_zone]["subnet"])
    src = src_ip or probe_ip(model, from_zone)
    hosts = t.get("listen_hosts")
    return (ipaddress.ip_address(t["ip"]) in net and from_zone in t["listen_from"]
            and (not hosts or src in [str(h) for h in hosts]))


def try_connect(ip: str, port: int, timeout: float) -> tuple[str, float]:
    t0 = time.perf_counter()
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return "open", (time.perf_counter() - t0) * 1000
    except ConnectionRefusedError:
        return "refused", (time.perf_counter() - t0) * 1000
    except OSError as e:  # timeout, no route, network unreachable
        kind = "timeout" if isinstance(e, TimeoutError | socket.timeout) else "unreachable"
        return kind, (time.perf_counter() - t0) * 1000


def try_udp_request(ip: str, port: int, timeout: float) -> tuple[str, float]:
    """EtherNet/IP ListIdentity over UDP: a reply means the port is open to us."""
    from cell.enip import codec

    t0 = time.perf_counter()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        try:
            s.connect((ip, port))
            s.send(codec.encap(codec.CMD_LIST_IDENTITY))
            s.recv(1500)
            return "open", (time.perf_counter() - t0) * 1000
        except ConnectionRefusedError:
            return "refused", (time.perf_counter() - t0) * 1000
        except TimeoutError:
            return "timeout", (time.perf_counter() - t0) * 1000
        except OSError:
            return "unreachable", (time.perf_counter() - t0) * 1000


def blind_udp(ip: str, port: int, n: int = 20) -> str:
    """Send n datagrams to a port that never replies; the target counts drops."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            for i in range(n):
                s.sendto(b"probe" + bytes([i]), (ip, port))
            return "sent"
        except OSError:
            return "unreachable"


def probe(zone: str, timeout: float = 1.5, model: dict | None = None) -> dict:
    model = model or load_zones()
    rows = []
    for t in targets(model):
        if t["transport"] == "udp":
            res, ms = try_udp_request(t["ip"], t["port"], timeout)
        else:
            res, ms = try_connect(t["ip"], t["port"], timeout)
        rows.append({**t, "from": zone, "result": res, "ms": round(ms, 2),
                     "reachable": res == "open", "expected": expected(model, zone, t)})
    blind = [{"service": t["service"], "ip": t["ip"], "port": t["port"], "transport": "udp", "sent": 20,
              "result": blind_udp(t["ip"], t["port"]), "expected": expected(model, zone, t)}
             for t in targets(model, blind=True)]
    return {"zone": zone, "src_ip": probe_ip(model, zone), "ts": time.time(), "rows": rows, "blind_udp": blind}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--zone", required=True)
    ap.add_argument("--out", type=Path, default=Path("results/security"))
    ap.add_argument("--timeout", type=float, default=1.5)
    a = ap.parse_args()
    res = probe(a.zone, a.timeout)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / f"probe_{a.zone}.json").write_text(json.dumps(res, indent=1))
    bad = [r for r in res["rows"] if r["reachable"] != r["expected"]]
    print(f"zone {a.zone}: {len(res['rows'])} flows tested, {len(bad)} differ from the zone model")
    for r in bad:
        print("  MISMATCH", r["service"], r["ip"], r["transport"], r["port"], r["result"], "expected", r["expected"])


if __name__ == "__main__":
    main()
