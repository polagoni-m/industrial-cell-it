"""Reachability probe logic on localhost: connect results and expected-vs-measured rows."""

import socket
import threading

from cell.security import reachability as rc


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_try_connect_open_and_refused():
    with socket.create_server(("127.0.0.1", 0)) as srv:
        res, ms = rc.try_connect("127.0.0.1", srv.getsockname()[1], 1.0)
        assert res == "open" and ms >= 0
    res, _ = rc.try_connect("127.0.0.1", free_port(), 1.0)
    assert res == "refused"


def test_try_udp_request_open_refused_and_timeout():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.settimeout(3)

        def answer():
            data, addr = srv.recvfrom(1500)
            srv.sendto(b"reply to " + data[:2], addr)

        th = threading.Thread(target=answer, daemon=True)
        th.start()
        res, _ = rc.try_udp_request("127.0.0.1", srv.getsockname()[1], 1.0)
        th.join(3)
        assert res == "open"
        # bound but silent: nothing comes back -> timeout
        res, _ = rc.try_udp_request("127.0.0.1", srv.getsockname()[1], 0.2)
        assert res == "timeout"
    res, _ = rc.try_udp_request("127.0.0.1", free_port(socket.SOCK_DGRAM), 1.0)
    assert res == "refused"  # ICMP port unreachable on loopback


def model(open_port: int, closed_port: int, udp_port: int = 44818) -> dict:
    return {
        "probe_ip": 1,
        "zones": {"ctl": {"subnet": "127.0.0.0/8"}, "ops": {"subnet": "172.30.40.0/24"}},
        "services": {
            "plc": {"ips": {"ctl": "127.0.0.1"},
                    "ports": {open_port: {"proto": "modbus", "listen_from": ["ctl"]},
                              closed_port: {"proto": "dnp3", "listen_from": ["ops"]}}},
            "drive": {"ips": {"ctl": "127.0.0.3"},
                      "udp_ports": {udp_port: {"proto": "enip", "listen_from": ["ctl"],
                                               "listen_hosts": ["127.0.0.2"]},
                                    2222: {"proto": "enip-io", "listen_from": ["ctl"], "probe": False}}},
            "probe-only": {"ips": {"ctl": "127.0.0.4"}},  # no ports: not a target
        },
    }


def test_targets_blind_ports_and_expected():
    m = model(502, 20000)
    ts = rc.targets(m)
    assert [(t["service"], t["port"], t["transport"]) for t in ts] == [
        ("plc", 502, "tcp"), ("plc", 20000, "tcp"), ("drive", 44818, "udp")]
    assert [(t["port"], t["transport"]) for t in rc.targets(m, blind=True)] == [(2222, "udp")]
    assert rc.probe_ip(m, "ctl") == "127.0.0.1"
    # same subnet and allowed -> expected; allowed zone but other subnet -> not expected
    assert rc.expected(m, "ctl", ts[0]) is True
    assert rc.expected(m, "ctl", ts[1]) is False
    assert rc.expected(m, "ops", ts[1]) is False
    # listen_hosts: only the named source address, not the zone's probe address
    assert rc.expected(m, "ctl", ts[2]) is False
    assert rc.expected(m, "ctl", ts[2], src_ip="127.0.0.2") is True


def test_blind_udp_sends():
    assert rc.blind_udp("127.0.0.1", free_port(socket.SOCK_DGRAM), n=3) == "sent"


def test_probe_rows_compare_measured_with_model():
    with socket.create_server(("127.0.0.1", 0)) as srv:
        open_port, closed_port = srv.getsockname()[1], free_port()
        m = model(open_port, closed_port, udp_port=free_port(socket.SOCK_DGRAM))
        m["services"]["drive"]["ips"]["ctl"] = "127.0.0.1"
        res = rc.probe("ctl", timeout=1.0, model=m)
    assert res["zone"] == "ctl" and res["src_ip"] == "127.0.0.1" and res["ts"] > 0
    by_port = {(r["port"], r["transport"]): r for r in res["rows"]}
    tcp_open, tcp_closed = by_port[(open_port, "tcp")], by_port[(closed_port, "tcp")]
    assert tcp_open["result"] == "open" and tcp_open["reachable"] and tcp_open["expected"]
    assert tcp_closed["result"] == "refused" and not tcp_closed["reachable"] and not tcp_closed["expected"]
    udp = [r for r in res["rows"] if r["transport"] == "udp"]
    assert len(udp) == 1 and udp[0]["result"] == "refused" and not udp[0]["expected"]
    assert res["blind_udp"] == [{"service": "drive", "ip": "127.0.0.1", "port": 2222, "transport": "udp",
                                 "sent": 20, "result": "sent", "expected": True}]
    assert all(r["from"] == "ctl" for r in res["rows"])


def test_committed_zone_model_targets_cover_every_port():
    m = rc.load_zones()
    n_ports = sum(len(s["ips"]) * (len(s.get("ports") or {}) + len(s.get("udp_ports") or {}))
                  for s in m["services"].values())
    ts, blind = rc.targets(m), rc.targets(m, blind=True)
    assert len(ts) + len(blind) == n_ports > 0
    assert all(t["transport"] == "udp" for t in blind)
    assert all(z in m["zones"] for t in ts + blind for z in t["listen_from"])
