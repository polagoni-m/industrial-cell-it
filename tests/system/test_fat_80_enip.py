"""FAT section EIP: the conveyor drive on EtherNet/IP (OpENer adapter in the
field zone, scanner in the PLC's network namespace).

The FAT container acts as the commissioning laptop: it is one of the two
hosts the drive's firewall accepts (the other is the scanner), so it can send
explicit messages and test Forward Opens of its own. Scanner state comes from
its stats file and event log on the shared audit volume.
"""

import json
import os
import time
from pathlib import Path

from pycomm3 import CIPDriver, Services

from cell import iomap
from cell.enip import codec as c
from cell.enip import drive as d
from cell.enip.scanner import Session, list_identity_udp

DRIVE = os.environ.get("ENIP_DRIVE", "172.30.10.40")
STATS = Path("/audit/enip_stats.json")
EVENTS = Path("/audit/enip_events.jsonl")


def stats() -> dict:
    return json.loads(STATS.read_text())


def events(since: float = 0.0) -> list[dict]:
    if not EVENTS.exists():
        return []
    return [e for e in map(json.loads, EVENTS.read_text().splitlines()) if e["ts"] >= since]


def eip_words(plc) -> dict:
    regs = plc.read_mw(d.MW_EIP_CTL, d.MW_EIP_FAULT - d.MW_EIP_CTL + 1)
    return {var: regs[w - d.MW_EIP_CTL] for w, var in d.MW_EIP_VARS.items()}


def wait_running(plant, min_speed: float, timeout: float = 30.0) -> dict:
    t_end = time.time() + timeout
    while time.time() < t_end:
        ps = plant.get("/state").json()
        if ps["coils"]["m1_run"] and ps["speed"] >= min_speed:
            return ps
        time.sleep(0.02)
    raise AssertionError("conveyor never ran at speed")


def test_eip_connection_established(cell, record):
    """FAT-EIP-01 EtherNet/IP: the scanner holds a Class 1 exclusive-owner connection to the drive at a 10 ms RPI (Forward Open accepted, actual packet interval 10 ms both ways), the drive answers ListIdentity and an explicit Identity read, and the PLC sees the link healthy."""
    s = stats()
    fo = [e for e in events() if e["event"] == "forward_open_ok"][-1]
    with CIPDriver(DRIVE) as drv:
        r = drv.generic_message(service=Services.get_attributes_all, class_code=c.CLASS_IDENTITY, instance=1,
                                connected=False, route_path=False, name="identity")
    ident = c.parse_identity_attrs(r.value)
    li = list_identity_udp(DRIVE)
    w = eip_words(cell)
    record(state=s["state"], rpi_ms=s["rpi_ms"], o_t_api_us=s["o_t_api_us"], t_o_api_us=s["t_o_api_us"],
           timeout_ms=s["timeout_ms"], o_t_conn_id=f"0x{fo['o_t_conn_id']:08X}", t_o_conn_id=f"0x{fo['t_o_conn_id']:08X}",
           forward_open_rtt_ms=fo["rtt_ms"], identity_product=ident.product_name, identity_device_type=ident.device_type,
           identity_vendor_id=ident.vendor_id, list_identity_udp=li.product_name if li else None,
           plc_conn=w["H_EipConn"], plc_drive_status=w["H_EipStatus"])
    assert s["state"] == "RUNNING" and s["o_t_api_us"] == 10000 and s["t_o_api_us"] == 10000
    assert r.error is None and ident.device_type == 43 and li is not None and li.serial == ident.serial
    assert w["H_EipConn"] == d.CONN_RUNNING and w["H_EipStatus"] & d.ST_READY


