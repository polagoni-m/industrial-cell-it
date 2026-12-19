"""Small MES (Level 3): product definitions, work orders, recipe download,
production response and OEE, behind a REST API.

Flows (all from the ops zone):
  * writes to the PLC (recipe block, start/stop/reset) go through the Modbus
    allow-list gateway (gw:5020) - the MES has no route to the PLC itself;
  * live cell state and counts are read from the OPC UA server
    (Basic256Sha256 SignAndEncrypt, pinned certificates);
  * work orders, events and the equipment state log live in PostgreSQL.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from cell import iomap
from cell.historian.logger import conninfo
from cell.mes import isa95, oee
from cell.opcua.client import connect_secure, make_client, tag_nodes
from cell.plcclient import PlcClient, PlcError

log = logging.getLogger("mes")

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS mes;
CREATE TABLE IF NOT EXISTS mes.product_definition (
  id serial PRIMARY KEY, name text UNIQUE NOT NULL, recipe_id integer UNIQUE NOT NULL,
  speed_mm_s integer NOT NULL, pick_timeout_ds integer NOT NULL, reject_bad integer NOT NULL,
  ideal_cycle_s double precision NOT NULL);
CREATE TABLE IF NOT EXISTS mes.work_order (
  id serial PRIMARY KEY, product_id integer NOT NULL REFERENCES mes.product_definition(id),
  qty integer NOT NULL, state text NOT NULL DEFAULT 'CREATED',
  created_at timestamptz NOT NULL DEFAULT now(), released_at timestamptz, started_at timestamptz,
  completed_at timestamptz, good integer NOT NULL DEFAULT 0, scrap integer NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS mes.event (
  id bigserial PRIMARY KEY, ts timestamptz NOT NULL DEFAULT now(), wo_id integer, kind text NOT NULL,
  detail jsonb);
CREATE TABLE IF NOT EXISTS mes.equipment_state (ts timestamptz NOT NULL, state text NOT NULL);
"""


class Db:
    def __init__(self, info: str):
        self.conn = psycopg.connect(info, autocommit=True)
        self.lock = threading.Lock()

    def q(self, sql: str, args: tuple | dict = ()) -> list[tuple]:
        with self.lock:
            cur = self.conn.execute(sql, args)
            return cur.fetchall() if cur.description else []


class ProductIn(BaseModel):
    name: str
    recipe_id: int = Field(ge=1, le=32767)
    speed_mm_s: int
    pick_timeout_ds: int = 300
    reject_bad: int = 1
    ideal_cycle_s: float = Field(gt=0)


class WorkOrderIn(BaseModel):
    product: str
    qty: int = Field(ge=1, le=10000)


