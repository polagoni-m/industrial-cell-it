"""FAT harness fixtures. Runs in the `fat` container (commissioning laptop on
every zone) against the running stack: soft PLC, plant simulator, URSim
simulator, OPC UA, gateway, historian, MES, DNP3 master.

Each test function is one FAT checklist item; its ID is the first word of
its docstring. Measured values go to results/fat/measurements.json through
the `record` fixture; tools/fat_report.py builds the report from the JUnit
XML and those measurements.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx
import pytest

from cell import iomap
from cell.plcclient import PlcClient
from cell.robot import ursim

PLANT = os.environ.get("PLANT_API", "http://172.30.10.10:8000")
URSIM = os.environ.get("URSIM_HOST", "172.30.10.20")
OUT = Path("results/fat")
_MEAS: dict[str, dict] = {}


def pytest_collection_modifyitems(config, items):
    for it in items:
        if "system" in it.nodeid:
            it.add_marker(pytest.mark.system)


@pytest.fixture(scope="session")
def plc() -> PlcClient:
    c = PlcClient(os.environ.get("PLC_HOST", "172.30.20.2"))
    assert c.connect(wait_s=30), "PLC not reachable"
    return c


@pytest.fixture(scope="session")
def plant() -> httpx.Client:
    return httpx.Client(base_url=PLANT, timeout=10.0)


@pytest.fixture
def record(request):
    fid = (request.node.function.__doc__ or request.node.name).split()[0]

    def _rec(**kw):
        _MEAS.setdefault(fid, {}).update(kw)

    return _rec


def pytest_sessionfinish(session, exitstatus):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "measurements.json").write_text(json.dumps(_MEAS, indent=1, sort_keys=True))


def ensure_robot_program(plc: PlcClient) -> None:
    """(Re)start the URScript program if the PLC reports a lost robot heartbeat."""
    st = plc.status()
    if st["H_Alarms"] >> iomap.ALARM_BY_NAME["ROBOT_HEARTBEAT_LOST"] & 1 or st["H_RbStatus"] == iomap.RB_INIT:
        ursim.start(URSIM)
        time.sleep(3.0)


def clean_cell(plc: PlcClient, plant: httpx.Client, qty: int = 4, speed: int = 500, pick_to: int = 300,
               reject_bad: int = 1, recipe: int = 900, wo: int = 900) -> dict:
    plant.post("/faults/clear")
    plant.post("/panel", json={"estop_pressed": False, "guard_open": False, "stop_pressed": False})
    plant.post("/parts/defects", json={"defects": []})
    st = plc.status()
    if st["state_name"] in ("RUNNING", "STARTING", "STOPPING"):
        plc.command(iomap.CMD_STOP)
        plc.wait_for(lambda s: s["state_name"] not in ("RUNNING", "STARTING", "STOPPING"), 60)
    time.sleep(1.2)  # watchdogs settle
    ensure_robot_program(plc)
    plant.post("/parts/clear")
    plc.command(iomap.CMD_RESET | iomap.CMD_CLEAR_TRACK)
    st = plc.wait_for(lambda s: s["state_name"] in ("IDLE", "COMPLETE"), 10)
    # an empty gripper and a ready robot: run a recovery cycle if needed
    if st["H_RbStatus"] == iomap.RB_ABORTED:
        plc.download_recipe(recipe, speed, 1, pick_to, reject_bad, wo)
        plc.command(iomap.CMD_START)
        plc.wait_for(lambda s: s["H_RbStatus"] in (iomap.RB_READY, iomap.RB_DONE) and s["state_name"] != "STARTING", 60)
        plc.command(iomap.CMD_STOP)
        plc.wait_for(lambda s: s["state_name"] in ("IDLE", "COMPLETE"), 60)
    plant.post("/parts/clear")
    plant.post("/reset")
    plc.command(iomap.CMD_RESET | iomap.CMD_CLEAR_TRACK)
    time.sleep(0.1)
    status = plc.download_recipe(recipe, speed, qty, pick_to, reject_bad, wo)
    assert status == 1, iomap.RECIPE_STATUS[status]
    return plc.status()


@pytest.fixture
def cell(plc, plant):
    """Cell idle, no alarms, fresh recipe (qty 4); stops the cell afterwards."""
    clean_cell(plc, plant)
    yield plc
    plant.post("/faults/clear")
    plant.post("/panel", json={"estop_pressed": False, "guard_open": False, "stop_pressed": False})
