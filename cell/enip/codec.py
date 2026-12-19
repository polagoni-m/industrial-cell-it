"""EtherNet/IP encapsulation and CIP encoding used by the scanner (originator).

Covers what a Class 1 scanner needs and nothing more:

* the 24-byte encapsulation header (RegisterSession, SendRRData, ListIdentity,
  UnRegisterSession) and Common Packet Format (CPF) items;
* CIP message router requests/replies, logical EPATH segments;
* Forward Open (0x54) / Forward Close (0x4E) to the Connection Manager, with
  the network connection parameter word built from its fields;
* Class 1 implicit I/O datagrams (UDP 2222): sequenced address item plus
  connected data item, with the 16-bit CIP sequence count and the 32-bit
  run/idle header on O->T;
* ListIdentity replies.

Byte order is little endian everywhere except the socket address inside
CPF sockaddr items (network order), as in the EtherNet/IP specification.
Explicit messaging in the FAT also uses pycomm3; the Forward Open and the
implicit I/O path are implemented here because pycomm3 has no Class 1
originator.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

# --------------------------------------------------------------- encapsulation
ENCAP_HEADER = struct.Struct("<HHII8sI")  # command, length, session, status, context, options
ENCAP_LEN = ENCAP_HEADER.size  # 24

CMD_NOP = 0x0000
CMD_LIST_SERVICES = 0x0004
CMD_LIST_IDENTITY = 0x0063
CMD_REGISTER_SESSION = 0x0065
CMD_UNREGISTER_SESSION = 0x0066
CMD_SEND_RR_DATA = 0x006F
CMD_SEND_UNIT_DATA = 0x0070
COMMAND_NAMES = {
    CMD_NOP: "NOP",
    CMD_LIST_SERVICES: "ListServices",
    CMD_LIST_IDENTITY: "ListIdentity",
    CMD_REGISTER_SESSION: "RegisterSession",
    CMD_UNREGISTER_SESSION: "UnRegisterSession",
    CMD_SEND_RR_DATA: "SendRRData",
    CMD_SEND_UNIT_DATA: "SendUnitData",
}

# CPF item type ids
ITEM_NULL = 0x0000
ITEM_LIST_IDENTITY = 0x000C
ITEM_CONNECTED_ADDRESS = 0x00A1
ITEM_CONNECTED_DATA = 0x00B1
ITEM_UNCONNECTED_DATA = 0x00B2
ITEM_SOCKADDR_O_T = 0x8000
ITEM_SOCKADDR_T_O = 0x8001
ITEM_SEQUENCED_ADDRESS = 0x8002

# CIP services
SVC_GET_ATTRIBUTES_ALL = 0x01
SVC_GET_ATTRIBUTE_SINGLE = 0x0E
SVC_SET_ATTRIBUTE_SINGLE = 0x10
SVC_FORWARD_CLOSE = 0x4E
SVC_FORWARD_OPEN = 0x54
SERVICE_NAMES = {
    SVC_GET_ATTRIBUTES_ALL: "Get_Attributes_All",
    SVC_GET_ATTRIBUTE_SINGLE: "Get_Attribute_Single",
    SVC_SET_ATTRIBUTE_SINGLE: "Set_Attribute_Single",
    SVC_FORWARD_CLOSE: "Forward_Close",
    SVC_FORWARD_OPEN: "Forward_Open",
}

CLASS_IDENTITY = 0x01
CLASS_ASSEMBLY = 0x04
CLASS_CONNECTION_MANAGER = 0x06

ENIP_TCP_PORT = 44818
ENIP_IO_PORT = 2222


class EnipError(RuntimeError):
    pass


@dataclass
class EncapHeader:
    command: int
    length: int
    session: int = 0
    status: int = 0
    context: bytes = b"\x00" * 8
    options: int = 0


def encap(command: int, data: bytes = b"", session: int = 0, context: bytes = b"\x00" * 8, status: int = 0) -> bytes:
    if len(context) != 8:
        raise ValueError("sender context is 8 bytes")
    return ENCAP_HEADER.pack(command, len(data), session, status, context, 0) + data


def parse_encap(buf: bytes) -> tuple[EncapHeader, bytes]:
    if len(buf) < ENCAP_LEN:
        raise EnipError(f"encapsulation header needs {ENCAP_LEN} bytes, got {len(buf)}")
    h = EncapHeader(*ENCAP_HEADER.unpack_from(buf))
    data = buf[ENCAP_LEN:ENCAP_LEN + h.length]
    if len(data) != h.length:
        raise EnipError(f"encapsulation length {h.length}, {len(data)} bytes present")
    return h, data


def register_session_request() -> bytes:
    return encap(CMD_REGISTER_SESSION, struct.pack("<HH", 1, 0))


# ------------------------------------------------------------------ CPF items
@dataclass
class CpfItem:
    type_id: int
    data: bytes = b""


def cpf(items: list[CpfItem]) -> bytes:
    out = struct.pack("<H", len(items))
    for it in items:
        out += struct.pack("<HH", it.type_id, len(it.data)) + it.data
    return out


def parse_cpf(buf: bytes) -> list[CpfItem]:
    if len(buf) < 2:
        raise EnipError("CPF needs an item count")
    (n,) = struct.unpack_from("<H", buf)
    off, items = 2, []
    for _ in range(n):
        if off + 4 > len(buf):
            raise EnipError("CPF item header truncated")
        t, ln = struct.unpack_from("<HH", buf, off)
        off += 4
        if off + ln > len(buf):
            raise EnipError(f"CPF item 0x{t:04X} length {ln} exceeds packet")
        items.append(CpfItem(t, bytes(buf[off:off + ln])))
        off += ln
    return items


def send_rr_data(session: int, mr_request: bytes, timeout: int = 0, context: bytes = b"\x00" * 8) -> bytes:
    """Unconnected explicit request (UCMM): null address + unconnected data item."""
    body = struct.pack("<IH", 0, timeout) + cpf([CpfItem(ITEM_NULL), CpfItem(ITEM_UNCONNECTED_DATA, mr_request)])
    return encap(CMD_SEND_RR_DATA, body, session=session, context=context)


def parse_send_rr_data(data: bytes) -> list[CpfItem]:
    if len(data) < 6:
        raise EnipError("SendRRData body too short")
    return parse_cpf(data[6:])


# ---------------------------------------------------------------- CIP / EPATH
def logical(kind: str, value: int) -> bytes:
    """Logical segment: kind in class/instance/attribute/conn_point; 8- or 16-bit format."""
    base = {"class": 0x20, "instance": 0x24, "conn_point": 0x2C, "attribute": 0x30}[kind]
    if value < 0x100:
        return bytes([base, value])
    if value < 0x10000:
        return bytes([base | 1, 0]) + struct.pack("<H", value)
    raise ValueError("32-bit logical segments not used here")


def epath(class_id: int, instance: int, attribute: int | None = None) -> bytes:
    p = logical("class", class_id) + logical("instance", instance)
    if attribute is not None:
        p += logical("attribute", attribute)
    return p


def parse_epath(path: bytes) -> list[tuple[str, int]]:
    names = {0x20: "class", 0x24: "instance", 0x2C: "conn_point", 0x30: "attribute"}
    out, i = [], 0
    while i < len(path):
        seg = path[i]
        kind = names.get(seg & 0xFC)
        if kind is None:
            if seg == 0x80:  # simple data segment (configuration data)
                n = path[i + 1] * 2
                out.append(("data", n))
                i += 2 + n
                continue
            raise EnipError(f"unsupported path segment 0x{seg:02X}")
        if seg & 3 == 0:
            out.append((kind, path[i + 1]))
            i += 2
        elif seg & 3 == 1:
            out.append((kind, struct.unpack_from("<H", path, i + 2)[0]))
            i += 4
        else:
            raise EnipError("32-bit logical segment")
    return out


def mr_request(service: int, path: bytes, data: bytes = b"") -> bytes:
    if len(path) % 2:
        raise ValueError("EPATH must be a whole number of 16-bit words")
    return bytes([service, len(path) // 2]) + path + data


@dataclass
class MrReply:
    service: int
    status: int
    ext_status: list[int]
    data: bytes

    @property
    def ok(self) -> bool:
        return self.status == 0


def parse_mr_reply(buf: bytes) -> MrReply:
    if len(buf) < 4:
        raise EnipError("message router reply too short")
    service, _, status, n_ext = struct.unpack_from("<BBBB", buf)
    if not service & 0x80:
        raise EnipError(f"not a reply: service 0x{service:02X}")
    ext = list(struct.unpack_from(f"<{n_ext}H", buf, 4))
    return MrReply(service & 0x7F, status, ext, bytes(buf[4 + 2 * n_ext:]))


# ------------------------------------------------- Forward Open / Forward Close
CONN_TYPE = {"null": 0, "multicast": 1, "p2p": 2}
PRIORITY = {"low": 0, "high": 1, "scheduled": 2, "urgent": 3}
TIMEOUT_MULTIPLIERS = [4, 8, 16, 32, 64, 128, 256, 512]


def net_params(size: int, conn_type: str = "p2p", priority: str = "scheduled", variable: bool = False,
               redundant_owner: bool = False) -> int:
    """16-bit network connection parameters of a (small) Forward Open."""
    if not 0 <= size <= 0x1FF:
        raise ValueError("connection size must fit 9 bits in a small Forward Open")
    return (redundant_owner << 15) | (CONN_TYPE[conn_type] << 13) | (PRIORITY[priority] << 10) | (variable << 9) | size


def parse_net_params(w: int) -> dict:
    inv_type = {v: k for k, v in CONN_TYPE.items()}
    inv_prio = {v: k for k, v in PRIORITY.items()}
    return {"redundant_owner": bool(w >> 15 & 1), "type": inv_type.get(w >> 13 & 3, "reserved"),
            "priority": inv_prio[w >> 10 & 3], "variable": bool(w >> 9 & 1), "size": w & 0x1FF}


@dataclass
class ForwardOpen:
    o_t_rpi_us: int
    t_o_rpi_us: int
    o_t_size: int  # bytes on the wire after the CPF item header: 2 seq + 4 run/idle + data
    t_o_size: int  # 2 seq + data (modeless)
    config_point: int
    o_t_point: int
    t_o_point: int
    t_o_conn_id: int
    conn_serial: int
    vendor_id: int = 0
    orig_serial: int = 0x1C17_0001
    timeout_multiplier: int = 16  # x RPI
    o_t_conn_id: int = 0  # chosen by the target
    o_t_type: str = "p2p"
    t_o_type: str = "p2p"
    priority_tick: int = 0x0A
    timeout_ticks: int = 0x0E
    transport: int = 0x01  # class 1, cyclic, client
    config_data: bytes = b""

    def path(self) -> bytes:
        """Application path: configuration instance, consumed (O->T) and produced
        (T->O) connection points, then the configuration data segment if any."""
        p = (logical("class", CLASS_ASSEMBLY) + logical("instance", self.config_point)
             + logical("conn_point", self.o_t_point) + logical("conn_point", self.t_o_point))
        if self.config_data:
            if len(self.config_data) % 2:
                raise ValueError("configuration data must be whole words")
            p += bytes([0x80, len(self.config_data) // 2]) + self.config_data
        return p

    def encode(self) -> bytes:
        """Message router request: Forward Open to Connection Manager instance 1."""
        mult = TIMEOUT_MULTIPLIERS.index(self.timeout_multiplier)
        path = self.path()
        body = struct.pack(
            "<BBIIHHIB3sIHIHBB",
            self.priority_tick, self.timeout_ticks,
            self.o_t_conn_id, self.t_o_conn_id,
            self.conn_serial, self.vendor_id, self.orig_serial,
            mult, b"\x00\x00\x00",
            self.o_t_rpi_us, net_params(self.o_t_size, self.o_t_type),
            self.t_o_rpi_us, net_params(self.t_o_size, self.t_o_type),
            self.transport, len(path) // 2,
        ) + path
        return mr_request(SVC_FORWARD_OPEN, epath(CLASS_CONNECTION_MANAGER, 1), body)


FO_FIXED = struct.Struct("<BBIIHHIB3sIHIHBB")


def parse_forward_open_request(mr: bytes) -> dict:
    """Decode a Forward Open message router request (for the pcap decoder and tests)."""
    service, words = mr[0], mr[1]
    if service != SVC_FORWARD_OPEN:
        raise EnipError("not a Forward Open")
    body = mr[2 + 2 * words:]
    f = FO_FIXED.unpack_from(body)
    path = body[FO_FIXED.size:FO_FIXED.size + 2 * f[14]]
    return {
        "priority_tick": f[0], "timeout_ticks": f[1], "o_t_conn_id": f[2], "t_o_conn_id": f[3],
        "conn_serial": f[4], "vendor_id": f[5], "orig_serial": f[6],
        "timeout_multiplier": TIMEOUT_MULTIPLIERS[f[7]],
        "o_t_rpi_us": f[9], "o_t_params": parse_net_params(f[10]),
        "t_o_rpi_us": f[11], "t_o_params": parse_net_params(f[12]),
        "transport": f[13], "path": parse_epath(path),
    }


@dataclass
class ForwardOpenReply:
    ok: bool
    status: int
    ext_status: list[int]
    o_t_conn_id: int = 0
    t_o_conn_id: int = 0
    conn_serial: int = 0
    o_t_api_us: int = 0
    t_o_api_us: int = 0
    extra_items: list[CpfItem] = field(default_factory=list)


def parse_forward_open_reply(r: MrReply) -> ForwardOpenReply:
    if r.service != SVC_FORWARD_OPEN:
        raise EnipError(f"expected a Forward Open reply, got service 0x{r.service:02X}")
    if not r.ok:
        return ForwardOpenReply(False, r.status, r.ext_status)
    o_t, t_o, serial, _vendor, _orig, o_t_api, t_o_api = struct.unpack_from("<IIHHIII", r.data)
    return ForwardOpenReply(True, 0, [], o_t, t_o, serial, o_t_api, t_o_api)


def forward_close(conn_serial: int, vendor_id: int, orig_serial: int, conn_path: bytes,
                  priority_tick: int = 0x0A, timeout_ticks: int = 0x0E) -> bytes:
    body = struct.pack("<BBHHIBB", priority_tick, timeout_ticks, conn_serial, vendor_id, orig_serial,
                       len(conn_path) // 2, 0) + conn_path
    return mr_request(SVC_FORWARD_CLOSE, epath(CLASS_CONNECTION_MANAGER, 1), body)


# General / extended status texts used in logs and the FAT report
GENERAL_STATUS = {0x00: "success", 0x01: "connection failure", 0x05: "path destination unknown",
                  0x08: "service not supported", 0x0E: "attribute not settable", 0x13: "not enough data",
                  0x14: "attribute not supported", 0x15: "too much data", 0x16: "object does not exist"}
EXT_STATUS = {0x0100: "connection in use or duplicate Forward Open", 0x0106: "ownership conflict",
              0x0107: "target connection not found", 0x0109: "invalid connection size",
              0x0111: "invalid RPI", 0x0113: "out of connections", 0x0114: "vendor id or product code mismatch",
              0x0117: "invalid producing/consuming application path", 0x0119: "non-listen only connection not opened",
              0x0127: "invalid O->T network connection size", 0x0128: "invalid T->O network connection size", 0x012F: "inconsistent application path combination",
              0x0203: "connection timed out", 0x0204: "unconnected request timed out",
              0x0315: "invalid segment in connection path", 0x0316: "invalid connection path"}


def status_text(status: int, ext: list[int] | None = None) -> str:
    s = f"0x{status:02X} {GENERAL_STATUS.get(status, '?')}"
    ext = list(ext or [])
    if ext:
        s += f", ext 0x{ext[0]:04X} {EXT_STATUS.get(ext[0], '?')}"
        if ext[0] in (0x0127, 0x0128) and len(ext) > 1:
            s += f" (target expects {ext[1]} bytes)"  # size errors carry the expected size
        else:
            s += "".join(f", 0x{e:04X}" for e in ext[1:])
    return s


# ------------------------------------------------------- Class 1 implicit I/O
@dataclass
class IoPacket:
    conn_id: int
    encap_seq: int
    cip_seq: int
    run_idle: int | None
    data: bytes


def io_packet(conn_id: int, encap_seq: int, cip_seq: int, data: bytes, run_idle: int | None = 1) -> bytes:
    """UDP payload of one Class 1 I/O datagram (CPF only, no encapsulation header)."""
    payload = struct.pack("<H", cip_seq & 0xFFFF)
    if run_idle is not None:
        payload += struct.pack("<I", run_idle)
    payload += data
    return cpf([CpfItem(ITEM_SEQUENCED_ADDRESS, struct.pack("<II", conn_id, encap_seq & 0xFFFFFFFF)),
                CpfItem(ITEM_CONNECTED_DATA, payload)])


def parse_io_packet(buf: bytes, run_idle_header: bool) -> IoPacket:
    items = parse_cpf(buf)
    if len(items) < 2 or items[0].type_id != ITEM_SEQUENCED_ADDRESS or items[1].type_id != ITEM_CONNECTED_DATA:
        raise EnipError("not a Class 1 I/O packet (sequenced address + connected data)")
    conn_id, seq = struct.unpack("<II", items[0].data)
    d = items[1].data
    (cip_seq,) = struct.unpack_from("<H", d)
    if run_idle_header:
        (ri,) = struct.unpack_from("<I", d, 2)
        return IoPacket(conn_id, seq, cip_seq, ri, d[6:])
    return IoPacket(conn_id, seq, cip_seq, None, d[2:])


def seq_gap(prev: int, cur: int, bits: int = 32) -> int:
    """Packets missing between two sequence numbers (modulo 2**bits); 0 = consecutive."""
    return ((cur - prev) % (1 << bits)) - 1


# --------------------------------------------------------------- ListIdentity
@dataclass
class Identity:
    vendor_id: int
    device_type: int
    product_code: int
    revision: str
    status: int
    serial: int
    product_name: str
    state: int | None = None
    address: str = ""


def parse_identity_attrs(d: bytes) -> Identity:
    """Identity object instance 1 attributes 1..7 (Get_Attributes_All reply data)."""
    vendor, dtype, pcode, major, minor, status, serial = struct.unpack_from("<HHHBBHI", d)
    n = d[14]
    name = d[15:15 + n].decode("ascii", "replace")
    return Identity(vendor, dtype, pcode, f"{major}.{minor}", status, serial, name)


def parse_list_identity(data: bytes) -> Identity:
    items = parse_cpf(data)
    it = next((i for i in items if i.type_id == ITEM_LIST_IDENTITY), None)
    if it is None:
        raise EnipError("no identity item")
    d = it.data
    # protocol version (LE), then a sockaddr_in in network byte order
    port = struct.unpack_from(">H", d, 4)[0]
    ident = parse_identity_attrs(d[18:])
    ident.address = ".".join(str(x) for x in d[6:10]) + f":{port}"
    tail = 18 + 15 + len(ident.product_name)
    ident.state = d[tail] if tail < len(d) else None
    return ident
