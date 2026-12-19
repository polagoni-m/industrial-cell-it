from cell import iomap
from cell.plant.model import PlantModel


def run(m: PlantModel, seconds: float, dt: float = 0.005) -> None:
    for _ in range(int(seconds / dt)):
        m.step(dt)


def di(m: PlantModel, name: str) -> bool:
    return m.discrete_inputs()[iomap.PLANT[name].index]


def drive(m: PlantModel, run_cmd: bool, speed: int = 500) -> None:
    m.write_coils(iomap.PLANT["m1_run"].index, [run_cmd])
    m.write_hregs(iomap.PLANT["m1_speed_sp"].index, [speed])


def release(m: PlantModel) -> None:
    i = iomap.PLANT["feeder_release"].index
    m.write_coils(i, [True])
    m.step(0.005)
    m.write_coils(i, [False])
    m.step(0.005)


def test_release_transport_and_pick_eye():
    m = PlantModel(seed=3)
    m.forced_defects = [False]
    release(m)
    assert m.released == 1 and di(m, "pe_entry")
    drive(m, True, 500)
    for _ in range(4000):
        m.step(0.005)
        if di(m, "pe_pick"):
            break
    assert di(m, "pe_pick") and di(m, "vision_ok")
    assert di(m, "m1_run_fb") and abs(m.speed - 500) < 1


def test_feeder_blocks_second_part_at_infeed():
    m = PlantModel()
    release(m)
    release(m)
    assert m.released == 1


def test_estop_removes_drive_power():
    m = PlantModel()
    drive(m, True, 400)
    run(m, 0.5)
    assert m.speed > 390
    m.panel.estop_pressed = True
    run(m, 0.3)
    assert m.speed == 0.0 and not di(m, "estop_ok") and not di(m, "m1_run_fb")


def test_overrun_when_belt_never_stops():
    m = PlantModel()
    release(m)
    drive(m, True, 600)
    run(m, 2.5)
    assert m.overruns == 1 and not m.parts


def test_grip_and_place_into_bins():
    m = PlantModel()
    p = m.add_part(m.p.pick_eye + 0.01, defect=True)
    assert di(m, "pe_pick") and not di(m, "vision_ok")
    m.on_gripper(True, iomap.STEP_GRIP)
    assert m.held is p and not di(m, "pe_pick")
    m.on_gripper(False, iomap.STEP_RELEASE_REJECT)
    assert m.bins.reject == [p]


def test_missed_grip_outside_window_or_wrong_step():
    m = PlantModel()
    m.add_part(m.p.pick_eye + 0.05)
    m.on_gripper(True, iomap.STEP_GRIP)
    assert m.held is None and m.missed_grips == 1
    m.parts.clear()
    m.add_part(m.p.pick_eye)
    m.on_gripper(True, iomap.STEP_APPROACH)
    assert m.held is None and m.missed_grips == 2


def test_release_outside_a_bin_counts_as_dropped():
    m = PlantModel()
    m.add_part(m.p.pick_eye)
    m.on_gripper(True, iomap.STEP_GRIP)
    m.on_gripper(False, iomap.STEP_TO_BIN)
    assert len(m.bins.dropped) == 1


def test_io_heartbeat_runs_and_freezes():
    m = PlantModel()
    run(m, 1.0)
    hb = m.heartbeat
    assert hb >= 9
    m.faults.io_freeze = True
    run(m, 1.0)
    assert m.heartbeat == hb


def test_defect_rate_is_seeded():
    a, b = PlantModel(seed=5), PlantModel(seed=5)
    for m in (a, b):
        for _ in range(50):
            m.parts.clear()
            release(m)
    assert [q.defect for q in a.parts] == [q.defect for q in b.parts]
