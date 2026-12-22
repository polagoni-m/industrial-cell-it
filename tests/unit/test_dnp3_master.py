"""DNP3 master request/response handling against a scripted outstation on localhost.

The outstation here is a few lines of test code built on the same codec; it
lets the master's link-status reply, multi-frame reassembly, application
confirm, stale-sequence skipping, timeout and disconnect paths run without
the OpenPLC container.
"""

import socket
import struct
import threading

import pytest

from cell.dnp3 import codec
from cell.dnp3.master import Master

OUT_ADDR, MASTER_ADDR = 10, 1
OUTSTATION_DATA = 0x44  # DIR=0, PRM=1, unconfirmed user data


def recv_frame(conn: socket.socket, buf: bytearray) -> codec.LinkFrame:
    while True:
        if len(buf) >= 10:
            n = codec.frame_length(bytes(buf[:10]))
            if len(buf) >= n:
                raw = bytes(buf[:n])
                del buf[:n]
                return codec.decode_link(raw)
        chunk = conn.recv(4096)
        if not chunk:
            raise ConnectionError("master closed")
        buf += chunk


def recv_apdu(conn: socket.socket, buf: bytearray) -> bytes:
    ra = codec.Reassembler()
    while True:
        f = recv_frame(conn, buf)
        assert (f.dest, f.src) == (OUT_ADDR, MASTER_ADDR)
        assert f.dir and f.prm and f.func == codec.LFC_UNCONFIRMED_DATA
        apdu = ra.add(f.data)
        if apdu is not None:
            return apdu


def frames(apdu: bytes, split: int | None = None, tp_seq: int = 0) -> bytes:
    """Link frames carrying one APDU, optionally split into two transport segments."""
    if split is None:
        segs = codec.transport_segments(apdu, tp_seq)
    else:
        segs = [bytes([0x40 | tp_seq]) + apdu[:split], bytes([0x80 | ((tp_seq + 1) & 0x3F)]) + apdu[split:]]
    return b"".join(codec.encode_link(OUTSTATION_DATA, MASTER_ADDR, OUT_ADDR, s) for s in segs)


def response(seq: int, con: bool = False, restart: bool = False) -> bytes:
    apdu = bytearray([codec.app_control(seq, con=con), codec.AFC_RESPONSE, 0x80 if restart else 0x00, 0x00])
    apdu += bytes([1, 2, 0x00, 0, 1]) + bytes([0x81, 0x01])  # g1v2 0..1: on, off
    apdu += bytes([30, 1, 0x00, 0, 0]) + struct.pack("<Bi", 1, 1234)  # g30v1 0: 1234
    return bytes(apdu)


class Outstation:
    """Accepts one master; `script(conn, buf, log)` decides what to send back."""

    def __init__(self, script):
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        self.log: list = []
        self.error: BaseException | None = None
        self.thread = threading.Thread(target=self._run, args=(script,), daemon=True)
        self.thread.start()

    def _run(self, script):
        try:
            conn, _ = self.srv.accept()
            with conn:
                conn.settimeout(5)
                script(conn, bytearray(), self.log)
        except BaseException as e:  # surfaced in the test thread
            self.error = e
        finally:
            self.srv.close()

    def join(self):
        self.thread.join(5)
        if self.error:
            raise self.error


def test_read_with_link_status_split_response_and_confirm():
    def script(conn, buf, log):
        req = recv_apdu(conn, buf)
        log.append(req)
        seq = req[0] & 0x0F
        # outstation asks for link status first; the master must answer and keep waiting
        conn.sendall(codec.encode_link(0x40 | codec.LFC_REQUEST_LINK_STATUS, MASTER_ADDR, OUT_ADDR))
        # then a response in two transport segments, both frames in one TCP write, CON set
        conn.sendall(frames(response(seq, con=True), split=7))
        log.append(recv_frame(conn, buf))  # link status reply
        log.append(recv_apdu(conn, buf))  # application confirm

    out = Outstation(script)
    m = Master("127.0.0.1", out.port, timeout=3.0)
    m.connect()
    r = m.read_static()
    out.join()
    m.close()

    read_req, link_status, conf = out.log
    assert read_req == codec.read_request(0, [(1, 0), (10, 0), (30, 0), (40, 0)])
    assert not link_status.prm and link_status.func == codec.LFC_LINK_STATUS and not link_status.data
    assert conf == codec.confirm(0)
    assert r.func == codec.AFC_RESPONSE and r.seq == 0
    vals = {(p.group, p.index): p.value for p in r.points}
    assert vals == {(1, 0): True, (1, 1): False, (30, 0): 1234}
    assert m.app_seq == 1 and m.frames_rx == 3


def test_stale_response_is_skipped_and_restart_cleared():
    def script(conn, buf, log):
        req = recv_apdu(conn, buf)
        seq = req[0] & 0x0F
        # a response with an old sequence number arrives first, then the right one
        conn.sendall(frames(response((seq - 1) & 0x0F)) + frames(response(seq, restart=True), tp_seq=1))
        req2 = recv_apdu(conn, buf)
        log.append(req2)
        conn.sendall(frames(response(req2[0] & 0x0F), tp_seq=2))

    out = Outstation(script)
    m = Master("127.0.0.1", out.port, timeout=3.0)
    m.app_seq = 15  # wraps to 0 on the next request
    m.connect()
    r = m.read_static()
    assert r.seq == 15 and r.device_restart
    r2 = m.clear_restart()
    out.join()
    m.close()
    assert out.log[0] == codec.clear_restart_request(0)
    assert r2.seq == 0 and not r2.device_restart
    assert m.app_seq == 1 and m.tp_seq == 2


def test_silent_outstation_times_out():
    def script(conn, buf, log):
        recv_apdu(conn, buf)
        try:
            conn.recv(1)  # wait for the master to give up and close
        except OSError:
            pass

    out = Outstation(script)
    m = Master("127.0.0.1", out.port, timeout=0.3)
    m.connect()
    with pytest.raises((TimeoutError, socket.timeout)):
        m.read_static()
    m.close()
    out.join()


def test_outstation_closing_raises_connection_error():
    def script(conn, buf, log):
        recv_apdu(conn, buf)

    out = Outstation(script)
    m = Master("127.0.0.1", out.port, timeout=3.0)
    m.connect()
    with pytest.raises(ConnectionError):
        m.read_static()
    m.close()
    out.join()


def test_corrupted_response_frame_raises_frame_error():
    def script(conn, buf, log):
        req = recv_apdu(conn, buf)
        raw = bytearray(frames(response(req[0] & 0x0F)))
        raw[12] ^= 0xFF  # flip a data byte, block CRC no longer matches
        conn.sendall(bytes(raw))

    out = Outstation(script)
    m = Master("127.0.0.1", out.port, timeout=3.0)
    m.connect()
    with pytest.raises(codec.FrameError):
        m.read_static()
    m.close()
    out.join()