class Mes:
    def __init__(self):
        self.db: Db | None = None
        gw = os.environ.get("MES_GATEWAY", "gw:5020")
        host, port = gw.rsplit(":", 1)
        self.plc = PlcClient(host, int(port))
        self.live: dict[str, Any] = {"connected": False}
        self.last_state: str | None = None

    # ------------------------------------------------------------ database
    def init_db(self) -> None:
        for _ in range(60):
            try:
                self.db = Db(conninfo())
                break
            except psycopg.OperationalError:
                time.sleep(1.0)
        if self.db is None:
            raise RuntimeError("database not reachable")
        self.db.q(SCHEMA)

    def event(self, kind: str, wo_id: int | None = None, **detail) -> None:
        self.db.q("INSERT INTO mes.event (wo_id, kind, detail) VALUES (%s, %s, %s)",
                  (wo_id, kind, json.dumps(detail)))

    def wo(self, wo_id: int) -> dict:
        rows = self.db.q(
            "SELECT w.id, w.qty, w.state, w.created_at, w.released_at, w.started_at, w.completed_at, w.good, w.scrap,"
            " p.name, p.recipe_id, p.speed_mm_s, p.pick_timeout_ds, p.reject_bad, p.ideal_cycle_s "
            "FROM mes.work_order w JOIN mes.product_definition p ON p.id = w.product_id WHERE w.id = %s", (wo_id,))
        if not rows:
            raise HTTPException(404, f"work order {wo_id} not found")
        keys = ["id", "qty", "state", "created_at", "released_at", "started_at", "completed_at", "good", "scrap",
                "product", "recipe_id", "speed_mm_s", "pick_timeout_ds", "reject_bad", "ideal_cycle_s"]
        return dict(zip(keys, rows[0], strict=True))

    def set_state(self, wo_id: int, new: str, ts_col: str | None = None) -> None:
        cur = self.wo(wo_id)["state"]
        try:
            isa95.check_transition(cur, new)
        except isa95.TransitionError as e:
            raise HTTPException(409, str(e)) from e
        if ts_col:
            self.db.q(f"UPDATE mes.work_order SET state = %s, {ts_col} = now() WHERE id = %s", (new, wo_id))
        else:
            self.db.q("UPDATE mes.work_order SET state = %s WHERE id = %s", (new, wo_id))
        self.event("state", wo_id, state=new)

    # ------------------------------------------------------------ OEE
    def oee_for(self, w: dict) -> dict | None:
        if not w["started_at"]:
            return None
        t0 = w["started_at"].timestamp()
        t1 = (w["completed_at"] or datetime.now(UTC)).timestamp()
        rows = self.db.q("SELECT ts, state FROM mes.equipment_state WHERE ts <= to_timestamp(%s) ORDER BY ts", (t1,))
        trans = [(r[0].timestamp(), r[1]) for r in rows]
        good, scrap = w["good"], w["scrap"]
        if w["state"] == "RUNNING":
            good, scrap = self.live.get("Production.Good", good), self.live.get("Production.Scrap", scrap)
        return oee.compute(trans, t0, t1, good, scrap, w["ideal_cycle_s"]).as_dict()

    # ------------------------------------------------------------ monitor
    async def monitor(self) -> None:
        """Follow the cell over OPC UA: state log, live counts, order completion."""
        pki = Path(os.environ.get("MES_PKI", "/pki"))
        url = os.environ.get("MES_OPCUA", "opc.tcp://opcua:4840")
        paths = ["PLC.State", "PLC.WorkOrder", "PLC.Alarms", "PLC.AlarmText", "Production.Good",
                 "Production.Scrap", "Production.LastCycleMs"]
        while True:
            client = make_client(url, pki, "mes")
            try:
                await connect_secure(client)
                nodes = await tag_nodes(client, paths)
                self.live["connected"] = True
                while True:
                    vals = await client.read_values(list(nodes.values()))
                    for p, v in zip(paths, vals, strict=True):
                        self.live[p] = v
                    self.live["ts"] = time.time()
                    await asyncio.to_thread(self.on_sample)
                    await asyncio.sleep(0.25)
            except Exception as e:  # noqa: BLE001
                self.live["connected"] = False
                log.warning("OPC UA monitor: %s; retrying", type(e).__name__)
                with contextlib.suppress(Exception):
                    await client.disconnect()
                await asyncio.sleep(2.0)

    def on_sample(self) -> None:
        state = self.live.get("PLC.State")
        if state and state != self.last_state:
            self.db.q("INSERT INTO mes.equipment_state (ts, state) VALUES (now(), %s)", (state,))
            self.last_state = state
        if state == "COMPLETE":
            rows = self.db.q("SELECT id FROM mes.work_order WHERE state = 'RUNNING' AND id = %s",
                             (self.live.get("PLC.WorkOrder"),))
            for (wo_id,) in rows:
                good, scrap = self.live["Production.Good"], self.live["Production.Scrap"]
                self.db.q("UPDATE mes.work_order SET good = %s, scrap = %s WHERE id = %s", (good, scrap, wo_id))
                self.set_state(wo_id, "COMPLETED", "completed_at")
                w = self.wo(wo_id)
                self.event("production_response", wo_id, good=good, scrap=scrap, oee=self.oee_for(w))


mes = Mes()


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(mes.init_db)
    task = asyncio.create_task(mes.monitor())
    yield
    task.cancel()


app = FastAPI(title="industrial-cell-it MES", lifespan=lifespan)


@app.exception_handler(isa95.TransitionError)
async def transition_error(request, exc: isa95.TransitionError):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": str(exc)})


def _gw(fn, *args):
    try:
        return fn(*args)
    except PlcError as e:
        raise HTTPException(502, f"gateway/PLC error: {e}") from e


@app.get("/health")
def health() -> dict:
    return {"ok": mes.db is not None, "opcua": mes.live.get("connected", False)}


@app.get("/cell")
def cell() -> dict:
    return mes.live


