"""FAT section MES: work order end to end through the ops/enterprise path."""

import os
import time

import httpx

from tests.system.conftest import clean_cell

MES = os.environ.get("MES_URL", "http://172.30.40.30:8000")


def test_mes_work_order_end_to_end(plc, plant, record):
    """FAT-MES-01 Work order via the MES REST API: release downloads the recipe through the gateway, start runs the cell, the MES closes the order with counts matching the bins."""
    clean_cell(plc, plant, qty=1)
    h = httpx.Client(base_url=MES, timeout=10)
    h.post("/products", json={"name": "fat-part", "recipe_id": 77, "speed_mm_s": 400, "pick_timeout_ds": 300,
                              "reject_bad": 1, "ideal_cycle_s": 3.6}).raise_for_status()
    plant.post("/reset")
    plant.post("/parts/defects", json={"defects": [False, False, True, False, False]})
    wo = h.post("/work-orders", json={"product": "fat-part", "qty": 5}).json()
    t0 = time.perf_counter()
    rel = h.post(f"/work-orders/{wo['id']}/release")
    rel_ms = (time.perf_counter() - t0) * 1000
    rel.raise_for_status()
    st = plc.status()
    assert st["H_RecipeActive"] == 77 and st["H_WoActive"] == wo["id"] and st["H_TargetQty"] == 5
    again = h.post(f"/work-orders/{wo['id']}/release")  # illegal transition
    h.post(f"/work-orders/{wo['id']}/start").raise_for_status()
    t1 = time.time()
    w = None
    while time.time() - t1 < 120:
        w = h.get(f"/work-orders/{wo['id']}").json()
        if w["state"] == "COMPLETED":
            break
        time.sleep(0.5)
    bins = plant.get("/state").json()["bins"]
    record(release_ms=round(rel_ms, 1), second_release_status=again.status_code, state=w["state"], good=w["good"],
           scrap=w["scrap"], bins=bins, oee=w["oee"])
    assert again.status_code == 409
    assert w["state"] == "COMPLETED" and (w["good"], w["scrap"]) == (4, 1)
    assert bins["good"] == 4 and bins["reject"] == 1
    assert 0 < w["oee"]["availability"] <= 1 and w["oee"]["quality"] == 0.8
