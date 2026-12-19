"""Plant model of the pick cell: infeed conveyor, feeder, photo-eyes, vision
check, push-button panel, E-stop chain, guard door and the two bins the robot
places into. Pure Python, stepped by the plant server against the wall clock.

The robot itself is not modelled here: it is the URSim simulator. The plant
only watches the robot's gripper output and program step (read from the
robot controller's Modbus server) to move a part from the belt into the
gripper and from the gripper into a bin.

Units: positions in m along the belt, speed in mm/s, time in s.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from cell import iomap


@dataclass
class PlantParams:
    belt_len: float = 1.00  # a part past this falls off the end (overrun)
    entry_eye: float = 0.05  # infeed photo-eye position
    pick_eye: float = 0.80  # pick photo-eye position
    part_half: float = 0.03  # half the part length: an eye sees x +- part_half
    grip_window: float = 0.035  # gripper closes on a part within pick_eye +- this
    speed_tau: float = 0.05  # drive speed first-order time constant, s
    run_fb_delay: float = 0.10  # drive running feedback delay, s
    defect_rate: float = 0.08  # fraction of parts failing inspection
    temp_good: float = 25.0  # part temperature, degC (inspection analog)
    temp_bad: float = 31.0


@dataclass
class Part:
    id: int
    x: float
    defect: bool
    temp: float


@dataclass
class Panel:
    start_pressed: bool = False
    stop_pressed: bool = False
    reset_pressed: bool = False
    estop_pressed: bool = False
    guard_open: bool = False


@dataclass
class Faults:
    overload: bool = False
    run_fb_broken: bool = False
    feeder_empty: bool = False
    io_freeze: bool = False  # remote I/O node stops updating (heartbeat frozen)


@dataclass
class Bins:
    good: list[Part] = field(default_factory=list)
    reject: list[Part] = field(default_factory=list)
    dropped: list[Part] = field(default_factory=list)


class PlantModel:
    def __init__(self, params: PlantParams | None = None, seed: int = 1):
        self.p = params or PlantParams()
        self.seed = seed
        # EtherNet/IP drive coupling: the drive's actual speed (mm/s) as sent
        # over the simulated motor shaft; None = no drive coupled, the Modbus
        # speed reference sets the belt speed directly
        self.drive_speed: float | None = None
        self.reset()

    def reset(self) -> None:
        self.rng = random.Random(self.seed)
        self.t = 0.0
        self.parts: list[Part] = []
        self.next_id = 1
        self.released = 0
        self.overruns = 0
        self.held: Part | None = None
        self.bins = Bins()
        self.panel = Panel()
        self.faults = Faults()
        self.speed = 0.0
        self.run_fb = False
        self._run_t = 0.0
        self.heartbeat = 0
        self._hb_t = 0.0
        self.coils = [False] * iomap.PLANT_CO_SIZE
        self.hregs = [0] * iomap.PLANT_HR_SIZE
        self._prev_release = False
        self.forced_defects: list[bool] = []  # queue of defect flags for the next parts
        self.missed_grips = 0
        self.events: list[tuple[float, str, int]] = []  # (t, event, part id)

    # ----------------------------------------------------------- outputs in
    def coil(self, name: str) -> bool:
        return self.coils[iomap.PLANT[name].index]

    def write_coils(self, address: int, values: list[bool]) -> None:
        for i, v in enumerate(values):
            if 0 <= address + i < len(self.coils):
                self.coils[address + i] = bool(v)

    def write_hregs(self, address: int, values: list[int]) -> None:
        for i, v in enumerate(values):
            if 0 <= address + i < len(self.hregs):
                self.hregs[address + i] = int(v) & 0xFFFF

    # ---------------------------------------------------------------- physics
    @property
    def drive_powered(self) -> bool:
        # the E-stop safety relay removes drive power directly (hardwired chain)
        return not self.panel.estop_pressed

    def step(self, dt: float) -> None:
        p = self.p
        self.t += dt
        run = self.coil("m1_run") and self.drive_powered and not self.faults.overload
        ref = self.drive_speed if self.drive_speed is not None else float(self.hregs[iomap.PLANT["m1_speed_sp"].index])
        target = ref if run else 0.0
        self.speed += (target - self.speed) * min(1.0, dt / p.speed_tau)
        if abs(self.speed) < 2.0 and target == 0.0:
            self.speed = 0.0
        if run:
            self._run_t += dt
        else:
            self._run_t = 0.0
        self.run_fb = run and self._run_t >= p.run_fb_delay and not self.faults.run_fb_broken

        dx = self.speed / 1000.0 * dt
        for part in self.parts:
            part.x += dx
        lost = [q for q in self.parts if q.x - p.part_half > p.belt_len]
        for q in lost:
            self.overruns += 1
            self.events.append((self.t, "overrun", q.id))
        self.parts = [q for q in self.parts if q not in lost]

        rel = self.coil("feeder_release")
        if rel and not self._prev_release:
            self._release()
        self._prev_release = rel

        if self.t - self._hb_t >= 0.1 and not self.faults.io_freeze:
            self._hb_t = self.t
            self.heartbeat = (self.heartbeat + 1) % 30000

    def _release(self) -> None:
        if self.faults.feeder_empty:
            return
        if any(q.x < 2 * self.p.part_half + 0.02 for q in self.parts):
            return  # infeed occupied: the feeder escapement cannot drop a part
        if self.forced_defects:
            defect = self.forced_defects.pop(0)
        else:
            defect = self.rng.random() < self.p.defect_rate
        temp = (self.p.temp_bad if defect else self.p.temp_good) + self.rng.uniform(-0.4, 0.4)
        part = Part(self.next_id, self.p.entry_eye, defect, temp)
        self.next_id += 1
        self.released += 1
        self.parts.append(part)
        self.events.append((self.t, "release", part.id))

    def add_part(self, x: float, defect: bool = False) -> Part:
        part = Part(self.next_id, x, defect, self.p.temp_bad if defect else self.p.temp_good)
        self.next_id += 1
        self.parts.append(part)
        return part

    # ----------------------------------------------------------- sensors out
    def _seen(self, eye: float) -> Part | None:
        for q in self.parts:
            if abs(q.x - eye) <= self.p.part_half:
                return q
        return None

    def part_at_pick(self) -> Part | None:
        return self._seen(self.p.pick_eye)

    def discrete_inputs(self) -> list[bool]:
        at_pick = self.part_at_pick()
        v = {
            "estop_ok": not self.panel.estop_pressed,
            "guard_closed": not self.panel.guard_open,
            "m1_run_fb": self.run_fb,
            "pe_entry": self._seen(self.p.entry_eye) is not None,
            "pe_pick": at_pick is not None,
            "vision_ok": at_pick is not None and not at_pick.defect,
            "pb_start": self.panel.start_pressed,
            "pb_stop": not self.panel.stop_pressed,
            "pb_reset": self.panel.reset_pressed,
            "m1_ol_ok": not self.faults.overload,
            "feeder_avail": not self.faults.feeder_empty,
        }
        out = [False] * iomap.PLANT_DI_SIZE
        for name, val in v.items():
            out[iomap.PLANT[name].index] = bool(val)
        return out

    def input_registers(self) -> list[int]:
        at_pick = self.part_at_pick()
        v = {
            "m1_speed": int(round(self.speed)),
            "parts_released": self.released % 65536,
            "io_heartbeat": self.heartbeat,
            "part_temp": int(round(at_pick.temp * 10)) if at_pick else 0,
        }
        out = [0] * iomap.PLANT_IR_SIZE
        for name, val in v.items():
            out[iomap.PLANT[name].index] = int(val) & 0xFFFF
        return out

    # --------------------------------------------------- robot interaction
    def on_gripper(self, closed: bool, robot_step: int) -> None:
        """Gripper output edge from the robot controller."""
        if closed and self.held is None:
            part = self._seen(self.p.pick_eye)
            if robot_step == iomap.STEP_GRIP and part and abs(part.x - self.p.pick_eye) <= self.p.grip_window:
                self.parts.remove(part)
                self.held = part
                self.events.append((self.t, "grip", part.id))
            else:
                self.missed_grips += 1
                self.events.append((self.t, "missed_grip", 0))
        elif not closed and self.held is not None:
            part, self.held = self.held, None
            if robot_step == iomap.STEP_RELEASE_GOOD:
                self.bins.good.append(part)
                self.events.append((self.t, "place_good", part.id))
            elif robot_step == iomap.STEP_RELEASE_REJECT:
                self.bins.reject.append(part)
                self.events.append((self.t, "place_reject", part.id))
            else:
                self.bins.dropped.append(part)
                self.events.append((self.t, "dropped", part.id))

    def snapshot(self) -> dict:
        return {
            "t": round(self.t, 3),
            "speed": round(self.speed, 1),
            "parts": [{"id": q.id, "x": round(q.x, 4), "defect": q.defect} for q in self.parts],
            "held": self.held.id if self.held else None,
            "released": self.released,
            "overruns": self.overruns,
            "missed_grips": self.missed_grips,
            "bins": {
                "good": len(self.bins.good),
                "good_defective": sum(q.defect for q in self.bins.good),
                "reject": len(self.bins.reject),
                "reject_defective": sum(q.defect for q in self.bins.reject),
                "dropped": len(self.bins.dropped),
            },
            "panel": vars(self.panel).copy(),
            "faults": vars(self.faults).copy(),
            "coils": {n: self.coil(n) for n, _, _ in iomap.PLANT_CO},
            "speed_sp": self.hregs[iomap.PLANT["m1_speed_sp"].index],
            "drive_speed": None if self.drive_speed is None else round(self.drive_speed, 1),
        }
