"""FAT section IO: I/O checkout (field device -> PLC image, PLC -> field device)."""

import time

from pymodbus.client import ModbusTcpClient

from cell import iomap
from tests.system.conftest import URSIM


def bit(word: int, n: int) -> bool:
    return bool(word >> n & 1)


def wait_bit(plc, word: int, n: int, value: bool, timeout: float = 2.0) -> float:
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        if bit(plc.read_mw(word, 1)[0], n) == value:
            return (time.perf_counter() - t0) * 1000
        time.sleep(0.005)
    raise AssertionError(f"%MW{word}.{n} did not become {value}")


def test_io_digital_inputs(cell, plant, record):
    """FAT-IO-01 Every plant digital input that can be driven from the field side reaches the PLC input image."""
    cases = [
        ("estop_ok", lambda v: plant.post("/panel", json={"estop_pressed": not v})),
        ("guard_closed", lambda v: plant.post("/panel", json={"guard_open": not v})),
        ("pb_stop", lambda v: plant.post("/panel", json={"stop_pressed": not v})),
        ("m1_ol_ok", lambda v: plant.post("/faults", json={"overload": not v})),
        ("feeder_avail", lambda v: plant.post("/faults", json={"feeder_empty": not v})),
    ]
    lat = {}
    samples = []
    for name, drive in cases:
        idx = iomap.PLANT[name].index
        per_point = []
        for _ in range(3):
            drive(False)
            per_point.append(round(wait_bit(cell, iomap.MW_DI_IMAGE, idx, False, 3.0), 1))
            drive(True)
            wait_bit(cell, iomap.MW_DI_IMAGE, idx, True, 3.0)
        lat[name] = max(per_point)
        samples += per_point
    # photo-eyes and vision: place a part at the pick eye
    plant.post("/parts/add", json={"x": 0.80, "defect": False})
    lat["pe_pick"] = round(wait_bit(cell, iomap.MW_DI_IMAGE, iomap.PLANT["pe_pick"].index, True), 1)
    wait_bit(cell, iomap.MW_DI_IMAGE, iomap.PLANT["vision_ok"].index, True)
    plant.post("/parts/clear")
    plant.post("/parts/add", json={"x": 0.80, "defect": True})
    time.sleep(0.2)
    assert not bit(cell.read_mw(iomap.MW_DI_IMAGE, 1)[0], iomap.PLANT["vision_ok"].index)
    plant.post("/parts/clear")
    plant.post("/parts/add", json={"x": 0.05})
    wait_bit(cell, iomap.MW_DI_IMAGE, iomap.PLANT["pe_entry"].index, True)
    plant.post("/parts/clear")
    samples.append(lat["pe_pick"])
    samples.sort()
    record(points_checked=len(cases) + 3, field_to_plc_image_max_ms=lat, samples=len(samples),
           median_ms=samples[len(samples) // 2], max_ms=max(samples))
    # acceptance: every change reaches the PLC image inside the 1 s I/O watchdog
    # plus one poll; typical is one 10 ms poll cycle (median is recorded)
    assert max(samples) < 1500 and samples[len(samples) // 2] < 100


def test_io_outputs_and_lamps(cell, plant, record):
    """FAT-IO-02 PLC outputs reach the field: stack light follows state (amber idle, red on fault), horn pulses on a new trip."""
    s = plant.get("/state").json()["coils"]
    assert s["lamp_amber"] and not s["lamp_red"] and not s["m1_run"]
    plant.post("/faults", json={"overload": True})
    t0 = time.perf_counter()
    horn = False
    while time.perf_counter() - t0 < 2.0:
        c = plant.get("/state").json()["coils"]
        horn |= c["horn"]
        if c["lamp_red"] and horn:
            break
        time.sleep(0.02)
    red_ms = (time.perf_counter() - t0) * 1000
    assert c["lamp_red"] and horn
    plant.post("/faults/clear")
    # reset only once the healthy overload contact is back in the input image
    wait_bit(cell, iomap.MW_DI_IMAGE, iomap.PLANT["m1_ol_ok"].index, True)
    cell.command(iomap.CMD_RESET)
    cell.wait_for(lambda st: st["state_name"] == "IDLE", 5)
    record(fault_to_red_lamp_ms=round(red_ms, 1))


def test_io_robot_interface(cell, record):
    """FAT-IO-03 Robot interface: robot heartbeat, status and permit registers exchanged with the PLC over Modbus."""
    rb = ModbusTcpClient(URSIM, port=502)
    assert rb.connect()
    hb = [rb.read_holding_registers(133, count=1, slave=1).registers[0]]
    time.sleep(0.5)
    hb.append(rb.read_holding_registers(133, count=1, slave=1).registers[0])
    permit = rb.read_holding_registers(130, count=1, slave=1).registers[0]
    st = cell.status()
    rb.close()
    assert hb[0] != hb[1], "robot heartbeat not running"
    assert permit == 1
    assert st["H_RbStatus"] in (iomap.RB_READY, iomap.RB_DONE)
    record(heartbeat_samples=hb, permit=permit, robot_status=st["H_RbStatus"])


def test_io_analog_speed(cell, plant, record):
    """FAT-IO-04 Analog: belt speed reference from the recipe reaches the drive and the measured speed returns to the PLC."""
    cell.command(iomap.CMD_START)
    seen = []
    t0 = time.time()
    while time.time() - t0 < 8:
        st = cell.status()
        ps = plant.get("/state").json()
        if ps["coils"]["m1_run"] and ps["speed"] > 450:
            seen.append((ps["speed_sp"], ps["speed"], st["H_Speed"]))
        time.sleep(0.05)
    cell.command(iomap.CMD_STOP)
    cell.wait_for(lambda st: st["state_name"] in ("IDLE", "COMPLETE"), 30)
    assert seen, "conveyor never reached speed"
    sp, plant_speed, plc_speed = seen[-1]
    record(speed_ref=sp, plant_speed=plant_speed, plc_speed=plc_speed)
    assert sp == 500 and abs(plc_speed - 500) <= 10
