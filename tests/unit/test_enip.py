"""EtherNet/IP codec, drive assembly map and pcap decoder (no network, no Docker)."""

import re
import struct
from pathlib import Path

import pytest

from cell import iomap
from cell.enip import codec as c
from cell.enip import drive as d
from cell.enip import pcap
from cell.plant.model import PlantModel

ROOT = Path(__file__).resolve().parents[2]
C_SRC = (ROOT / "enip" / "conveyor_drive.c").read_text()
ST = (ROOT / "plc" / "st" / "10_prg_pick_cell.st").read_text()


# ------------------------------------------------------------ encapsulation
def test_register_session_bytes():
    # command 0x0065, length 4, session 0, status 0, context 0, options 0; protocol version 1, flags 0
    want = bytes.fromhex("6500 0400 00000000 00000000 0000000000000000 00000000 0100 0000".replace(" ", ""))
    assert c.register_session_request() == want


def test_encap_roundtrip_and_truncation():
    msg = c.encap(c.CMD_SEND_RR_DATA, b"\x01\x02\x03", session=0x11223344, context=b"ctx12345")
    h, data = c.parse_encap(msg)
    assert (h.command, h.length, h.session, h.context, data) == (0x6F, 3, 0x11223344, b"ctx12345", b"\x01\x02\x03")
    assert msg[4:8] == bytes.fromhex("44332211")  # little endian session handle
    with pytest.raises(c.EnipError):
        c.parse_encap(msg[:-1])
    with pytest.raises(c.EnipError):
        c.parse_encap(msg[:10])


def test_cpf_items_roundtrip_and_bounds():
    items = [c.CpfItem(c.ITEM_NULL), c.CpfItem(c.ITEM_UNCONNECTED_DATA, b"\x0e\x03\x20\x01\x24\x01\x30\x07")]
    raw = c.cpf(items)
    assert raw[:2] == b"\x02\x00" and raw[2:6] == b"\x00\x00\x00\x00" and raw[6:10] == b"\xb2\x00\x08\x00"
    assert c.parse_cpf(raw) == items
    with pytest.raises(c.EnipError):
        c.parse_cpf(raw[:-1])


def test_send_rr_data_wraps_a_ucmm_request():
    mr = c.mr_request(c.SVC_GET_ATTRIBUTE_SINGLE, c.epath(1, 1, 7))
    assert mr == bytes([0x0E, 3, 0x20, 0x01, 0x24, 0x01, 0x30, 0x07])
    h, data = c.parse_encap(c.send_rr_data(5, mr))
    assert h.command == c.CMD_SEND_RR_DATA and data[:6] == b"\x00" * 6  # interface handle 0, timeout 0
    items = c.parse_send_rr_data(data)
    assert [i.type_id for i in items] == [c.ITEM_NULL, c.ITEM_UNCONNECTED_DATA] and items[1].data == mr


def test_epath_8_and_16_bit_segments():
    assert c.epath(c.CLASS_CONNECTION_MANAGER, 1) == bytes([0x20, 0x06, 0x24, 0x01])
    assert c.logical("instance", 0x2C1) == bytes([0x25, 0x00, 0xC1, 0x02])
    assert c.parse_epath(c.logical("class", 4) + c.logical("instance", 0x2C1) + c.logical("conn_point", 150)) == [
        ("class", 4), ("instance", 0x2C1), ("conn_point", 150)]


def test_mr_reply_with_extended_status():
    r = c.parse_mr_reply(bytes([0xD4, 0, 0x01, 1, 0x15, 0x03]) + b"\xaa")
    assert (r.service, r.status, r.ext_status, r.data, r.ok) == (0x54, 1, [0x0315], b"\xaa", False)
    assert "invalid segment in connection path" in c.status_text(r.status, r.ext_status)
    assert c.status_text(1, [0x0128, 14]).endswith("invalid T->O network connection size (target expects 14 bytes)")
    with pytest.raises(c.EnipError):
        c.parse_mr_reply(bytes([0x54, 0, 0, 0]))  # a request, not a reply


# -------------------------------------------------------------- Forward Open
def _fo(**kw):
    base = dict(o_t_rpi_us=10000, t_o_rpi_us=10000, o_t_size=d.O_T_CONN_SIZE, t_o_size=d.T_O_CONN_SIZE,
                config_point=d.ASM_CONFIG, o_t_point=d.ASM_COMMAND, t_o_point=d.ASM_STATUS,
                t_o_conn_id=0x12345678, conn_serial=0x0102, vendor_id=0, orig_serial=0xA1B2C3D4,
                timeout_multiplier=16)
    base.update(kw)
    return c.ForwardOpen(**base)


