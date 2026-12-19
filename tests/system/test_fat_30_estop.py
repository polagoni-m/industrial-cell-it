"""FAT section ES: E-stop chain (simulated; the PLC monitors it, the drive
power cut is modelled in the plant, the robot stop is a software stop in the
URScript program - none of this is safety-rated)."""

import statistics
import threading
import time

import rtde_receive

from cell import iomap
from tests.system.conftest import URSIM, clean_cell


def wait_robot_moving(plc, timeout=30.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = plc.status()
        if st["H_RbStatus"] == iomap.RB_BUSY and st["H_RbStep"] in (iomap.STEP_TO_BIN, iomap.STEP_APPROACH):
            return st
        time.sleep(0.01)
    raise AssertionError("robot never moving")


def one_estop(plc, plant) -> dict:
    """Press E-stop while the robot is moving; measure PLC, drive and robot reactions."""
    clean_cell(plc, plant, qty=6)
    r = rtde_receive.RTDEReceiveInterface(URSIM, 125.0)
    plc.command(iomap.CMD_START)
    st = wait_robot_moving(plc)
    speeds: list[tuple[float, float]] = []
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            v = r.getActualTCPSpeed()
            speeds.append((time.perf_counter(), sum(x * x for x in v[:3]) ** 0.5))
            time.sleep(0.004)

    th = threading.Thread(target=sample)
    th.start()
    time.sleep(0.15)
    t_press = time.perf_counter()
    plant.post("/panel", json={"estop_pressed": True})
    t_state = None
    while time.perf_counter() - t_press < 3:
        if plc.status()["state_name"] == "ESTOP":
            t_state = time.perf_counter()
            break
        time.sleep(0.002)
    time.sleep(1.5)
    stop.set()
    th.join()
    r.disconnect()
    moving_before = max(s for t, s in speeds if t < t_press)
    still = [t for t, s in speeds if t > t_press and s < 0.001]
    after = plc.status()
    return {
        "robot_step_at_press": st["H_RbStep"],
        "tcp_speed_before_m_s": round(moving_before, 3),
        "estop_to_plc_estop_state_ms": round((t_state - t_press) * 1000, 1) if t_state else None,
        "estop_to_robot_stopped_ms": round((still[0] - t_press) * 1000, 1) if still else None,
        "robot_status_after": after["H_RbStatus"],
        "state_after": after["state_name"],
    }


def test_es_estop_during_robot_motion(plc, plant, record):
    """FAT-ES-01 E-stop while the robot moves: PLC goes to ESTOP, conveyor drive off, robot permit drops and the robot stops (5 repeats)."""
    runs = [one_estop(plc, plant) for _ in range(5)]
    lat_drive = plant.get("/latency").json()["estop_to_m1_off_ms"]
    plant.post("/panel", json={"estop_pressed": False})
    stops = [r["estop_to_robot_stopped_ms"] for r in runs]
    record(runs=runs, estop_to_robot_stopped_ms_median=statistics.median([s for s in stops if s is not None]),
           estop_to_robot_stopped_ms_max=max(s for s in stops if s is not None),
           estop_to_conveyor_off_ms=lat_drive)
    for r in runs:
        assert r["state_after"] == "ESTOP" and r["robot_status_after"] == iomap.RB_ABORTED
        assert r["tcp_speed_before_m_s"] > 0.05 and r["estop_to_robot_stopped_ms"] is not None
        assert r["estop_to_robot_stopped_ms"] < 1000


def test_es_reset_needs_released_estop_then_recovers(plc, plant, record):
    """FAT-ES-02 Reset is refused while the E-stop is pressed; after release + reset + start the robot recovers and the order completes."""
    clean_cell(plc, plant, qty=4)
    plc.command(iomap.CMD_START)
    wait_robot_moving(plc)
    plant.post("/panel", json={"estop_pressed": True})
    plc.wait_for(lambda s: s["state_name"] == "ESTOP", 3)
    plc.command(iomap.CMD_RESET)
    time.sleep(0.5)
    refused = plc.status()["state_name"] == "ESTOP"
    plant.post("/panel", json={"estop_pressed": False})
    time.sleep(0.3)
    plc.command(iomap.CMD_RESET)
    plc.wait_for(lambda s: s["state_name"] == "IDLE", 5)
    plc.command(iomap.CMD_START)
    st = plc.wait_for(lambda s: s["state_name"] in ("COMPLETE", "FAULTED"), 120)
    bins = plant.get("/state").json()["bins"]
    record(reset_refused_while_pressed=refused, final=st["state_name"], good=st["H_Good"], scrap=st["H_Scrap"],
           bins=bins)
    assert refused and st["state_name"] == "COMPLETE"
    assert st["H_Good"] + st["H_Scrap"] == 4
    assert bins["good"] + bins["reject"] == st["H_Good"] + st["H_Scrap"] and bins["dropped"] == 0


def test_es_estop_during_conveyor_transport(plc, plant, record):
    """FAT-ES-03 E-stop while the conveyor runs: PLC drops the drive run output (measured at the I/O node), 5 repeats."""
    lat = []
    for _ in range(5):
        clean_cell(plc, plant, qty=2)
        plc.command(iomap.CMD_START)
        plc.wait_for(lambda s: s["H_DoImage"] & 1, 20, 0.005)
        time.sleep(0.2)
        plant.post("/panel", json={"estop_pressed": True})
        plc.wait_for(lambda s: s["state_name"] == "ESTOP", 3, 0.01)
        time.sleep(0.3)
        # clean_cell resets the plant (and its latency probes), so read each repeat now
        lat += plant.get("/latency").json()["estop_to_m1_off_ms"]
        plant.post("/panel", json={"estop_pressed": False})
    record(estop_to_run_output_off_ms=lat, median_ms=statistics.median(lat), max_ms=max(lat))
    assert len(lat) == 5 and max(lat) < 200
