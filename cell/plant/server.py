"""Plant simulator process: Modbus TCP remote I/O node + robot watcher + control API.

One asyncio loop runs:
  - the physics loop, stepping PlantModel every 5 ms against the wall clock;
  - a pymodbus TCP server (unit 1) polled by the OpenPLC Modbus master;
  - a robot watcher that polls the robot controller's Modbus server (URSim
    simulator) for the gripper output and program step every 10 ms;
  - optionally (--shaft-port) the simulated motor shaft of the EtherNet/IP
    conveyor drive: a UDP datagram with the drive's actual speed every 5 ms;
    the belt follows it, and with no datagram for 50 ms the motor has no
    torque and the belt stops. This is simulation plumbing standing in for
    the drive's power output, not a cell network protocol;
  - a small FastAPI control API for tests and the FAT harness: panel buttons,
    E-stop, guard door, fault injection, plant state and event timestamps.

The control API is the "outside world" (field devices and operator). It never
talks to the PLC.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import struct
import time
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from pymodbus.client import AsyncModbusTcpClient
from pymodbus.datastore import ModbusServerContext
from pymodbus.datastore.context import ModbusBaseSlaveContext
from pymodbus.server import ModbusTcpServer

from cell import iomap
from cell.plant.model import PlantModel, PlantParams

log = logging.getLogger("plant")
logging.getLogger("pymodbus").setLevel(logging.CRITICAL)

DT = 0.005  # physics step, s
SHAFT_TIMEOUT = 0.05  # s without a shaft datagram -> no torque


class PlantSim:
    def __init__(self, seed: int = 1, defect_rate: float | None = None):
        params = PlantParams()
        if defect_rate is not None:
            params.defect_rate = defect_rate
        self.model = PlantModel(params, seed=seed)
        self.di_image = self.model.discrete_inputs()
        self.ir_image = self.model.input_registers()
        self.steps = 0
        self.overruns = 0
        self.robot_ok = False
        self.robot_polls = 0
        self.gripper = False
        self.robot_step = 0
        self.wall0 = time.time()
        # latency probes
        self._estop_fall: float | None = None
        self.lat: dict[str, list[float]] = {"estop_to_m1_off_ms": []}
        # EtherNet/IP drive shaft coupling
        self.shaft = False
        self.shaft_t = 0.0
        self.shaft_packets = 0
        self.shaft_status = 0

    def on_shaft(self, data: bytes) -> None:
        if len(data) < 14 or data[:4] != b"SHFT":
            return
        _seq, speed, status = struct.unpack_from("<IfH", data, 4)
        self.model.drive_speed = max(0.0, float(speed))
        self.shaft_status = status
        self.shaft_t = time.perf_counter()
        self.shaft_packets += 1

    def _publish(self) -> None:
        di = self.model.discrete_inputs()
        i_es = iomap.PLANT["estop_ok"].index
        if not di[i_es] and self.di_image[i_es]:
            self._estop_fall = time.perf_counter()
        if not self.model.faults.io_freeze:
            self.di_image = di
        self.ir_image = self.model.input_registers()

    async def run_physics(self) -> None:
        next_t = time.perf_counter()
        while True:
            now = time.perf_counter()
            if self.shaft and now - self.shaft_t > SHAFT_TIMEOUT:
                self.model.drive_speed = 0.0  # drive gone or silent: no torque
            n = 0
            while next_t <= now and n < 20:
                self.model.step(DT)
                self.steps += 1
                next_t += DT
                n += 1
            if n >= 20:
                self.overruns += 1
                next_t = time.perf_counter() + DT
            self._publish()
            await asyncio.sleep(max(0.0, next_t - time.perf_counter()))

    async def watch_robot(self, host: str, port: int) -> None:
        """Poll the robot controller's Modbus server for gripper DO0 and step."""
        client = AsyncModbusTcpClient(host, port=port, timeout=1, retries=0)
        i_step = iomap.ROBOT["rb_step"].index
        while True:
            try:
                if not client.connected:
                    await client.connect()
                    if not client.connected:
                        self.robot_ok = False
                        await asyncio.sleep(1.0)
                        continue
                rr = await client.read_discrete_inputs(iomap.ROBOT_DO_START, count=1, slave=1)
                hr = await client.read_holding_registers(i_step, count=1, slave=1)
                if rr.isError() or hr.isError():
                    raise OSError("robot modbus error")
                self.robot_ok = True
                self.robot_polls += 1
                grip, step = bool(rr.bits[0]), int(hr.registers[0])
                if grip != self.gripper:
                    self.model.on_gripper(grip, step)
                self.gripper, self.robot_step = grip, step
            except Exception:  # noqa: BLE001 - robot restarts are normal in the sim
                self.robot_ok = False
                client.close()
                await asyncio.sleep(0.5)
            await asyncio.sleep(0.01)

    def on_coils(self, address: int, values: list[bool]) -> None:
        old = list(self.model.coils)
        self.model.write_coils(address, values)
        i_run = iomap.PLANT["m1_run"].index
        if old[i_run] and not self.model.coils[i_run] and self._estop_fall is not None:
            dt_ms = (time.perf_counter() - self._estop_fall) * 1000.0
            if dt_ms < 2000.0:
                self.lat["estop_to_m1_off_ms"].append(round(dt_ms, 3))
            self._estop_fall = None


