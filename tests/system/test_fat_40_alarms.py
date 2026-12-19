"""FAT section AL: alarm tests (trip, annunciation, reset only after the cause is gone)."""

import time

import pytest

from cell import iomap


def alarm(st, name):
    return bool(st["H_Alarms"] >> iomap.ALARM_BY_NAME[name] & 1)


def latched(st, name):
    return bool(st["H_AlarmsLatched"] >> iomap.ALARM_BY_NAME[name] & 1)


@pytest.mark.parametrize("fid,fault,name,running,persists", [
    ("FAT-AL-01", {"overload": True}, "M1_OVERLOAD", False, True),
    # the feedback fault is only observable while the drive is commanded: once
    # the trip has stopped the drive the condition is gone and reset clears it
    ("FAT-AL-02", {"run_fb_broken": True}, "M1_NO_FEEDBACK", True, False),
    ("FAT-AL-03", {"io_freeze": True}, "IO_COMM_LOST", False, True),
])
def test_al_trip_and_reset(cell, plant, record, fid, fault, name, running, persists):
    """FAT-AL Trip alarms latch, stop the cell, and reset only once the cause is cleared."""
    if running:
        cell.command(iomap.CMD_START)
        cell.wait_for(lambda s: s["H_DoImage"] & 1, 10, 0.01)
    t0 = time.perf_counter()
    plant.post("/faults", json=fault)
    st = cell.wait_for(lambda s: latched(s, name), 5, 0.01)
    trip_ms = (time.perf_counter() - t0) * 1000
    assert st["state_name"] == "FAULTED" and not st["H_DoImage"] & 1
    cell.command(iomap.CMD_RESET)
    time.sleep(0.5)
    still = latched(cell.status(), name)
    plant.post("/faults/clear")
    time.sleep(1.2)
    cell.command(iomap.CMD_RESET)
    st2 = cell.wait_for(lambda s: s["state_name"] == "IDLE", 5)
    record(**{f"{fid}_{name}_trip_ms": round(trip_ms, 1), f"{fid}_latched_after_reset_while_cause_present": still})
    assert still == persists and not latched(st2, name)
    if name == "M1_NO_FEEDBACK":
        assert 900 <= trip_ms <= 1500  # 1 s feedback supervision timer


def test_al_feeder_empty_warning(cell, plant, record):
    """FAT-AL-04 Feeder empty is a non-latching warning: the cell waits and continues when parts return."""
    plant.post("/faults", json={"feeder_empty": True})
    # start only once the PLC input image shows the empty magazine
    cell.wait_for(lambda s: not (s["H_DiImage"] >> iomap.PLANT["feeder_avail"].index) & 1, 2, 0.01)
    cell.command(iomap.CMD_START)
    st = cell.wait_for(lambda s: alarm(s, "FEEDER_EMPTY"), 10)
    assert st["state_name"] == "RUNNING" and st["H_AlarmsLatched"] == 0
    plant.post("/faults", json={"feeder_empty": False})
    st = cell.wait_for(lambda s: s["state_name"] == "COMPLETE", 120)
    record(warning_seen=True, final=st["state_name"], good=st["H_Good"], scrap=st["H_Scrap"])
    assert not alarm(st, "FEEDER_EMPTY")
