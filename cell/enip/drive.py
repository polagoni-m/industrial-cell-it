"""Assembly map of the conveyor drive M1 adapter (enip/conveyor_drive.c) and
its bridge to the PLC's %MW words.

tests/unit/test_enip.py checks these constants against the #defines and the
byte offsets in the C source, and the %MW words against the ST program.

    O->T  assembly 150, 8 bytes  : control word, speed reference, PLC heartbeat, reserved
    T->O  assembly 100, 12 bytes : status word, actual speed, update counter,
                                   PLC heartbeat echo, fault code, O->T packets received
    config assembly 151, 4 bytes : acceleration (10 mm/s^2), max speed (mm/s)

On the wire (Class 1, UDP 2222) the O->T connected data item carries a 16-bit
CIP sequence count and the 32-bit run/idle header before the 8 data bytes
(14 bytes = O->T connection size); T->O is modeless: sequence count + 12 bytes
(14 bytes).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

ASM_STATUS = 100  # T->O, produced by the drive
ASM_COMMAND = 150  # O->T, consumed by the drive
ASM_CONFIG = 151
ASM_HB_INPUT_ONLY = 152
ASM_HB_LISTEN_ONLY = 153
ASM_STATUS_SIZE = 12
ASM_COMMAND_SIZE = 8
ASM_CONFIG_SIZE = 4
SIM_CLASS = 0x64  # vendor-specific "simulation test hooks" class
SIM_ATTR_FREEZE_MS, SIM_ATTR_RX_COUNT, SIM_ATTR_TX_COUNT = 1, 2, 3

O_T_CONN_SIZE = 2 + 4 + ASM_COMMAND_SIZE  # sequence count + run/idle header + data
T_O_CONN_SIZE = 2 + ASM_STATUS_SIZE  # sequence count + data (modeless)

# status word bits (T->O word 0)
ST_READY, ST_RUNNING, ST_AT_REF, ST_FAULT, ST_CONNECTED = 0x01, 0x02, 0x04, 0x08, 0x10
# control word bits (O->T word 0)
CW_RUN, CW_FAULT_RESET = 0x01, 0x02
FAULT_NONE, FAULT_COMM_LOSS = 0, 1

_CMD = struct.Struct("<HhHH")
_STS = struct.Struct("<HhHHHH")
_CFG = struct.Struct("<HH")


@dataclass
class DriveCommand:
    control: int = 0
    speed_ref: int = 0
    plc_heartbeat: int = 0
    reserved: int = 0

    def pack(self) -> bytes:
        return _CMD.pack(self.control & 0xFFFF, max(-32768, min(32767, self.speed_ref)), self.plc_heartbeat & 0xFFFF,
                         self.reserved & 0xFFFF)

    @classmethod
    def unpack(cls, b: bytes) -> DriveCommand:
        if len(b) != ASM_COMMAND_SIZE:
            raise ValueError(f"O->T assembly is {ASM_COMMAND_SIZE} bytes, got {len(b)}")
        return cls(*_CMD.unpack(b))


@dataclass
class DriveStatus:
    status: int = 0
    speed_act: int = 0
    update_counter: int = 0
    plc_heartbeat_echo: int = 0
    fault: int = 0
    rx_count: int = 0

    def pack(self) -> bytes:
        return _STS.pack(self.status, self.speed_act, self.update_counter, self.plc_heartbeat_echo, self.fault,
                         self.rx_count)

    @classmethod
    def unpack(cls, b: bytes) -> DriveStatus:
        if len(b) != ASM_STATUS_SIZE:
            raise ValueError(f"T->O assembly is {ASM_STATUS_SIZE} bytes, got {len(b)}")
        return cls(*_STS.unpack(b))

    @property
    def flags(self) -> list[str]:
        names = {ST_READY: "READY", ST_RUNNING: "RUNNING", ST_AT_REF: "AT_REF", ST_FAULT: "FAULT",
                 ST_CONNECTED: "CONNECTED"}
        return [n for bit, n in names.items() if self.status & bit]


def config_data(accel_mm_s2: int = 10000, max_speed: int = 1000) -> bytes:
    return _CFG.pack(accel_mm_s2 // 10, max_speed)


# ------------------------------------------------ bridge to the PLC (%MW words)
# written by the PLC program, read by the scanner
MW_EIP_CTL = 40  # drive control word (bit0 run = Q_M1Run, bit1 fault reset pulse)
MW_EIP_SPEED_REF = 41  # speed reference, mm/s
# written by the scanner, read by the PLC program
MW_EIP_STATUS = 42  # drive status word
MW_EIP_SPEED_ACT = 43  # drive actual speed, mm/s
MW_EIP_CONN = 44  # scanner connection state, see CONN_STATES
MW_EIP_SCAN_HB = 45  # scanner heartbeat (+1 per bridge cycle)
MW_EIP_DRIVE_CNT = 46  # drive status update counter (from T->O)
MW_EIP_FAULT = 47  # drive fault code
MW_EIP_FIRST_IN, MW_EIP_LAST_IN = MW_EIP_STATUS, MW_EIP_FAULT

CONN_IDLE, CONN_RUNNING, CONN_TIMED_OUT, CONN_REJECTED, CONN_CLOSED = 0, 1, 2, 3, 4
CONN_STATES = {CONN_IDLE: "CONNECTING", CONN_RUNNING: "RUNNING", CONN_TIMED_OUT: "TIMED_OUT",
               CONN_REJECTED: "FORWARD_OPEN_REJECTED", CONN_CLOSED: "CLOSED"}

MW_EIP_VARS = {
    MW_EIP_CTL: "H_EipCtl",
    MW_EIP_SPEED_REF: "H_EipSpeedRef",
    MW_EIP_STATUS: "H_EipStatus",
    MW_EIP_SPEED_ACT: "H_EipSpeedAct",
    MW_EIP_CONN: "H_EipConn",
    MW_EIP_SCAN_HB: "H_EipScanHb",
    MW_EIP_DRIVE_CNT: "H_EipDriveCnt",
    MW_EIP_FAULT: "H_EipFault",
}


def plc_words(st: DriveStatus, conn_state: int, scan_hb: int) -> list[int]:
    """Values for %MW42..%MW47, in order."""
    return [st.status & 0xFFFF, st.speed_act & 0xFFFF, conn_state, scan_hb & 0xFFFF, st.update_counter & 0xFFFF,
            st.fault & 0xFFFF]


def command_from_plc(ctl: int, speed_ref: int, plc_heartbeat: int) -> DriveCommand:
    ref = speed_ref - 0x10000 if speed_ref & 0x8000 else speed_ref
    return DriveCommand(ctl & (CW_RUN | CW_FAULT_RESET), ref, plc_heartbeat)
