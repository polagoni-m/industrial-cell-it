"""Build the FAT report from the executed test results.

Inputs : results/fat/junit.xml (pytest), results/fat/measurements.json,
         test docstrings (checklist item ID + acceptance text)
Outputs: results/fat/FAT_report.md, results/fat/fat_summary.json

The sign-off block is left blank on purpose: the harness executes and
records, people sign.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FAT = ROOT / "results" / "fat"


def docstrings() -> dict[str, str]:
    out = {}
    for f in sorted((ROOT / "tests" / "system").glob("test_fat_*.py")):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
                out[node.name] = ast.get_docstring(node) or node.name
    return out


def main() -> None:
    docs = docstrings()
    junit = FAT / "junit.xml"
    meas = json.loads((FAT / "measurements.json").read_text()) if (FAT / "measurements.json").exists() else {}
    tree = ET.parse(junit)
    suite = tree.getroot().find("testsuite") if tree.getroot().tag == "testsuites" else tree.getroot()
    rows = []
    for tc in suite.iter("testcase"):
        name = tc.get("name")
        base = name.split("[")[0]
        doc = docs.get(base, base)
        m = re.match(r"(FAT-[A-Z]+-\d+)", name.split("[")[1]) if "[" in name else None
        fid = m.group(1) if m else doc.split()[0]
        text = doc.split(" ", 1)[1] if doc.startswith("FAT-") else doc
        if m:
            text = f"{text} ({name.split('[')[1].rstrip(']').split('-', 3)[-1]})"
        if tc.find("failure") is not None or tc.find("error") is not None:
            result = "FAIL"
        elif tc.find("skipped") is not None:
            result = "SKIP"
        else:
            result = "PASS"
        rows.append({"id": fid, "item": text, "result": result, "time_s": round(float(tc.get("time", 0)), 1)})
    rows.sort(key=lambda r: r["id"])
    n_pass = sum(r["result"] == "PASS" for r in rows)
    summary = {"items": len(rows), "passed": n_pass, "failed": sum(r["result"] == "FAIL" for r in rows),
               "skipped": sum(r["result"] == "SKIP" for r in rows), "executed_at": suite.get("timestamp"),
               "duration_s": round(float(suite.get("time", 0)), 1),
               "junit_sha256": hashlib.sha256(junit.read_bytes()).hexdigest(), "rows": rows}
    (FAT / "fat_summary.json").write_text(json.dumps(summary, indent=1))

    md = [
        "# Factory Acceptance Test report - simulated pick cell",
        "",
        "System under test: OpenPLC soft PLC (IEC 61131-3 ST) + Python plant simulator + URSim simulator (UR5e) "
        "+ conveyor drive with an EtherNet/IP adapter (OpENer) and a Python EtherNet/IP scanner "
        "+ OPC UA server, Modbus allow-list gateway, PostgreSQL historian, MES, DNP3 master, all in Docker on one PC. "
        "This is a FAT of a simulation: no physical equipment was tested.",
        "",
        f"Executed: {summary['executed_at']} (duration {summary['duration_s']} s), automated harness "
        "`tests/system` run in the `fat` container.",
        f"Result: **{n_pass} / {len(rows)} items passed**, {summary['failed']} failed, {summary['skipped']} skipped.",
        f"Evidence: `results/fat/junit.xml` (sha256 `{summary['junit_sha256'][:16]}...`), "
        "`results/fat/measurements.json`.",
        "",
        "| ID | Checklist item / acceptance criterion | Result | Time (s) | Measured |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        mm = meas.get(r["id"], {})
        if r["id"].startswith("FAT-AL-0") and r["id"] != "FAT-AL-04":
            mm = {k: v for k, v in meas.get("FAT-AL", {}).items() if k.startswith(r["id"])}
        short = ", ".join(f"{k}={v}" for k, v in mm.items() if not isinstance(v, (dict, list)))[:160]
        md.append(f"| {r['id']} | {r['item']} | {r['result']} | {r['time_s']} | {short} |")
    md += [
        "",
        "## Punch list",
        "",
        "None open." if summary["failed"] == 0 else "Failed items above are open punch-list entries.",
        "",
        "## Sign-off",
        "",
        "| Role | Name | Signature | Date |",
        "|---|---|---|---|",
        "| Integrator (test executed by) | | | |",
        "| Customer witness | | | |",
        "",
        "SAT items (site I/O, wiring, safety validation, network on the real plant) are listed in "
        "`docs/sat_checklist.md` and are NOT covered by this simulated FAT.",
    ]
    (FAT / "FAT_report.md").write_text("\n".join(md) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, indent=1))


if __name__ == "__main__":
    main()