def test_eip_io_exchange(cell, plant, record):
    """FAT-EIP-02 EtherNet/IP I/O exchange: with the cell running, the drive's consumed O->T data carries RUN and the recipe speed reference (450 mm/s), its T->O status (RUNNING, AT_REF, actual speed) reaches the PLC, the plant belt follows the drive, and no T->O packet is lost meanwhile."""
    from tests.system.conftest import clean_cell

    clean_cell(cell, plant, qty=2, speed=450, recipe=980, wo=980)
    before = stats()["counters"]
    cell.command(iomap.CMD_START)
    ps = wait_running(plant, 440.0)
    time.sleep(0.2)
    sess = Session(DRIVE)
    sess.open()
    try:
        o_t = d.DriveCommand.unpack(sess.get_attribute_single(c.CLASS_ASSEMBLY, d.ASM_COMMAND, 3).data)
        t_o = d.DriveStatus.unpack(sess.get_attribute_single(c.CLASS_ASSEMBLY, d.ASM_STATUS, 3).data)
    finally:
        sess.close()
    w = eip_words(cell)
    hb = cell.read_mw(iomap.MW_HEARTBEAT, 1)[0]
    ps = plant.get("/state").json()
    st = cell.wait_for(lambda s: s["state_name"] == "COMPLETE", 60)
    after = stats()
    lost = after["counters"]["t_o_lost"] - before["t_o_lost"]
    rx = after["counters"]["t_o_packets"] - before["t_o_packets"]
    record(o_t_control=o_t.control, o_t_speed_ref=o_t.speed_ref, t_o_flags=t_o.flags, t_o_speed_act=t_o.speed_act,
           plc_speed_act=w["H_EipSpeedAct"], plc_status=w["H_EipStatus"], plant_drive_speed=ps["drive_speed"],
           plant_belt_speed=ps["speed"], heartbeat_echo_lag=(hb - t_o.plc_heartbeat_echo) % 30000,
           t_o_packets=rx, t_o_lost=lost, t_o_interval_p50_ms=after["t_o_interval"]["p50_ms"], good=st["H_Good"],
           scrap=st["H_Scrap"])
    assert o_t.control & d.CW_RUN and o_t.speed_ref == 450
    assert {"READY", "RUNNING", "AT_REF", "CONNECTED"} <= set(t_o.flags) and abs(t_o.speed_act - 450) <= 5
    assert abs(w["H_EipSpeedAct"] - 450) <= 5 and w["H_EipStatus"] & d.ST_AT_REF
    assert abs(ps["drive_speed"] - 450) <= 5
    assert (hb - t_o.plc_heartbeat_echo) % 30000 <= 2  # PLC heartbeat went PLC -> drive -> back within 200 ms
    assert lost == 0 and rx > 500
    assert st["H_Good"] + st["H_Scrap"] == 2


def test_eip_timeout_safe_state(cell, plant, record):
    """FAT-EIP-03 EtherNet/IP timeout: the drive adapter hangs for 2 s while the conveyor runs (test hook); the scanner declares the connection timed out after RPI x 16 = 160 ms of T->O silence, the PLC latches ENIP_COMM_LOST, goes FAULTED and drops the conveyor run output (measured at the I/O node); reset is refused until the scanner has re-opened the connection, then reset clears the alarm and the drive fault."""
    from tests.system.conftest import clean_cell

    clean_cell(cell, plant, qty=4, speed=500, recipe=981, wo=981)
    cell.command(iomap.CMD_START)
    wait_running(plant, 400.0)
    sess = Session(DRIVE)
    sess.open()
    t0 = time.time()
    r = sess.set_attribute_single(d.SIM_CLASS, 1, d.SIM_ATTR_FREEZE_MS, (2000).to_bytes(2, "little"))
    sess.close()
    assert r.ok, c.status_text(r.status, r.ext_status)
    t_coil = None
    while time.time() - t0 < 3.0:
        if not plant.get("/state").json()["coils"]["m1_run"]:
            t_coil = time.time()
            break
        time.sleep(0.003)
    st = cell.wait_for(lambda s: s["state_name"] == "FAULTED", 5)
    latched = iomap.alarm_names(st["H_AlarmsLatched"])
    # reset while the adapter is still hung (the scanner cannot re-open yet)
    cell.command(iomap.CMD_RESET)
    time.sleep(0.3)
    still = cell.status()
    ev = events(t0)
    to = next(e for e in ev if e["event"] == "timeout")
    t_end = time.time() + 10
    while eip_words(cell)["H_EipConn"] != d.CONN_RUNNING and time.time() < t_end:
        time.sleep(0.05)
    reopen = next(e for e in events(t0) if e["event"] == "forward_open_ok")
    fault_after = eip_words(cell)["H_EipFault"]
    cell.command(iomap.CMD_RESET)
    st2 = cell.wait_for(lambda s: s["state_name"] == "IDLE", 5)
    time.sleep(0.8)  # 500 ms fault-reset pulse
    w = eip_words(cell)
    record(timeout_event_after_ms=round((to["ts"] - t0) * 1000, 1), t_o_silence_at_timeout_ms=to["silence_ms"],
           timeout_limit_ms=to["limit_ms"], coil_off_after_ms=round((t_coil - t0) * 1000, 1) if t_coil else None,
           plc_state=st["state_name"], alarms_latched=latched, reset_while_link_down_state=still["state_name"],
           reopened_after_ms=round((reopen["ts"] - t0) * 1000, 1), drive_fault_after_reopen=fault_after,
           state_after_reset=st2["state_name"], drive_status_after_reset=w["H_EipStatus"],
           drive_fault_after_reset=w["H_EipFault"])
    assert t_coil is not None and "ENIP_COMM_LOST" in latched
    assert to["silence_ms"] >= 160.0 and (to["ts"] - t0) * 1000 < 160 + 150
    assert still["state_name"] == "FAULTED"
    assert fault_after == d.FAULT_COMM_LOSS
    assert w["H_EipFault"] == 0 and w["H_EipStatus"] & d.ST_READY


