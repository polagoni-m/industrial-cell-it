"""FAT section RB: PLC <-> robot handshake, timeouts and recovery."""

import time

import rtde_io
from pymodbus.client import ModbusTcpClient

from cell import iomap
from cell.robot import ursim
from tests.system.conftest import URSIM, clean_cell


def test_rb_handshake_good_and_reject(cell, plant, record):
    """FAT-RB-01 Handshake: each part gets one command; parts passing inspection go to the good bin, failing parts to the reject bin."""
    plant.post("/parts/defects", json={"defects": [False, True, False, True]})
    cell.command(iomap.CMD_START)
    st = cell.wait_for(lambda s: s["state_name"] == "COMPLETE", 120)
    s = plant.get("/state").json()
    record(good=st["H_Good"], scrap=st["H_Scrap"], picks=st["H_Picks"], bins=s["bins"],
           last_cycle_ms=st["H_LastCycleMs"])
    assert (st["H_Good"], st["H_Scrap"], st["H_Picks"]) == (2, 2, 4)
    assert s["bins"] == {"good": 2, "good_defective": 0, "reject": 2, "reject_defective": 2, "dropped": 0}


def test_rb_pick_timeout(plc, plant, record):
    """FAT-RB-02 Robot too slow (speed slider at 5 %): ROBOT_TIMEOUT trips after the recipe pick timeout (5.0 s) while the heartbeat stays alive."""
    clean_cell(plc, plant, qty=2, pick_to=50)
    io = rtde_io.RTDEIOInterface(URSIM)
    try:
        io.setSpeedSlider(0.05)
        plc.command(iomap.CMD_START)
        plc.wait_for(lambda s: s["H_RbStatus"] == iomap.RB_BUSY, 30, 0.01)
        t0 = time.perf_counter()
        st = plc.wait_for(lambda s: s["H_AlarmsLatched"] >> iomap.ALARM_BY_NAME["ROBOT_TIMEOUT"] & 1, 20, 0.02)
        dt = time.perf_counter() - t0
    finally:
        io.setSpeedSlider(1.0)
        io.disconnect()
    hb_lost = bool(st["H_AlarmsLatched"] >> iomap.ALARM_BY_NAME["ROBOT_HEARTBEAT_LOST"] & 1)
    record(command_to_timeout_s=round(dt, 2), heartbeat_lost=hb_lost, state=st["state_name"])
    # the robot finishes its (slow) move; reset and let the cell settle
    plc.wait_for(lambda s: s["H_RbStatus"] in (iomap.RB_DONE, iomap.RB_READY, iomap.RB_ABORTED), 120)
    assert st["state_name"] == "FAULTED" and not hb_lost and 4.5 <= dt <= 6.0


def test_rb_heartbeat_loss_and_program_restart(plc, plant, record):
    """FAT-RB-03 Robot program stopped mid-order: ROBOT_HEARTBEAT_LOST within 1.5 s; after program restart, reset and start the order completes."""
    clean_cell(plc, plant, qty=3)
    plc.command(iomap.CMD_START)
    plc.wait_for(lambda s: s["H_Good"] >= 1, 60)
    d = ursim.Dashboard(URSIM)
    t0 = time.perf_counter()
    d.cmd("stop")
    st = plc.wait_for(lambda s: s["H_AlarmsLatched"] >> iomap.ALARM_BY_NAME["ROBOT_HEARTBEAT_LOST"] & 1, 5, 0.02)
    dt = time.perf_counter() - t0
    assert st["state_name"] == "FAULTED"
    ursim.start(URSIM)
    time.sleep(2.0)
    plc.command(iomap.CMD_RESET)
    plc.wait_for(lambda s: s["state_name"] == "IDLE", 10)
    plc.command(iomap.CMD_START)
    st = plc.wait_for(lambda s: s["state_name"] in ("COMPLETE", "FAULTED"), 120)
    bins = plant.get("/state").json()["bins"]
    record(stop_to_alarm_s=round(dt, 3), final=st["state_name"], good=st["H_Good"], scrap=st["H_Scrap"], bins=bins)
    assert dt < 1.5 and st["state_name"] == "COMPLETE" and st["H_Good"] + st["H_Scrap"] == 3


def test_rb_guard_open_with_part_in_gripper(plc, plant, record):
    """FAT-RB-04 Guard opened while the robot carries a part: robot aborts, recovery drops the part in the reject bin, counts stay consistent."""
    clean_cell(plc, plant, qty=3)
    plc.command(iomap.CMD_START)
    rb = ModbusTcpClient(URSIM, port=502)
    rb.connect()
    t0 = time.time()
    while time.time() - t0 < 60:  # wait until the gripper holds a part (robot DO0 + step 30/40)
        step = rb.read_holding_registers(134, count=1, slave=1).registers[0]
        grip = rb.read_discrete_inputs(16, count=1, slave=1).bits[0]
        if grip and step in (iomap.STEP_RETRACT, iomap.STEP_TO_BIN):
            break
        time.sleep(0.01)
    rb.close()
    plant.post("/panel", json={"guard_open": True})
    st = plc.wait_for(lambda s: s["state_name"] == "FAULTED", 3, 0.01)
    held = plant.get("/state").json()["held"]
    plc.wait_for(lambda s: s["H_RbStatus"] == iomap.RB_ABORTED, 5, 0.02)
    plant.post("/panel", json={"guard_open": False})
    time.sleep(0.3)
    plc.command(iomap.CMD_RESET)
    plc.wait_for(lambda s: s["state_name"] == "IDLE", 5)
    plc.command(iomap.CMD_START)
    st = plc.wait_for(lambda s: s["state_name"] in ("COMPLETE", "FAULTED"), 120)
    bins = plant.get("/state").json()["bins"]
    record(part_held_at_abort=held is not None, final=st["state_name"], good=st["H_Good"], scrap=st["H_Scrap"],
           bins=bins)
    assert held is not None and st["state_name"] == "COMPLETE"
    assert st["H_Good"] + st["H_Scrap"] == 3 and st["H_Scrap"] >= 1
    assert bins["good"] == st["H_Good"] and bins["reject"] == st["H_Scrap"] and bins["dropped"] == 0
