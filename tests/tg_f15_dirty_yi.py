"""tileglaze-15 · 乙写法正确性：未清扫装车请求只停影子扣留匣，装车栏保持空闲，
清扫牌摘掉后原子升正。失败测乙：窑车把未扫画成已扫假绿。
"""
from __future__ import annotations

import json

import pytest

from backend.mes import clean_next, kiln_cars


def test_repro_unclean_k11_goes_to_shadow(fresh_db):
    """先复现：未清扫 K-11 装车请求只进影子扣留匣，正式装车栏不改。"""
    conn = fresh_db
    out = clean_next.attempt_load_yi(conn, "K-11", 2, operator="glaze01")
    assert out["held"] is True
    car = kiln_cars.get_car(conn, "K-11")
    assert car["cleaned"] == 0
    assert car["load_status"] == "idle", "装车栏升正前必须保持空闲"
    assert car["last_run_id"] is None
    bins = conn.execute(
        "SELECT * FROM shadow_bins WHERE kind='clean_next' ORDER BY id DESC"
    ).fetchall()
    assert len(bins) == 1
    assert bins[0]["promoted"] == 0
    payload = json.loads(bins[0]["payload"])
    assert payload["car_no"] == "K-11"
    assert payload["run_id"] == 2
    assert payload["operator"] == "glaze01"


def test_yi_does_not_paint_dirty_as_clean(fresh_db):
    """失败测乙：窑车不得把未扫画成已扫假绿 —— 任何路径都不许置 cleaned=1。"""
    conn = fresh_db
    clean_next.attempt_load_yi(conn, "K-11", 2, operator="glaze01")
    row = conn.execute(
        "SELECT cleaned, load_status, sweep_note FROM kiln_cars WHERE car_no='K-11'"
    ).fetchone()
    assert row["cleaned"] == 0
    assert row["load_status"] == "idle"
    assert (row["sweep_note"] or "") == ""


def test_yi_repeat_does_not_duplicate_bins(fresh_db):
    """同一车同一批次重复请求，影子匣不重复开箱。"""
    conn = fresh_db
    for _ in range(3):
        clean_next.attempt_load_yi(conn, "K-11", 2, operator="glaze01")
    n = conn.execute("SELECT COUNT(*) FROM shadow_bins WHERE kind='clean_next'").fetchone()[0]
    assert n == 1


def test_yi_promotes_atomically_after_tag_removed(fresh_db):
    """清扫牌摘掉后，影子扣留匣原子升正：正式装车行落库 + 匣标记 promoted。"""
    conn = fresh_db
    clean_next.attempt_load_yi(conn, "K-11", 2, operator="glaze01")
    # 清扫牌摘掉：由清扫工位显式标记（不是由装车路径代写）
    kiln_cars.mark_cleaned(conn, "K-11", "上一车釉点铲净")
    conn.commit()
    res = clean_next.promote_held_yi(conn, "K-11", operator="glaze01")
    assert res["promoted"] is True
    car = kiln_cars.get_car(conn, "K-11")
    assert car["load_status"] == "loaded"
    assert car["last_run_id"] == 2
    assert car["cleaned"] == 1
    bins = conn.execute(
        "SELECT promoted FROM shadow_bins WHERE kind='clean_next' ORDER BY id DESC"
    ).fetchall()
    assert bins and bins[0]["promoted"] == 1


def test_yi_promote_refused_while_still_dirty(fresh_db):
    """清扫牌还挂着时，升正必须失败且不动正式装车行。"""
    conn = fresh_db
    clean_next.attempt_load_yi(conn, "K-11", 2, operator="glaze01")
    with pytest.raises(clean_next.CleanNextBlocked):
        clean_next.promote_held_yi(conn, "K-11", operator="glaze01")
    car = kiln_cars.get_car(conn, "K-11")
    assert car["cleaned"] == 0
    assert car["load_status"] == "idle"
    assert car["last_run_id"] is None


def test_yi_error_carries_car_no(fresh_db):
    conn = fresh_db
    with pytest.raises(clean_next.CleanNextBlocked) as ei:
        clean_next.promote_held_yi(conn, "K-11", operator="glaze01")
    assert ei.value.car_no == "K-11"
