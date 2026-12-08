"""tileglaze-15 · 争用正确性：两路同时往窑车码砖，只能留一路，另一路砖回地面。

失败测：互斥车道服务两路都装上；假绿分属窑车调度服务、窑车、互斥车道服务，
三处各有独立断言，禁止用单点补丁把三红一次救齐。
"""
from __future__ import annotations

import sqlite3
import threading

import pytest

from backend.mes import clean_next, kiln_cars, mutex_lane


def _connect(path):
    c = sqlite3.connect(path, timeout=10, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=15000")
    return c


def _race(path, fn):
    """两路并发执行 fn(conn, lane)，用栅栏确保真正同时起跑。"""
    barrier = threading.Barrier(2)
    results: list[tuple[str, str, object]] = []
    lock = threading.Lock()

    def worker(lane: str):
        conn = _connect(path)
        try:
            barrier.wait(timeout=10)
            try:
                out = fn(conn, lane)
                with lock:
                    results.append((lane, "ok", out))
            except Exception as exc:  # noqa: BLE001 - 逐类记录给断言用
                conn.rollback()
                with lock:
                    results.append((lane, type(exc).__name__, exc))
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(ln,)) for ln in ("A", "B")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive(), "争用线程未结束"
    return results


def _row(conn, car_no="K-11"):
    return dict(conn.execute(
        "SELECT car_no, cleaned, load_status, last_run_id, sweep_note "
        "FROM kiln_cars WHERE car_no=?",
        (car_no,),
    ).fetchone())


def _event_count(conn, run_id=2, kind="load_jia"):
    return conn.execute(
        "SELECT COUNT(*) FROM run_events WHERE run_id=? AND event_type=?",
        (run_id, kind),
    ).fetchone()[0]


def test_unclean_k11_two_lanes_never_both_load(seeded_path):
    """未清扫 K-11：两路同时码砖，两路都必须退回地面，正式装车行零改。"""
    results = _race(
        seeded_path,
        lambda conn, lane: clean_next.attempt_load_jia(
            conn, "K-11", 2, operator="loader01", lane=lane
        ),
    )
    assert all(status != "ok" for _, status, _ in results), results
    assert {name for _, name, _ in results} <= {"CleanNextBlocked", "MutexLaneLost"}
    check = _connect(seeded_path)
    try:
        row = _row(check)
        assert row["cleaned"] == 0
        assert row["load_status"] == "idle"
        assert row["last_run_id"] is None
        assert _event_count(check) == 0
        assert check.execute("SELECT COUNT(*) FROM shadow_bins").fetchone()[0] == 0
    finally:
        check.close()


def test_clean_k11_two_lanes_only_one_wins(seeded_path):
    """已清扫 K-11：两路同时码砖，只留一路，另一路砖回地面。"""
    setup = _connect(seeded_path)
    setup.execute("UPDATE kiln_cars SET cleaned=1 WHERE car_no='K-11'")
    setup.commit()
    setup.close()

    results = _race(
        seeded_path,
        lambda conn, lane: clean_next.attempt_load_jia(
            conn, "K-11", 2, operator="loader01", lane=lane
        ),
    )
    ok = [r for r in results if r[1] == "ok"]
    lost = [r for r in results if r[1] == "MutexLaneLost"]
    assert len(ok) == 1, results
    assert len(lost) == 1, results
    loser = lost[0][2]
    assert getattr(loser, "returned_to_ground", False) is True
    assert loser.car_no == "K-11"

    check = _connect(seeded_path)
    try:
        row = _row(check)
        assert row["load_status"] == "loaded"
        assert row["last_run_id"] == 2
        assert row["cleaned"] == 1
        assert _event_count(check) == 1
        marks = [dict(m) for m in check.execute(
            "SELECT lock_name, winner FROM mutex_marks ORDER BY id"
        ).fetchall()]
        assert len(marks) == 1, "只应留下胜路的持锁痕"
        assert marks[0]["lock_name"] == "load:K-11"
    finally:
        check.close()


def test_clean_k11_later_run_is_not_permanently_locked(seeded_path):
    """互斥只护本次装载：同一车下一批次仍可正常装（锁痕不作永久锁）。"""
    setup = _connect(seeded_path)
    setup.execute("UPDATE kiln_cars SET cleaned=1 WHERE car_no='K-11'")
    setup.commit()
    setup.close()
    conn = _connect(seeded_path)
    try:
        out1 = clean_next.attempt_load_jia(conn, "K-11", 2, operator="loader01", lane="A")
        assert out1["loaded"] is True
        out2 = clean_next.attempt_load_jia(conn, "K-11", 3, operator="loader01", lane="A")
        assert out2["loaded"] is True
        assert _row(conn)["last_run_id"] == 3
    finally:
        conn.close()


def test_mutex_lane_does_not_fake_green(seeded_path):
    """假绿 · 互斥车道服务：两路对未清扫车争用后，清扫标记不得被写成已扫。"""
    results = _race(
        seeded_path,
        lambda conn, lane: second_lane_probe(conn, lane),
    )
    check = _connect(seeded_path)
    try:
        assert _row(check)["cleaned"] == 0
    finally:
        check.close()
    assert all(name != "ok" for _, name, _ in results), results


def second_lane_probe(conn, lane):
    """直接打互斥车道服务：未清扫时两路都不得拿锁装车。"""
    with clean_next._txn(conn):
        token = mutex_lane.acquire_load(conn, "K-11", lane, 2)
        clean_next.assert_clean(conn, "K-11", stage=f"lane:{lane}")
        return token


def test_kiln_dispatch_service_does_not_fake_green(seeded_path):
    """假绿 · 窑车调度服务：未清扫车走调度写入路径，行不得变成已扫/已装。"""
    conn = _connect(seeded_path)
    try:
        with pytest.raises(kiln_cars.CarNotCleaned):
            kiln_cars.attach_run(conn, "K-11", 2)
        row = _row(conn)
        assert row["cleaned"] == 0
        assert row["load_status"] == "idle"
        assert row["last_run_id"] is None
    finally:
        conn.close()


def test_kiln_car_rows_match_same_car_number(seeded_path):
    """清扫标记与装车态必须落在同一车号；不得张冠李戴到 K-08。"""
    conn = _connect(seeded_path)
    try:
        k08_before = _row(conn, "K-08")
        with pytest.raises((kiln_cars.CarNotCleaned, clean_next.CleanNextBlocked)):
            clean_next.attempt_load_jia(conn, "K-11", 2, operator="loader01", lane="A")
        assert _row(conn, "K-08") == k08_before
        assert _row(conn)["car_no"] == "K-11"
    finally:
        conn.close()
