"""tileglaze-15 · 甲写法正确性：装载与清扫标记核验同一数据库事务。

失败测甲：窑车调度服务在未清扫时写入装车（attach_run 不得落库）。
"""
from __future__ import annotations

import sqlite3

import pytest

from backend.mes import clean_next, kiln_cars


def _snapshot(conn):
    car = dict(conn.execute(
        "SELECT car_no, cleaned, load_status, last_run_id FROM kiln_cars WHERE car_no='K-11'"
    ).fetchone())
    runs = [dict(r) for r in conn.execute(
        "SELECT id, status, wet_g, reclaim_g, updated_at FROM glaze_runs ORDER BY id"
    ).fetchall()]
    bins = conn.execute("SELECT COUNT(*) FROM shadow_bins").fetchone()[0]
    return car, runs, bins


def test_repro_unclean_k11_load_must_fail(fresh_db):
    """先复现：种子 K-11 未清扫，装车必须失败，正式装车行零改。"""
    conn = fresh_db
    before = _snapshot(conn)
    with pytest.raises(clean_next.CleanNextBlocked) as ei:
        clean_next.attempt_load_jia(conn, "K-11", 2, operator="glaze01")
    assert "未清扫" in str(ei.value) or "清扫" in str(ei.value)
    after = _snapshot(conn)
    assert after[0]["cleaned"] == 0
    assert after[0]["load_status"] == "idle"
    assert after[0]["last_run_id"] is None
    assert after[1] == before[1], "未清扫时正式装车行不得有任何改动"
    assert after[2] == before[2], "甲写法不得把请求扣进影子匣"


def test_dispatch_service_refuses_unclean_car(fresh_db):
    """失败测甲：窑车调度服务（attach_run）在未清扫时写入装车 —— 必须拒绝。"""
    conn = fresh_db
    with pytest.raises(kiln_cars.CarNotCleaned):
        kiln_cars.attach_run(conn, "K-11", 2)
    row = conn.execute(
        "SELECT cleaned, load_status, last_run_id FROM kiln_cars WHERE car_no='K-11'"
    ).fetchone()
    assert row["cleaned"] == 0
    assert row["load_status"] == "idle"
    assert row["last_run_id"] is None


def test_jia_atomic_success_on_clean_car(fresh_db):
    """已清扫车：核验与装载同事务提交，标记与装车态对上同一车号。"""
    conn = fresh_db
    conn.execute("UPDATE kiln_cars SET cleaned=1 WHERE car_no='K-11'")
    conn.commit()
    out = clean_next.attempt_load_jia(conn, "K-11", 2, operator="glaze01")
    assert out["loaded"] is True
    car = kiln_cars.get_car(conn, "K-11")
    assert car["load_status"] == "loaded"
    assert car["last_run_id"] == 2
    assert car["cleaned"] == 1
    assert out["car_no"] == car["car_no"] == "K-11"
    ev = conn.execute(
        "SELECT COUNT(*) FROM run_events WHERE run_id=2 AND event_type='load_jia'"
    ).fetchone()[0]
    assert ev == 1


def test_jia_rolls_back_when_tag_flips_mid_transaction(fresh_db):
    """同一事务内看到未清扫，则整笔回滚，不留下半截写入。"""
    conn = fresh_db
    conn.execute("UPDATE kiln_cars SET cleaned=1 WHERE car_no='K-11'")
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE kiln_cars SET cleaned=0 WHERE car_no='K-11'")
    with pytest.raises(clean_next.CleanNextBlocked):
        clean_next.attempt_load_jia(conn, "K-11", 2, operator="glaze01")
    conn.rollback()
    row = conn.execute(
        "SELECT cleaned, load_status, last_run_id FROM kiln_cars WHERE car_no='K-11'"
    ).fetchone()
    assert row["cleaned"] == 1  # 回滚恢复到事务前
    assert row["load_status"] == "idle"
    assert row["last_run_id"] is None


def test_jia_error_carries_car_no(fresh_db):
    conn = fresh_db
    with pytest.raises(clean_next.CleanNextBlocked) as ei:
        clean_next.attempt_load_jia(conn, "K-11", 2, operator="glaze01")
    assert ei.value.car_no == "K-11"
