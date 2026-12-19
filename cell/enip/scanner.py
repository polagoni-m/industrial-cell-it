"""EtherNet/IP scanner (originator) for the conveyor drive, bridged to the soft PLC.

Runs in the PLC container's network namespace (docker compose
`network_mode: service:plc`), like a communication module in the PLC rack:
the drive sees the PLC's field-side address as the originator, and the
bridge reaches the OpenPLC Modbus server on 127.0.0.1:502.

Threads
  * connection manager: TCP session (RegisterSession), identity check
    (Get_Attributes_All on the Identity object: device type and product
    code must match), Forward Open with
    O->T / T->O point-to-point Class 1 connections at the configured RPI,
    re-opens after a timeout or rejection (once per second);
  * producer: one O->T datagram per RPI on an absolute schedule (CIP
    sequence count, 32-bit run/idle header, drive command assembly);
  * consumer: T->O datagrams, checks the connection id, counts sequence gaps,
    records arrival intervals; no T->O for RPI x timeout multiplier = connection
    timed out (the producer stops, the state goes to TIMED_OUT);
  * PLC bridge: every 10 ms reads %MW0..47 (command words written by the ST
    program) and writes the drive status words %MW42..47; if the PLC cannot
    be read for 100 ms the O->T run/idle header goes to idle and RUN is
    dropped, so the drive ramps to a stop.

Events (Forward Open/Close, timeouts, rejections, PLC state changes) go to a
JSON-lines log with wall-clock timestamps; counters and interval statistics
to a JSON file every second. tests/system/test_fat_80_enip.py and
bench/enip_timeout.py read both.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import random
import socket
import struct
import threading
import time
from pathlib import Path

from cell.enip import codec as c
from cell.enip import drive as d

log = logging.getLogger("enip.scanner")
logging.getLogger("pymodbus").setLevel(logging.CRITICAL)

VENDOR_ID = 0  # no ODVA vendor id: simulation
ORIG_SERIAL = 0x1C17_0001
EXPECTED_KEY = (43, 1)  # identity device type (generic, keyable) and product code of the drive


class Session:
    """TCP encapsulation session for explicit (UCMM) messages."""

    def __init__(self, host: str, port: int = c.ENIP_TCP_PORT, timeout: float = 1.0):
        self.host, self.port, self.timeout = host, port, timeout
        self.sock: socket.socket | None = None
        self.session = 0

    def open(self) -> int:
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.sendall(c.register_session_request())
        h, _ = self._recv()
        if h.command != c.CMD_REGISTER_SESSION or h.status != 0:
            raise c.EnipError(f"RegisterSession refused, status 0x{h.status:X}")
        self.session = h.session
        return self.session

    def _recv(self) -> tuple[c.EncapHeader, bytes]:
        assert self.sock is not None
        buf = b""
        while len(buf) < c.ENCAP_LEN:
            chunk = self.sock.recv(c.ENCAP_LEN - len(buf))
            if not chunk:
                raise ConnectionError("adapter closed the TCP session")
            buf += chunk
        (length,) = struct.unpack_from("<H", buf, 2)
        while len(buf) < c.ENCAP_LEN + length:
            chunk = self.sock.recv(c.ENCAP_LEN + length - len(buf))
            if not chunk:
                raise ConnectionError("adapter closed the TCP session")
            buf += chunk
        return c.parse_encap(buf)

    def request(self, mr: bytes) -> c.MrReply:
        assert self.sock is not None
        self.sock.sendall(c.send_rr_data(self.session, mr))
        h, data = self._recv()
        if h.status != 0:
            raise c.EnipError(f"encapsulation status 0x{h.status:X}")
        items = c.parse_send_rr_data(data)
        return c.parse_mr_reply(items[1].data)

    def get_attribute_single(self, cls: int, inst: int, attr: int) -> c.MrReply:
        return self.request(c.mr_request(c.SVC_GET_ATTRIBUTE_SINGLE, c.epath(cls, inst, attr)))

    def set_attribute_single(self, cls: int, inst: int, attr: int, value: bytes) -> c.MrReply:
        return self.request(c.mr_request(c.SVC_SET_ATTRIBUTE_SINGLE, c.epath(cls, inst, attr), value))

    def forward_open(self, fo: c.ForwardOpen) -> c.ForwardOpenReply:
        return c.parse_forward_open_reply(self.request(fo.encode()))

    def forward_close(self, fo: c.ForwardOpen) -> c.MrReply:
        return self.request(c.forward_close(fo.conn_serial, fo.vendor_id, fo.orig_serial, fo.path()))

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.sendall(c.encap(c.CMD_UNREGISTER_SESSION, session=self.session))
            except OSError:
                pass
            self.sock.close()
        self.sock = None


def list_identity_udp(host: str, timeout: float = 1.0) -> c.Identity | None:
    """ListIdentity over UDP 44818 (unicast); None if no reply."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.sendto(c.encap(c.CMD_LIST_IDENTITY), (host, c.ENIP_TCP_PORT))
        try:
            buf, _ = s.recvfrom(1500)
        except TimeoutError:
            return None
    _, data = c.parse_encap(buf)
    return c.parse_list_identity(data)


