"""Single source of truth for every address in the cell.

Three Modbus maps meet in the PLC:

* plant remote I/O node (Python simulator, Modbus TCP server, unit 1),
  polled by the OpenPLC Modbus master as "device0";
* robot controller (the URSim simulator's built-in Modbus TCP server), polled
  as "device1": general purpose registers 128..135 carry the PLC <-> robot
  handshake, discrete inputs 16..23 mirror the robot's standard digital
  outputs (DO0 = gripper);
* the PLC's own Modbus TCP server (%MW words, holding register 1024 + n),
  which the Level-3 side reaches only through the allow-list gateway and
  which the OPC UA server reads; %MW40..47 are the EtherNet/IP drive bridge
  (cell/enip/drive.py), written and read by the scanner in the PLC's network
  namespace.

OpenPLC maps slave-device tables sequentially from %IX100.0 / %QX100.0 /
%IW100 / %QW100 across devices (modbus_master.cpp): per device the discrete
inputs, the coils, the input registers followed by the "holding read"
registers (both into %IW), and the holding registers.

tests/unit/test_iomap.py checks this module against the AT declarations in
plc/st/*.st, plc/mbconfig.cfg.in and the URScript program.
"""

from __future__ import annotations

from dataclasses import dataclass

from cell.enip.drive import MW_EIP_VARS

MW_BASE = 1024  # holding register address of %MW0 on the OpenPLC Modbus server


@dataclass(frozen=True)
class Signal:
    name: str  # Python identifier
    plc_var: str  # ST variable name
    table: str  # "di", "co", "ir", "hr" on the remote node
    index: int  # 0-based address on the remote node
    plc_address: str  # IEC address in the PLC
    desc: str


# ----------------------------------------------------------- plant (device0)
PLANT_DI = [
    ("estop_ok", "I_EStopOk", "E-stop chain healthy (safety relay output, TRUE = OK)"),
    ("guard_closed", "I_GuardClosed", "robot cell guard door closed"),
    ("m1_run_fb", "I_M1RunFb", "conveyor drive running feedback"),
    ("pe_entry", "I_PeEntry", "photo-eye at infeed, TRUE = part present"),
    ("pe_pick", "I_PePick", "photo-eye at pick position, TRUE = part present"),
    ("vision_ok", "I_VisionOk", "inspection result for the part at pick, TRUE = good"),
    ("pb_start", "I_PbStart", "start push button (NO)"),
    ("pb_stop", "I_PbStop", "stop push button (NC, TRUE = released)"),
    ("pb_reset", "I_PbReset", "reset push button (NO)"),
    ("m1_ol_ok", "I_M1OlOk", "conveyor overload relay healthy (NC)"),
    ("feeder_avail", "I_FeederAvail", "feeder magazine has parts"),
]
PLANT_CO = [
    ("m1_run", "Q_M1Run", "conveyor drive run command"),
    ("feeder_release", "Q_FeederRel", "feeder release, one part per rising edge"),
    ("lamp_green", "Q_LampGreen", "stack light green"),
    ("lamp_amber", "Q_LampAmber", "stack light amber"),
    ("lamp_red", "Q_LampRed", "stack light red"),
    ("horn", "Q_Horn", "horn"),
]
PLANT_IR = [
    ("m1_speed", "I_M1Speed", "belt speed, mm/s"),
    ("parts_released", "I_PartsReleased", "feeder release counter (mod 65536)"),
    ("io_heartbeat", "I_IoHeartbeat", "remote I/O node heartbeat (+1 every 100 ms)"),
    ("part_temp", "I_PartTemp", "part temperature at pick, 0.1 degC (inspection analog)"),
]
PLANT_HR = [
    ("m1_speed_sp", "Q_M1SpeedSp", "belt speed reference, mm/s"),
    ("spare_hr1", "Q_Spare1", "spare"),
]

# ----------------------------------------------------------- robot (device1)
# general purpose registers of the robot controller's Modbus server
ROBOT_HR_CMD_START = 128  # written by the PLC (OpenPLC "holding registers")
ROBOT_HR_STS_START = 131  # read by the PLC ("holding read registers")
ROBOT_DO_START = 16  # discrete inputs 16..23 = standard digital outputs 0..7

