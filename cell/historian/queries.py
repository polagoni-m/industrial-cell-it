"""Historian read queries (PostgreSQL).

raw            stored samples of one tag in a time range
downsample     fixed buckets (date_bin): avg / min / max / count per bucket
latest         last stored value of every tag (LATERAL index probe per tag;
               the DISTINCT ON form is kept for the benchmark)
time_weighted  time-weighted average of a step signal over a range
"""

from __future__ import annotations

from datetime import datetime

import psycopg

RAW = """
SELECT s.ts, s.value, s.quality FROM sample s JOIN tag t ON t.id = s.tag_id
WHERE t.path = %(tag)s AND s.ts >= %(t0)s AND s.ts < %(t1)s ORDER BY s.ts
"""

DOWNSAMPLE = """
SELECT date_bin(%(bucket)s::interval, s.ts, %(t0)s) AS bucket,
       avg(s.value) AS avg, min(s.value) AS min, max(s.value) AS max, count(*) AS n
FROM sample s JOIN tag t ON t.id = s.tag_id
WHERE t.path = %(tag)s AND s.ts >= %(t0)s AND s.ts < %(t1)s AND s.quality = 0
GROUP BY bucket ORDER BY bucket
"""

# latest value per tag: one backward index probe per tag on (tag_id, ts)
LATEST = """
SELECT t.path, s.ts, s.value, s.quality
FROM tag t CROSS JOIN LATERAL (
  SELECT ts, value, quality FROM sample
  WHERE tag_id = t.id ORDER BY ts DESC LIMIT 1
) s
ORDER BY t.id
"""

# the obvious form; it sorts/scans the whole table (kept for the benchmark)
LATEST_DISTINCT_ON = """
SELECT DISTINCT ON (s.tag_id) t.path, s.ts, s.value, s.quality
FROM sample s JOIN tag t ON t.id = s.tag_id
ORDER BY s.tag_id, s.ts DESC
"""

# step interpolation: each stored value holds until the next one
TIME_WEIGHTED = """
WITH s AS (
  SELECT s.ts, s.value, lead(s.ts, 1, %(t1)s::timestamptz) OVER (ORDER BY s.ts) AS ts_next
  FROM sample s JOIN tag t ON t.id = s.tag_id
  WHERE t.path = %(tag)s AND s.ts >= %(t0)s AND s.ts < %(t1)s AND s.quality = 0
)
SELECT sum(value * extract(epoch FROM ts_next - ts)) / nullif(sum(extract(epoch FROM ts_next - ts)), 0)
FROM s
"""


def raw(conn: psycopg.Connection, tag: str, t0: datetime, t1: datetime) -> list[tuple]:
    return conn.execute(RAW, {"tag": tag, "t0": t0, "t1": t1}).fetchall()


def downsample(conn: psycopg.Connection, tag: str, t0: datetime, t1: datetime, bucket: str = "10 seconds") -> list[tuple]:
    return conn.execute(DOWNSAMPLE, {"tag": tag, "t0": t0, "t1": t1, "bucket": bucket}).fetchall()


def latest(conn: psycopg.Connection, distinct_on: bool = False) -> list[tuple]:
    return conn.execute(LATEST_DISTINCT_ON if distinct_on else LATEST).fetchall()


def time_weighted(conn: psycopg.Connection, tag: str, t0: datetime, t1: datetime) -> float | None:
    row = conn.execute(TIME_WEIGHTED, {"tag": tag, "t0": t0, "t1": t1}).fetchone()
    return None if row is None or row[0] is None else float(row[0])