def test_network_connection_parameters_word():
    # point-to-point (2 << 13), scheduled priority (2 << 10), fixed size, 14 bytes
    assert c.net_params(14) == 0x480E
    assert c.net_params(14, "multicast", "high", variable=True) == (1 << 13) | (1 << 10) | (1 << 9) | 14
    assert c.parse_net_params(0x480E) == {"redundant_owner": False, "type": "p2p", "priority": "scheduled",
                                          "variable": False, "size": 14}
    with pytest.raises(ValueError):
        c.net_params(600)


def test_forward_open_request_fields_at_their_offsets():
    mr = _fo().encode()
    assert mr[:6] == bytes([0x54, 0x02, 0x20, 0x06, 0x24, 0x01])  # to Connection Manager instance 1
    b = mr[6:]
    assert b[0:2] == bytes([0x0A, 0x0E])  # priority/time tick, timeout ticks
    assert struct.unpack_from("<II", b, 2) == (0, 0x12345678)  # O->T id (target picks), T->O id
    assert struct.unpack_from("<HHI", b, 10) == (0x0102, 0, 0xA1B2C3D4)  # serial, vendor, originator serial
    assert b[18] == 2 and b[19:22] == b"\x00\x00\x00"  # timeout multiplier code 2 = x16
    assert struct.unpack_from("<IHIH", b, 22) == (10000, 0x480E, 10000, 0x480E)
    assert b[34] == 0x01  # transport class 1, cyclic, client
    assert b[35] == 4 and b[36:44] == bytes([0x20, 0x04, 0x24, 151, 0x2C, 150, 0x2C, 100])
    assert len(b) == 44


def test_forward_open_with_config_data_puts_the_data_segment_last():
    fo = _fo(config_data=d.config_data(10000, 1000))
    p = fo.path()
    assert p[-6:-4] == bytes([0x80, 2]) and p[-4:] == struct.pack("<HH", 1000, 1000)
    parsed = c.parse_forward_open_request(fo.encode())
    assert parsed["path"][-1] == ("data", 4)
    assert parsed["o_t_params"]["size"] == 14 and parsed["timeout_multiplier"] == 16
    assert parsed["t_o_conn_id"] == 0x12345678 and parsed["o_t_rpi_us"] == 10000


def test_forward_open_reply_success_and_failure():
    ok = c.MrReply(c.SVC_FORWARD_OPEN, 0, [], struct.pack("<IIHHIIIBB", 0xAABB0001, 0x12345678, 0x0102, 0,
                                                         0xA1B2C3D4, 10000, 9000, 0, 0))
    r = c.parse_forward_open_reply(ok)
    assert r.ok and (r.o_t_conn_id, r.t_o_conn_id, r.o_t_api_us, r.t_o_api_us) == (0xAABB0001, 0x12345678, 10000, 9000)
    bad = c.parse_forward_open_reply(c.MrReply(c.SVC_FORWARD_OPEN, 1, [0x0106], b""))
    assert not bad.ok and bad.ext_status == [0x0106]
    with pytest.raises(c.EnipError):
        c.parse_forward_open_reply(c.MrReply(c.SVC_FORWARD_CLOSE, 0, [], b""))


def test_forward_close_uses_the_same_triad_and_path():
    fo = _fo()
    mr = c.forward_close(fo.conn_serial, fo.vendor_id, fo.orig_serial, fo.path())
    assert mr[0] == 0x4E
    body = mr[6:]
    assert struct.unpack_from("<HHI", body, 2) == (0x0102, 0, 0xA1B2C3D4)
    assert body[10] == 4 and body[11] == 0 and body[12:] == fo.path()


# ------------------------------------------------------------- Class 1 I/O
def test_o_t_io_packet_bytes():
    cmd = d.DriveCommand(d.CW_RUN, 500, 7).pack()
    raw = c.io_packet(0xAABB0001, 5, 6, cmd, run_idle=1)
    assert raw[:2] == b"\x02\x00"
    assert raw[2:6] == b"\x02\x80\x08\x00" and struct.unpack_from("<II", raw, 6) == (0xAABB0001, 5)
    assert raw[14:18] == b"\xb1\x00\x0e\x00"  # connected data, 14 bytes = O->T connection size
    assert raw[18:20] == b"\x06\x00" and raw[20:24] == b"\x01\x00\x00\x00" and raw[24:] == cmd
    p = c.parse_io_packet(raw, run_idle_header=True)
    assert (p.conn_id, p.encap_seq, p.cip_seq, p.run_idle, p.data) == (0xAABB0001, 5, 6, 1, cmd)


