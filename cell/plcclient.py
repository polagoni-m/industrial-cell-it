"""Modbus TCP client for the PLC's %MW interface (OpenPLC server, or the gateway).

Used by the OPC UA server, MES, FAT harness and benchmarks. Reads the status
block in one request and writes commands / recipes.
"""

from __future__ import annotations

import logging
import threading
import time

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ModbusException

from cell import iomap

logging.getLogger("pymodbus").setLevel(logging.CRITICAL)


class PlcError(RuntimeError):
    pass


class PlcClient:
    def __init__(self, host: str = "plc", port: int = 502, timeout: float = 1.0, unit: int = 1):
        self.client = ModbusTcpClient(host, port=port, timeout=timeout, retries=0)
        self.unit = unit
        self._lock = threading.Lock()

    def connect(self, wait_s: float = 0.0) -> bool:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                if self.client.connect():
                    self.read_mw(iomap.MW_STATE, 1)
                    return True
            except (PlcError, ModbusException, OSError):
                self.client.close()
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.25)

    def close(self) -> None:
        self.client.close()

    def _call(self, fn, *args, **kw):
        with self._lock:
            for attempt in (0, 1):
                try:
                    if not self.client.connected:
                        self.client.connect()
                    rr = fn(*args, slave=self.unit, **kw)
                    if rr.isError():
                        raise PlcError(str(rr))
                    return rr
                except (ModbusException, OSError) as e:
                    self.client.close()
                    if attempt:
                        raise PlcError(str(e)) from e
        raise PlcError("unreachable")

    # ------------------------------------------------------------ raw access
    def read_mw(self, n: int, count: int) -> list[int]:
        return list(self._call(self.client.read_holding_registers, iomap.mw(n), count=count).registers)

    def write_mw(self, n: int, values: list[int]) -> None:
        self._call(self.client.write_registers, iomap.mw(n), values=[v & 0xFFFF for v in values])

    # --------------------------------------------------------------- helpers
    def status(self) -> dict[str, int]:
        regs = self.read_mw(0, iomap.MW_STATUS_LEN)
        out = {var: regs[w] for w, var in iomap.MW_VARS.items() if w < iomap.MW_STATUS_LEN}
        out["state_name"] = iomap.STATE_NAMES.get(regs[iomap.MW_STATE], "?")
        return out

    def command(self, bits: int) -> None:
        self.write_mw(iomap.MW_CMD, [bits])

    def download_recipe(self, rid: int, speed: int, qty: int, pick_timeout_ds: int, reject_bad: int, wo: int,
                        checksum: int | None = None, wait_s: float = 2.0) -> int:
        """Write the recipe block + request; return the PLC's recipe status."""
        words = [rid, speed, qty, pick_timeout_ds, reject_bad, wo]
        chk = iomap.recipe_checksum(words) if checksum is None else checksum
        self.write_mw(iomap.MW_RCP_ID, [*words, chk, 1])
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if self.read_mw(iomap.MW_RCP_REQ, 1)[0] == 0:
                return self.read_mw(iomap.MW_RECIPE_STATUS, 1)[0]
            time.sleep(0.02)
        raise PlcError("PLC did not evaluate the recipe download")

    def wait_for(self, pred, timeout: float, period: float = 0.05) -> dict[str, int]:
        deadline = time.monotonic() + timeout
        st = self.status()
        while not pred(st):
            if time.monotonic() > deadline:
                raise TimeoutError(f"condition not met within {timeout} s; last status {st}")
            time.sleep(period)
            st = self.status()
        return st