class IntervalStats:
    """Streaming interval statistics with a 0.1 ms histogram (0..200 ms)."""

    BIN_MS = 0.1
    NBINS = 2000

    def __init__(self) -> None:
        self.n = 0
        self.sum = 0.0
        self.sumsq = 0.0
        self.min = math.inf
        self.max = 0.0
        self.hist = [0] * (self.NBINS + 1)

    def add(self, ms: float) -> None:
        self.n += 1
        self.sum += ms
        self.sumsq += ms * ms
        self.min = min(self.min, ms)
        self.max = max(self.max, ms)
        self.hist[min(self.NBINS, int(ms / self.BIN_MS))] += 1

    def percentile(self, q: float) -> float | None:
        if not self.n:
            return None
        target, acc = q * self.n, 0
        for i, k in enumerate(self.hist):
            acc += k
            if acc >= target:
                return round((i + 0.5) * self.BIN_MS, 2)
        return round(self.max, 2)

    def summary(self) -> dict:
        if not self.n:
            return {"n": 0}
        mean = self.sum / self.n
        sd = math.sqrt(max(0.0, self.sumsq / self.n - mean * mean))
        return {"n": self.n, "mean_ms": round(mean, 3), "std_ms": round(sd, 3), "min_ms": round(self.min, 3),
                "p50_ms": self.percentile(0.5), "p99_ms": self.percentile(0.99),
                "p999_ms": self.percentile(0.999), "max_ms": round(self.max, 3)}


