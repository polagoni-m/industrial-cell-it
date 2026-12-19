"""Historian measurements.

1. Logging from the real run: rows per tag, notifications received vs rows
   stored (deadband effect), from the `sample` and `logger_stats` tables.
2. Query latency on a SYNTHETIC backfill: 20 tags x 24 h at 1 Hz
   (1,728,000 rows of a sawtooth signal written by COPY under a separate
   `synthetic.*` tag namespace and deleted afterwards), plus the same queries
   on the real run data. Each query is run 30 times (the latest-value queries
   10 times on the backfill); median and p95 are reported.
3. Bulk insert rate: COPY of the synthetic rows.

Writes results/historian/historian_bench.json.
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg

from cell.historian import queries
from cell.historian.logger import conninfo

N_TAGS, HOURS = 20, 24


def timed(fn, n: int = 30) -> dict:
    xs = []
    for _ in range(n):
        t0 = time.perf_counter()
        out = fn()
        xs.append((time.perf_counter() - t0) * 1000)
    xs.sort()
    return {"median_ms": round(statistics.median(xs), 2), "p95_ms": round(xs[int(0.95 * (len(xs) - 1))], 2),
            "rows_returned": len(out) if isinstance(out, list) else 1}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=Path("results/historian"))
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    res: dict = {}
    with psycopg.connect(conninfo(), autocommit=True) as conn:
        # ---- 1. real logging
        per_tag = conn.execute(
            "SELECT t.path, t.deadband, count(s.*), min(s.ts), max(s.ts) FROM tag t LEFT JOIN sample s ON s.tag_id = t.id "
            "WHERE t.path NOT LIKE 'synthetic.%' GROUP BY t.path, t.deadband ORDER BY t.path").fetchall()
        stats = dict(((p, (r, s)) for p, r, s in conn.execute(
            "SELECT DISTINCT ON (t.path) t.path, ls.received, ls.stored FROM logger_stats ls JOIN tag t ON t.id = ls.tag_id "
            "ORDER BY t.path, ls.ts DESC").fetchall()))
        t_first = min(r[3] for r in per_tag if r[3])
        t_last = max(r[4] for r in per_tag if r[4])
        res["real"] = {
            "tags": len(per_tag),
            "rows": sum(r[2] for r in per_tag),
            "span_h": round((t_last - t_first).total_seconds() / 3600, 2),
            "received_total": sum(v[0] for v in stats.values()),
            "stored_total": sum(v[1] for v in stats.values()),
            "per_tag": {p: {"deadband": db, "rows": n, "received": stats.get(p, (None,))[0],
                            "stored": stats.get(p, (None, None))[1]} for p, db, n, _, _ in per_tag},
        }
        hb = stats.get("PLC.Heartbeat")
        if hb:
            res["real"]["heartbeat_reduction"] = round(1 - hb[1] / hb[0], 4)
        t1 = t_last + timedelta(seconds=1)
        t0 = t1 - timedelta(hours=1)
        res["real_queries"] = {
            "raw_good_count_1h": timed(lambda: queries.raw(conn, "Production.Good", t0, t1)),
            "downsample_speed_1h_10s": timed(lambda: queries.downsample(conn, "Conveyor.SpeedMmS", t0, t1, "10 seconds")),
            "latest_all_tags": timed(lambda: queries.latest(conn)),
            "time_weighted_speed_1h": timed(lambda: queries.time_weighted(conn, "Conveyor.SpeedMmS", t0, t1)),
        }

        # ---- 2/3. synthetic backfill
        conn.execute("DELETE FROM sample WHERE tag_id IN (SELECT id FROM tag WHERE path LIKE 'synthetic.%')")
        conn.execute("DELETE FROM tag WHERE path LIKE 'synthetic.%'")
        ids = [conn.execute("INSERT INTO tag (path, deadband, max_interval_s) VALUES (%s, 0, 60) RETURNING id",
                            (f"synthetic.T{i:02d}",)).fetchone()[0] for i in range(N_TAGS)]
        base = datetime(2026, 1, 1, tzinfo=UTC)
        n = N_TAGS * HOURS * 3600
        t_ins = time.perf_counter()
        with conn.cursor() as cur, cur.copy("COPY sample (ts, tag_id, value, quality) FROM STDIN") as cp:
            for k, tid in enumerate(ids):
                for sec in range(HOURS * 3600):
                    cp.write_row((base + timedelta(seconds=sec), tid, (sec % 600) / 10.0 + k, 0))
        ins_s = time.perf_counter() - t_ins
        conn.execute("ANALYZE sample")
        size = conn.execute("SELECT pg_total_relation_size('sample')").fetchone()[0]
        res["synthetic"] = {"tags": N_TAGS, "hours": HOURS, "rows": n, "copy_s": round(ins_s, 2),
                            "copy_rows_per_s": round(n / ins_s), "sample_table_bytes_with_synthetic": size}
        # both latest-value forms must return the same rows before they are timed
        lat, dis = sorted(queries.latest(conn)), sorted(queries.latest(conn, distinct_on=True))
        if lat != dis:
            raise SystemExit("latest-value queries disagree: LATERAL vs DISTINCT ON")
        res["synthetic"]["latest_queries_identical_rows"] = len(lat)
        s0, s1 = base + timedelta(hours=12), base + timedelta(hours=13)
        day1 = base + timedelta(hours=HOURS)
        res["synthetic_queries"] = {
            "raw_1_tag_1h": timed(lambda: queries.raw(conn, "synthetic.T05", s0, s1)),
            "downsample_1_tag_24h_1min": timed(lambda: queries.downsample(conn, "synthetic.T05", base, day1, "1 minute")),
            "downsample_1_tag_24h_1h": timed(lambda: queries.downsample(conn, "synthetic.T05", base, day1, "1 hour")),
            "time_weighted_1_tag_24h": timed(lambda: queries.time_weighted(conn, "synthetic.T05", base, day1)),
            "latest_all_tags": timed(lambda: queries.latest(conn), n=10),
            "latest_all_tags_distinct_on": timed(lambda: queries.latest(conn, distinct_on=True), n=10),
        }
        conn.execute("DELETE FROM sample WHERE tag_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM tag WHERE id = ANY(%s)", (ids,))
    (a.out / "historian_bench.json").write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps({k: v for k, v in res.items() if k != "real"} | {"real_rows": res["real"]["rows"]}, indent=1))


if __name__ == "__main__":
    main()
