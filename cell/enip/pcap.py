"""Decode EtherNet/IP traffic from a pcap file with the codec in this package.

No Wireshark needed: reads classic pcap (Ethernet, Linux cooked v1/v2 link
types), IPv4, TCP and UDP, reassembles the encapsulation messages of each TCP
stream (in capture order; enough on a local bridge without retransmissions),
and decodes

* TCP 44818: RegisterSession, SendRRData with the message router request or
  reply inside (Forward Open fields, Forward Close, Get/Set_Attribute_Single,
  general and extended status), UnRegisterSession;
* UDP 44818: ListIdentity request and reply;
* UDP 2222: Class 1 I/O datagrams per connection id (encapsulation sequence
  number, CIP sequence count, run/idle header on O->T, data length).

`io_timing()` turns the Class 1 packets into per-direction interval statistics
(capture timestamps, i.e. the kernel's view in the capturing namespace) and
counts sequence-number gaps. An interval longer than CLOCK_STEP_S between two
datagrams with consecutive encapsulation sequence numbers is a step of the
capturing host's clock, not a silent link (the sender's schedule cannot skip
a second without skipping sequence numbers, and the scanner would have timed
out): those are counted as `clock_steps` and left out of the interval
statistics. When the capture starts after the Forward Open, `--scanner-stats`
supplies the O->T connection id and the RPI from the scanner's stats file.

    python -m cell.enip.pcap results/pcap/enip_ns.pcap --md results/pcap/enip_decode.md
"""

from __future__ import annotations

import argparse
import json
import statistics
import struct
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from cell.enip import codec as c

LINKTYPE_ETHERNET, LINKTYPE_LINUX_SLL, LINKTYPE_LINUX_SLL2 = 1, 113, 276
HIST_BIN_MS, HIST_BINS = 0.1, 300
CLOCK_STEP_S = 1.0


@dataclass
class Frame:
    ts: float
    src: str
    dst: str
    proto: str  # "tcp" | "udp"
    sport: int
    dport: int
    payload: bytes


