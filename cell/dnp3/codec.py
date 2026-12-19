"""Minimal DNP3 (IEEE 1815) master-side codec: data link, transport and the
application-layer subset needed to poll an outstation's static data.

Covered:
  link layer   0x0564 frames, CRC-16/DNP per header and per 16-byte block,
               unconfirmed user data, link status request/response
  transport    one-byte header (FIN/FIR/sequence), reassembly
  application  READ (0x01) with group/variation 0 + qualifier 0x06 headers,
               WRITE (0x02) g80v1 to clear IIN1.7 DEVICE_RESTART,
               CONFIRM (0x00); response (0x81) parsing of
               g1v1/g1v2, g10v1/g10v2, g30v1..4, g40v1/g40v2 with
               qualifiers 0x00/0x01 (start-stop ranges)

Not covered: events, unsolicited responses, select-before-operate, time
sync, secure authentication.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

START = b"\x05\x64"

# link-layer function codes (primary)
LFC_RESET_LINK = 0
LFC_CONFIRMED_DATA = 3
LFC_UNCONFIRMED_DATA = 4
LFC_REQUEST_LINK_STATUS = 9
# secondary
LFC_ACK = 0
LFC_LINK_STATUS = 11

# application function codes
AFC_CONFIRM = 0x00
AFC_READ = 0x01
AFC_WRITE = 0x02
AFC_RESPONSE = 0x81
AFC_UNSOLICITED = 0x82


def _crc_table() -> list[int]:
    table = []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA6BC if crc & 1 else crc >> 1
        table.append(crc)
    return table


_TABLE = _crc_table()


def crc16(data: bytes) -> int:
    """CRC-16/DNP (poly 0x3D65 reflected = 0xA6BC, init 0, final XOR 0xFFFF)."""
    crc = 0
    for b in data:
        crc = (crc >> 8) ^ _TABLE[(crc ^ b) & 0xFF]
    return ~crc & 0xFFFF


def _with_crc(block: bytes) -> bytes:
    return block + struct.pack("<H", crc16(block))


class FrameError(ValueError):
    pass


@dataclass
class LinkFrame:
    control: int
    dest: int
    src: int
    data: bytes

    @property
    def dir(self) -> bool:
        return bool(self.control & 0x80)

    @property
    def prm(self) -> bool:
        return bool(self.control & 0x40)

    @property
    def func(self) -> int:
        return self.control & 0x0F


def encode_link(control: int, dest: int, src: int, data: bytes = b"") -> bytes:
    if len(data) > 250:
        raise ValueError("link frame user data is limited to 250 bytes")
    header = START + struct.pack("<BBHH", 5 + len(data), control, dest, src)
    out = bytearray(_with_crc(header))
    for i in range(0, len(data), 16):
        out += _with_crc(data[i : i + 16])
    return bytes(out)


def frame_length(header: bytes) -> int:
    """Total on-wire length of a frame given its first 10 bytes."""
    if header[:2] != START:
        raise FrameError("bad start bytes")
    n = header[2] - 5
    if n < 0:
        raise FrameError("bad length")
    blocks = (n + 15) // 16
    return 10 + n + 2 * blocks


def decode_link(raw: bytes) -> LinkFrame:
    if len(raw) < 10 or raw[:2] != START:
        raise FrameError("not a DNP3 frame")
    if crc16(raw[:8]) != struct.unpack("<H", raw[8:10])[0]:
        raise FrameError("header CRC mismatch")
    length, control, dest, src = struct.unpack("<BBHH", raw[2:8])
    n = length - 5
    data = bytearray()
    pos = 10
    while len(data) < n:
        chunk = raw[pos : pos + min(16, n - len(data))]
        crc = raw[pos + len(chunk) : pos + len(chunk) + 2]
        if len(crc) != 2 or crc16(chunk) != struct.unpack("<H", crc)[0]:
            raise FrameError("data block CRC mismatch")
        data += chunk
        pos += len(chunk) + 2
    if pos != len(raw):
        raise FrameError("trailing bytes")
    return LinkFrame(control, dest, src, bytes(data))


def master_control(func: int) -> int:
    """Control byte for a master->outstation primary frame (DIR=1, PRM=1)."""
    return 0x80 | 0x40 | func


# ------------------------------------------------------------ transport
def transport_segments(apdu: bytes, seq: int) -> list[bytes]:
    out = []
    chunks = [apdu[i : i + 249] for i in range(0, len(apdu), 249)] or [b""]
    for i, c in enumerate(chunks):
        th = (seq + i) & 0x3F
        if i == 0:
            th |= 0x40
        if i == len(chunks) - 1:
            th |= 0x80
        out.append(bytes([th]) + c)
    return out


class Reassembler:
    def __init__(self):
        self.buf = bytearray()
        self.active = False

    def add(self, tpdu: bytes) -> bytes | None:
        th = tpdu[0]
        fir, fin = bool(th & 0x40), bool(th & 0x80)
        if fir:
            self.buf = bytearray()
            self.active = True
        if not self.active:
            return None
        self.buf += tpdu[1:]
        if fin:
            self.active = False
            return bytes(self.buf)
        return None


# ------------------------------------------------------------ application
def app_control(seq: int, fir: bool = True, fin: bool = True, con: bool = False, uns: bool = False) -> int:
    return (0x80 if fir else 0) | (0x40 if fin else 0) | (0x20 if con else 0) | (0x10 if uns else 0) | (seq & 0x0F)


def read_request(seq: int, groups: list[tuple[int, int]]) -> bytes:
    """READ with 'all objects' (qualifier 0x06) headers, e.g. [(1, 0), (30, 0)]."""
    body = b"".join(bytes([g, v, 0x06]) for g, v in groups)
    return bytes([app_control(seq), AFC_READ]) + body


def clear_restart_request(seq: int) -> bytes:
    """WRITE g80v1, qualifier 0x00 start=7 stop=7, value 0 (clear DEVICE_RESTART)."""
    return bytes([app_control(seq), AFC_WRITE, 80, 1, 0x00, 7, 7, 0x00])


def confirm(seq: int, uns: bool = False) -> bytes:
    return bytes([app_control(seq, uns=uns), AFC_CONFIRM])


@dataclass
class Point:
    group: int
    variation: int
    index: int
    value: float | bool
    flags: int

    @property
    def online(self) -> bool:
        return bool(self.flags & 0x01)


@dataclass
class Response:
    control: int
    func: int
    iin: int
    points: list[Point] = field(default_factory=list)

    @property
    def seq(self) -> int:
        return self.control & 0x0F

    @property
    def con(self) -> bool:
        return bool(self.control & 0x20)

    @property
    def device_restart(self) -> bool:
        return bool(self.iin & 0x8000)  # IIN1.7 (first IIN byte, high bit)

    @property
    def iin_errors(self) -> int:
        """IIN2 bits 0..2: function not supported, object unknown, parameter error."""
        return self.iin & 0x07


# variation -> (bytes per point, decoder(data) -> (value, flags))
def _flag_bool(d: bytes):
    return bool(d[0] & 0x80), d[0]


def _ai(fmt: str):
    size = struct.calcsize("<" + fmt)

    def dec(d: bytes):
        if len(fmt) == 1:  # no flag variants (g30v3/v4)
            return struct.unpack("<" + fmt, d)[0], 0x01
        flag, val = struct.unpack("<" + fmt, d)
        return val, flag

    return size, dec


FIXED = {
    (1, 2): (1, _flag_bool),
    (10, 2): (1, _flag_bool),
    (30, 1): _ai("Bi"),
    (30, 2): _ai("Bh"),
    (30, 3): _ai("i"),
    (30, 4): _ai("h"),
    (40, 1): _ai("Bi"),
    (40, 2): _ai("Bh"),
}
PACKED = {(1, 1), (10, 1)}


def parse_response(apdu: bytes) -> Response:
    if len(apdu) < 4:
        raise FrameError("APDU too short")
    control, func = apdu[0], apdu[1]
    if func not in (AFC_RESPONSE, AFC_UNSOLICITED):
        raise FrameError(f"not a response (function 0x{func:02x})")
    iin = (apdu[2] << 8) | apdu[3]
    resp = Response(control, func, iin)
    pos = 4
    while pos < len(apdu):
        if pos + 3 > len(apdu):
            raise FrameError("truncated object header")
        g, v, q = apdu[pos], apdu[pos + 1], apdu[pos + 2]
        pos += 3
        if q == 0x00:
            start, stop = apdu[pos], apdu[pos + 1]
            pos += 2
        elif q == 0x01:
            start, stop = struct.unpack("<HH", apdu[pos : pos + 4])
            pos += 4
        else:
            raise FrameError(f"unsupported qualifier 0x{q:02x} for g{g}v{v}")
        count = stop - start + 1
        if (g, v) in PACKED:
            nbytes = (count + 7) // 8
            data = apdu[pos : pos + nbytes]
            for i in range(count):
                resp.points.append(Point(g, v, start + i, bool(data[i // 8] >> (i % 8) & 1), 0x01))
            pos += nbytes
        elif (g, v) in FIXED:
            size, dec = FIXED[(g, v)]
            for i in range(count):
                val, flags = dec(apdu[pos : pos + size])
                resp.points.append(Point(g, v, start + i, val, flags))
                pos += size
        else:
            raise FrameError(f"unsupported object g{g}v{v}")
    return resp