def test_t_o_io_packet_is_modeless():
    sts = d.DriveStatus(d.ST_READY | d.ST_RUNNING, 480, 9, 7, 0, 100).pack()
    raw = c.io_packet(0x12345678, 1, 1, sts, run_idle=None)
    assert struct.unpack_from("<H", raw, 16)[0] == d.T_O_CONN_SIZE
    p = c.parse_io_packet(raw, run_idle_header=False)
    assert p.run_idle is None and d.DriveStatus.unpack(p.data).speed_act == 480
    with pytest.raises(c.EnipError):
        c.parse_io_packet(c.cpf([c.CpfItem(c.ITEM_NULL)]), run_idle_header=False)


def test_sequence_gaps_wrap():
    assert c.seq_gap(1, 2) == 0 and c.seq_gap(1, 5) == 3
    assert c.seq_gap(0xFFFFFFFF, 0) == 0 and c.seq_gap(0xFFFFFFFE, 1) == 2


def test_list_identity_reply():
    ident = struct.pack("<HHHBBHI", 0, 43, 1, 2, 3, 0x0060, 123456789) + bytes([5]) + b"drive" + b"\x03"
    item = struct.pack("<H", 1) + struct.pack(">hH4s8s", 2, 44818, bytes([172, 30, 10, 40]), b"\x00" * 8) + ident
    data = c.cpf([c.CpfItem(c.ITEM_LIST_IDENTITY, item)])
    r = c.parse_list_identity(data)
    assert (r.vendor_id, r.device_type, r.product_code, r.revision, r.serial, r.product_name, r.state) == (
        0, 43, 1, "2.3", 123456789, "drive", 3)
    assert r.address == "172.30.10.40:44818"


# ------------------------------------------------------------ assembly map
def _define(name: str) -> int:
    return int(re.search(rf"#define {name} (\w+)", C_SRC).group(1), 0)


def test_assembly_numbers_and_sizes_match_the_c_source():
    for py, cname in [(d.ASM_STATUS, "ASM_STATUS"), (d.ASM_COMMAND, "ASM_COMMAND"), (d.ASM_CONFIG, "ASM_CONFIG"),
                      (d.ASM_HB_INPUT_ONLY, "ASM_HB_INPUT_ONLY"), (d.ASM_HB_LISTEN_ONLY, "ASM_HB_LISTEN_ONLY"),
                      (d.ASM_STATUS_SIZE, "ASM_STATUS_SIZE"), (d.ASM_COMMAND_SIZE, "ASM_COMMAND_SIZE"),
                      (d.ASM_CONFIG_SIZE, "ASM_CONFIG_SIZE"), (d.SIM_CLASS, "SIM_CLASS_CODE")]:
        assert py == _define(cname), cname
    for py, cname in [(d.ST_READY, "ST_READY"), (d.ST_RUNNING, "ST_RUNNING"), (d.ST_AT_REF, "ST_AT_REF"),
                      (d.ST_FAULT, "ST_FAULT"), (d.ST_CONNECTED, "ST_CONNECTED"), (d.CW_RUN, "CW_RUN"),
                      (d.CW_FAULT_RESET, "CW_FAULT_RESET"), (d.FAULT_COMM_LOSS, "FAULT_COMM_LOSS")]:
        assert py == _define(cname), cname


def test_scanner_identity_key_matches_the_adapter_build():
    from cell.enip.scanner import EXPECTED_KEY

    dockerfile = (ROOT / "enip" / "Dockerfile").read_text()
    assert f"-DOpENer_Device_Config_Device_Type={EXPECTED_KEY[0]}" in dockerfile
    assert f"-DOpENer_Device_Config_Product_Code={EXPECTED_KEY[1]}" in dockerfile
    assert "-DOpENer_Device_Config_Vendor_Id=0" in dockerfile  # no vendor id borrowed from a real company


def test_status_word_offsets_match_the_c_source():
    offs = [int(o) for o in re.findall(r"put_u16\(g_status, (\d+),", C_SRC)]
    assert offs == list(range(0, d.ASM_STATUS_SIZE, 2))
    assert [int(o) for o in re.findall(r"get_u16\(g_command, (\d+)\)", C_SRC)] == [0, 2, 4]
    assert [int(o) for o in re.findall(r"get_u16\(g_config, (\d+)\)", C_SRC)] == [0, 2]


