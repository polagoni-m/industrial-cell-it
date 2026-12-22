"""Historian schema, COPY writer and read queries against a real PostgreSQL.

Opt-in: skipped unless HISTORIAN_TEST_DSN points at an empty scratch
database, e.g.

    docker run -d --rm --name icit-pg-test -e POSTGRES_PASSWORD=test -p 55432:5432 postgres:16-alpine
    HISTORIAN_TEST_DSN="host=127.0.0.1 port=55432 user=postgres password=test dbname=postgres" \
        python -m pytest tests/unit/test_historian_queries_pg.py
    docker stop icit-pg-test

The tables are dropped before and after the test.
"""

import os
from datetime import UTC, datetime, timedelta

import pytest

psycopg = pytest.importorskip("psycopg")

from cell.historian import logger as hl  # noqa: E402
from cell.historian import queries as q  # noqa: E402

DSN = os.environ.get("HISTORIAN_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="HISTORIAN_TEST_DSN not set (needs a scratch PostgreSQL)")

T0 = datetime(2026, 1, 1, tzinfo=UTC)
TAGS = {"Conveyor.SpeedMmS": {"deadband": 0.0, "max_interval_s": 3600.0},
        "Production.Good": {"deadband": 0.0, "max_interval_s": 3600.0}}


def drop(conn):
    conn.execute("DROP TABLE IF EXISTS logger_stats, sample, tag")
    conn.commit()


@pytest.fixture
def conn():
    c = psycopg.connect(DSN)
    drop(c)
    yield c
    drop(c)
    c.close()


@pytest.fixture
def loaded(conn):
    ids = hl.init_db(conn, TAGS)
    assert hl.init_db(conn, TAGS) == ids  # idempotent: same ids on restart
    lg = hl.Logger(ids, TAGS)
    base = T0.timestamp()
    # speed: 0 for 10 s, 500 for 30 s, then 100 for 20 s (step signal over 60 s)
    for t, v in [(0, 0), (10, 500), (40, 100)]:
        lg.offer("Conveyor.SpeedMmS", v, 0, ts=base + t)
    lg.offer("Conveyor.SpeedMmS", None, 1, ts=base + 50)  # bad-quality gap marker
    for t in range(0, 60, 5):
        lg.offer("Production.Good", t // 5, 0, ts=base + t)
    assert lg.flush(conn) == 4 + 12
    assert lg.pending == [] and lg.flush(conn) == 0
    lg.write_stats(conn)
    return conn, ids


def test_raw_returns_rows_in_range_in_order(loaded):
    conn, _ = loaded
    rows = q.raw(conn, "Conveyor.SpeedMmS", T0, T0 + timedelta(seconds=45))
    assert [(r[0] - T0).total_seconds() for r in rows] == [0, 10, 40]
    assert [r[1] for r in rows] == [0, 500, 100]
    assert q.raw(conn, "No.Such.Tag", T0, T0 + timedelta(hours=1)) == []


def test_downsample_buckets_skip_bad_quality(loaded):
    conn, _ = loaded
    rows = q.downsample(conn, "Production.Good", T0, T0 + timedelta(minutes=1), bucket="20 seconds")
    assert [(r[0] - T0).total_seconds() for r in rows] == [0, 20, 40]
    assert [(r[1], r[2], r[3], r[4]) for r in rows] == [(1.5, 0, 3, 4), (5.5, 4, 7, 4), (9.5, 8, 11, 4)]
    speed = q.downsample(conn, "Conveyor.SpeedMmS", T0, T0 + timedelta(minutes=1), bucket="1 minute")
    assert len(speed) == 1 and speed[0][4] == 3  # the quality=1 row is left out


def test_time_weighted_average_of_a_step_signal(loaded):
    conn, _ = loaded
    # good rows: 0 over [0,10), 500 over [10,40), 100 over [40,60) -> (0*10 + 500*30 + 100*20) / 60
    avg = q.time_weighted(conn, "Conveyor.SpeedMmS", T0, T0 + timedelta(seconds=60))
    assert avg == pytest.approx((500 * 30 + 100 * 20) / 60)
    assert q.time_weighted(conn, "Conveyor.SpeedMmS", T0 - timedelta(hours=2), T0 - timedelta(hours=1)) is None


def test_latest_lateral_and_distinct_on_agree(loaded):
    conn, ids = loaded
    lateral = q.latest(conn)
    assert lateral == q.latest(conn, distinct_on=True)
    by_path = {r[0]: r for r in lateral}
    assert by_path["Conveyor.SpeedMmS"][2] is None and by_path["Conveyor.SpeedMmS"][3] == 1
    assert by_path["Production.Good"][2] == 11 and (by_path["Production.Good"][1] - T0).total_seconds() == 55
    stats = conn.execute("SELECT tag_id, received, stored FROM logger_stats ORDER BY tag_id").fetchall()
    assert stats == [(ids["Conveyor.SpeedMmS"], 4, 4), (ids["Production.Good"], 12, 12)]