ROBOT_CMD = [
    ("rb_cmd_seq", "Q_RbCmdSeq", "command sequence number, +1 per command"),
    ("rb_cmd_code", "Q_RbCmdCode", "1 pick->good bin, 2 pick->reject bin, 3 recover/home"),
    ("rb_permit", "Q_RbPermit", "1 = robot may move (E-stop OK, guard closed)"),
]
ROBOT_STS = [
    ("rb_status", "I_RbStatus", "0 init, 1 ready, 2 busy, 3 done, 4 aborted"),
    ("rb_ack_seq", "I_RbAckSeq", "sequence number of the last finished command"),
    ("rb_heartbeat", "I_RbHeartbeat", "robot program heartbeat (0..999, every 100 ms)"),
    ("rb_step", "I_RbStep", "robot program step (see robot/cell_program.script)"),
    ("rb_done_count", "I_RbDoneCount", "completed pick/place cycles"),
]
ROBOT_DO = [
    ("rb_gripper", "I_RbGripper", "robot DO0: gripper close command"),
]

# robot status / command codes
RB_INIT, RB_READY, RB_BUSY, RB_DONE, RB_ABORTED = 0, 1, 2, 3, 4
CMD_PICK_GOOD, CMD_PICK_REJECT, CMD_RECOVER = 1, 2, 3
# robot program steps (written by the URScript program to register 134)
STEP_IDLE, STEP_APPROACH, STEP_GRIP, STEP_RETRACT, STEP_TO_BIN = 0, 10, 20, 30, 40
STEP_RELEASE_GOOD, STEP_RELEASE_REJECT, STEP_HOME, STEP_ABORTED = 50, 51, 60, 99


def _bits(base_byte: int, start_bit: int, rows, table: str, offset: int = 0) -> list[Signal]:
    out = []
    kind = "IX" if table == "di" else "QX"
    for i, (name, var, desc) in enumerate(rows):
        byte, bit = divmod(start_bit + i, 8)
        out.append(Signal(name, var, table, offset + i, f"%{kind}{base_byte + byte}.{bit}", desc))
    return out


def _words(prefix: str, start_word: int, rows, table: str, offset: int = 0) -> list[Signal]:
    return [Signal(n, v, table, offset + i, f"%{prefix}{start_word + i}", d) for i, (n, v, d) in enumerate(rows)]


# table sizes polled by OpenPLC (must match plc/mbconfig.cfg.in)
PLANT_DI_SIZE, PLANT_CO_SIZE, PLANT_IR_SIZE, PLANT_HR_SIZE = 16, 8, 4, 2
ROBOT_DI_SIZE, ROBOT_HR_READ_SIZE, ROBOT_HR_SIZE = 8, 5, 3

SIGNALS: list[Signal] = (
    _bits(100, 0, PLANT_DI, "di")
    + _bits(100, 0, PLANT_CO, "co")
    + _words("IW", 100, PLANT_IR, "ir")
    + _words("QW", 100, PLANT_HR, "hr")
    + _bits(100, PLANT_DI_SIZE, ROBOT_DO, "di", offset=ROBOT_DO_START)
    + _words("IW", 100 + PLANT_IR_SIZE, ROBOT_STS, "hr", offset=ROBOT_HR_STS_START)
    + _words("QW", 100 + PLANT_HR_SIZE, ROBOT_CMD, "hr", offset=ROBOT_HR_CMD_START)
)
BY_NAME = {s.name: s for s in SIGNALS}
_PLANT_NAMES = {r[0] for r in PLANT_DI + PLANT_CO + PLANT_IR + PLANT_HR}
PLANT = {s.name: s for s in SIGNALS if s.name in _PLANT_NAMES}
ROBOT = {s.name: s for s in SIGNALS if s.name not in _PLANT_NAMES}