@app.post("/products", status_code=201)
def create_product(p: ProductIn) -> dict:
    try:
        isa95.Recipe(p.recipe_id, p.speed_mm_s, p.pick_timeout_ds, p.reject_bad).validate()
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    try:
        rows = mes.db.q(
            "INSERT INTO mes.product_definition (name, recipe_id, speed_mm_s, pick_timeout_ds, reject_bad, ideal_cycle_s) "
            "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (name) DO UPDATE SET recipe_id = EXCLUDED.recipe_id, "
            "speed_mm_s = EXCLUDED.speed_mm_s, pick_timeout_ds = EXCLUDED.pick_timeout_ds, "
            "reject_bad = EXCLUDED.reject_bad, ideal_cycle_s = EXCLUDED.ideal_cycle_s RETURNING id",
            (p.name, p.recipe_id, p.speed_mm_s, p.pick_timeout_ds, p.reject_bad, p.ideal_cycle_s))
    except psycopg.errors.UniqueViolation as e:
        raise HTTPException(409, f"recipe id {p.recipe_id} already belongs to another product") from e
    return {"id": rows[0][0], **p.model_dump()}


@app.get("/products")
def list_products() -> list[dict]:
    rows = mes.db.q("SELECT id, name, recipe_id, speed_mm_s, pick_timeout_ds, reject_bad, ideal_cycle_s "
                    "FROM mes.product_definition ORDER BY id")
    keys = ["id", "name", "recipe_id", "speed_mm_s", "pick_timeout_ds", "reject_bad", "ideal_cycle_s"]
    return [dict(zip(keys, r, strict=True)) for r in rows]


@app.post("/work-orders", status_code=201)
def create_wo(w: WorkOrderIn) -> dict:
    rows = mes.db.q("SELECT id FROM mes.product_definition WHERE name = %s", (w.product,))
    if not rows:
        raise HTTPException(404, f"product {w.product} not defined")
    wo_id = mes.db.q("INSERT INTO mes.work_order (product_id, qty) VALUES (%s, %s) RETURNING id",
                     (rows[0][0], w.qty))[0][0]
    if wo_id > 32767:
        raise HTTPException(500, "work order number exceeds the PLC's 16-bit field")
    mes.event("created", wo_id, product=w.product, qty=w.qty)
    return mes.wo(wo_id)


@app.get("/work-orders/{wo_id}")
def get_wo(wo_id: int) -> dict:
    w = mes.wo(wo_id)
    w["oee"] = mes.oee_for(w)
    return w


@app.post("/work-orders/{wo_id}/release")
def release(wo_id: int) -> dict:
    w = mes.wo(wo_id)
    isa95.check_transition(w["state"], "RELEASED")
    r = isa95.Recipe(w["recipe_id"], w["speed_mm_s"], w["pick_timeout_ds"], w["reject_bad"])
    words = r.words(w["qty"], wo_id)
    status = _gw(mes.plc.download_recipe, *words)
    name = iomap.RECIPE_STATUS.get(status, str(status))
    mes.event("recipe_download", wo_id, words=words, plc_status=name)
    if status != 1:
        raise HTTPException(409, f"PLC rejected the recipe: {name}")
    mes.set_state(wo_id, "RELEASED", "released_at")
    return mes.wo(wo_id)


@app.post("/work-orders/{wo_id}/start")
def start(wo_id: int) -> dict:
    w = mes.wo(wo_id)
    isa95.check_transition(w["state"], "RUNNING")
    st = _gw(mes.plc.status)
    if st["H_WoActive"] != wo_id:
        raise HTTPException(409, f"PLC holds work order {st['H_WoActive']}, not {wo_id}; release again")
    _gw(mes.plc.command, iomap.CMD_START)
    try:
        mes.plc.wait_for(lambda s: s["H_State"] in (iomap.ST_STARTING, iomap.ST_RUNNING, iomap.ST_COMPLETE), 3.0)
    except (TimeoutError, PlcError) as e:
        st = _gw(mes.plc.status)
        raise HTTPException(409, f"cell did not start: state {st['state_name']}, alarms "
                                 f"{iomap.alarm_names(st['H_Alarms'])}") from e
    mes.set_state(wo_id, "RUNNING", "started_at")
    return mes.wo(wo_id)


@app.post("/work-orders/{wo_id}/abort")
def abort(wo_id: int) -> dict:
    w = mes.wo(wo_id)
    isa95.check_transition(w["state"], "ABORTED")
    if w["state"] == "RUNNING":
        _gw(mes.plc.command, iomap.CMD_STOP)
    mes.set_state(wo_id, "ABORTED", "completed_at")
    return mes.wo(wo_id)


@app.post("/cell/reset")
def reset() -> dict:
    _gw(mes.plc.command, iomap.CMD_RESET)
    mes.event("cell_reset")
    return {"ok": True}


@app.post("/cell/resume")
def resume() -> dict:
    """Restart the cell after a stop/fault for the RUNNING work order."""
    _gw(mes.plc.command, iomap.CMD_START)
    mes.event("cell_resume")
    return {"ok": True}
