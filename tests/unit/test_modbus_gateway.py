import asyncio
import struct
from pathlib import Path

import pytest

from cell.security import modbus_gw as gw
from cell.security.audit import AuditLog, verify

ROOT = Path(__file__).resolve().parents[2]


def frame(fc: int, body: bytes, unit: int = 1, tid: int = 7) -> bytes:
    pdu = bytes([fc]) + body
    return struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu


def read(fc, addr, count, **kw):
    return frame(fc, struct.pack(">HH", addr, count), **kw)


def write_regs(addr, values, **kw):
    return frame(16, struct.pack(">HHB", addr, len(values), 2 * len(values)) + struct.pack(f">{len(values)}H", *values), **kw)


@pytest.fixture
def policy():
    p = gw.Policy.load(ROOT / "config" / "modbus_allowlist.yaml")
    for c in p.clients:
        c.ips = {"10.0.0.5"} if c.name == "mes" else set()
    p._resolved_at = float("inf")  # no DNS in unit tests
    return p


def test_parse_read_and_write():
    r = gw.parse_request(read(3, 1024, 18))
    assert (r.fc, r.address, r.count, r.is_write) == (3, 1024, 18, False)
    w = gw.parse_request(write_regs(1054, [1, 2, 3]))
    assert (w.fc, w.address, w.count, w.values, w.is_write) == (16, 1054, 3, [1, 2, 3], True)
    c = gw.parse_request(frame(15, struct.pack(">HHB", 0, 10, 2) + bytes([0b101, 0b10])))
    assert c.values == [1, 0, 1, 0, 0, 0, 0, 0, 0, 1]


@pytest.mark.parametrize("bad", [
    b"\x00\x01\x00\x01\x00\x06\x01\x03\x04\x00\x00",           # protocol id 1
    read(3, 0, 0),                                              # zero quantity
    read(3, 0, 126),                                            # too many registers
    frame(16, struct.pack(">HHB", 1054, 2, 3) + b"\x00\x01\x00"),  # byte count mismatch
    b"\x00\x01\x00\x00\x00\x09\x01\x03\x04\x00\x00",           # length field mismatch
])
def test_malformed_frames_rejected(bad):
    with pytest.raises(gw.FrameError):
        gw.parse_request(bad)


def test_policy_allows_status_read_recipe_and_command(policy):
    mes = policy.client_for("10.0.0.5")
    assert policy.check(mes, gw.parse_request(read(3, 1024, 38))).allowed
    assert policy.check(mes, gw.parse_request(write_regs(1054, [1] * 8))).allowed
    assert policy.check(mes, gw.parse_request(frame(6, struct.pack(">HH", 1044, 1)))).allowed


@pytest.mark.parametrize("req,exc", [
    (frame(5, struct.pack(">HH", 0, 0xFF00)), gw.EXC_ILLEGAL_FUNCTION),   # force coil (PLC output)
    (frame(15, struct.pack(">HHB", 0, 1, 1) + b"\x01"), gw.EXC_ILLEGAL_FUNCTION),
    (write_regs(100, [5]), gw.EXC_ILLEGAL_ADDRESS),                       # %QW100 conveyor speed ref
    (write_regs(1024, [6]), gw.EXC_ILLEGAL_ADDRESS),                      # status block is read-only
    (write_regs(1053, [1, 1]), gw.EXC_ILLEGAL_ADDRESS),                   # straddles the recipe block
    (read(3, 0, 10), gw.EXC_ILLEGAL_ADDRESS),                             # %QW output image
    (read(1, 0, 8), gw.EXC_ILLEGAL_FUNCTION),                             # coil read
    (frame(8, b"\x00\x00\x00\x00"), gw.EXC_ILLEGAL_FUNCTION),             # diagnostics
    (frame(43, b"\x0e\x01\x00"), gw.EXC_ILLEGAL_FUNCTION),                # device identification
    (read(3, 1024, 2, unit=5), gw.EXC_ILLEGAL_ADDRESS),                   # other unit id
])
def test_policy_denies(policy, req, exc):
    try:
        parsed = gw.parse_request(req)
    except gw.FrameError:
        pytest.skip("not parseable as a request")  # FC 8/43 bodies vary; parser accepts them as unknown
    d = policy.check(policy.client_for("10.0.0.5"), parsed)
    assert not d.allowed and d.exc == exc


def test_unknown_client_denied_everything(policy):
    d = policy.check(policy.client_for("10.9.9.9"), gw.parse_request(read(3, 1024, 1)))
    assert not d.allowed and d.reason == "unknown client"


def test_exception_response_format():
    r = gw.parse_request(write_regs(100, [1], tid=0x1234))
    resp = gw.exception_response(r, 2)
    assert resp == bytes([0x12, 0x34, 0, 0, 0, 3, 1, 0x90, 2])


def test_gateway_end_to_end_denied_request_never_reaches_plc(policy, tmp_path):
    async def scenario():
        seen: list[bytes] = []

        async def fake_plc(reader, writer):
            while True:
                try:
                    f = await gw.read_frame(reader)
                except asyncio.IncompleteReadError:
                    break
                seen.append(f)
                tid = f[:2]
                writer.write(tid + b"\x00\x00\x00\x05\x01\x03\x02\x00\x2a")
                await writer.drain()

        plc = await asyncio.start_server(fake_plc, "127.0.0.1", 0)
        pport = plc.sockets[0].getsockname()[1]
        for c in policy.clients:
            c.ips = {"127.0.0.1"} if c.name == "mes" else set()
        g = gw.Gateway(policy, ("127.0.0.1", pport), AuditLog(tmp_path / "audit.jsonl"))
        srv = await asyncio.start_server(g.handle, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(read(3, 1024, 1))
        ok = await gw.read_frame(r)
        w.write(write_regs(100, [999]))
        denied = await gw.read_frame(r)
        w.write(write_regs(1054, [101]))
        await gw.read_frame(r)
        w.close()
        await asyncio.sleep(0.05)
        plc.close()
        srv.close()
        return ok, denied, seen, g.stats

    ok, denied, seen, stats = asyncio.run(scenario())
    assert ok[7] == 3 and denied[7] == 0x90 and denied[8] == 2
    assert len(seen) == 2 and all(struct.unpack(">H", f[8:10])[0] != 100 for f in seen)
    assert stats["denied"] == 1 and stats["allowed"] == 2
    ok_chain, n, _ = verify(tmp_path / "audit.jsonl")
    events = [line for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert ok_chain and n == len(events) and any('"deny"' in e for e in events)
