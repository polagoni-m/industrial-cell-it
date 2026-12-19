"""Merge the per-zone probe results into the reachability matrix (JSON + Markdown)."""

from __future__ import annotations

import json
import time
from pathlib import Path

OUT = Path("results/security")
ZONES = ["ent", "ops", "ctl", "fld"]


def main() -> None:
    probes = {z: json.loads((OUT / f"probe_{z}.json").read_text()) for z in ZONES}
    rows = [r for z in ZONES for r in probes[z]["rows"]]
    violations = [r for r in rows if r["reachable"] != r["expected"]]
    targets = sorted({(r["service"], r["zone"], r["ip"], r["port"], r["proto"]) for r in rows},
                     key=lambda t: (t[2], t[3]))
    cell = {(r["from"], r["ip"], r["port"]): r for r in rows}
    summary = {
        "measured_at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(min(p["ts"] for p in probes.values()))) + " UTC",
        "flows_tested": len(rows),
        "open_expected": sum(r["expected"] for r in rows),
        "open_measured": sum(r["reachable"] for r in rows),
        "blocked_measured": sum(not r["reachable"] for r in rows),
        "violations": len(violations),
        "violation_rows": violations,
        "blocked_by": {k: sum(1 for r in rows if not r["reachable"] and r["result"] == k)
                       for k in ("refused", "timeout", "unreachable")},
    }
    (OUT / "reachability_matrix.json").write_text(json.dumps(summary, indent=1))
    lines = ["# Zone reachability matrix (measured)", "",
             f"Measured {summary['measured_at']} by one probe container per zone. "
             "`OPEN` = TCP connect succeeded; `drop` = timeout (host firewall), `no-route` = network "
             "unreachable (different Docker network), `refused` = nothing listening. "
             "A `!` marks a result that differs from the zone model.", "",
             f"Flows tested: {summary['flows_tested']}; open: {summary['open_measured']} "
             f"(expected {summary['open_expected']}); violations: {summary['violations']}.", "",
             "| target | zone | port | protocol | from ent | from ops | from ctl | from fld |",
             "|---|---|---|---|---|---|---|---|"]
    short = {"open": "OPEN", "timeout": "drop", "unreachable": "no-route", "refused": "refused"}
    for svc, zone, ip, port, proto in targets:
        cells = []
        for z in ZONES:
            r = cell[(z, ip, port)]
            cells.append(short[r["result"]] + ("" if r["reachable"] == r["expected"] else " !"))
        lines.append(f"| {svc} {ip} | {zone} | {port} | {proto} | " + " | ".join(cells) + " |")
    (OUT / "reachability_matrix.md").write_text("\n".join(lines) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "violation_rows"}, indent=1))


if __name__ == "__main__":
    main()