def test_command_and_status_packing():
    assert d.DriveCommand(d.CW_RUN | d.CW_FAULT_RESET, 500, 0x1234).pack() == bytes.fromhex("0300f40134120000")
    assert d.DriveCommand(0, -1, 0).pack()[2:4] == b"\xff\xff"
    st = d.DriveStatus.unpack(bytes.fromhex("1300 f401 0a00 3412 0000 6400".replace(" ", "")))
    assert (st.status, st.speed_act, st.update_counter, st.plc_heartbeat_echo, st.fault, st.rx_count) == (
        0x13, 500, 10, 0x1234, 0, 100)
    assert st.flags == ["READY", "RUNNING", "CONNECTED"]
    with pytest.raises(ValueError):
        d.DriveStatus.unpack(b"\x00" * 11)
    assert d.O_T_CONN_SIZE == 14 and d.T_O_CONN_SIZE == 14


def test_bridge_words_to_and_from_the_plc():
    cmd = d.command_from_plc(0x0003 | 0x0100, 0xFFFF, 42)  # only run + reset bits pass; INT sign kept
    assert (cmd.control, cmd.speed_ref, cmd.plc_heartbeat) == (3, -1, 42)
    words = d.plc_words(d.DriveStatus(0x13, 480, 9, 0, 1, 0), d.CONN_RUNNING, 0x8001)
    assert words == [0x13, 480, 1, 0x8001, 9, 1]
    assert len(words) == d.MW_EIP_LAST_IN - d.MW_EIP_FIRST_IN + 1


def test_bridge_words_are_declared_in_the_st_program():
    for word, var in d.MW_EIP_VARS.items():
        assert re.search(rf"\b{var}\s+AT %MW{word}\b", ST), var
        assert iomap.MW_VARS[word] == var
    assert iomap.ALARM_BITS[12] == "ENIP_COMM_LOST"
    assert "WORD#16#1CFF" in ST  # bit 12 latches


def test_plc_interlocks_use_the_drive_link():
    code = " ".join(re.sub(r"\(\*.*?\*\)", " ", ST, flags=re.S).split())
    q = re.search(r"\bQ_M1Run := (.*?);", code).group(1)
    assert "EipReady" in q
    assert "EipReady" in re.search(r"\bStartPermissive := (.*?);", code).group(1)
    assert re.search(r"EipLost := H_EipConn <> 1 OR wdEipScan.Lost OR wdEipDrive.Lost;", code)
    assert re.search(r"EipReady := NOT EipLost AND \(H_EipStatus AND WORD#1\) <> WORD#0;", code)


def test_plant_belt_follows_the_drive_shaft_when_coupled():
    m = PlantModel()
    m.write_coils(iomap.PLANT["m1_run"].index, [True])
    m.write_hregs(iomap.PLANT["m1_speed_sp"].index, [500])
    for _ in range(200):
        m.step(0.005)
    assert abs(m.speed - 500) < 1  # not coupled: Modbus speed reference
    m.drive_speed = 300.0
    for _ in range(200):
        m.step(0.005)
    assert abs(m.speed - 300) < 1
    m.drive_speed = 0.0  # drive silent: no torque
    for _ in range(200):
        m.step(0.005)
    assert m.speed == 0.0


# --------------------------------------------------------------- pcap decoder
def _sll2_udp(src, dst, sport, dport, payload):
    udp = struct.pack(">HHHH", sport, dport, 8 + len(payload), 0) + payload
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, bytes(src), bytes(dst)) + udp
    return struct.pack(">HHIHBB8s", 0x0800, 0, 3, 1, 0, 6, b"\x00" * 8) + ip


def _sll2_tcp(src, dst, sport, dport, payload):
    tcp = struct.pack(">HHIIBBHHH", sport, dport, 1, 1, 5 << 4, 0x18, 1000, 0, 0) + payload
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp), 0, 0, 64, 6, 0, bytes(src), bytes(dst)) + tcp
    return struct.pack(">HHIHBB8s", 0x0800, 0, 3, 1, 0, 6, b"\x00" * 8) + ip


def _write_pcap(path, frames):
    out = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, pcap.LINKTYPE_LINUX_SLL2)
    for ts, f in frames:
        out += struct.pack("<IIII", int(ts), int(round((ts % 1) * 1e6)), len(f), len(f)) + f
    path.write_bytes(out)