class Scanner:
    def __init__(self, adapter: str, rpi_ms: float = 10.0, multiplier: int = 16, plc_host: str | None = None,
                 plc_port: int = 502, events: Path | None = None, stats: Path | None = None,
                 io_port: int = c.ENIP_IO_PORT, retry_s: float = 1.0):
        self.adapter = adapter
        self.rpi_us = int(rpi_ms * 1000)
        self.multiplier = multiplier
        self.timeout_s = self.rpi_us * multiplier / 1e6
        self.plc_host, self.plc_port = plc_host, plc_port
        self.events_path, self.stats_path = events, stats
        self.io_port = io_port
        self.retry_s = retry_s
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.state = d.CONN_IDLE
        self.session: Session | None = None
        self.fo: c.ForwardOpen | None = None
        self.reply: c.ForwardOpenReply | None = None
        self.command = d.DriveCommand()
        self.run_idle = 0  # idle until the PLC has been read
        self.status = d.DriveStatus()
        self.status_fresh_t = 0.0
        self.last_rx = 0.0
        self.last_tx = 0.0
        self.t_o_seq: int | None = None
        self.o_t_seq = 0
        self.cip_seq = 0
        self.serial = random.randint(1, 0xFFFF)
        self.counters = {"forward_open_ok": 0, "forward_open_rejected": 0, "timeouts": 0, "forward_close": 0,
                         "t_o_packets": 0, "t_o_lost": 0, "t_o_foreign": 0, "o_t_packets": 0, "o_t_late": 0,
                         "bridge_cycles": 0, "bridge_errors": 0}
        self.rx_intervals = IntervalStats()
        self.tx_intervals = IntervalStats()
        self.started = time.time()
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.udp.bind(("0.0.0.0", io_port))
        self.udp.settimeout(min(0.005, self.rpi_us / 2e6))
        self.plc_state: dict[str, int] = {}

    # ----------------------------------------------------------------- events
    def event(self, name: str, **kw) -> None:
        rec = {"ts": round(time.time(), 6), "event": name, **kw}
        log.info("%s %s", name, json.dumps(kw))
        if self.events_path:
            with self.events_path.open("a") as f:
                f.write(json.dumps(rec) + "\n")

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "ts": round(time.time(), 3), "since": round(self.started, 3), "adapter": self.adapter,
                "state": d.CONN_STATES[self.state], "rpi_ms": self.rpi_us / 1000, "timeout_multiplier": self.multiplier,
                "timeout_ms": round(self.timeout_s * 1000, 1),
                "o_t_conn_id": self.reply.o_t_conn_id if self.reply and self.reply.ok else None,
                "t_o_conn_id": self.reply.t_o_conn_id if self.reply and self.reply.ok else None,
                "o_t_api_us": self.reply.o_t_api_us if self.reply and self.reply.ok else None,
                "t_o_api_us": self.reply.t_o_api_us if self.reply and self.reply.ok else None,
                "counters": dict(self.counters), "t_o_interval": self.rx_intervals.summary(),
                "o_t_interval": self.tx_intervals.summary(),
                "command": vars(self.command).copy(), "run_idle": self.run_idle,
                "status": {**vars(self.status), "flags": self.status.flags}, "plc": dict(self.plc_state),
            }

    def write_stats(self) -> None:
        if not self.stats_path:
            return
        tmp = self.stats_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.snapshot(), indent=1))
        os.replace(tmp, self.stats_path)

    # ------------------------------------------------------------- connection
    def make_forward_open(self) -> c.ForwardOpen:
        self.serial = (self.serial % 0xFFFF) + 1
        return c.ForwardOpen(
            o_t_rpi_us=self.rpi_us, t_o_rpi_us=self.rpi_us,
            o_t_size=d.O_T_CONN_SIZE, t_o_size=d.T_O_CONN_SIZE,
            config_point=d.ASM_CONFIG, o_t_point=d.ASM_COMMAND, t_o_point=d.ASM_STATUS,
            t_o_conn_id=random.randint(0x1000_0000, 0x7FFF_FFFF), conn_serial=self.serial,
            vendor_id=VENDOR_ID, orig_serial=ORIG_SERIAL, timeout_multiplier=self.multiplier,
            config_data=d.config_data())

    def open_connection(self) -> bool:
        fo = self.make_forward_open()
        s = Session(self.adapter)
        try:
            s.open()
            # identity check before connecting (a software electronic key)
            r = s.request(c.mr_request(c.SVC_GET_ATTRIBUTES_ALL, c.epath(c.CLASS_IDENTITY, 1)))
            if not r.ok:
                raise c.EnipError(f"identity read failed: {c.status_text(r.status, r.ext_status)}")
            ident = c.parse_identity_attrs(r.data)
            if (ident.device_type, ident.product_code) != EXPECTED_KEY:
                s.close()
                self.event("identity_mismatch", device_type=ident.device_type, product_code=ident.product_code,
                           expected=list(EXPECTED_KEY))
                return False
            t0 = time.perf_counter()
            r = s.forward_open(fo)
            rtt = (time.perf_counter() - t0) * 1000
        except (OSError, c.EnipError) as e:
            s.close()
            self.event("connect_failed", error=f"{type(e).__name__}: {e}")
            return False
        if not r.ok:
            s.close()
            with self.lock:
                self.state = d.CONN_REJECTED
                self.counters["forward_open_rejected"] += 1
            self.event("forward_open_rejected", status=r.status, ext_status=r.ext_status,
                       text=c.status_text(r.status, r.ext_status))
            return False
        with self.lock:
            self.session, self.fo, self.reply = s, fo, r
            self.t_o_seq = None
            self.last_rx = time.perf_counter()  # the consumer timeout starts at the reply
            self.state = d.CONN_RUNNING
            self.counters["forward_open_ok"] += 1
        self.event("forward_open_ok", session=s.session, o_t_conn_id=r.o_t_conn_id, t_o_conn_id=r.t_o_conn_id,
                   conn_serial=r.conn_serial, o_t_api_us=r.o_t_api_us, t_o_api_us=r.t_o_api_us,
                   rpi_us=self.rpi_us, timeout_multiplier=self.multiplier, rtt_ms=round(rtt, 3),
                   product=ident.product_name, serial=ident.serial)
        return True

    def close_connection(self, send_close: bool = True) -> None:
        with self.lock:
            s, fo = self.session, self.fo
            self.session = None
            if self.state == d.CONN_RUNNING:
                self.state = d.CONN_CLOSED
        if s is None:
            return
        if send_close and fo is not None:
            # The adapter drops a TCP session that carried no explicit message for its
            # encapsulation inactivity timeout (OpENer: 120 s), so the session opened for the
            # Forward Open is usually gone by now: retry the Forward Close on a new session.
            for attempt in (1, 2):
                try:
                    if attempt == 2:
                        s.close()
                        s = Session(self.adapter)
                        s.open()
                    r = s.forward_close(fo)
                    self.counters["forward_close"] += 1
                    self.event("forward_close", status=r.status, text=c.status_text(r.status, r.ext_status),
                               new_session=attempt == 2)
                    break
                except (OSError, c.EnipError) as e:
                    if attempt == 2:
                        self.event("forward_close_failed", error=str(e))
        s.close()

    def manage(self) -> None:
        next_try = 0.0
        while not self.stop.is_set():
            if self.state != d.CONN_RUNNING and time.monotonic() >= next_try:
                if self.session is not None:
                    self.close_connection(send_close=False)
                if not self.open_connection():
                    next_try = time.monotonic() + self.retry_s
            self.write_stats()
            self.stop.wait(min(1.0, self.retry_s))

    # ---------------------------------------------------------------- producer
    def produce(self) -> None:
        period = self.rpi_us / 1e6
        nxt = time.perf_counter()
        while not self.stop.is_set():
            now = time.perf_counter()
            if now - nxt > period:  # fell more than one RPI behind: resynchronise
                self.counters["o_t_late"] += 1
                nxt = now
            with self.lock:
                running = self.state == d.CONN_RUNNING and self.reply is not None
                if running:
                    self.o_t_seq = (self.o_t_seq + 1) & 0xFFFFFFFF
                    self.cip_seq = (self.cip_seq + 1) & 0xFFFF
                    pkt = c.io_packet(self.reply.o_t_conn_id, self.o_t_seq, self.cip_seq, self.command.pack(),
                                      run_idle=self.run_idle)
            if running:
                try:
                    self.udp.sendto(pkt, (self.adapter, self.io_port))
                    t = time.perf_counter()
                    if self.last_tx:
                        self.tx_intervals.add((t - self.last_tx) * 1000)
                    self.last_tx = t
                    self.counters["o_t_packets"] += 1
                except OSError:
                    pass
            else:
                self.last_tx = 0.0
            nxt += period
            delay = nxt - time.perf_counter()
            if delay > 0:
                time.sleep(delay)

    # ---------------------------------------------------------------- consumer
    def consume(self) -> None:
        while not self.stop.is_set():
            try:
                buf, src = self.udp.recvfrom(1500)
            except TimeoutError:
                buf = None
            now = time.perf_counter()
            if buf is not None:
                self._on_packet(buf, now)
            with self.lock:
                timed_out = self.state == d.CONN_RUNNING and now - self.last_rx > self.timeout_s
                if timed_out:
                    silence = (now - self.last_rx) * 1000
                    self.state = d.CONN_TIMED_OUT
                    self.counters["timeouts"] += 1
                    last_rx_wall = time.time() - silence / 1000
            if timed_out:
                self.event("timeout", silence_ms=round(silence, 2), last_rx_ts=round(last_rx_wall, 6),
                           limit_ms=round(self.timeout_s * 1000, 1))

    def _on_packet(self, buf: bytes, now: float) -> None:
        try:
            pkt = c.parse_io_packet(buf, run_idle_header=False)
        except (c.EnipError, struct.error):
            self.counters["t_o_foreign"] += 1
            return
        with self.lock:
            if self.state != d.CONN_RUNNING or self.reply is None or pkt.conn_id != self.reply.t_o_conn_id:
                self.counters["t_o_foreign"] += 1
                return
            if self.t_o_seq is not None:
                gap = c.seq_gap(self.t_o_seq, pkt.encap_seq)
                if 0 < gap < 1000:
                    self.counters["t_o_lost"] += gap
                self.rx_intervals.add((now - self.last_rx) * 1000)
            self.t_o_seq = pkt.encap_seq
            self.last_rx = now
            self.counters["t_o_packets"] += 1
            try:
                self.status = d.DriveStatus.unpack(pkt.data)
                self.status_fresh_t = now
            except ValueError:
                self.counters["t_o_foreign"] += 1

    # ------------------------------------------------------------------ bridge
    def bridge(self, period_s: float = 0.010) -> None:
        from pymodbus.client import ModbusTcpClient

        from cell import iomap

        client = ModbusTcpClient(self.plc_host, port=self.plc_port, timeout=0.5, retries=0)
        hb = 0
        last_ok = 0.0
        prev: dict[str, int] = {}
        nxt = time.perf_counter()
        while not self.stop.is_set():
            try:
                if not client.connected:
                    client.connect()
                rr = client.read_holding_registers(iomap.mw(0), count=d.MW_EIP_LAST_IN + 1, slave=1)
                if rr.isError():
                    raise OSError(str(rr))
                regs = rr.registers
                with self.lock:
                    self.command = d.command_from_plc(regs[d.MW_EIP_CTL], regs[d.MW_EIP_SPEED_REF],
                                                      regs[iomap.MW_HEARTBEAT])
                    self.run_idle = 1
                    st, state = self.status, self.state
                    if state != d.CONN_RUNNING or time.perf_counter() - self.status_fresh_t > self.timeout_s:
                        st = d.DriveStatus()  # no valid drive data: report zeros, not stale values
                hb = (hb + 1) & 0x7FFF
                wr = client.write_registers(iomap.mw(d.MW_EIP_FIRST_IN), d.plc_words(st, state, hb), slave=1)
                if wr.isError():
                    raise OSError(str(wr))
                last_ok = time.perf_counter()
                self.counters["bridge_cycles"] += 1
                obs = {"state": regs[iomap.MW_STATE], "m1_run": regs[iomap.MW_DO_IMAGE] & 1,
                       "alarms_latched": regs[iomap.MW_ALARMS_LATCHED]}
                self.plc_state = obs
                if obs != prev:
                    self.event("plc", state=iomap.STATE_NAMES.get(obs["state"], "?"), m1_run=obs["m1_run"],
                               alarms_latched=iomap.alarm_names(obs["alarms_latched"]), conn=d.CONN_STATES[state])
                    prev = obs
            except Exception as e:  # noqa: BLE001 - keep bridging through PLC restarts
                self.counters["bridge_errors"] += 1
                client.close()
                if time.perf_counter() - last_ok > 0.1:
                    with self.lock:  # PLC lost: drive to idle, RUN off
                        if self.run_idle:
                            self.event("plc_lost", error=str(e)[:80])
                        self.run_idle = 0
                        self.command = d.DriveCommand(0, 0, self.command.plc_heartbeat)
            nxt += period_s
            delay = nxt - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            else:
                nxt = time.perf_counter()

    # --------------------------------------------------------------------- run
    def run(self) -> None:
        threads = [threading.Thread(target=f, name=f.__name__, daemon=True)
                   for f in (self.produce, self.consume)]
        if self.plc_host:
            threads.append(threading.Thread(target=self.bridge, name="bridge", daemon=True))
        else:
            self.run_idle = 1
        for t in threads:
            t.start()
        self.event("start", adapter=self.adapter, rpi_us=self.rpi_us, timeout_multiplier=self.multiplier,
                   plc=self.plc_host)
        try:
            self.manage()
        finally:
            self.close_connection(send_close=True)
            self.write_stats()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--adapter", default="172.30.10.40")
    ap.add_argument("--rpi-ms", type=float, default=10.0)
    ap.add_argument("--multiplier", type=int, default=16, choices=c.TIMEOUT_MULTIPLIERS)
    ap.add_argument("--plc", default="127.0.0.1", help="PLC Modbus server; empty = no bridge")
    ap.add_argument("--events", type=Path, default=None)
    ap.add_argument("--stats", type=Path, default=None)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    sc = Scanner(a.adapter, a.rpi_ms, a.multiplier, a.plc or None, events=a.events, stats=a.stats)
    import signal

    signal.signal(signal.SIGTERM, lambda *_: sc.stop.set())
    sc.run()


if __name__ == "__main__":
    main()
