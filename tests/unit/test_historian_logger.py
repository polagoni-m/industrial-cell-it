"""Historian logger without a database: OPC UA notification -> deadband -> pending rows."""

from datetime import UTC, datetime
from types import SimpleNamespace

from cell.historian import logger as hl

TAGS = {"PLC.Heartbeat": {"deadband": 50.0, "max_interval_s": 5.0},
        "Production.Good": {"deadband": 0.0, "max_interval_s": 60.0}}
IDS = {"PLC.Heartbeat": 7, "Production.Good": 9}


def notification(nodeid: str, good: bool | None):
    status = None if good is None else SimpleNamespace(is_good=lambda: good)
    node = SimpleNamespace(nodeid=SimpleNamespace(to_string=lambda: nodeid))
    data = SimpleNamespace(monitored_item=SimpleNamespace(Value=SimpleNamespace(StatusCode=status)))
    return node, data


def test_offer_applies_per_tag_deadband():
    lg = hl.Logger(IDS, TAGS)
    for i, hb in enumerate([0, 10, 49, 51, 60, 102]):
        lg.offer("PLC.Heartbeat", hb, 0, ts=1000.0 + i * 0.1)
    for i, good in enumerate([0, 0, 1]):
        lg.offer("Production.Good", good, 0, ts=1000.0 + i)
    assert [(r[1], r[2]) for r in lg.pending] == [(7, 0), (7, 51), (7, 102), (9, 0), (9, 1)]
    assert lg.pending[0][0] == datetime.fromtimestamp(1000.0, UTC)
    assert lg.current == {"PLC.Heartbeat": (102.0, 0), "Production.Good": (1.0, 0)}
    assert lg.filters["PLC.Heartbeat"].received == 6 and lg.filters["PLC.Heartbeat"].stored == 3


def test_reoffer_lets_max_interval_store_a_flat_signal(monkeypatch):
    lg = hl.Logger(IDS, TAGS)
    lg.offer("PLC.Heartbeat", 5, 0, ts=0.0)
    now = [1.0]
    monkeypatch.setattr(hl.time, "time", lambda: now[0])
    lg.reoffer()
    assert len(lg.pending) == 1  # 1 s later, unchanged: not stored
    now[0] = 5.0
    lg.reoffer()
    assert len(lg.pending) == 2 and lg.pending[-1][2] == 5.0  # max interval reached: keep-alive row


def test_datachange_maps_nodes_quality_and_missing_values():
    lg = hl.Logger(IDS, TAGS)
    lg.by_node = {"ns=2;s=Good": "Production.Good"}
    node, data = notification("ns=2;s=Unknown", True)
    lg.datachange_notification(node, 3, data)
    assert lg.pending == []  # node not subscribed by this logger: ignored
    node, data = notification("ns=2;s=Good", None)
    lg.datachange_notification(node, 4, data)  # no status code counts as good
    node, data = notification("ns=2;s=Good", False)
    lg.datachange_notification(node, None, data)  # bad quality, no value
    assert [(r[1], r[2], r[3]) for r in lg.pending] == [(9, 4.0, 0), (9, None, 1)]
    assert lg.current["Production.Good"] == (0.0, 1)


def test_flush_with_nothing_pending_does_not_touch_the_database():
    lg = hl.Logger(IDS, TAGS)
    assert lg.flush(conn=None) == 0


def test_conninfo_reads_environment(monkeypatch):
    for k, v in {"HISTORIAN_DB_HOST": "db1", "HISTORIAN_DB_NAME": "h", "HISTORIAN_DB_USER": "u",
                 "HISTORIAN_DB_PASSWORD": "p"}.items():
        monkeypatch.setenv(k, v)
    assert hl.conninfo() == "host=db1 dbname=h user=u password=p"


def test_load_tags_fills_defaults(tmp_path):
    f = tmp_path / "tags.yaml"
    f.write_text("defaults: {deadband: 1, max_interval_s: 30}\ntags:\n  A: {}\n  B: {deadband: 5}\n  C:\n")
    assert hl.load_tags(f) == {"A": {"deadband": 1.0, "max_interval_s": 30.0},
                               "B": {"deadband": 5.0, "max_interval_s": 30.0},
                               "C": {"deadband": 1.0, "max_interval_s": 30.0}}