def test_pcap_decoder_on_a_synthetic_capture(tmp_path):
    scn, drv = [172, 30, 10, 2], [172, 30, 10, 40]
    fo = _fo(config_data=d.config_data())
    reply = bytes([0xD4, 0, 0, 0]) + struct.pack("<IIHHIIIBB", 0xAABB0001, 0x12345678, 0x0102, 0, 0xA1B2C3D4,
                                                 10000, 10000, 0, 0)
    req_msg, rep_msg = c.send_rr_data(1, fo.encode()), c.send_rr_data(1, reply)
    frames = [(100.000, _sll2_tcp(scn, drv, 40000, 44818, c.register_session_request() + req_msg[:10])),
              (100.0005, _sll2_tcp(scn, drv, 40000, 44818, req_msg[10:])),  # split across two segments
              (100.001, _sll2_tcp(drv, scn, 44818, 40000, rep_msg))]
    t = 100.002
    for i in range(1, 51):
        if i != 20:  # one O->T datagram lost
            frames.append((t, _sll2_udp(scn, drv, 2222, 2222, c.io_packet(0xAABB0001, i, i, b"\x01" * 8, 1))))
        frames.append((t + 0.0003, _sll2_udp(drv, scn, 2222, 2222,
                                             c.io_packet(0x12345678, i, i, b"\x00" * 12, None))))
        t += 0.010 if i != 30 else 0.020  # one late interval in both directions
    p = tmp_path / "x.pcap"
    _write_pcap(p, frames)
    explicit, io = pcap.decode(p)
    assert [m.command for m in explicit] == ["RegisterSession", "SendRRData", "SendRRData"]
    assert explicit[1].detail["service"] == "Forward_Open" and explicit[1].detail["o_t_rpi_us"] == 10000
    assert explicit[2].detail["o_t_conn_id"] == 0xAABB0001
    s = pcap.summarize(p)
    o_t, t_o = s["io"]["O->T 0xAABB0001"], s["io"]["T->O 0x12345678"]
    assert (o_t["packets"], o_t["lost_by_sequence"], o_t["data_bytes"], o_t["first_run_idle"]) == (49, 1, 8, 1)
    assert (t_o["packets"], t_o["lost_by_sequence"], t_o["data_bytes"]) == (50, 0, 12)
    assert t_o["interval_ms"]["p50"] == pytest.approx(10.0, abs=0.01)
    assert t_o["intervals_over_1_5_rpi"] == 1 and o_t["intervals_over_1_5_rpi"] == 2
    assert "Forward_Open" in pcap.markdown(p)
    # without the Forward Open (capture started later) the direction is not guessed
    io_only = tmp_path / "io_only.pcap"
    _write_pcap(io_only, frames[3:])
    assert {v["direction"] for v in pcap.summarize(io_only)["io"].values()} == {"unknown"}



def test_pcap_clock_step_is_not_counted_as_a_link_gap(tmp_path):
    """A host clock step between consecutive sequence numbers is reported apart; without the
    Forward Open in the capture the direction and RPI come from the scanner's stats."""
    scn, drv = [172, 30, 10, 2], [172, 30, 10, 40]
    frames, t = [], 50.0
    for i in range(1, 101):
        frames.append((t, _sll2_udp(scn, drv, 2222, 2222, c.io_packet(0xAABB0001, i, i, b"\x01" * 8, 1))))
        frames.append((t + 0.0003, _sll2_udp(drv, scn, 2222, 2222, c.io_packet(0x12345678, i, i, b"\x00" * 12, None))))
        t += 0.010 if i != 40 else 3.6  # the capturing host's clock jumps 3.59 s, no datagram missing
    p = tmp_path / "steps.pcap"
    _write_pcap(p, frames)
    s = pcap.summarize(p, {"o_t_conn_id": 0xAABB0001, "t_o_conn_id": 0x12345678, "rpi_ms": 10.0})
    assert s["rpi_ms"] == 10.0 and s["direction_and_rpi_from"].startswith("scanner stats")
    o_t, t_o = s["io"]["O->T 0xAABB0001"], s["io"]["T->O 0x12345678"]
    assert o_t["first_run_idle"] == 1 and o_t["data_bytes"] == 8
    for v in (o_t, t_o):
        assert v["lost_by_sequence"] == 0
        assert v["clock_steps"] == {"count": 1, "total_s": pytest.approx(3.6, abs=0.001)}
        assert v["interval_ms"]["max"] == pytest.approx(10.0, abs=0.01)
        assert v["intervals_over_1_5_rpi"] == 0