class PlantIOContext(ModbusBaseSlaveContext):
    """Modbus data model backed directly by the simulator (0-based addresses)."""

    _sizes = {"d": iomap.PLANT_DI_SIZE, "c": iomap.PLANT_CO_SIZE, "i": iomap.PLANT_IR_SIZE, "h": iomap.PLANT_HR_SIZE}

    def __init__(self, sim: PlantSim):
        self.sim = sim

    def reset(self) -> None:
        pass

    def validate(self, fc_as_hex, address, count=1):
        size = self._sizes[self.decode(fc_as_hex)]
        return 0 <= address and address + count <= size

    def getValues(self, fc_as_hex, address, count=1):
        table = self.decode(fc_as_hex)
        src = {
            "d": self.sim.di_image,
            "i": self.sim.ir_image,
            "c": self.sim.model.coils,
            "h": self.sim.model.hregs,
        }[table]
        return list(src[address : address + count])

    def setValues(self, fc_as_hex, address, values):
        table = self.decode(fc_as_hex)
        if table == "c":
            self.sim.on_coils(address, [bool(v) for v in values])
        elif table == "h":
            self.sim.model.write_hregs(address, [int(v) for v in values])


class PanelReq(BaseModel):
    estop_pressed: bool | None = None
    guard_open: bool | None = None
    stop_pressed: bool | None = None


class PulseReq(BaseModel):
    button: str  # start | stop | reset
    ms: int = 300


class FaultReq(BaseModel):
    overload: bool | None = None
    run_fb_broken: bool | None = None
    feeder_empty: bool | None = None
    io_freeze: bool | None = None


class DefectReq(BaseModel):
    defects: list[bool]


class AddPartReq(BaseModel):
    x: float
    defect: bool = False


