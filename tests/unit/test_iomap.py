"""The address map in cell/iomap.py must match the ST program, the OpenPLC
slave-device config and the URScript program."""

import re
from pathlib import Path

from cell import iomap

ROOT = Path(__file__).resolve().parents[2]
ST = "\n".join(p.read_text() for p in sorted((ROOT / "plc" / "st").glob("*.st")))
AT = dict(re.findall(r"(\w+)\s+AT\s+(%[IQM][XW][\d.]+)", ST))


def test_every_field_signal_is_declared_at_its_address():
    for s in iomap.SIGNALS:
        assert AT.get(s.plc_var) == s.plc_address, s


def test_mw_words_match_st():
    for word, var in iomap.MW_VARS.items():
        assert AT.get(var) == f"%MW{word}", var


def test_scada_summary_points_match_st():
    for i, (_, var) in enumerate(iomap.DNP3_SUMMARY_BITS):
        assert AT[var] == f"%QX0.{i}"
    for i, (_, var) in enumerate(iomap.DNP3_SUMMARY_WORDS):
        assert AT[var] == f"%QW{i}"


def test_no_address_used_twice():
    addrs = list(AT.values())
    assert len(addrs) == len(set(addrs))


def test_mbconfig_matches_table_sizes():
    cfg = dict(re.findall(r'^(device\d\.\w+) = "([^"]*)"', (ROOT / "plc" / "mbconfig.cfg.in").read_text(), re.M))
    assert int(cfg["device0.Discrete_Inputs_Size"]) == iomap.PLANT_DI_SIZE
    assert int(cfg["device0.Coils_Size"]) == iomap.PLANT_CO_SIZE
    assert int(cfg["device0.Input_Registers_Size"]) == iomap.PLANT_IR_SIZE
    assert int(cfg["device0.Holding_Registers_Size"]) == iomap.PLANT_HR_SIZE
    assert int(cfg["device1.Discrete_Inputs_Start"]) == iomap.ROBOT_DO_START
    assert int(cfg["device1.Discrete_Inputs_Size"]) == iomap.ROBOT_DI_SIZE
    assert int(cfg["device1.Holding_Registers_Read_Start"]) == iomap.ROBOT_HR_STS_START
    assert int(cfg["device1.Holding_Registers_Read_Size"]) == iomap.ROBOT_HR_READ_SIZE == len(iomap.ROBOT_STS)
    assert int(cfg["device1.Holding_Registers_Start"]) == iomap.ROBOT_HR_CMD_START
    assert int(cfg["device1.Holding_Registers_Size"]) == iomap.ROBOT_HR_SIZE == len(iomap.ROBOT_CMD)


def test_urscript_registers_match_map():
    src = (ROOT / "robot" / "cell_program.script").read_text()
    regs = {k: int(v) for k, v in re.findall(r"^\s*REG_(\w+) = (\d+)", src, re.M)}
    names = ["CMD_SEQ", "CMD_CODE", "PERMIT"]
    for i, n in enumerate(names):
        assert regs[n] == iomap.ROBOT_HR_CMD_START + i
    for i, n in enumerate(["STATUS", "ACK", "HB", "STEP", "DONE"]):
        assert regs[n] == iomap.ROBOT_HR_STS_START + i
    for step in (iomap.STEP_APPROACH, iomap.STEP_GRIP, iomap.STEP_RETRACT, iomap.STEP_TO_BIN,
                 iomap.STEP_RELEASE_GOOD, iomap.STEP_RELEASE_REJECT, iomap.STEP_HOME, iomap.STEP_ABORTED):
        assert f"set_step({step})" in src


def test_recipe_checksum_and_limits_match_st():
    assert iomap.recipe_checksum([0] * 6) == 0xA5A5
    assert iomap.recipe_checksum([101, 500, 120, 300, 1, 1]) == (101 + 500 + 120 + 300 + 1 + 1) ^ 0xA5A5
    lo, hi = iomap.RECIPE_LIMITS["speed"]
    assert f"H_RcpSpeed < {lo} OR H_RcpSpeed > {hi}" in ST
    lo, hi = iomap.RECIPE_LIMITS["pick_timeout"]
    assert f"H_RcpPickTo < {lo} OR H_RcpPickTo > {hi}" in ST


def test_dnp3_point_list_is_contiguous_per_type():
    pts = iomap.dnp3_points()
    assert [i for i, _ in pts["binary_output_status"]] == list(range(len(iomap.DNP3_SUMMARY_BITS)))
    assert pts["binary_input"][-1] == (16, "rb_gripper")
    assert pts["analog_input"][4] == (4, "rb_status")