# --------------------------------------------- PLC Modbus server (%MW words)
# status block: read by the OPC UA server and (through the gateway) by MES
MW_STATE = 0  # cell state, see STATE_NAMES
MW_STEP = 1  # sequence step
MW_ALARMS = 2  # active alarm bits (ALARM_BITS)
MW_ALARMS_LATCHED = 3  # latched alarms waiting for reset
MW_GOOD = 4  # good parts placed (this work order)
MW_SCRAP = 5  # parts placed in the reject bin (this work order)
MW_PICKS = 6  # robot cycles requested
MW_LAST_CYCLE_MS = 7  # last part cycle (feeder release -> robot done), ms
MW_RB_STATUS = 8  # robot status echo
MW_RECIPE_ACTIVE = 9  # active recipe id
MW_RECIPE_STATUS = 10  # see RECIPE_STATUS
MW_WO_ACTIVE = 11  # active work order number
MW_HEARTBEAT = 12  # PLC heartbeat (+1 every 100 ms)
MW_SPEED = 13  # belt speed, mm/s
MW_DI_IMAGE = 14  # plant DI image, packed (bit n = DI n)
MW_DO_IMAGE = 15  # plant coil image, packed
MW_TARGET_QTY = 16  # active target quantity
MW_RB_STEP = 17  # robot step echo
MW_STATUS_LEN = 18

# command block (one-shot bits, cleared by the PLC)
MW_CMD = 20  # bit0 start, bit1 stop, bit2 reset, bit3 clear part tracking (belt emptied)
CMD_START, CMD_STOP, CMD_RESET, CMD_CLEAR_TRACK = 1, 2, 4, 8

# recipe download block
MW_RCP_ID = 30
MW_RCP_SPEED = 31  # belt speed mm/s (100..600)
MW_RCP_QTY = 32  # target quantity (1..10000)
MW_RCP_PICK_TO = 33  # robot pick/place timeout, 0.1 s (50..600)
MW_RCP_REJECT_BAD = 34  # 1 = parts failing inspection go to the reject bin
MW_RCP_WO = 35  # work order number
MW_RCP_CHECKSUM = 36  # (sum of MW30..MW35 mod 65536) XOR 0xA5A5
MW_RCP_REQ = 37  # 1 = download request; the PLC clears it after evaluating
RECIPE_STATUS = {0: "NONE", 1: "ACCEPTED", 2: "REJECTED_RANGE", 3: "REJECTED_CHECKSUM", 4: "REJECTED_NOT_IDLE"}
RECIPE_LIMITS = {"speed": (100, 600), "qty": (1, 10000), "pick_timeout": (50, 600)}

# write allow-list for the Level-3 side (inclusive %MW ranges)
MW_WRITABLE = [(MW_CMD, MW_CMD), (MW_RCP_ID, MW_RCP_REQ)]
MW_READABLE = [(0, MW_RCP_REQ)]

STATE_NAMES = {0: "IDLE", 1: "STARTING", 2: "RUNNING", 3: "STOPPING", 4: "COMPLETE", 5: "FAULTED", 6: "ESTOP"}
ST_IDLE, ST_STARTING, ST_RUNNING, ST_STOPPING, ST_COMPLETE, ST_FAULTED, ST_ESTOP = range(7)

ALARM_BITS = {
    0: "ESTOP",
    1: "GUARD_OPEN",
    2: "M1_OVERLOAD",
    3: "M1_NO_FEEDBACK",
    4: "TRANSPORT_TIMEOUT",
    5: "ROBOT_TIMEOUT",
    6: "ROBOT_HEARTBEAT_LOST",
    7: "ROBOT_ABORTED",
    8: "RECIPE_REJECTED",
    9: "FEEDER_EMPTY",
    10: "PICK_FAILED",
    11: "IO_COMM_LOST",
    12: "ENIP_COMM_LOST",
}
ALARM_BY_NAME = {v: k for k, v in ALARM_BITS.items()}

