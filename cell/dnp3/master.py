"""DNP3 master (SCADA side) polling the PLC's DNP3 outstation over TCP.

The outstation is the OpenDNP3 stack built into the OpenPLC runtime
(plc/dnp3.cfg: outstation address 10, master address 1). This master uses the
codec in cell/dnp3/codec.py: it clears the outstation's DEVICE_RESTART IIN
bit, then reads binary inputs, binary output status, analog inputs and
analog output status every period and logs the named point values
(cell/iomap.py dnp3_points) as JSON lines, one line per change or every
30 s.
"""

from __future__ import annotations

import argparse
import json
import logging
import socket
import time
from pathlib import Path

from cell import iomap
from cell.dnp3 import codec

log = logging.getLogger("dnp3")

GROUPS = [(1, 0), (10, 0), (30, 0), (40, 0)]
TYPE_OF_GROUP = {1: "binary_input", 10: "binary_output_status", 30: "analog_input", 40: "analog_output_status"}


class Master:
    def __init__(self, host: str, port: int = 20000, master_addr: int = 1, outstation_addr: int = 10,
                 timeout: float = 3.0):
        self.host, self.port = host, port
        self.addr, self.out = master_addr, outstation_addr
        self.timeout = timeout
        self.sock: socket.socket | None = None
        self.app_seq = 0
        self.tp_seq = 0
        self.rx = bytearray()
        self.frames_tx = self.frames_rx = 0

    def connect(self) -> None:
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self.rx.clear()

    def close(self) -> None:
        if self.sock:
            self.sock.close()
        self.sock = None

    # -------------------------------------------------------------- link
    def _send_link(self, func: int, data: bytes = b"") -> None:
        self.sock.sendall(codec.encode_link(codec.master_control(func), self.out, self.addr, data))
        self.frames_tx += 1

    def _recv_frame(self, deadline: float) -> codec.LinkFrame:
        while True:
            if len(self.rx) >= 10:
                n = codec.frame_length(bytes(self.rx[:10]))
                if len(self.rx) >= n:
                    raw = bytes(self.rx[:n])
                    del self.rx[:n]
                    self.frames_rx += 1
                    return codec.decode_link(raw)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("no response from outstation")
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("outstation closed the connection")
            self.rx += chunk

    def _send_apdu(self, apdu: bytes) -> None:
        for seg in codec.transport_segments(apdu, self.tp_seq):
            self._send_link(codec.LFC_UNCONFIRMED_DATA, seg)
            self.tp_seq = (self.tp_seq + 1) & 0x3F

    def request(self, apdu: bytes) -> codec.Response:
        """Send one request APDU and return the (reassembled) solicited response."""
        self._send_apdu(apdu)
        seq = apdu[0] & 0x0F
        self.app_seq = (self.app_seq + 1) & 0x0F
        deadline = time.monotonic() + self.timeout
        ra = codec.Reassembler()
        while True:
            f = self._recv_frame(deadline)
            if f.prm and f.func == codec.LFC_REQUEST_LINK_STATUS:
                self.sock.sendall(codec.encode_link(0x80 | codec.LFC_LINK_STATUS, self.out, self.addr))
                continue
            if not f.data:
                continue
            apdu_in = ra.add(f.data)
            if apdu_in is None:
                continue
            resp = codec.parse_response(apdu_in)
            if resp.con:
                self._send_apdu(codec.confirm(resp.seq, uns=resp.func == codec.AFC_UNSOLICITED))
            if resp.func == codec.AFC_RESPONSE and resp.seq == seq:
                return resp

    def read_static(self) -> codec.Response:
        return self.request(codec.read_request(self.app_seq, GROUPS))

    def clear_restart(self) -> codec.Response:
        return self.request(codec.clear_restart_request(self.app_seq))


def name_points(resp: codec.Response) -> dict[str, dict[str, float | bool]]:
    names = {k: dict(v) for k, v in iomap.dnp3_points().items()}
    out: dict[str, dict] = {k: {} for k in names}
    for p in resp.points:
        kind = TYPE_OF_GROUP.get(p.group)
        if kind and p.index in names[kind]:
            out[kind][names[kind][p.index]] = p.value
    return out


def run(args: argparse.Namespace) -> None:
    logpath = Path(args.log)
    logpath.parent.mkdir(parents=True, exist_ok=True)
    m = Master(args.host, args.port)
    last_values = None
    last_write = 0.0
    polls = 0
    while True:
        try:
            m.connect()
            r = m.read_static()
            if r.device_restart:
                m.clear_restart()
            log.info("connected to outstation %s:%d", args.host, args.port)
            while True:
                t0 = time.perf_counter()
                r = m.read_static()
                rtt = (time.perf_counter() - t0) * 1000
                polls += 1
                values = name_points(r)
                now = time.time()
                # heartbeats change every poll; log on any other change or every 30 s
                key = {k: {n: x for n, x in v.items() if "heartbeat" not in n} for k, v in values.items()}
                if key != last_values or now - last_write > 30:
                    rec = {"ts": round(now, 3), "poll": polls, "rtt_ms": round(rtt, 2), "iin": f"0x{r.iin:04x}",
                           "n_points": len(r.points), **values}
                    with logpath.open("a") as f:
                        f.write(json.dumps(rec) + "\n")
                    last_values, last_write = key, now
                time.sleep(max(0.0, args.period - (time.perf_counter() - t0)))
        except (OSError, TimeoutError, ConnectionError, codec.FrameError) as e:
            log.warning("DNP3 link down (%s: %s); reconnecting", type(e).__name__, e)
            m.close()
            time.sleep(2.0)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="plc")
    ap.add_argument("--port", type=int, default=20000)
    ap.add_argument("--period", type=float, default=1.0)
    ap.add_argument("--log", default="/audit/dnp3_master.jsonl")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    run(a)


if __name__ == "__main__":
    main()
