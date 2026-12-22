"""The committed FAT report and zone matrix are reproducible from their committed inputs.

tools/fat_report.py and tools/reachability_report.py are rerun into a temp
folder on the committed junit.xml / measurements.json and probe_*.json files;
their outputs must equal the files in results/. A second set of tests feeds
them small hand-made inputs to check the counting (failures, skips,
violations).
"""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_tool(name: str):
    spec = importlib.util.spec_from_file_location(f"tool_{name}", ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def fat_report(tmp_path, monkeypatch):
    mod = load_tool("fat_report")
    monkeypatch.setattr(mod, "FAT", tmp_path)
    return mod


@pytest.fixture
def reach_report(tmp_path, monkeypatch):
    mod = load_tool("reachability_report")
    monkeypatch.setattr(mod, "OUT", tmp_path)
    return mod


def test_fat_report_reproduces_committed_files(fat_report, tmp_path):
    for f in ("junit.xml", "measurements.json"):
        shutil.copy(ROOT / "results" / "fat" / f, tmp_path / f)
    fat_report.main()
    for f in ("fat_summary.json", "FAT_report.md"):
        assert (tmp_path / f).read_text() == (ROOT / "results" / "fat" / f).read_text(), f


def test_fat_report_counts_failures_and_skips(fat_report, tmp_path):
    (tmp_path / "junit.xml").write_text(
        '<testsuites><testsuite name="pytest" time="12.5" timestamp="2026-01-01T00:00:00">'
        '<testcase classname="t" name="test_estop_drops_run_output" time="1.04"/>'
        '<testcase classname="t" name="test_estop_drops_run_output" time="2"><failure message="x"/></testcase>'
        '<testcase classname="t" name="test_no_such_doc" time="0"><skipped/></testcase>'
        "</testsuite></testsuites>"
    )
    fat_report.main()
    s = json.loads((tmp_path / "fat_summary.json").read_text())
    assert (s["items"], s["passed"], s["failed"], s["skipped"]) == (3, 1, 1, 1)
    assert s["duration_s"] == 12.5 and s["executed_at"] == "2026-01-01T00:00:00"
    md = (tmp_path / "FAT_report.md").read_text()
    assert "**1 / 3 items passed**, 1 failed, 1 skipped" in md
    assert "Failed items above are open punch-list entries." in md
    assert "None open." not in md


def test_reachability_report_reproduces_committed_files(reach_report, tmp_path):
    for z in reach_report.ZONES:
        shutil.copy(ROOT / "results" / "security" / f"probe_{z}.json", tmp_path)
    shutil.copy(ROOT / "results" / "security" / "udp_drop_counters.json", tmp_path)
    reach_report.main()
    for f in ("reachability_matrix.json", "reachability_matrix.md"):
        assert (tmp_path / f).read_text() == (ROOT / "results" / "security" / f).read_text(), f


def test_reachability_report_flags_violations(reach_report, tmp_path):
    def row(frm, ip, port, result, expected):
        return {"service": f"svc{port}", "zone": "ctl", "ip": ip, "port": port, "transport": "tcp",
                "proto": "modbus", "from": frm, "result": result, "reachable": result == "open", "expected": expected}

    for z in reach_report.ZONES:
        rows = [row(z, "10.0.0.2", 502, "open" if z in ("ctl", "fld") else "timeout", z == "ctl"),
                row(z, "10.0.0.3", 20000, "refused" if z == "ops" else "unreachable", False)]
        (tmp_path / f"probe_{z}.json").write_text(json.dumps({"zone": z, "ts": 0, "rows": rows}))
    reach_report.main()
    s = json.loads((tmp_path / "reachability_matrix.json").read_text())
    assert (s["flows_tested"], s["open_expected"], s["open_measured"], s["blocked_measured"]) == (8, 1, 2, 6)
    assert s["violations"] == 1 and s["violation_rows"][0]["from"] == "fld"
    assert s["blocked_by"] == {"refused": 1, "timeout": 2, "unreachable": 3}
    assert s["measured_at"] == "1970-01-01 00:00:00 UTC"
    assert s["by_transport"] == {"tcp": 8, "udp": 0} and "udp_no_reply_ports" not in s
    md = (tmp_path / "reachability_matrix.md").read_text()
    assert "| svc502 10.0.0.2 | ctl | 502/tcp | modbus | drop | drop | OPEN | OPEN ! |" in md
