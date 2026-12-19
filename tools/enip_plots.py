"""Interval histogram of the Class 1 I/O run (results/enip/rpi_run_pcap.json -> rpi_intervals.png)."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

P = Path("results/enip")


def main() -> None:
    d = json.loads((P / "rpi_run_pcap.json").read_text())
    rpi = d["rpi_ms"]
    fig, ax = plt.subplots(figsize=(8, 3.6), dpi=110)
    colors = {"O->T": "#2a6fb0", "T->O": "#d0702c"}
    for _name, v in sorted(d["io"].items()):
        h = v["hist_0_1ms_to_30ms"][:-1]
        x = [(i + 0.5) * 0.1 for i in range(len(h))]
        st = v["interval_ms"]
        ax.step(x, h, where="mid", color=colors[v["direction"]], lw=1.2,
                label=f"{v['direction']} ({v['packets']} pkts, p50 {st['p50']} ms, p99 {st['p99']} ms, "
                      f"max {st['max']} ms, lost {v['lost_by_sequence']}, "
                      f"clock steps excluded {v['clock_steps']['count']})")
    ax.axvline(rpi, color="0.4", ls="--", lw=0.8)
    ax.set_yscale("log")
    ax.set_xlim(0, 25)
    ax.set_xlabel("interval between consecutive datagrams (ms), capture timestamps")
    ax.set_ylabel("count (log)")
    ax.set_title(f"EtherNet/IP Class 1 I/O at RPI {rpi:g} ms during a 120-part order (simulation, one PC)")
    ax.legend(fontsize=7, loc="upper right")
    fig.tight_layout()
    fig.savefig(P / "rpi_intervals.png")
    print("wrote", P / "rpi_intervals.png")


if __name__ == "__main__":
    main()
