import struct

import pytest

from cell import iomap
from cell.dnp3 import codec
from cell.dnp3.master import name_points


def test_crc_known_vector():
    # link header of a frame header, dest 1, src 1024 (widely used DNP3 example): CRC = 0x21E9 (bytes E9 21)
    assert codec.crc16(bytes.fromhex("056405c001000004")) == 0x21E9


def test_link_roundtrip_with_multiple_blocks():
    data = bytes(range(40))
    raw = codec.encode_link(codec.master_control(codec.LFC_UNCONFIRMED_DATA), 10, 1, data)
    assert len(raw) == codec.frame_length(raw[:10]) == 10 + 40 + 2 * 3
    f = codec.decode_link(raw)
    assert (f.dest, f.src, f.data, f.dir, f.prm, f.func) == (10, 1, data, True, True, 4)


def test_corrupted_block_rejected():
    raw = bytearray(codec.encode_link(0xC4, 10, 1, b"\x01\x02\x03"))
    raw[11] ^= 0xFF
    with pytest.raises(codec.FrameError):
        codec.decode_link(bytes(raw))


def test_transport_segmentation_and_reassembly():
    apdu = bytes(range(256)) * 2
    segs = codec.transport_segments(apdu, 62)
    assert len(segs) == 3 and segs[0][0] & 0x40 and segs[-1][0] & 0x80
    assert [s[0] & 0x3F for s in segs] == [62, 63, 0]
    ra = codec.Reassembler()
    outs = [ra.add(s) for s in segs]
    assert outs[:2] == [None, None] and outs[2] == apdu


def test_read_request_bytes():
    assert codec.read_request(3, [(1, 0), (30, 0)]) == bytes([0xC3, 0x01, 1, 0, 6, 30, 0, 6])


def build_response() -> bytes:
    apdu = bytearray([0xC2, 0x81, 0x80, 0x00])  # FIR|FIN seq 2, IIN1.7 restart
    apdu += bytes([1, 2, 0x00, 0, 2]) + bytes([0x81, 0x01, 0x81])          # g1v2 0..2
    apdu += bytes([10, 2, 0x00, 0, 1]) + bytes([0x01, 0x81])               # g10v2 0..1
    apdu += bytes([30, 1, 0x01]) + struct.pack("<HH", 0, 1) + struct.pack("<Bi", 1, 500) + struct.pack("<Bi", 1, -3)
    apdu += bytes([40, 2, 0x00, 0, 0]) + struct.pack("<Bh", 1, 42)
    apdu += bytes([1, 1, 0x00, 0, 9]) + bytes([0b00000101, 0b10])          # g1v1 packed 0..9
    return bytes(apdu)


def test_parse_static_response():
    r = codec.parse_response(build_response())
    assert r.seq == 2 and r.device_restart and r.iin_errors == 0
    vals = {(p.group, p.index): p.value for p in r.points}
    assert vals[(1, 0)] is True and vals[(1, 1)] is False
    assert vals[(30, 0)] == 500 and vals[(30, 1)] == -3 and vals[(40, 0)] == 42
    packed = [p.value for p in r.points if p.variation == 1 and p.group == 1]
    assert packed == [True, False, True, False, False, False, False, False, False, True]


def test_unsupported_object_rejected():
    with pytest.raises(codec.FrameError):
        codec.parse_response(bytes([0xC0, 0x81, 0, 0, 20, 1, 0x00, 0, 0, 1, 0, 0, 0, 0]))


def test_points_named_from_iomap():
    apdu = bytearray([0xC0, 0x81, 0, 0])
    apdu += bytes([1, 2, 0x00, 0, 16]) + bytes([0x81] + [0x01] * 15 + [0x81])
    apdu += bytes([40, 2, 0x00, 0, 1]) + struct.pack("<BhBh", 1, 2, 1, 17)
    named = name_points(codec.parse_response(bytes(apdu)))
    assert named["binary_input"]["estop_ok"] is True and named["binary_input"]["rb_gripper"] is True
    assert named["analog_output_status"] == {"state": 2, "good": 17}
    assert len(iomap.dnp3_points()["binary_input"]) == 12
