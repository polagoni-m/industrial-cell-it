"""FAT section SEC / COM: OT security controls and plant-IT communications."""

import asyncio
import json
import os
import shutil
import struct
import tempfile
import time
from pathlib import Path

import psycopg
import pytest
from asyncua import Client, ua
from pymodbus.client import ModbusTcpClient

from cell import iomap
from cell.historian.logger import conninfo
from cell.opcua.client import connect_secure, make_client, tag_nodes
from cell.security.audit import verify
from cell.security.pki import make

GW = os.environ.get("GW_HOST", "172.30.30.11")
OPCUA = os.environ.get("OPCUA_URL", "opc.tcp://172.30.30.10:4840")
PKI = Path(os.environ.get("PKI_DIR", "/pki"))


def test_sec_gateway_allow_list(cell, record):
    """FAT-SEC-01 Modbus gateway: allowed reads/recipe writes pass; output, coil and status writes are refused with an exception and logged; the PLC is unchanged."""
    c = ModbusTcpClient(GW, port=5020)
    assert c.connect()
    ok_read = not c.read_holding_registers(iomap.mw(0), count=18, slave=1).isError()
    before = cell.read_mw(iomap.MW_GOOD, 1)[0]
    attempts = {
        "write %QW100 speed ref": c.write_register(100, 999, slave=1),
        "force coil %QX100.0": c.write_coil(0, True, slave=1),
        "write %MW4 good count": c.write_register(iomap.mw(iomap.MW_GOOD), 777, slave=1),
        "read %QW outputs": c.read_holding_registers(100, count=5, slave=1),
        "read coils": c.read_coils(0, count=8, slave=1),
        "unit id 7": c.read_holding_registers(iomap.mw(0), count=1, slave=7),
    }
    c.close()
    refused = {k: r.isError() for k, r in attempts.items()}
    codes = {k: getattr(r, "exception_code", None) for k, r in attempts.items()}
    after = cell.read_mw(iomap.MW_GOOD, 1)[0]
    time.sleep(0.2)
    ok_chain, n, bad = verify("/audit/gw_audit.jsonl")
    denies = sum(1 for line in Path("/audit/gw_audit.jsonl").read_text().splitlines() if '"event": "deny"' in line)
    record(allowed_read=ok_read, refused=refused, exception_codes=codes, audit_chain_ok=ok_chain, audit_records=n,
           audit_denies_total=denies)
    assert ok_read and all(refused.values()) and before == after
    assert ok_chain and denies >= len(attempts)


def test_sec_plc_field_side_firewalled(record):
    """FAT-SEC-02 The PLC's Modbus server is not reachable on its field-side address (host firewall drops it) while the control-side address answers."""
    import socket

    res = {}
    for label, ip in [("ctl 172.30.20.2", "172.30.20.2"), ("fld 172.30.10.2", "172.30.10.2")]:
        try:
            socket.create_connection((ip, 502), timeout=1.5).close()
            res[label] = "open"
        except OSError as e:
            res[label] = type(e).__name__
    record(results=res)
    assert res["ctl 172.30.20.2"] == "open" and res["fld 172.30.10.2"] != "open"


async def _try_connect(client: Client, secure: bool = True) -> str:
    try:
        if secure:
            await connect_secure(client)
        else:
            await client.connect()
        node = (await tag_nodes(client, ["Production.Good"]))["Production.Good"]
        await node.read_value()
        await client.disconnect()
        return "connected"
    except Exception as e:  # noqa: BLE001
        return type(e).__name__ + ":" + str(e)[:60]


def test_sec_opcua_security(record):
    """FAT-SEC-03 OPC UA: no unsecured endpoint, untrusted client certificate and wrong password refused, trusted client reads, writes refused."""

    async def scenario():
        out = {}
        probe = Client(OPCUA, timeout=4)
        eps = await probe.connect_and_get_server_endpoints()
        out["endpoints"] = sorted({(e.SecurityPolicyUri.split("#")[-1], e.SecurityMode.name) for e in eps})
        out["none_policy"] = await _try_connect(Client(OPCUA, timeout=4), secure=False)
        tmp = Path(tempfile.mkdtemp())
        shutil.copytree(PKI / "server", tmp / "server")
        await make(tmp, "fat", "urn:icit:fat", "fat", server=False)  # same name, new key: not pinned
        out["untrusted_cert"] = await _try_connect(make_client(OPCUA, tmp, "fat"))
        out["wrong_password"] = await _try_connect(make_client(OPCUA, PKI, "fat", password="wrong-password"))
        c = make_client(OPCUA, PKI, "fat")
        await connect_secure(c)
        node = (await tag_nodes(c, ["Production.Good"]))["Production.Good"]
        out["trusted_read"] = await node.read_value()
        try:
            await node.write_value(ua.DataValue(ua.Variant(999, ua.VariantType.Int16)))
            out["write"] = "accepted"
        except Exception as e:  # noqa: BLE001
            out["write"] = type(e).__name__
        await c.disconnect()
        return out

    out = asyncio.run(scenario())
    record(**{k: (v if isinstance(v, (int, str, list)) else str(v)) for k, v in out.items()})
    assert out["endpoints"] == [("Basic256Sha256", "SignAndEncrypt")]
    assert out["none_policy"] != "connected"
    assert out["untrusted_cert"] != "connected" and out["wrong_password"] != "connected"
    assert isinstance(out["trusted_read"], int) and out["write"] != "accepted"


