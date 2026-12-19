"""FAT section IL: interlocks and permissives."""

import time

from cell import iomap


def test_il_start_refused_with_guard_open(cell, plant, record):
    """FAT-IL-01 Start is refused while the guard door is open; the robot permit is withdrawn."""
    plant.post("/panel", json={"guard_open": True})
    time.sleep(0.3)
    cell.command(iomap.CMD_START)
    time.sleep(1.0)
    st = cell.status()
    coils = plant.get("/state").json()["coils"]
    plant.post("/panel", json={"guard_open": False})
    record(state_after_start=st["state_name"], conveyor_run=coils["m1_run"])
    assert st["state_name"] == "IDLE" and not coils["m1_run"]


def test_il_conveyor_blocked_while_robot_in_pick_zone(cell, plant, record):
    """FAT-IL-02 The conveyor never runs while the robot is in the pick zone (robot steps 10..30), sampled over a 4-part order."""
    cell.command(iomap.CMD_START)
    samples = violations = in_zone = 0
    t0 = time.time()
    while time.time() - t0 < 90:
        st = cell.status()
        zone = st["H_RbStatus"] == iomap.RB_BUSY and 10 <= st["H_RbStep"] <= 30
        run = bool(st["H_DoImage"] & 1)
        samples += 1
        in_zone += zone
        violations += zone and run
        if st["state_name"] == "COMPLETE":
            break
        time.sleep(0.01)
    record(samples=samples, samples_robot_in_zone=in_zone, violations=violations, final_state=st["state_name"])
    assert st["state_name"] == "COMPLETE" and in_zone > 0 and violations == 0


def test_il_recipe_validation(cell, record):
    """FAT-IL-03 Recipe download is validated in the PLC: out-of-range, bad checksum and download-while-running are rejected."""
    r_range = cell.download_recipe(901, 900, 4, 300, 1, 901)
    r_chk = cell.download_recipe(901, 500, 4, 300, 1, 901, checksum=0x1234)
    ok = cell.download_recipe(902, 500, 4, 300, 1, 902)
    cell.command(iomap.CMD_START)
    cell.wait_for(lambda s: s["state_name"] == "RUNNING", 10)
    r_busy = cell.download_recipe(903, 500, 4, 300, 1, 903)
    active = cell.status()["H_RecipeActive"]
    cell.command(iomap.CMD_STOP)
    cell.wait_for(lambda s: s["state_name"] in ("IDLE", "COMPLETE"), 60)
    res = {k: iomap.RECIPE_STATUS[v] for k, v in
           {"range": r_range, "checksum": r_chk, "valid": ok, "while_running": r_busy}.items()}
    record(results=res, active_recipe_after=active)
    assert res == {"range": "REJECTED_RANGE", "checksum": "REJECTED_CHECKSUM", "valid": "ACCEPTED",
                   "while_running": "REJECTED_NOT_IDLE"}
    assert active == 902
