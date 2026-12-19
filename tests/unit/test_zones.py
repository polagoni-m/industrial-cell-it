"""The zone model (config/zones.yaml) and docker-compose.yml must agree."""

import ipaddress
from pathlib import Path

import yaml

from cell.security import reachability as rc

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
ZONES = rc.load_zones()


def test_networks_and_subnets_match():
    for z, spec in ZONES["zones"].items():
        net = COMPOSE["networks"][z]
        assert net["ipam"]["config"][0]["subnet"] == spec["subnet"]
        assert net.get("internal", False) == (z != "ent")


def test_service_ips_match_compose():
    for svc, spec in ZONES["services"].items():
        nets = COMPOSE["services"][svc]["networks"]
        assert set(nets) == set(spec["ips"]), svc
        for z, ip in spec["ips"].items():
            assert nets[z]["ipv4_address"] == ip
            assert ipaddress.ip_address(ip) in ipaddress.ip_network(ZONES["zones"][z]["subnet"])


def test_only_boundary_services_are_dual_homed():
    multi = {s for s, spec in COMPOSE["services"].items()
             if isinstance(spec.get("networks"), dict) and len(spec["networks"]) > 1}
    assert multi == {"mes", "opcua", "gw", "plc", "fat"}
    assert COMPOSE["services"]["fat"]["profiles"] == ["test"]


def test_dual_homed_services_run_a_host_firewall_matching_listen_from():
    for svc in ("mes", "opcua", "gw", "plc"):
        env = COMPOSE["services"][svc]["environment"]
        rules = dict(r.split("=") for r in env["FW_RULES"].split(";"))
        for ports, net in rules.items():
            for port in ports.split(","):
                allowed = ZONES["services"][svc]["ports"][int(port)]["listen_from"]
                assert [ZONES["zones"][z]["subnet"] for z in allowed] == [net]


def test_expected_matrix_examples():
    t = {x["service"] + str(x["port"]) + x["zone"]: x for x in rc.targets(ZONES)}
    assert rc.expected(ZONES, "ent", t["mes8000ent"])
    assert not rc.expected(ZONES, "ops", t["mes8000ops"])
    assert rc.expected(ZONES, "ops", t["gw5020ops"])
    assert not rc.expected(ZONES, "ops", t["plc502ctl"])
    assert not rc.expected(ZONES, "fld", t["plc502fld"])
    assert rc.expected(ZONES, "ctl", t["plc20000ctl"])
    assert not rc.expected(ZONES, "ent", t["postgres5432ops"])


def test_every_conduit_is_an_expected_flow():
    tg = rc.targets(ZONES) + rc.targets(ZONES, blind=True)
    for c in ZONES["conduits"]:
        assert any(x["service"] == c["to"] and x["port"] == c["port"]
                   and x["transport"] == c.get("transport", "tcp")
                   and rc.expected(ZONES, c["from"], x, c.get("from_host"))
                   for x in tg), c["name"]


def test_enip_drive_only_from_the_scanner_and_commissioning_laptop():
    tg = [x for x in rc.targets(ZONES) + rc.targets(ZONES, blind=True) if x["service"] == "enip-drive"]
    assert {(x["transport"], x["port"]) for x in tg} == {("tcp", 44818), ("udp", 44818), ("udp", 2222)}
    scanner = COMPOSE["services"]["plc"]["networks"]["fld"]["ipv4_address"]
    laptop = COMPOSE["services"]["fat"]["networks"]["fld"]["ipv4_address"]
    for x in tg:
        assert rc.expected(ZONES, "fld", x, scanner) and rc.expected(ZONES, "fld", x, laptop)
        assert not rc.expected(ZONES, "fld", x)  # the fld zone probe (.250) is blocked
        assert not any(rc.expected(ZONES, z, x) for z in ("ent", "ops", "ctl"))


def test_enip_drive_firewall_rules_match_listen_hosts():
    svc = COMPOSE["services"]["enip-drive"]
    rules = dict(r.split("=") for r in svc["environment"]["FW_RULES"].split(";"))
    spec = ZONES["services"]["enip-drive"]
    assert rules["44818"].split(",") == spec["ports"][44818]["listen_hosts"]
    udp = [k for k in rules if k.startswith("udp:")]
    assert len(udp) == 1
    assert sorted(int(p) for p in udp[0][4:].split(",")) == sorted(spec["udp_ports"])
    for p in spec["udp_ports"]:
        assert rules[udp[0]].split(",") == spec["udp_ports"][p]["listen_hosts"]


def test_enip_scanner_lives_in_the_plc_namespace():
    sc = COMPOSE["services"]["enip-scanner"]
    assert sc["network_mode"] == "service:plc" and "networks" not in sc
    assert "172.30.10.40" in sc["command"]
    assert ZONES["services"]["enip-drive"]["ips"]["fld"] == "172.30.10.40"
