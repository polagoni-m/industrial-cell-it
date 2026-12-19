"""EtherNet/IP scanner behaviour without a network: what it puts on the wire
(Forward Open fields, O->T sequence counters), its consumer timeout, and the
places the timeout settings and the drive's allowed hosts are configured."""

import ipaddress
import json
import re
import struct
import threading
import time
from pathlib import Path

import yaml

from cell.enip import codec as c
from cell.enip import drive as d
from cell.enip.scanner import Scanner

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
ZONES = yaml.safe_load((ROOT / "config" / "zones.yaml").read_text())
ST = (ROOT / "plc" / "st" / "10_prg_pick_cell.st").read_text()
README = (ROOT / "README.md").read_text(encoding="utf-8")


class FakeUdp:
    """Stands in for the scanner's UDP socket: records sends, never receives."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def sendto(self, buf: bytes, addr) -> None:
        self.sent.append(buf)

    def recvfrom(self, n: int):
        time.sleep(0.001)
        raise TimeoutError

    def close(self) -> None:
        pass


def scanner(**kw) -> Scanner:
    sc = Scanner("127.0.0.1", io_port=0, **kw)
    sc.udp.close()
    sc.udp = FakeUdp()
    return sc


def running(sc: Scanner) -> None:
    sc.reply = c.ForwardOpenReply(True, 0, [], o_t_conn_id=0xAABB0001, t_o_conn_id=0x12345678)
    sc.state = d.CONN_RUNNING
    sc.run_idle = 1


def run_for(fn, sc: Scanner, seconds: float) -> None:
    t = threading.Thread(target=fn, daemon=True)
    t.start()
    time.sleep(seconds)
    sc.stop.set()
    t.join(1.0)


def test_forward_open_uses_command_for_o_t_and_status_for_t_o():
    fo = c.parse_forward_open_request(scanner().make_forward_open().encode())
    assert fo["path"][:4] == [("class", c.CLASS_ASSEMBLY), ("instance", d.ASM_CONFIG),
                              ("conn_point", d.ASM_COMMAND), ("conn_point", d.ASM_STATUS)]
    assert fo["o_t_params"]["size"] == d.O_T_CONN_SIZE and fo["t_o_params"]["size"] == d.T_O_CONN_SIZE
    assert fo["o_t_rpi_us"] == fo["t_o_rpi_us"] == 10000 and fo["timeout_multiplier"] == 16
    assert fo["o_t_params"]["type"] == fo["t_o_params"]["type"] == "p2p" and fo["transport"] == 0x01


def test_consumer_timeout_is_rpi_times_multiplier():
    assert scanner().timeout_s == 0.160
    assert scanner(rpi_ms=20.0, multiplier=4).timeout_s == 0.080


def test_compose_runs_the_scanner_at_10_ms_times_16():
    cmd = COMPOSE["services"]["enip-scanner"]["command"]
    assert cmd[cmd.index("--multiplier") + 1] == "16"
    assert cmd[cmd.index("--rpi-ms") + 1] == "${ENIP_RPI_MS:-10}"
    kill = json.loads((ROOT / "results" / "enip" / "kill_test.json").read_text())
    assert kill["timeout_ms"] == kill["rpi_ms"] * kill["timeout_multiplier"] == 160.0


def test_producer_increments_both_sequence_counters_every_packet():
    sc = scanner()
    running(sc)
    run_for(sc.produce, sc, 0.08)
    pkts = [c.parse_io_packet(b, run_idle_header=True) for b in sc.udp.sent]
    assert len(pkts) >= 4
    assert all(p.conn_id == 0xAABB0001 and p.run_idle == 1 and len(p.data) == d.ASM_COMMAND_SIZE for p in pkts)
    assert [p.encap_seq for p in pkts] == list(range(pkts[0].encap_seq, pkts[0].encap_seq + len(pkts)))
    assert [p.cip_seq for p in pkts] == list(range(pkts[0].cip_seq, pkts[0].cip_seq + len(pkts)))


def test_producer_sends_nothing_without_a_connection():
    sc = scanner()
    run_for(sc.produce, sc, 0.03)
    assert sc.udp.sent == []


def test_consumer_times_out_after_the_limit_and_not_before():
    sc = scanner()
    running(sc)
    sc.last_rx = time.perf_counter()
    t = threading.Thread(target=sc.consume, daemon=True)
    t.start()
    time.sleep(0.10)
    assert sc.state == d.CONN_RUNNING  # 100 ms of silence < 160 ms
    time.sleep(0.12)
    sc.stop.set()
    t.join(1.0)
    assert sc.state == d.CONN_TIMED_OUT and sc.counters["timeouts"] == 1


def test_consumer_counts_t_o_sequence_gaps():
    sc = scanner()
    running(sc)
    for seq in (1, 2, 5):
        pkt = c.io_packet(0x12345678, seq, seq, d.DriveStatus().pack(), run_idle=None)
        sc._on_packet(pkt, time.perf_counter())
    assert sc.counters["t_o_packets"] == 3 and sc.counters["t_o_lost"] == 2


def test_plc_raises_and_latches_enip_comm_lost_from_the_link_state():
    code = " ".join(re.sub(r"\(\*.*?\*\)", " ", ST, flags=re.S).split())
    assert "AlmCond := F_SetBit(AlmCond, 12, EipLost AND (Active OR F_GetBit(AlmLatched, 12)));" in code
    assert "Active := State = 1 OR State = 2 OR State = 3;" in code
    assert re.search(r"ELSIF AlmLatched <> WORD#0 THEN State := 5;", code)  # latched alarm -> FAULTED


def test_drive_accepts_only_the_scanner_and_the_commissioning_laptop():
    plc = COMPOSE["services"]["plc"]["networks"]["fld"]["ipv4_address"]
    laptop = COMPOSE["services"]["fat"]["networks"]["fld"]["ipv4_address"]
    fld = ipaddress.ip_network(ZONES["zones"]["fld"]["subnet"])
    spec = ZONES["services"]["enip-drive"]
    for ports in (spec["ports"], spec["udp_ports"]):
        for p in ports.values():
            assert p["listen_from"] == ["fld"]
            assert set(p["listen_hosts"]) == {plc, laptop}
            assert all(ipaddress.ip_address(h) in fld for h in p["listen_hosts"])


def test_readme_kill_test_silence_range_matches_results():
    kill = json.loads((ROOT / "results" / "enip" / "kill_test.json").read_text())
    s = [r["t_o_silence_at_timeout_ms"] for r in kill["repeats"]]
    assert f"{min(s)}-{max(s)} ms" in README
    assert all(x >= kill["timeout_ms"] for x in s)


def test_readme_clock_rate_matches_the_clock_check():
    clk = json.loads((ROOT / "results" / "enip" / "vm_clock_check.json").read_text())
    checks = [clk["clean_check"][k]["mono_vs_raw_ppm"] for k in ("before", "after")]
    assert clk["clean_check"]["max_abs_ppm"] == max(round(abs(p)) for p in checks) <= 2000
    assert f"unadjusted monotonic clock before and after the runs: within {clk['clean_check']['max_abs_ppm']} ppm" in \
        " ".join(README.split())


def test_scanner_io_packet_layout_is_what_the_drive_expects():
    sc = scanner()
    running(sc)
    run_for(sc.produce, sc, 0.025)
    raw = sc.udp.sent[0]
    items = c.parse_cpf(raw)
    assert [i.type_id for i in items] == [c.ITEM_SEQUENCED_ADDRESS, c.ITEM_CONNECTED_DATA]
    assert len(items[1].data) == d.O_T_CONN_SIZE
    assert struct.unpack_from("<I", items[0].data)[0] == 0xAABB0001