def build_api(sim: PlantSim) -> FastAPI:
    app = FastAPI(title="plant simulator control API")
    m = sim.model

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "t": m.t, "steps": sim.steps, "robot_ok": sim.robot_ok}

    @app.get("/state")
    def state() -> dict[str, Any]:
        snap = m.snapshot()
        snap.update(
            steps=sim.steps,
            overruns_sim=sim.overruns,
            robot_ok=sim.robot_ok,
            robot_polls=sim.robot_polls,
            gripper=sim.gripper,
            robot_step=sim.robot_step,
            shaft_packets=sim.shaft_packets,
            drive_status=sim.shaft_status,
        )
        return snap

    @app.get("/events")
    def events(since: float = 0.0) -> dict[str, Any]:
        """Plant event log (sim time) plus the wall-clock offset of sim t = 0."""
        return {
            "wall0": sim.wall0,
            "events": [{"t": round(t, 4), "event": e, "part": pid} for t, e, pid in m.events if t >= since],
        }

    @app.post("/reset")
    def reset() -> dict[str, Any]:
        coils, hregs = list(m.coils), list(m.hregs)
        held = m.held
        m.reset()
        m.coils, m.hregs = coils, hregs  # outputs belong to the PLC
        m.held = held  # a part in the gripper stays there
        sim.lat = {k: [] for k in sim.lat}
        sim.wall0 = time.time()
        return {"ok": True}

    @app.post("/panel")
    def panel(req: PanelReq) -> dict[str, Any]:
        for k, v in req.model_dump(exclude_none=True).items():
            setattr(m.panel, k, v)
        return vars(m.panel)

    @app.post("/panel/pulse")
    async def pulse(req: PulseReq) -> dict[str, Any]:
        attr = {"start": "start_pressed", "stop": "stop_pressed", "reset": "reset_pressed"}.get(req.button)
        if attr is None:
            raise HTTPException(400, f"unknown button {req.button}")
        setattr(m.panel, attr, True)
        await asyncio.sleep(req.ms / 1000.0)
        setattr(m.panel, attr, False)
        return {"ok": True}

    @app.post("/faults")
    def faults(req: FaultReq) -> dict[str, Any]:
        for k, v in req.model_dump(exclude_none=True).items():
            setattr(m.faults, k, bool(v))
        return vars(m.faults)

    @app.post("/faults/clear")
    def faults_clear() -> dict[str, Any]:
        for k in vars(m.faults):
            setattr(m.faults, k, False)
        return vars(m.faults)

    @app.post("/parts/defects")
    def parts_defects(req: DefectReq) -> dict[str, Any]:
        m.forced_defects = list(req.defects)
        return {"queued": len(m.forced_defects)}

    @app.post("/parts/add")
    def parts_add(req: AddPartReq) -> dict[str, Any]:
        q = m.add_part(req.x, req.defect)
        return {"id": q.id}

    @app.post("/parts/clear")
    def parts_clear() -> dict[str, Any]:
        m.parts.clear()
        return {"ok": True}

    @app.get("/latency")
    def latency() -> dict[str, Any]:
        return sim.lat

    return app


class _Shaft(asyncio.DatagramProtocol):
    def __init__(self, sim: PlantSim):
        self.sim = sim

    def datagram_received(self, data: bytes, addr) -> None:
        self.sim.on_shaft(data)


async def main_async(args: argparse.Namespace) -> None:
    sim = PlantSim(seed=args.seed, defect_rate=args.defect_rate)
    context = ModbusServerContext(slaves=PlantIOContext(sim), single=True)
    server = ModbusTcpServer(context, address=("0.0.0.0", args.modbus_port))
    api = uvicorn.Server(uvicorn.Config(build_api(sim), host="0.0.0.0", port=args.api_port, log_level="warning"))
    log.info("plant: modbus :%d, api :%d, robot %s:%d", args.modbus_port, args.api_port, args.robot_host, args.robot_port)
    tasks = [sim.run_physics(), server.serve_forever(), api.serve()]
    if args.shaft_port:
        sim.shaft = True
        sim.model.drive_speed = 0.0
        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(lambda: _Shaft(sim), local_addr=("0.0.0.0", args.shaft_port))
        log.info("plant: conveyor speed from the EtherNet/IP drive shaft, udp :%d", args.shaft_port)
    if args.robot_host:
        tasks.append(sim.watch_robot(args.robot_host, args.robot_port))
    await asyncio.gather(*tasks)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--modbus-port", type=int, default=502)
    ap.add_argument("--api-port", type=int, default=8000)
    ap.add_argument("--robot-host", default="ursim")
    ap.add_argument("--robot-port", type=int, default=502)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--defect-rate", type=float, default=None)
    ap.add_argument("--shaft-port", type=int, default=0, help="UDP port for the EtherNet/IP drive shaft (0 = off)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
