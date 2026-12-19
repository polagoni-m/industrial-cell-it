"""Static checks on the PLC program, the robot program and the Modbus
allow-list: the interlocks, the handshake sequence checks and the write
ranges the FAT relies on must stay in the source. These run in CI without the
Docker stack; the FAT (tests/system) checks the same behaviour at run time."""

import re
from pathlib import Path

import pytest
import yaml

from cell import iomap
from cell.security import modbus_gw as gw

ROOT = Path(__file__).resolve().parents[2]
ST = (ROOT / "plc" / "st" / "10_prg_pick_cell.st").read_text()
URS = (ROOT / "robot" / "cell_program.script").read_text()


def _code(text: str) -> str:
    """ST without (* comments *), whitespace collapsed."""
    return " ".join(re.sub(r"\(\*.*?\*\)", " ", text, flags=re.S).split())


CODE = _code(ST)


def _assignment(var: str) -> str:
    m = re.search(rf"\b{var} := (.*?);", CODE)
    assert m, var
    return m.group(1)


def _case_branch(selector: str, label: str) -> str:
    """Body of `label:` in `CASE selector OF` up to the next numeric label."""
    case = CODE[CODE.index(f"CASE {selector} OF"):]
    case = case[:case.index("END_CASE")]
    m = re.search(rf"(?:^|; | OF ){label}: (.*?)(?= \d+(?:, \d+)?: |$)", case)
    assert m, (selector, label)
    return m.group(1)


def test_conveyor_run_interlocks():
    expr = _assignment("Q_M1Run")
    for term in ("NOT RobotInPickZone", "I_EStopOk", "I_GuardClosed", "I_M1OlOk", "AlmLatched = WORD#0",
                 "NOT I_PePick"):
        assert term in expr, term
    assert " OR " not in expr.replace("(State = 2 OR State = 3)", "")  # no bypass path


def test_pick_zone_is_robot_busy_steps_10_to_30():
    assert _assignment("RobotInPickZone") == "I_RbStatus = 2 AND I_RbStep >= 10 AND I_RbStep <= 30"


def test_robot_permit_needs_estop_and_guard():
    m = re.search(r"\bIF ((?:(?!\bIF |\bTHEN\b).)*) THEN Q_RbPermit := 1; ELSE Q_RbPermit := 0; END_IF;", CODE)
    assert m
    cond = m.group(1)
    for term in ("I_EStopOk", "I_GuardClosed", "NOT F_GetBit(AlmLatched, 0)", "NOT F_GetBit(AlmLatched, 1)"):
        assert term in cond, term
    assert " OR " not in cond


@pytest.mark.parametrize("label", ["20", "52"])
def test_robot_done_only_counts_for_the_current_sequence_number(label):
    body = _case_branch("RbSeq", label)
    done = re.findall(r"IF ([^;]*?I_RbStatus = 3[^;]*?) THEN", body)
    assert done, body
    assert all("I_RbAckSeq = CmdSeq" in c for c in done), done


def test_new_command_increments_the_sequence_number():
    for label in ("10", "50"):
        assert "CmdSeq := (CmdSeq MOD 30000) + 1;" in _case_branch("RbSeq", label)


def test_urscript_runs_a_command_only_on_a_new_sequence_number_with_permit():
    assert re.search(r"if seq != last_seq and read_port_register\(REG_PERMIT\) == 1:", URS)
    assert "write_port_register(REG_ACK, seq)" in URS
    # permit watchdog kills the motion thread
    assert re.search(r"if read_port_register\(REG_PERMIT\) != 1:\s*kill mover\s*stopj", URS)


def test_allow_list_write_ranges_are_exactly_the_command_word_and_recipe_block():
    doc = yaml.safe_load((ROOT / "config" / "modbus_allowlist.yaml").read_text())
    want = sorted((iomap.MW_BASE + a, iomap.MW_BASE + b) for a, b in iomap.MW_WRITABLE)
    read_lo, read_hi = iomap.MW_READABLE[0]
    for c in doc["clients"]:
        writes = sorted((r["start"], r["end"]) for r in c["rules"] if set(r["fc"]) & {5, 6, 15, 16})
        reads = [(r["start"], r["end"]) for r in c["rules"] if set(r["fc"]) & {1, 2, 3, 4}]
        assert writes == want, c["name"]
        assert all(set(r["fc"]) <= {6, 16} for r in c["rules"] if (r["start"], r["end"]) in want), c["name"]
        assert reads == [(iomap.MW_BASE + read_lo, iomap.MW_BASE + read_hi)], c["name"]


def test_rule_range_is_inclusive_and_not_wider():
    rule = gw.Rule({16}, 1054, 1061)

    def req(addr, n):
        return gw.Request(tid=1, unit=1, fc=16, address=addr, count=n, values=[0] * n, raw=b"")

    assert rule.covers(req(1054, 8)) and rule.covers(req(1061, 1))
    assert not rule.covers(req(1054, 9)) and not rule.covers(req(1062, 1)) and not rule.covers(req(1053, 1))