def test_sec_zone_reachability_matrix(record):
    """FAT-SEC-04 Zone reachability matrix measured by single-zone probes matches the zones/conduits model (no forbidden flow open, every conduit open)."""
    p = Path("results/security/reachability_matrix.json")
    if not p.exists():
        pytest.fail("run tools/run_reachability.sh before the FAT")
    m = json.loads(p.read_text())
    record(flows_tested=m["flows_tested"], open_expected=m["open_expected"], open_measured=m["open_measured"],
           violations=m["violations"], measured_at=m["measured_at"])
    assert m["violations"] == 0 and m["open_measured"] == m["open_expected"]


def test_com_dnp3_points_match_plc(cell, plant, record):
    """FAT-COM-01 DNP3: the SCADA master's latest poll of the OpenPLC outstation agrees with the PLC's Modbus/%MW values."""
    plant.post("/panel", json={"guard_open": True})
    time.sleep(3.0)  # master polls every 1 s and logs on change
    lines = Path("/audit/dnp3_master.jsonl").read_text().splitlines()
    last = json.loads(lines[-1])
    st = cell.status()
    plant.post("/panel", json={"guard_open": False})
    record(dnp3_poll=last["poll"], rtt_ms=last["rtt_ms"], iin=last["iin"], n_points=last["n_points"],
           dnp3_guard_closed=last["binary_input"]["guard_closed"], dnp3_state=last["analog_output_status"]["state"],
           plc_state=st["H_State"], dnp3_recipe=last["analog_output_status"]["recipe_id"],
           plc_recipe=st["H_RecipeActive"])
    assert last["binary_input"]["guard_closed"] is False
    assert last["analog_output_status"]["state"] == st["H_State"]
    assert last["analog_output_status"]["recipe_id"] == st["H_RecipeActive"]
    assert last["analog_input"]["rb_status"] == st["H_RbStatus"]


def test_com_historian_logging(record):
    """FAT-COM-02 Historian: every configured tag has stored rows, the newest heartbeat row is under 7 s old (deadband 50 counts = 5 s), and the deadband stores under a third of the values received."""
    with psycopg.connect(conninfo()) as conn:
        n_tags = conn.execute("SELECT count(*) FROM tag").fetchone()[0]
        no_rows = conn.execute("SELECT count(*) FROM tag t WHERE NOT EXISTS (SELECT 1 FROM sample s WHERE s.tag_id = t.id)").fetchone()[0]
        lag = conn.execute("SELECT extract(epoch FROM now() - max(ts)) FROM sample s JOIN tag t ON t.id = s.tag_id "
                           "WHERE t.path = 'PLC.Heartbeat'").fetchone()[0]
        rec, sto = conn.execute("SELECT received, stored FROM logger_stats ls JOIN tag t ON t.id = ls.tag_id "
                                "WHERE t.path = 'PLC.Heartbeat' ORDER BY ls.ts DESC LIMIT 1").fetchone()
    record(tags=n_tags, tags_without_rows=no_rows, heartbeat_lag_s=round(float(lag), 2), heartbeat_received=rec,
           heartbeat_stored=sto)
    assert n_tags == 20 and no_rows == 0 and float(lag) < 7.0 and sto < rec / 3


def test_com_modbus_frame_inspection(record):
    """FAT-COM-03 Gateway parser does not forward a malformed frame (length field lie): no reply within 3 s, connection closed or held."""
    import socket

    s = socket.create_connection((GW, 5020), timeout=2)
    bad = struct.pack(">HHHB", 1, 0, 200, 1) + b"\x03\x04\x00\x00\x01"
    s.sendall(bad)
    s.settimeout(3)
    try:
        data = s.recv(100)
    except TimeoutError:
        data = b"timeout"
    s.close()
    record(response=data.hex() if data else "closed")
    assert data in (b"", b"timeout")
