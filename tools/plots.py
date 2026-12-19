"""Plots and the demo GIF from committed result files (matplotlib).

  results/order_run/robot_tcp.png      TCP height/speed and gripper over 60 s
  results/order_run/part_cycles.png    per-part cycle time over the order
  results/order_run/robot_topview.gif  top view of the robot TCP path (RTDE log, 25 Hz)
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.animation import FuncAnimation, PillowWriter  # noqa: E402

P = Path("results/order_run")


def load_rtde():
    with (P / "robot_rtde.csv").open() as f:
        rows = list(csv.DictReader(f))
    return rows


def tcp_plot(rows) -> None:
    t = [float(r["t"]) for r in rows]
    t0 = t[0] + 20
    sel = [r for r in rows if t0 <= float(r["t"]) <= t0 + 60]
    ts = [float(r["t"]) - t0 for r in sel]
    fig, ax = plt.subplots(3, 1, figsize=(9, 6), sharex=True)
    ax[0].plot(ts, [float(r["z"]) for r in sel], color="#1f77b4")
    ax[0].set_ylabel("TCP z (m)")
    ax[1].plot(ts, [float(r["tcp_speed"]) for r in sel], color="#ff7f0e")
    ax[1].set_ylabel("TCP speed (m/s)")
    ax[2].step(ts, [int(r["dout"]) & 1 for r in sel], where="post", color="#2ca02c")
    ax[2].set_ylabel("gripper DO0")
    ax[2].set_xlabel("time (s)")
    fig.suptitle("URSim simulator UR5e, RTDE log during the 120-part order run (60 s window)")
    fig.tight_layout()
    fig.savefig(P / "robot_tcp.png", dpi=110)
    plt.close(fig)


def cycles_plot() -> None:
    with (P / "part_cycles.csv").open() as f:
        rows = list(csv.DictReader(f))
    s = json.loads((P / "run_summary.json").read_text())
    fig, ax = plt.subplots(figsize=(9, 3.5))
    xs = range(1, len(rows) + 1)
    ax.bar(xs, [float(r["cycle_s"]) for r in rows],
           color=["#2ca02c" if r["bin"] == "good" else "#d62728" for r in rows])
    ax.set_xlabel("part (placement order)")
    ax.set_ylabel("release -> placed (s)")
    ax.set_title(f"Part cycle time, {len(rows)} parts (green good bin, red reject bin); "
                 f"median {s['part_cycle_s']['median']} s")
    fig.tight_layout()
    fig.savefig(P / "part_cycles.png", dpi=110)
    plt.close(fig)


def gif(rows) -> None:
    t = [float(r["t"]) for r in rows]
    start = t[0] + 20
    sel = [r for r in rows if start <= float(r["t"]) <= start + 16][::2]
    xs = [float(r["x"]) for r in sel]
    ys = [float(r["y"]) for r in sel]
    fig, ax = plt.subplots(figsize=(4.8, 4.8))
    ax.set_xlim(-0.75, -0.1)
    ax.set_ylim(-0.65, 0.2)
    ax.set_aspect("equal")
    ax.set_xlabel("x (m)")
    ax.set_ylabel("y (m)")
    ax.add_patch(plt.Rectangle((-0.72, -0.29), 0.62, 0.08, color="#cccccc", label="conveyor"))
    ax.plot([-0.45], [-0.25], "ks", label="pick")
    ax.plot([-0.25], [-0.50], "gs", label="good bin")
    ax.plot([-0.60], [0.10], "rs", label="reject bin")
    (trail,) = ax.plot([], [], "-", color="#1f77b4", lw=1)
    (dot,) = ax.plot([], [], "o", color="#1f77b4", ms=8)
    ax.legend(loc="upper right", fontsize=7)
    ax.set_title("UR5e TCP top view (URSim, RTDE)", fontsize=9)

    def frame(i):
        lo = max(0, i - 40)
        trail.set_data(xs[lo : i + 1], ys[lo : i + 1])
        grip = int(sel[i]["dout"]) & 1
        dot.set_data([xs[i]], [ys[i]])
        dot.set_color("#d62728" if grip else "#1f77b4")
        return trail, dot

    anim = FuncAnimation(fig, frame, frames=len(sel), blit=True)
    anim.save(P / "robot_topview.gif", writer=PillowWriter(fps=12))
    plt.close(fig)


def main() -> None:
    rows = load_rtde()
    tcp_plot(rows)
    cycles_plot()
    gif(rows)
    print("plots written")


if __name__ == "__main__":
    main()
