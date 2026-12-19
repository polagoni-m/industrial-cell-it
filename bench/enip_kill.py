"""EtherNet/IP connection-loss test: the drive adapter container is killed
(SIGKILL) while the conveyor runs, then started again.

Runs in the `fat` container together with tools/enip_kill_test.sh on the
host, which does the killing (the FAT container has no Docker access). The
two sides hand over through marker files in results/enip/.sync:

    bench  -> ready_<i>      conveyor is running at speed
    host   -> killed_<i>     container State.FinishedAt (RFC 3339, ns)
    bench  -> faulted_<i>    PLC is FAULTED with ENIP_COMM_LOST
    host   -> restarted_<i>  container State.StartedAt

Per repeat it measures, from the moment the container stopped: the scanner's
timeout event (and the T->O silence it saw), the PLC state change to FAULTED
(scanner event log), the conveyor run output dropping at the plant I/O node,
the belt standing still; and from the restart: the scanner's new Forward Open.
Writes results/enip/kill_test.json.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from datetime import datetime
from pathlib import Path

import httpx

from cell import iomap
from cell.enip import drive as d
from cell.plcclient import PlcClient
from tests.system.conftest import PLANT, clean_cell

EVENTS = Path("/audit/enip_events.jsonl")
STATS = Path("/audit/enip_stats.json")


def rfc3339(s: str) -> float:
    s = s.strip().replace("Z", "+00:00")
    head, _, tz = s.partition("+")
    if "." in head:
        base, frac = head.split(".")
        head = f"{base}.{frac[:6]:0<6}"
    return datetime.fromisoformat(f"{head}+{tz}").timestamp()


def wait_file(p: Path, timeout: float = 60.0) -> str:
    t_end = time.time() + timeout
    while not p.exists():
        if time.time() > t_end:
            raise TimeoutError(p)
        time.sleep(0.002)
    time.sleep(0.01)
    return p.read_text()


def events(since: float) -> list[dict]:
    return [e for e in map(json.loads, EVENTS.read_text().splitlines()) if e["ts"] >= since]


def one(i: int, plc: PlcClient, plant: httpx.Client, sync: Path) -> dict:
    clean_cell(plc, plant, qty=50, speed=500, recipe=990, wo=990)
    plc.command(iomap.CMD_START)
    t_end = time.time() + 30
    while True:
        ps = plant.get("/state").json()
        if ps["coils"]["m1_run"] and ps["speed"] > 400:
            break
        if time.time() > t_end:
            raise RuntimeError("conveyor never ran")
        time.sleep(0.005)
    (sync / f"ready_{i}").write_text(str(time.time()))
    t_coil = t_belt = None
    t_ready = time.time()
    while time.time() - t_ready < 5.0 and (t_coil is None or t_belt is None):
        ps = plant.get("/state").json()
        now = time.time()
        if t_coil is None and not ps["coils"]["m1_run"]:
            t_coil = now
        if t_belt is None and ps["speed"] < 1.0:
            t_belt = now
        time.sleep(0.003)
    t_kill = rfc3339(wait_file(sync / f"killed_{i}"))
    st = plc.wait_for(lambda s: s["state_name"] == "FAULTED", 5)
    (sync / f"faulted_{i}").write_text(str(time.time()))
    t_start = rfc3339(wait_file(sync / f"restarted_{i}"))
    t_end = time.time() + 15
    reopen = None
    while time.time() < t_end and reopen is None:
        reopen = next((e for e in events(t_start) if e["event"] == "forward_open_ok"), None)
        time.sleep(0.05)
    ev = events(t_kill - 1.0)
    to = next(e for e in ev if e["event"] == "timeout" and e["ts"] >= t_kill)
    faulted = next(e for e in ev if e["event"] == "plc" and e["state"] == "FAULTED" and e["ts"] >= t_kill)
    plc.command(iomap.CMD_RESET)
    st2 = plc.wait_for(lambda s: s["state_name"] == "IDLE", 10)
    w = plc.read_mw(d.MW_EIP_STATUS, 1)[0]
    ms = lambda t: None if t is None else round((t - t_kill) * 1000, 1)  # noqa: E731
    return {
        "repeat": i, "timeout_event_ms": ms(to["ts"]), "t_o_silence_at_timeout_ms": to["silence_ms"],
        "timeout_limit_ms": to["limit_ms"], "plc_faulted_ms": ms(faulted["ts"]),
        "alarms_latched": iomap.alarm_names(st["H_AlarmsLatched"]), "coil_off_ms": ms(t_coil),
        "belt_stopped_ms": ms(t_belt),
        "restart_to_forward_open_ms": None if reopen is None else round((reopen["ts"] - t_start) * 1000, 1),
        "state_after_reset": st2["state_name"], "drive_status_after_reset": w,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--out", type=Path, default=Path("results/enip"))
    a = ap.parse_args()
    sync = a.out / ".sync"
    plc = PlcClient(os.environ.get("PLC_HOST", "172.30.20.2"))
    assert plc.connect(wait_s=30)
    plant = httpx.Client(base_url=PLANT, timeout=10.0)
    rows = [one(i, plc, plant, sync) for i in range(1, a.repeats + 1)]
    # leave an idle cell with empty part tracking: the last repeat stops with a part on the belt,
    # and a later MES order (cell reset only) would otherwise wait for that part
    clean_cell(plc, plant)

    def summ(k):
        v = [r[k] for r in rows if r[k] is not None]
        return {"median": round(statistics.median(v), 1), "min": min(v), "max": max(v), "n": len(v)} if v else None

    s = json.loads(STATS.read_text())
    out = {
        "what": "drive adapter container killed (SIGKILL) while the conveyor runs; times from the container's "
                "State.FinishedAt; restart = State.StartedAt",
        "rpi_ms": s["rpi_ms"], "timeout_multiplier": s["timeout_multiplier"], "timeout_ms": s["timeout_ms"],
        "repeats": rows,
        "summary": {k: summ(k) for k in ("timeout_event_ms", "plc_faulted_ms", "coil_off_ms", "belt_stopped_ms",
                                         "restart_to_forward_open_ms")},
        "all_faulted_with_enip_comm_lost": all("ENIP_COMM_LOST" in r["alarms_latched"] for r in rows),
        "all_recovered_idle_ready": all(r["state_after_reset"] == "IDLE" and r["drive_status_after_reset"] & d.ST_READY
                                        for r in rows),
    }
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "kill_test.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out["summary"], indent=1))


if __name__ == "__main__":
    main()
