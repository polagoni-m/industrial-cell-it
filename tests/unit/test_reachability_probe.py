"""Reachability probe logic on localhost: connect results and expected-vs-measured rows."""

import socket

from cell.security import reachability as rc


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_try_connect_open_and_refused():
    with socket.create_server(("127.0.0.1", 0)) as srv:
        res, ms = rc.try_connect("127.0.0.1", srv.getsockname()[1], 1.0)
        assert res == "open" and ms >= 0
    res, _ = rc.try_connect("127.0.0.1", free_port(), 1.0)
    assert res == "refused"


def model(open_port: int, closed_port: int) -> dict:
    return {
        "zones": {"ctl": {"subnet": "127.0.0.0/8"}, "ops": {"subnet": "172.30.40.0/24"}},
        "services": {
            "plc": {"ips": {"ctl": "127.0.0.1"},
                    "ports": {open_port: {"proto": "modbus", "listen_from": ["ctl"]},
                              closed_port: {"proto": "dnp3", "listen_from": ["ops"]}}},
            "probe-only": {"ips": {"ctl": "127.0.0.2"}},  # no ports: not a target
        },
    }


def test_targets_and_expected_follow_subnet_and_listen_from():
    m = model(502, 20000)
    ts = rc.targets(m)
    assert [(t["service"], t["port"], t["proto"]) for t in ts] == [("plc", 502, "modbus"), ("plc", 20000, "dnp3")]
    # same subnet and allowed -> expected; allowed zone but other subnet -> not expected
    assert rc.expected(m, "ctl", ts[0]) is True
    assert rc.expected(m, "ctl", ts[1]) is False
    assert rc.expected(m, "ops", ts[1]) is False


def test_probe_rows_compare_measured_with_model():
    with socket.create_server(("127.0.0.1", 0)) as srv:
        open_port, closed_port = srv.getsockname()[1], free_port()
        res = rc.probe("ctl", timeout=1.0, model=model(open_port, closed_port))
    assert res["zone"] == "ctl" and res["ts"] > 0
    by_port = {r["port"]: r for r in res["rows"]}
    assert by_port[open_port]["result"] == "open"
    assert by_port[open_port]["reachable"] and by_port[open_port]["expected"]
    assert by_port[closed_port]["result"] == "refused"
    assert not by_port[closed_port]["reachable"] and not by_port[closed_port]["expected"]
    assert all(r["from"] == "ctl" for r in res["rows"])


def test_committed_zone_model_targets_cover_every_port():
    m = rc.load_zones()
    ts = rc.targets(m)
    n_ports = sum(len(s["ips"]) * len(s.get("ports") or {}) for s in m["services"].values())
    assert len(ts) == n_ports > 0
    assert all(z in m["zones"] for t in ts for z in t["listen_from"])
