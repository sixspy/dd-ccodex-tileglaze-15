"""tileglaze-15 · API 口径：装车工席、装车钮灰、未扫请求退回地面。"""
from __future__ import annotations

import pytest


def _token(api, username, password=None):
    r = api.post("/api/login", json={"username": username, "password": password or username})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_button_grey_before_tag_removed(api, token):
    r = api.get("/api/mes/clean_next/status?car=K-11", headers={"X-Token": token})
    assert r.status_code == 200
    body = r.json()
    assert body["button"]["enabled"] is False
    assert body["button"]["grey"] is True


def test_load_operator_seat_refused_on_unclean(api):
    """装车工席：未清扫 K-11 装车请求 409 退回地面，正式装车行零改。"""
    t = _token(api, "glaze02")
    r = api.post("/api/mes/load", json={"car_no": "K-11", "run_id": 2, "lane": "A"},
                 headers={"X-Token": t})
    assert r.status_code == 409
    body = r.json()
    assert body["car_no"] == "K-11"
    assert body["returned_to_ground"] is True
    cars = api.get("/api/mes/cars", headers={"X-Token": t}).json()["items"]
    k11 = next(c for c in cars if c["car_no"] == "K-11")
    assert k11["load_status"] == "idle"
    assert k11["cleaned"] == 0


def test_viewer_cannot_load(api):
    t = _token(api, "view01")
    r = api.post("/api/mes/load", json={"car_no": "K-11", "run_id": 2},
                 headers={"X-Token": t})
    assert r.status_code == 401


def test_load_succeeds_after_sweep(api, token):
    r = api.post("/api/mes/cars/K-11/sweep", headers={"X-Token": token})
    assert r.status_code == 200
    assert r.json()["cleaned"] == 1
    r2 = api.post("/api/mes/load", json={"car_no": "K-11", "run_id": 2, "lane": "A"},
                  headers={"X-Token": token})
    assert r2.status_code == 200, r2.text
    assert r2.json()["loaded"] is True
    btn = api.get("/api/mes/clean_next/status?car=K-11", headers={"X-Token": token}).json()
    assert btn["button"]["enabled"] is True


def test_yi_held_via_api_then_promote(api, fresh_db, token):
    r = api.post("/api/mes/load/yi", json={"car_no": "K-11", "run_id": 2},
                 headers={"X-Token": token})
    assert r.status_code == 200
    assert r.json()["held"] is True
    cars = api.get("/api/mes/cars", headers={"X-Token": token}).json()["items"]
    assert next(c for c in cars if c["car_no"] == "K-11")["load_status"] == "idle"
    bad = api.post("/api/mes/load/promote", json={"car_no": "K-11", "run_id": 2},
                   headers={"X-Token": token})
    assert bad.status_code == 409
    assert bad.json()["returned_to_ground"] is True
    cars = api.get("/api/mes/cars", headers={"X-Token": token}).json()["items"]
    assert next(c for c in cars if c["car_no"] == "K-11")["load_status"] == "idle"
    api.post("/api/mes/cars/K-11/sweep", headers={"X-Token": token})
    r3 = api.post("/api/mes/load/promote", json={"car_no": "K-11", "run_id": 2},
                  headers={"X-Token": token})
    assert r3.status_code == 200
    assert r3.json()["promoted"] is True
