"""Modbus TCP allow-list gateway (deep packet inspection proxy) for the
ops (L3) -> control (L2) conduit.

Every request frame is parsed (MBAP header + PDU) and checked against a
per-client policy (config/modbus_allowlist.yaml): client identity by source
IP (resolved from host names), unit id, function code and register range.
Allowed requests are forwarded to the PLC and the response relayed back;
denied requests get a Modbus exception response (01 illegal function or
02 illegal data address) and never reach the PLC. Malformed frames close the
connection. Denials, writes and connection events go to the hash-chained
audit log.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import socket
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from cell.security.audit import AuditLog

log = logging.getLogger("modbus_gw")

READ_FCS = {1, 2, 3, 4}
WRITE_SINGLE_FCS = {5, 6}
WRITE_MULTI_FCS = {15, 16}
KNOWN_FCS = READ_FCS | WRITE_SINGLE_FCS | WRITE_MULTI_FCS
EXC_ILLEGAL_FUNCTION = 0x01
EXC_ILLEGAL_ADDRESS = 0x02
MAX_PDU = 253


class FrameError(ValueError):
    pass


@dataclass
class Request:
    tid: int
    unit: int
    fc: int
    address: int | None
    count: int | None
    values: list[int] | None
    raw: bytes

    @property
    def is_write(self) -> bool:
        return self.fc in WRITE_SINGLE_FCS | WRITE_MULTI_FCS


def parse_request(frame: bytes) -> Request:
    """Parse one Modbus TCP request frame (MBAP + PDU)."""
    if len(frame) < 8:
        raise FrameError("frame too short")
    tid, proto, length, unit = struct.unpack(">HHHB", frame[:7])
    if proto != 0:
        raise FrameError("protocol id is not 0")
    pdu = frame[7:]
    if length != len(pdu) + 1 or len(pdu) > MAX_PDU or len(pdu) < 1:
        raise FrameError("length field does not match")
    fc = pdu[0]
    address = count = None
    values = None
    if fc in READ_FCS:
        if len(pdu) != 5:
            raise FrameError("bad read PDU length")
        address, count = struct.unpack(">HH", pdu[1:5])
        limit = 2000 if fc in (1, 2) else 125
        if not 1 <= count <= limit:
            raise FrameError("bad quantity")
    elif fc in WRITE_SINGLE_FCS:
        if len(pdu) != 5:
            raise FrameError("bad write-single PDU length")
        address, val = struct.unpack(">HH", pdu[1:5])
        count = 1
        values = [val]
    elif fc in WRITE_MULTI_FCS:
        if len(pdu) < 6:
            raise FrameError("bad write-multiple PDU length")
        address, count, nbytes = struct.unpack(">HHB", pdu[1:6])
        data = pdu[6:]
        if len(data) != nbytes:
            raise FrameError("byte count does not match")
        if fc == 16:
            if nbytes != 2 * count or not 1 <= count <= 123:
                raise FrameError("bad register count")
            values = list(struct.unpack(f">{count}H", data))
        else:
            if nbytes != (count + 7) // 8 or not 1 <= count <= 1968:
                raise FrameError("bad coil count")
            values = [(data[i // 8] >> (i % 8)) & 1 for i in range(count)]
    return Request(tid, unit, fc, address, count, values, frame)


def exception_response(req: Request, code: int) -> bytes:
    return struct.pack(">HHHBBB", req.tid, 0, 3, req.unit, (req.fc | 0x80) & 0xFF, code)


@dataclass
class Rule:
    fcs: set[int]
    start: int
    end: int  # inclusive

    def covers(self, req: Request) -> bool:
        return req.address is not None and req.count is not None and \
            self.start <= req.address and req.address + req.count - 1 <= self.end


@dataclass
class ClientPolicy:
    name: str
    hosts: list[str]
    rules: list[Rule]
    max_writes_per_s: float = 20.0
    ips: set[str] = field(default_factory=set)


@dataclass
class Decision:
    allowed: bool
    reason: str
    exc: int | None = None


class Policy:
    def __init__(self, doc: dict):
        self.unit = int(doc.get("unit", 1))
        self.clients = [
            ClientPolicy(
                c["name"],
                list(c.get("hosts", [])),
                [Rule(set(r["fc"]), int(r["start"]), int(r["end"])) for r in c.get("rules", [])],
                float(c.get("max_writes_per_s", 20.0)),
                set(c.get("ips", [])),
            )
            for c in doc.get("clients", [])
        ]
        self._resolved_at = 0.0

    @classmethod
    def load(cls, path: Path | str) -> Policy:
        return cls(yaml.safe_load(Path(path).read_text()))

    def resolve(self, force: bool = False) -> None:
        """(Re)resolve client host names to IPs; containers come and go."""
        if not force and time.monotonic() - self._resolved_at < 5.0:
            return
        for c in self.clients:
            for h in c.hosts:
                try:
                    for info in socket.getaddrinfo(h, None, socket.AF_INET):
                        c.ips.add(info[4][0])
                except OSError:
                    pass
        self._resolved_at = time.monotonic()

    def client_for(self, ip: str) -> ClientPolicy | None:
        for c in self.clients:
            if ip in c.ips:
                return c
        self.resolve()
        for c in self.clients:
            if ip in c.ips:
                return c
        return None

    def check(self, client: ClientPolicy | None, req: Request) -> Decision:
        if client is None:
            return Decision(False, "unknown client", EXC_ILLEGAL_FUNCTION)
        if req.unit not in (self.unit, 255):
            return Decision(False, f"unit {req.unit} not allowed", EXC_ILLEGAL_ADDRESS)
        if req.fc not in KNOWN_FCS:
            return Decision(False, f"function code {req.fc} not allowed", EXC_ILLEGAL_FUNCTION)
        fc_rules = [r for r in client.rules if req.fc in r.fcs]
        if not fc_rules:
            return Decision(False, f"function code {req.fc} not allowed for {client.name}", EXC_ILLEGAL_FUNCTION)
        if not any(r.covers(req) for r in fc_rules):
            return Decision(False, f"address {req.address}+{req.count} outside allow-list", EXC_ILLEGAL_ADDRESS)
        return Decision(True, "allow-list match")


async def read_frame(reader: asyncio.StreamReader) -> bytes:
    head = await reader.readexactly(7)
    length = struct.unpack(">H", head[4:6])[0]
    if length < 2 or length > MAX_PDU + 1:
        raise FrameError("bad MBAP length")
    return head + await reader.readexactly(length - 1)


class Gateway:
    def __init__(self, policy: Policy, upstream: tuple[str, int], audit: AuditLog):
        self.policy = policy
        self.upstream = upstream
        self.audit = audit
        self.stats = {"allowed": 0, "denied": 0, "malformed": 0, "connections": 0}

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")[0]
        client = self.policy.client_for(peer)
        name = client.name if client else "unknown"
        self.stats["connections"] += 1
        self.audit.write("connect", client_ip=peer, client=name)
        up_r = up_w = None
        write_times: list[float] = []
        try:
            while True:
                try:
                    frame = await read_frame(reader)
                    req = parse_request(frame)
                except asyncio.IncompleteReadError:
                    break
                except FrameError as e:
                    self.stats["malformed"] += 1
                    self.audit.write("malformed", client_ip=peer, client=name, reason=str(e))
                    break
                dec = self.policy.check(client, req)
                if dec.allowed and req.is_write and client is not None:
                    now = time.monotonic()
                    write_times = [t for t in write_times if now - t < 1.0] + [now]
                    if len(write_times) > client.max_writes_per_s:
                        dec = Decision(False, "write rate limit", EXC_ILLEGAL_FUNCTION)
                if not dec.allowed:
                    self.stats["denied"] += 1
                    self.audit.write("deny", client_ip=peer, client=name, unit=req.unit, fc=req.fc,
                                     address=req.address, count=req.count, values=req.values, reason=dec.reason)
                    writer.write(exception_response(req, dec.exc or EXC_ILLEGAL_FUNCTION))
                    await writer.drain()
                    continue
                if up_w is None:
                    up_r, up_w = await asyncio.wait_for(asyncio.open_connection(*self.upstream), 3.0)
                up_w.write(frame)
                await up_w.drain()
                resp = await asyncio.wait_for(read_frame(up_r), 3.0)
                self.stats["allowed"] += 1
                if req.is_write:
                    self.audit.write("write", client_ip=peer, client=name, unit=req.unit, fc=req.fc,
                                     address=req.address, count=req.count, values=req.values,
                                     result="exception" if resp[7] & 0x80 else "ok")
                writer.write(resp)
                await writer.drain()
        except (OSError, TimeoutError, asyncio.TimeoutError, asyncio.IncompleteReadError) as e:
            self.audit.write("error", client_ip=peer, client=name, reason=type(e).__name__)
        finally:
            for w in (writer, up_w):
                if w is not None:
                    w.close()
            self.audit.write("disconnect", client_ip=peer, client=name)


async def serve(args: argparse.Namespace) -> None:
    policy = Policy.load(args.policy)
    policy.resolve(force=True)
    host, port = args.upstream.rsplit(":", 1)
    gw = Gateway(policy, (host, int(port)), AuditLog(args.audit))
    server = await asyncio.start_server(gw.handle, "0.0.0.0", args.listen_port)
    log.info("modbus gateway :%d -> %s, clients %s", args.listen_port, args.upstream,
             {c.name: sorted(c.ips) for c in policy.clients})
    async with server:
        await server.serve_forever()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--listen-port", type=int, default=5020)
    ap.add_argument("--upstream", default="plc:502")
    ap.add_argument("--policy", default="config/modbus_allowlist.yaml")
    ap.add_argument("--audit", default="/audit/gw_audit.jsonl")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    asyncio.run(serve(args))


if __name__ == "__main__":
    main()