def read_pcap(path: Path) -> tuple[int, list[tuple[float, bytes]]]:
    buf = Path(path).read_bytes()
    magic = buf[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        e = "<"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        e = ">"
    else:
        raise ValueError("not a classic pcap file (pcapng is not supported)")
    nano = magic in (b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d")
    linktype = struct.unpack_from(e + "I", buf, 20)[0] & 0x0FFFFFFF
    off, out = 24, []
    while off + 16 <= len(buf):
        sec, frac, incl, _orig = struct.unpack_from(e + "IIII", buf, off)
        off += 16
        out.append((sec + frac / (1e9 if nano else 1e6), buf[off:off + incl]))
        off += incl
    return linktype, out


def ip_payload(linktype: int, frame: bytes) -> bytes | None:
    if linktype == LINKTYPE_ETHERNET:
        et, off = struct.unpack_from(">H", frame, 12)[0], 14
        while et == 0x8100:
            et, off = struct.unpack_from(">H", frame, off + 2)[0], off + 4
    elif linktype == LINKTYPE_LINUX_SLL:
        et, off = struct.unpack_from(">H", frame, 14)[0], 16
    elif linktype == LINKTYPE_LINUX_SLL2:
        et, off = struct.unpack_from(">H", frame, 0)[0], 20
    else:
        raise ValueError(f"unsupported link type {linktype}")
    return frame[off:] if et == 0x0800 else None


def parse_frame(ts: float, ip: bytes) -> Frame | None:
    if len(ip) < 20 or ip[0] >> 4 != 4:
        return None
    ihl = (ip[0] & 0x0F) * 4
    total = struct.unpack_from(">H", ip, 2)[0]
    proto = ip[9]
    src, dst = ".".join(map(str, ip[12:16])), ".".join(map(str, ip[16:20]))
    seg = ip[ihl:total]
    if proto == 6:
        sport, dport = struct.unpack_from(">HH", seg)
        doff = (seg[12] >> 4) * 4
        return Frame(ts, src, dst, "tcp", sport, dport, bytes(seg[doff:]))
    if proto == 17:
        sport, dport = struct.unpack_from(">HH", seg)
        return Frame(ts, src, dst, "udp", sport, dport, bytes(seg[8:]))
    return None


def frames(path: Path) -> list[Frame]:
    linktype, recs = read_pcap(path)
    out = []
    for ts, raw in recs:
        ip = ip_payload(linktype, raw)
        if ip is not None:
            f = parse_frame(ts, ip)
            if f is not None:
                out.append(f)
    return out


@dataclass
class Message:
    ts: float
    src: str
    dst: str
    transport: str
    command: str
    detail: dict = field(default_factory=dict)


def _decode_mr(data: bytes, is_request: bool) -> dict:
    if is_request:
        svc, words = data[0], data[1]
        path = c.parse_epath(data[2:2 + 2 * words])
        out = {"service": c.SERVICE_NAMES.get(svc, f"0x{svc:02X}"), "path": path}
        if svc == c.SVC_FORWARD_OPEN:
            fo = c.parse_forward_open_request(data)
            out.update({k: fo[k] for k in ("o_t_rpi_us", "t_o_rpi_us", "o_t_params", "t_o_params", "t_o_conn_id",
                                           "conn_serial", "timeout_multiplier", "transport", "path")})
        return out
    r = c.parse_mr_reply(data)
    out = {"service": c.SERVICE_NAMES.get(r.service, f"0x{r.service:02X}") + " reply",
           "status": c.status_text(r.status, r.ext_status)}
    if r.service == c.SVC_FORWARD_OPEN:
        fo = c.parse_forward_open_reply(r)
        if fo.ok:
            out.update(o_t_conn_id=fo.o_t_conn_id, t_o_conn_id=fo.t_o_conn_id, o_t_api_us=fo.o_t_api_us,
                       t_o_api_us=fo.t_o_api_us)
    return out


def decode_encap(ts: float, src: str, dst: str, transport: str, msg: bytes, to_target: bool) -> Message:
    h, data = c.parse_encap(msg)
    name = c.COMMAND_NAMES.get(h.command, f"0x{h.command:04X}")
    detail: dict = {"session": h.session}
    if h.status:
        detail["encap_status"] = h.status
    if h.command == c.CMD_SEND_RR_DATA and data:
        items = c.parse_send_rr_data(data)
        mr = next((i for i in items if i.type_id == c.ITEM_UNCONNECTED_DATA), None)
        if mr is not None:
            detail.update(_decode_mr(mr.data, to_target))
    elif h.command == c.CMD_LIST_IDENTITY and data:
        ident = c.parse_list_identity(data)
        detail.update(vendor_id=ident.vendor_id, device_type=ident.device_type, product=ident.product_name,
                      serial=ident.serial, revision=ident.revision)
    return Message(ts, src, dst, transport, name, detail)


def decode(path: Path, target_port: int = c.ENIP_TCP_PORT) -> tuple[list[Message], list[tuple[Frame, c.IoPacket]]]:
    explicit: list[Message] = []
    io: list[tuple[Frame, c.IoPacket]] = []
    streams: dict[tuple, bytes] = defaultdict(bytes)
    for f in frames(path):
        if f.proto == "tcp" and target_port in (f.sport, f.dport) and f.payload:
            key = (f.src, f.sport, f.dst, f.dport)
            streams[key] += f.payload
            buf = streams[key]
            while len(buf) >= c.ENCAP_LEN:
                n = c.ENCAP_LEN + struct.unpack_from("<H", buf, 2)[0]
                if len(buf) < n:
                    break
                explicit.append(decode_encap(f.ts, f.src, f.dst, "tcp", buf[:n], f.dport == target_port))
                buf = buf[n:]
            streams[key] = buf
        elif f.proto == "udp" and target_port in (f.sport, f.dport):
            explicit.append(decode_encap(f.ts, f.src, f.dst, "udp", f.payload, f.dport == target_port))
        elif f.proto == "udp" and c.ENIP_IO_PORT in (f.sport, f.dport):
            try:
                pkt = c.parse_io_packet(f.payload, run_idle_header=False)
            except (c.EnipError, struct.error):
                continue
            io.append((f, pkt))
    return explicit, io


def _q(sorted_values: list[float], p: float) -> float | None:
    if not sorted_values:
        return None
    return round(sorted_values[min(len(sorted_values) - 1, int(p * len(sorted_values)))], 3)


def io_timing(io: list[tuple[Frame, c.IoPacket]], o_t_ids: set[int], rpi_ms: float | None = None,
              t_o_ids: set[int] | None = None) -> dict:
    """Interval statistics and sequence gaps per connection id (one id per direction);
    with the RPI, also the intervals longer than 1.5 x RPI. With `t_o_ids`, a connection id
    that is in neither set (its Forward Open is not in the capture) is labelled "unknown"."""
    by_id: dict[int, list[tuple[Frame, c.IoPacket]]] = defaultdict(list)
    for f, p in io:
        by_id[p.conn_id].append((f, p))
    out = {}
    for cid, pkts in by_id.items():
        ts = [f.ts for f, _ in pkts]
        iv, steps = [], []
        for (fa, a), (fb, b) in zip(pkts, pkts[1:], strict=False):
            dt = fb.ts - fa.ts
            if dt > CLOCK_STEP_S and c.seq_gap(a.encap_seq, b.encap_seq) == 0:
                steps.append(dt)
            else:
                iv.append(dt * 1000)
        gaps = sum(max(0, c.seq_gap(a.encap_seq, b.encap_seq)) for (_, a), (_, b) in zip(pkts, pkts[1:], strict=False))
        dup = sum(1 for (_, a), (_, b) in zip(pkts, pkts[1:], strict=False) if b.encap_seq == a.encap_seq)
        if cid in o_t_ids:
            direction = "O->T"
        elif t_o_ids is None or cid in t_o_ids:
            direction = "T->O"
        else:
            direction = "unknown"
        first = pkts[0]
        payload = first[1].data
        if direction == "O->T":
            run_idle = struct.unpack_from("<I", payload)[0]
            data_len = len(payload) - 4
        else:
            run_idle, data_len = None, len(payload)
        s = sorted(iv)
        out[f"{direction} 0x{cid:08X}"] = {
            "direction": direction, "src": first[0].src, "dst": first[0].dst, "packets": len(pkts),
            "duration_s": round(ts[-1] - ts[0], 3) if len(ts) > 1 else 0.0,
            "lost_by_sequence": gaps, "duplicates": dup, "data_bytes": data_len, "first_run_idle": run_idle,
            "clock_steps": {"count": len(steps), "total_s": round(sum(steps), 3)},
            "interval_ms": {"mean": round(statistics.fmean(iv), 4) if iv else None,
                            "std": round(statistics.pstdev(iv), 4) if len(iv) > 1 else None,
                            "min": round(min(iv), 3) if iv else None, "p50": _q(s, 0.5),
                            "p99": _q(s, 0.99), "p999": _q(s, 0.999), "max": round(max(iv), 3) if iv else None},
        }
        if rpi_ms:
            out[f"{direction} 0x{cid:08X}"]["intervals_over_1_5_rpi"] = sum(1 for x in iv if x > 1.5 * rpi_ms)
        hist = [0] * (HIST_BINS + 1)  # 0.1 ms bins up to 30 ms, last bin = overflow
        for x in iv:
            hist[min(HIST_BINS, int(x / HIST_BIN_MS))] += 1
        out[f"{direction} 0x{cid:08X}"]["hist_0_1ms_to_30ms"] = hist
    return out


def _rpi_ms(explicit: list[Message]) -> float | None:
    fo = [m for m in explicit if m.detail.get("service") == "Forward_Open"]
    return fo[-1].detail["o_t_rpi_us"] / 1000 if fo else None


def summarize(path: Path, scanner_stats: dict | None = None) -> dict:
    """Decode and time a capture; `scanner_stats` (the scanner's stats file) names the O->T
    connection id and the RPI when the capture does not contain the Forward Open."""
    explicit, io = decode(path)
    o_t_ids = {m.detail["o_t_conn_id"] for m in explicit if "o_t_conn_id" in m.detail}
    t_o_ids = {m.detail["t_o_conn_id"] for m in explicit if "t_o_conn_id" in m.detail}
    fo = [m for m in explicit if m.detail.get("service") == "Forward_Open"]
    rpi, source = _rpi_ms(explicit), "Forward Open in the capture"
    if not fo and scanner_stats:
        o_t_ids, t_o_ids = {int(scanner_stats["o_t_conn_id"])}, {int(scanner_stats["t_o_conn_id"])}
        rpi, source = float(scanner_stats["rpi_ms"]), "scanner stats file (capture starts after the Forward Open)"
    return {"file": Path(path).name, "explicit_messages": len(explicit), "io_packets": len(io),
            "forward_open_requests": len(fo), "rpi_ms": rpi, "direction_and_rpi_from": source,
            "io": io_timing(io, o_t_ids, rpi, t_o_ids)}


def markdown(path: Path, max_io_rows: int = 4) -> str:
    explicit, io = decode(path)
    o_t_ids = {m.detail["o_t_conn_id"] for m in explicit if "o_t_conn_id" in m.detail}
    t_o_ids = {m.detail["t_o_conn_id"] for m in explicit if "t_o_conn_id" in m.detail}
    t0 = min([m.ts for m in explicit] + [f.ts for f, _ in io]) if (explicit or io) else 0.0
    lines = [f"## {Path(path).name}: EtherNet/IP decoded with cell/enip/pcap.py", "",
             "Explicit messages and ListIdentity in capture order (t in ms from the first packet):", "",
             "| t (ms) | from -> to | | command | decoded |", "|---|---|---|---|---|"]
    for m in explicit:
        d = {k: v for k, v in m.detail.items() if k != "session"}
        lines.append(f"| {(m.ts - t0) * 1000:.3f} | {m.src} -> {m.dst} | {m.transport} | {m.command} | "
                     f"{json.dumps(d).replace('|', '/')} |")
    lines += ["", f"Class 1 I/O datagrams (UDP 2222): {len(io)}; first {max_io_rows} per connection id "
              "(direction \"unknown\" and run/idle \"?\" = opened before the capture started):", "",
              "| t (ms) | from -> to | conn id | encap seq | CIP seq | run/idle | data |", "|---|---|---|---|---|---|---|"]
    shown: dict[int, int] = defaultdict(int)
    for f, p in io:
        if shown[p.conn_id] >= max_io_rows:
            continue
        shown[p.conn_id] += 1
        if p.conn_id in o_t_ids:
            ri, data = struct.unpack_from("<I", p.data)[0], p.data[4:]
        else:
            ri, data = ("-" if p.conn_id in t_o_ids else "?"), p.data
        lines.append(f"| {(f.ts - t0) * 1000:.3f} | {f.src} -> {f.dst} | 0x{p.conn_id:08X} | {p.encap_seq} | "
                     f"{p.cip_seq} | {ri} | {data.hex(' ')} |")
    lines += ["", "Per-direction timing from capture timestamps:", "", "```",
              json.dumps({k: {kk: vv for kk, vv in v.items() if not kk.startswith("hist")}
                          for k, v in io_timing(io, o_t_ids, _rpi_ms(explicit), t_o_ids).items()}, indent=1), "```", ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("pcap", type=Path)
    ap.add_argument("--md", type=Path)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--scanner-stats", type=Path, help="scanner stats JSON (O->T id and RPI if no Forward Open)")
    a = ap.parse_args()
    if a.md:
        a.md.write_text(markdown(a.pcap))
    s = summarize(a.pcap, json.loads(a.scanner_stats.read_text()) if a.scanner_stats else None)
    if a.json:
        a.json.write_text(json.dumps(s, indent=1))
    print(json.dumps(s, indent=1))


if __name__ == "__main__":
    main()
