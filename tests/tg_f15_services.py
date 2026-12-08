"""tileglaze-15 · 旁通四服务 + 五页口径的回归断言（初跑应为红）。

覆盖：窑车调度服务、互斥车道服务、淋釉线服务、喷釉位服务；以及清扫牌摘前
装车钮灰、干釉渣进废斗不进回收桶、换人重看牌等页上口径。
"""
from __future__ import annotations

import pytest

from backend.mes import clean_next, glaze_line, kiln_cars, reclaim, spray_booth


def test_glaze_line_refuses_unclean_car(fresh_db):
    """淋釉线服务不得为未清扫的车开淋。"""
    conn = fresh_db
    with pytest.raises(glaze_line.CarNotCleaned):
        glaze_line.start_spray(conn, "K-11", "SP-01", operator="glaze01")


def test_spray_booth_refuses_unclean_car_registration(fresh_db):
    """喷釉位服务不得把未扫的车登记成在枪下。"""
    conn = fresh_db
    with pytest.raises(spray_booth.CarNotCleaned):
        spray_booth.register_under_gun(conn, "SP-01", "K-11", operator="glaze01")
    booth = spray_booth.get_booth(conn, "SP-01")
    assert booth["holder"] != "K-11"


def test_booth_valve_not_opened_by_proximity(fresh_db):
    """淋釉线服务不得因为车已靠近就开阀。"""
    conn = fresh_db
    out = glaze_line.proximity_probe(conn, "K-11", "SP-01")
    assert out["valve_open"] is False
    assert out["reason"] in {"unclean", "car_dirty"}


def test_load_button_grey_until_tag_removed(fresh_db):
    """清扫牌摘下之前装车钮是灰的。"""
    conn = fresh_db
    btn = clean_next.load_button_state(conn, "K-11")
    assert btn["enabled"] is False
    assert btn["grey"] is True
    reason = btn["reason"]
    assert "清扫" in reason


def test_operator_change_must_reread_tag(fresh_db):
    """装车工换人后要重新看牌，不能凭上一班口头说已扫。"""
    conn = fresh_db
    # 上一班用一台车已清扫的场景做背景，但 K-11 实际未扫
    state = clean_next.handover_check(conn, "K-11", previous_operator="glaze01",
                                      new_operator="glaze02")
    assert state["reread_required"] is True
    assert state["can_load"] is False


def test_dry_dregs_go_to_waste_not_reclaim(fresh_db):
    """干釉渣要扫进废斗，不能扫进回收桶；回收九十五克不得被并进干渣。"""
    conn = fresh_db
    before = reclaim.total_reclaim_g(conn)
    out = reclaim.sweep_dry_dregs(conn, car_no="K-11", grams=120.0,
                                  target="reclaim", operator="sweeper01")
    assert out["accepted"] is False
    assert out["routed_to"] == "waste_bin"
    assert reclaim.total_reclaim_g(conn) == before
    # 干渣另过秤另记
    assert out["weighed_g"] == 120.0


def test_dry_dregs_to_waste_bin_records_weighing(fresh_db):
    conn = fresh_db
    out = reclaim.sweep_dry_dregs(conn, car_no="K-11", grams=120.0,
                                  target="waste_bin", operator="sweeper01")
    assert out["accepted"] is True
    assert out["routed_to"] == "waste_bin"
    assert reclaim.total_reclaim_g(conn) == 95.0  # 种子回收仍是 95g
    n = conn.execute("SELECT COUNT(*) FROM waste_weighings WHERE car_no='K-11'").fetchone()[0]
    assert n == 1