def test_eip_wrong_assembly_rejected(cell, record):
    """FAT-EIP-04 EtherNet/IP rejections: Forward Opens with a non-existent O->T or T->O assembly (0x012F), a wrong T->O size (0x0128) or a second exclusive owner (0x0106) are refused, an explicit write to the drive's command assembly is refused (0x0E), and the scanner's running connection is not disturbed."""
    before = stats()
    t0 = time.time()
    sess = Session(DRIVE)
    sess.open()
    base = dict(o_t_rpi_us=10000, t_o_rpi_us=10000, o_t_size=d.O_T_CONN_SIZE, t_o_size=d.T_O_CONN_SIZE,
                config_point=d.ASM_CONFIG, o_t_point=d.ASM_COMMAND, t_o_point=d.ASM_STATUS, vendor_id=0,
                orig_serial=0x0FA7_0004, timeout_multiplier=16)
    # expected extended status per case
    cases = {
        "O->T assembly 199": (dict(o_t_point=199), 0x012F),
        "T->O assembly 199": (dict(t_o_point=199), 0x012F),
        "input-only, T->O size 12 (drive produces 14)": (dict(o_t_point=d.ASM_HB_INPUT_ONLY, o_t_size=2,
                                                             t_o_size=12), 0x0128),
        "second exclusive owner": ({}, 0x0106),
    }
    out = {}
    try:
        for i, (name, (kw, _)) in enumerate(cases.items()):
            fo = c.ForwardOpen(**{**base, **kw}, t_o_conn_id=0x5000_0000 + i, conn_serial=0x7000 + i)
            r = sess.forward_open(fo)
            out[name] = "accepted" if r.ok else c.status_text(r.status, r.ext_status)
            if r.ok:
                sess.forward_close(fo)
        w = sess.set_attribute_single(c.CLASS_ASSEMBLY, d.ASM_COMMAND, 3, d.DriveCommand(d.CW_RUN, 999, 0).pack())
        out["Set_Attribute_Single on assembly 150"] = "accepted" if w.ok else c.status_text(w.status, w.ext_status)
    finally:
        sess.close()
    time.sleep(0.5)
    after = stats()
    disturbed = [e["event"] for e in events(t0) if e["event"] in ("timeout", "forward_open_ok", "forward_open_rejected")]
    record(results=out, scanner_state=after["state"], scanner_events=disturbed,
           t_o_lost=after["counters"]["t_o_lost"] - before["counters"]["t_o_lost"])
    assert all(v != "accepted" for v in out.values()), out
    for name, (_, ext) in cases.items():
        assert out[name].startswith(f"0x01 connection failure, ext 0x{ext:04X}"), (name, out[name])
    assert out["Set_Attribute_Single on assembly 150"].startswith("0x0E")
    assert after["state"] == "RUNNING" and disturbed == []
    assert after["counters"]["t_o_lost"] == before["counters"]["t_o_lost"]
