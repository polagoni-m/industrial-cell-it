"""Production run through the whole stack, driven like an operator + ERP would:

  1. clean plant, reset the cell (MES -> gateway -> PLC)
  2. product definition + work order in the MES, release (recipe download to
     the PLC through the allow-list gateway), start
  3. optional disturbance: guard door opened for --stop-s seconds at part
     --stop-at, then closed, reset and resumed through the MES
  4. wait for the MES to close the work order (it follows the cell over
     OPC UA), log the robot over RTDE meanwhile
  5. write results/production/: run_summary.json, part_cycles.csv,
     robot_rtde.csv

Runs in the `fat` container (the only one that reaches every zone).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import statistics
import threading
import time
from pathlib import Path

import httpx

from cell.plcclient import PlcClient

PLANT = os.environ.get("PLANT_API", "http://172.30.10.10:8000")
MES = os.environ.get("MES_URL", "http://172.30.40.30:8000")
URSIM = os.environ.get("URSIM_HOST", "172.30.10.20")
PLC = os.environ.get("PLC_HOST", "172.30.20.2")


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def wait(pred, timeout: float, period: float = 0.5, what: str = "condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(period)
    raise TimeoutError(f"timeout waiting for {what}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--qty", type=int, default=120)
    ap.add_argument("--speed", type=int, default=500)
    ap.add_argument("--ideal-cycle-s", type=float, default=6.0)
    ap.add_argument("--stop-at", type=int, default=60, help="open the guard after this many parts (0 = no stop)")
    ap.add_argument("--stop-s", type=float, default=20.0)
    ap.add_argument("--out", type=Path, default=Path("results/production"))
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    http = httpx.Client(timeout=10.0)
    plc = PlcClient(PLC)
    plc.connect(10)

    # 1. clean start
    http.post(f"{PLANT}/faults/clear")
    http.post(f"{PLANT}/panel", json={"estop_pressed": False, "guard_open": False, "stop_pressed": False})
    http.post(f"{PLANT}/parts/clear")
    http.post(f"{PLANT}/reset")
    wait(lambda: http.get(f"{MES}/health").json()["opcua"], 60, what="MES OPC UA link")
    http.post(f"{MES}/cell/reset").raise_for_status()
    wait(lambda: plc.status()["state_name"] in ("IDLE", "COMPLETE"), 10, what="cell idle")

    # 2. order
    prod = {"name": "widget-A", "recipe_id": 101, "speed_mm_s": a.speed, "pick_timeout_ds": 300,
            "reject_bad": 1, "ideal_cycle_s": a.ideal_cycle_s}
    http.post(f"{MES}/products", json=prod).raise_for_status()
    wo = http.post(f"{MES}/work-orders", json={"product": "widget-A", "qty": a.qty}).json()
    wid = wo["id"]
    t_release0 = time.perf_counter()
    http.post(f"{MES}/work-orders/{wid}/release").raise_for_status()
    release_ms = (time.perf_counter() - t_release0) * 1000
    rtde_stop = threading.Event()
    rtde_rows: list[list] = []

    def rtde_thread() -> None:
        import rtde_receive

        r = rtde_receive.RTDEReceiveInterface(URSIM, 25.0)
        t0 = time.time()
        while not rtde_stop.is_set():
            q = r.getActualQ()
            tcp = r.getActualTCPPose()
            sp = r.getActualTCPSpeed()
            rtde_rows.append([round(time.time() - t0, 3), *[round(v, 5) for v in q], *[round(v, 5) for v in tcp[:3]],
                              round(sum(v * v for v in sp[:3]) ** 0.5, 5), r.getActualDigitalOutputBits()])
            time.sleep(0.04)
        r.disconnect()

    th = threading.Thread(target=rtde_thread, daemon=True)
    th.start()
    t_start = time.time()
    http.post(f"{MES}/work-orders/{wid}/start").raise_for_status()

    # 3. disturbance
    disturbance = None
    if a.stop_at:
        wait(lambda: plc.status()["H_Good"] + plc.status()["H_Scrap"] >= a.stop_at, 3600, what="stop point")
        t_open = time.time()
        http.post(f"{PLANT}/panel", json={"guard_open": True})
        st = wait(lambda: (s := plc.status())["state_name"] == "FAULTED" and s, 5, 0.05, "guard fault")
        time.sleep(a.stop_s)
        http.post(f"{PLANT}/panel", json={"guard_open": False})
        time.sleep(0.5)
        http.post(f"{MES}/cell/reset").raise_for_status()
        wait(lambda: plc.status()["state_name"] == "IDLE", 10, 0.1, "idle after reset")
        http.post(f"{MES}/cell/resume").raise_for_status()
        disturbance = {"at_part": a.stop_at, "guard_open_s": a.stop_s, "t_open": t_open,
                       "plc_alarms": st["H_Alarms"], "robot_status_at_fault": st["H_RbStatus"]}

    # 4. completion
    w = wait(lambda: (x := http.get(f"{MES}/work-orders/{wid}").json())["state"] == "COMPLETED" and x,
             a.qty * 30 + 120, 1.0, "work order completion")
    t_end = time.time()
    rtde_stop.set()
    th.join(timeout=5)

    # 5. results
    ev = http.get(f"{PLANT}/events").json()
    state = http.get(f"{PLANT}/state").json()
    rel: dict[int, float] = {}
    rows = []
    for e in ev["events"]:
        if e["event"] == "release":
            rel[e["part"]] = e["t"]
        elif e["event"] in ("place_good", "place_reject") and e["part"] in rel:
            rows.append({"part": e["part"], "release_t": rel[e["part"]], "place_t": e["t"],
                         "cycle_s": round(e["t"] - rel[e["part"]], 3), "bin": e["event"][6:]})
    rows.sort(key=lambda r: r["place_t"])
    with (a.out / "part_cycles.csv").open("w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=["part", "release_t", "place_t", "cycle_s", "bin"])
        wr.writeheader()
        wr.writerows(rows)
    with (a.out / "robot_rtde.csv").open("w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["t", *[f"q{i}" for i in range(6)], "x", "y", "z", "tcp_speed", "dout"])
        wr.writerows(rtde_rows)

    places = [r["place_t"] for r in rows]
    gaps = [b - a_ for a_, b in zip(places, places[1:], strict=False)]
    # steady state: place-to-place intervals, excluding the one spanning the guard stop
    steady = [g for g in gaps if g < 3 * statistics.median(gaps)] if gaps else []
    cyc = [r["cycle_s"] for r in rows]
    summary = {
        "work_order": wid,
        "qty": a.qty,
        "belt_speed_mm_s": a.speed,
        "ideal_cycle_s_assumed": a.ideal_cycle_s,
        "recipe_release_ms": round(release_ms, 1),
        "wall_time_s": round(t_end - t_start, 1),
        "mes_good": w["good"],
        "mes_scrap": w["scrap"],
        "oee": w["oee"],
        "plant_bins": state["bins"],
        "plant_released": state["released"],
        "overruns": state["overruns"],
        "missed_grips": state["missed_grips"],
        "parts_tracked": len(rows),
        "part_cycle_s": {"median": round(statistics.median(cyc), 3), "p95": round(pct(cyc, 0.95), 3),
                         "max": round(max(cyc), 3)} if cyc else None,
        "place_interval_s": {"median": round(statistics.median(steady), 3), "p95": round(pct(steady, 0.95), 3),
                             "n": len(steady)} if steady else None,
        "throughput_parts_per_h_steady": round(3600 / statistics.mean(steady), 1) if steady else None,
        "throughput_parts_per_h_overall": round(len(rows) / (t_end - t_start) * 3600, 1),
        "rtde_samples": len(rtde_rows),
        "disturbance": disturbance,
    }
    (a.out / "run_summary.json").write_text(json.dumps(summary, indent=1, default=str))
    print(json.dumps(summary, indent=1, default=str))


if __name__ == "__main__":
    main()
