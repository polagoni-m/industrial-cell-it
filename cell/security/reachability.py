"""Reachability probe: from inside one zone, try every service IP and port.

Each probe container is attached to exactly one zone network. It attempts a
TCP connection to every (service, IP, port) in config/zones.yaml, including
IPs in other zones (an attacker who knows the IP plan), and records
open / refused / timeout. `expected()` derives the intended result from the
zone model; tools/reachability_report.py merges the four probes into the
matrix and counts violations.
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


def targets(model: dict) -> list[dict]:
    out = []
    for svc, spec in model["services"].items():
        for zone, ip in spec["ips"].items():
            for port, pspec in (spec.get("ports") or {}).items():
                out.append({"service": svc, "zone": zone, "ip": ip, "port": int(port),
                            "proto": pspec["proto"], "listen_from": pspec["listen_from"]})
    return out


def expected(model: dict, from_zone: str, t: dict) -> bool:
    """A probe in from_zone should reach t iff t's IP is in the probe's own
    subnet (layer 3: one network per probe) and from_zone is allowed by the
    port's listen_from (layer 4 host firewall)."""
    net = ipaddress.ip_network(model["zones"][from_zone]["subnet"])
    return ipaddress.ip_address(t["ip"]) in net and from_zone in t["listen_from"]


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


def probe(zone: str, timeout: float = 1.5, model: dict | None = None) -> dict:
    model = model or load_zones()
    rows = []
    for t in targets(model):
        res, ms = try_connect(t["ip"], t["port"], timeout)
        rows.append({**t, "from": zone, "result": res, "ms": round(ms, 2),
                     "reachable": res == "open", "expected": expected(model, zone, t)})
    return {"zone": zone, "ts": time.time(), "rows": rows}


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
        print("  MISMATCH", r["service"], r["ip"], r["port"], r["result"], "expected", r["expected"])


if __name__ == "__main__":
    main()
