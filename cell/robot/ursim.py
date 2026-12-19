"""Helpers for the URSim simulator: Dashboard server, script upload, RTDE state.

* Dashboard server (TCP 29999): power on, brake release, robot/safety mode.
* Secondary client interface (TCP 30002): a URScript program sent as text
  ("def name(): ... end") is compiled and run by the controller.
* RTDE (TCP 30004) via the ur_rtde library: joint positions, TCP pose and
  speed, robot mode, digital outputs - read only.

`python -m cell.robot.ursim start` brings the simulated arm up and starts
robot/cell_program.script; the robot then runs the PLC handshake on its own.
"""

from __future__ import annotations

import argparse
import csv
import socket
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "robot" / "cell_program.script"


class Dashboard:
    def __init__(self, host: str, port: int = 29999, timeout: float = 5.0):
        self.host, self.port, self.timeout = host, port, timeout

    def cmd(self, command: str) -> str:
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as s:
            s.recv(1024)  # greeting
            s.sendall((command + "\n").encode())
            return s.recv(4096).decode(errors="replace").strip()

    def wait_up(self, timeout_s: float = 120.0) -> str:
        deadline = time.monotonic() + timeout_s
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                return self.cmd("robotmode")
            except OSError as e:
                last = e
                time.sleep(1.0)
        raise TimeoutError(f"dashboard server not up: {last}")

    def power_and_release(self, timeout_s: float = 120.0) -> str:
        """Power on and release the brakes; repeat commands until RUNNING
        (the controller ignores them while PolyScope is still loading)."""
        deadline = time.monotonic() + timeout_s
        last_cmd = 0.0
        mode = ""
        while time.monotonic() < deadline:
            mode = self.cmd("robotmode")
            if "RUNNING" in mode:
                return mode
            if time.monotonic() - last_cmd > 3.0:
                if "POWER_OFF" in mode:
                    self.cmd("close safety popup")
                    self.cmd("power on")
                elif "IDLE" in mode:
                    self.cmd("brake release")
                last_cmd = time.monotonic()
            time.sleep(0.5)
        raise TimeoutError(f"robot did not reach RUNNING (last: {mode})")


def send_script(host: str, text: str, port: int = 30002) -> None:
    with socket.create_connection((host, port), timeout=5.0) as s:
        s.sendall(text.encode())
        time.sleep(0.2)


def start(host: str, script: Path = SCRIPT) -> str:
    dash = Dashboard(host)
    dash.wait_up()
    mode = dash.power_and_release()
    send_script(host, script.read_text())
    return mode


def rtde_log(host: str, seconds: float, out: Path, hz: float = 50.0) -> int:
    """Log joint positions, TCP pose/speed and digital outputs to CSV."""
    import rtde_receive  # ur_rtde, imported lazily (not needed for unit tests)

    r = rtde_receive.RTDEReceiveInterface(host, hz)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    t0 = time.time()
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t", *[f"q{i}" for i in range(6)], "x", "y", "z", "tcp_speed", "robot_mode", "dout"])
        while time.time() - t0 < seconds:
            q = r.getActualQ()
            tcp = r.getActualTCPPose()
            sp = r.getActualTCPSpeed()
            speed = sum(v * v for v in sp[:3]) ** 0.5
            w.writerow(
                [f"{time.time() - t0:.3f}", *[f"{v:.5f}" for v in q], *[f"{v:.5f}" for v in tcp[:3]],
                 f"{speed:.5f}", r.getRobotMode(), r.getActualDigitalOutputBits()]
            )
            n += 1
            time.sleep(1.0 / hz)
    r.disconnect()
    return n


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=["start", "mode", "log"])
    ap.add_argument("--host", default="ursim")
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--out", type=Path, default=Path("results/robot_rtde.csv"))
    a = ap.parse_args()
    if a.action == "start":
        print(start(a.host))
    elif a.action == "mode":
        d = Dashboard(a.host)
        print(d.cmd("robotmode"), "|", d.cmd("safetystatus"))
    else:
        print(rtde_log(a.host, a.seconds, a.out))


if __name__ == "__main__":
    main()