# (word, ST variable) pairs, checked against the ST source
MW_VARS = {
    MW_STATE: "H_State",
    MW_STEP: "H_Step",
    MW_ALARMS: "H_Alarms",
    MW_ALARMS_LATCHED: "H_AlarmsLatched",
    MW_GOOD: "H_Good",
    MW_SCRAP: "H_Scrap",
    MW_PICKS: "H_Picks",
    MW_LAST_CYCLE_MS: "H_LastCycleMs",
    MW_RB_STATUS: "H_RbStatus",
    MW_RECIPE_ACTIVE: "H_RecipeActive",
    MW_RECIPE_STATUS: "H_RecipeStatus",
    MW_WO_ACTIVE: "H_WoActive",
    MW_HEARTBEAT: "H_Heartbeat",
    MW_SPEED: "H_Speed",
    MW_DI_IMAGE: "H_DiImage",
    MW_DO_IMAGE: "H_DoImage",
    MW_TARGET_QTY: "H_TargetQty",
    MW_RB_STEP: "H_RbStep",
    MW_CMD: "H_Cmd",
    MW_RCP_ID: "H_RcpId",
    MW_RCP_SPEED: "H_RcpSpeed",
    MW_RCP_QTY: "H_RcpQty",
    MW_RCP_PICK_TO: "H_RcpPickTo",
    MW_RCP_REJECT_BAD: "H_RcpRejectBad",
    MW_RCP_WO: "H_RcpWo",
    MW_RCP_CHECKSUM: "H_RcpChecksum",
    MW_RCP_REQ: "H_RcpReq",
}
# EtherNet/IP drive bridge words %MW40..47 (map in cell/enip/drive.py)
MW_VARS.update(MW_EIP_VARS)


def mw(n: int) -> int:
    """Holding register address of %MWn on the PLC's Modbus server."""
    return MW_BASE + n


def recipe_checksum(words: list[int]) -> int:
    """Checksum of MW30..MW35 as computed by the PLC."""
    if len(words) != 6:
        raise ValueError("checksum covers exactly 6 words (MW30..MW35)")
    return (sum(w & 0xFFFF for w in words) & 0xFFFF) ^ 0xA5A5


def alarm_names(word: int) -> list[str]:
    return [name for bit, name in ALARM_BITS.items() if word >> bit & 1]


# ----------------------------------------------------------- DNP3 point map
# OpenPLC's built-in OpenDNP3 outstation, offsets set in plc/dnp3.cfg:
#   BI n = flat bool input 800 + n  -> %IX100.0 + n  (plant DI, then robot DO)
#   BO n = flat bool output n       -> %QX0.0 + n    (summary bits for SCADA)
#   AI n = int input 100 + n        -> %IW100 + n    (plant IR, then robot status)
#   AO n = int output n             -> %QW0 + n      (summary words for SCADA)
DNP3_SUMMARY_BITS = [
    ("running", "Q_ScRunning"),
    ("faulted", "Q_ScFaulted"),
    ("estop_active", "Q_ScEstop"),
    ("robot_busy", "Q_ScRobotBusy"),
    ("order_complete", "Q_ScComplete"),
    ("alarm_latched", "Q_ScAlarmLatched"),
]
DNP3_SUMMARY_WORDS = [
    ("state", "Q_ScState"),
    ("good", "Q_ScGood"),
    ("scrap", "Q_ScScrap"),
    ("last_cycle_ms", "Q_ScCycleMs"),
    ("alarms", "Q_ScAlarms"),
    ("recipe_id", "Q_ScRecipe"),
    ("work_order", "Q_ScWo"),
    ("heartbeat", "Q_ScHeartbeat"),
]


def dnp3_points() -> dict[str, list[tuple[int, str]]]:
    """DNP3 point list (index, name) per point type, derived from the maps above."""
    bi = [(i, n) for i, (n, _, _) in enumerate(PLANT_DI)]
    bi += [(PLANT_DI_SIZE + i, n) for i, (n, _, _) in enumerate(ROBOT_DO)]
    ai = [(i, n) for i, (n, _, _) in enumerate(PLANT_IR)]
    ai += [(PLANT_IR_SIZE + i, n) for i, (n, _, _) in enumerate(ROBOT_STS)]
    return {
        "binary_input": bi,
        "binary_output_status": [(i, n) for i, (n, _) in enumerate(DNP3_SUMMARY_BITS)],
        "analog_input": ai,
        "analog_output_status": [(i, n) for i, (n, _) in enumerate(DNP3_SUMMARY_WORDS)],
    }
