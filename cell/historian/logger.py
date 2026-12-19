"""Historian logger: OPC UA subscription -> deadband filter -> PostgreSQL.

Connects to the cell's OPC UA server with Basic256Sha256 SignAndEncrypt and
its own pinned client certificate, subscribes to the tags in
config/historian_tags.yaml (100 ms publishing interval), applies the
per-tag exception deadband and writes the stored values with COPY in
batches every 0.5 s. Reconnects on loss; while disconnected, one bad-quality
row per tag marks the gap.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import yaml

from cell.historian.deadband import DeadbandFilter
from cell.opcua.client import connect_secure, make_client, tag_nodes

log = logging.getLogger("historian")
ROOT = Path(__file__).resolve().parents[2]


def conninfo() -> str:
    e = os.environ
    return (f"host={e.get('HISTORIAN_DB_HOST', 'postgres')} dbname={e.get('HISTORIAN_DB_NAME', 'historian')} "
            f"user={e.get('HISTORIAN_DB_USER', 'historian')} password={e.get('HISTORIAN_DB_PASSWORD', '')}")


def load_tags(path: Path = ROOT / "config" / "historian_tags.yaml") -> dict[str, dict]:
    doc = yaml.safe_load(path.read_text())
    d = doc.get("defaults", {})
    return {p: {"deadband": float((c or {}).get("deadband", d.get("deadband", 0))),
                "max_interval_s": float((c or {}).get("max_interval_s", d.get("max_interval_s", 60)))}
            for p, c in doc["tags"].items()}


def init_db(conn: psycopg.Connection, tags: dict[str, dict]) -> dict[str, int]:
    conn.execute((ROOT / "cell" / "historian" / "schema.sql").read_text())
    ids = {}
    for path, cfg in tags.items():
        row = conn.execute(
            "INSERT INTO tag (path, deadband, max_interval_s) VALUES (%s, %s, %s) "
            "ON CONFLICT (path) DO UPDATE SET deadband = EXCLUDED.deadband, max_interval_s = EXCLUDED.max_interval_s "
            "RETURNING id", (path, cfg["deadband"], cfg["max_interval_s"])).fetchone()
        ids[path] = row[0]
    conn.commit()
    return ids


class Logger:
    def __init__(self, ids: dict[str, int], tags: dict[str, dict]):
        self.ids = ids
        self.filters = {p: DeadbandFilter(c["deadband"], c["max_interval_s"]) for p, c in tags.items()}
        self.current: dict[str, tuple[float, int]] = {}
        self.pending: list[tuple[datetime, int, float | None, int]] = []
        self.by_node: dict[str, str] = {}

    def offer(self, path: str, value: float | None, quality: int, ts: float | None = None) -> None:
        ts = time.time() if ts is None else ts
        v = 0.0 if value is None else float(value)
        self.current[path] = (v, quality)
        if self.filters[path].offer(ts, v, quality):
            self.pending.append((datetime.fromtimestamp(ts, UTC), self.ids[path], value, quality))

    # asyncua subscription handler
    def datachange_notification(self, node, val, data) -> None:
        path = self.by_node.get(node.nodeid.to_string())
        if path is None:
            return
        dv = data.monitored_item.Value
        good = dv.StatusCode is None or dv.StatusCode.is_good()
        value = None if val is None else float(val)
        self.offer(path, value, 0 if good else 1)

    def reoffer(self) -> None:
        for path, (v, q) in list(self.current.items()):
            self.offer(path, v, q)

    def flush(self, conn: psycopg.Connection) -> int:
        rows, self.pending = self.pending, []
        if rows:
            with conn.cursor() as cur, cur.copy("COPY sample (ts, tag_id, value, quality) FROM STDIN") as cp:
                for r in rows:
                    cp.write_row(r)
            conn.commit()
        return len(rows)

    def write_stats(self, conn: psycopg.Connection) -> None:
        with conn.cursor() as cur:
            for p, f in self.filters.items():
                cur.execute("INSERT INTO logger_stats (tag_id, received, stored) VALUES (%s, %s, %s)",
                            (self.ids[p], f.received, f.stored))
        conn.commit()


async def run(args: argparse.Namespace) -> None:
    tags = load_tags()
    conn = await asyncio.to_thread(psycopg.connect, conninfo())
    ids = init_db(conn, tags)
    lg = Logger(ids, tags)
    last_stats = time.monotonic()
    while True:
        client = make_client(args.opcua, args.pki, "historian")
        try:
            await connect_secure(client)
            nodes = await tag_nodes(client, list(tags))
            lg.by_node = {n.nodeid.to_string(): p for p, n in nodes.items()}
            sub = await client.create_subscription(100, lg)
            await sub.subscribe_data_change(list(nodes.values()), sampling_interval=100)
            log.info("subscribed to %d tags", len(nodes))
            tick = 0
            while True:
                await asyncio.sleep(0.5)
                tick += 1
                if tick % 2 == 0:
                    lg.reoffer()
                n = await asyncio.to_thread(lg.flush, conn)
                if n:
                    log.debug("stored %d rows", n)
                if time.monotonic() - last_stats > 10:
                    await asyncio.to_thread(lg.write_stats, conn)
                    last_stats = time.monotonic()
                await client.check_connection()
        except Exception as e:  # noqa: BLE001 - reconnect on any OPC UA / network error
            log.warning("OPC UA connection lost or refused (%s); retrying", type(e).__name__)
            for p in list(lg.current):
                lg.offer(p, None, 1)
            await asyncio.to_thread(lg.flush, conn)
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(2.0)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--opcua", default="opc.tcp://opcua:4840")
    ap.add_argument("--pki", type=Path, default=Path("/pki"))
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("asyncua").setLevel(logging.ERROR)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
