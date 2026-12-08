"""tileglaze-15 · 窑车未清扫禁装下一车（清扫牌主链路）。

两种正式写法，口径互斥，不得混用：

* 甲（jia）：下一车装载与清扫标记核验放进同一数据库事务；未清扫则装载失败，
  正式装车行零改。
* 乙（yi）：未清扫的装车请求只停在影子扣留匣；装车栏升正前保持空闲，清扫牌
  摘掉后原子升正。

生产主链路采用甲；乙保留为影子扣留路径（影子匣可供审计观察）。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from backend.mes import mutex_lane

CUT = "窑车未清扫禁装下一车"
SHADOW_KIND = "clean_next"


class CleanNextBlocked(Exception):
    """装载被清扫牌拦下。"""

    def __init__(self, car_no: str, stage: str, message: str):
        super().__init__(message)
        self.car_no = car_no
        self.stage = stage
        self.message = message


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def _txn(conn: sqlite3.Connection) -> Iterator[None]:
    """若调用方已开事务则沿用；否则自开 BEGIN IMMEDIATE 并负责提交/回滚。"""
    owned = not conn.in_transaction
    if owned:
        conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        if owned:
            conn.commit()
    except BaseException:
        if owned:
            conn.rollback()
        raise


def assert_clean(conn: sqlite3.Connection, car_no: str, stage: str) -> dict[str, Any]:
    """在指定阶段核验清扫牌；牌面未扫时抛 CleanNextBlocked。"""
    row = conn.execute(
        "SELECT car_no, cleaned, load_status, last_run_id, sweep_note "
        "FROM kiln_cars WHERE car_no=?",
        (car_no,),
    ).fetchone()
    if row is None:
        raise CleanNextBlocked(car_no, stage, f"窑车{car_no}未登记")
    if not row["cleaned"]:
        raise CleanNextBlocked(
            car_no, stage,
            f"窑车{car_no}清扫牌仍挂未扫，装车请求退回地面（阶段：{stage}）",
        )
    return dict(row)


def _log_load(conn: sqlite3.Connection, run_id: int, car_no: str, lane: str, operator: str) -> None:
    conn.execute(
        "INSERT INTO run_events(run_id, event_type, detail, created_at) VALUES (?,?,?,?)",
        (run_id, "load_jia", f"窑车{car_no}装车·车道{lane}·{operator}", _now()),
    )


def attempt_load_jia(
    conn: sqlite3.Connection,
    car_no: str,
    run_id: int,
    operator: str,
    lane: str = "A",
) -> dict[str, Any]:
    """甲：核验 + 互斥 + 装载同事务；未清扫则整笔不落库。"""
    with _txn(conn):
        car = assert_clean(conn, car_no, stage=f"load:{lane}")
        try:
            token = mutex_lane.acquire_load(conn, car_no, lane, run_id)
        except mutex_lane.MutexLaneLost as lost:
            # 另一路已占住该车，本路砖回地面（事务内不写正式行）。
            raise
        conn.execute(
            "UPDATE kiln_cars SET last_run_id=?, load_status='loaded', updated_at=? "
            "WHERE car_no=? AND cleaned=1",
            (run_id, _now(), car_no),
        )
        # 复核：装车态必须落在同一车号且仍为已清扫。
        after = conn.execute(
            "SELECT last_run_id, load_status, cleaned FROM kiln_cars WHERE car_no=?",
            (car_no,),
        ).fetchone()
        if after["last_run_id"] != run_id or after["load_status"] != "loaded" or not after["cleaned"]:
            raise CleanNextBlocked(car_no, "post_write", "装载落库后复核不一致")
        _log_load(conn, run_id, car_no, lane, operator)
        return {
            "car_no": car_no,
            "run_id": run_id,
            "lane": lane,
            "operator": operator,
            "loaded": True,
            "lock_token": token,
        }


def _existing_hold(conn: sqlite3.Connection, car_no: str, run_id: int) -> sqlite3.Row | None:
    rows = conn.execute(
        "SELECT * FROM shadow_bins WHERE kind=? AND promoted=0 ORDER BY id",
        (SHADOW_KIND,),
    ).fetchall()
    for row in rows:
        try:
            payload = json.loads(row["payload"] or "{}")
        except json.JSONDecodeError:
            continue
        if payload.get("car_no") == car_no and payload.get("run_id") == run_id:
            return row
    return None


def attempt_load_yi(
    conn: sqlite3.Connection,
    car_no: str,
    run_id: int,
    operator: str,
    lane: str = "A",
) -> dict[str, Any]:
    """乙：未清扫的装车请求只停在影子扣留匣，装车栏保持空闲。"""
    with _txn(conn):
        row = conn.execute(
            "SELECT cleaned FROM kiln_cars WHERE car_no=?", (car_no,)
        ).fetchone()
        if row is None:
            raise CleanNextBlocked(car_no, "shadow", f"窑车{car_no}未登记")
        if row["cleaned"]:
            # 已清扫：乙路径直接走正式装载（与本匣无关）。
            return attempt_load_jia(conn, car_no, run_id, operator, lane=lane)
        if _existing_hold(conn, car_no, run_id) is not None:
            return {"held": True, "car_no": car_no, "run_id": run_id, "duplicate": True}
        payload = json.dumps(
            {
                "car_no": car_no,
                "run_id": run_id,
                "operator": operator,
                "lane": lane,
                "reason": "sweep_tag_present",
                "at": _now(),
            },
            ensure_ascii=False,
        )
        cur = conn.execute(
            "INSERT INTO shadow_bins(kind, payload, promoted) VALUES (?,?,0)",
            (SHADOW_KIND, payload),
        )
        return {
            "held": True,
            "car_no": car_no,
            "run_id": run_id,
            "bin_id": int(cur.lastrowid),
            "duplicate": False,
            "formal_untouched": True,
        }


def promote_held_yi(conn: sqlite3.Connection, car_no: str, operator: str) -> dict[str, Any]:
    """清扫牌摘掉后，影子扣留匣原子升正。"""
    with _txn(conn):
        assert_clean(conn, car_no, stage="promote")
        hold = None
        rows = conn.execute(
            "SELECT * FROM shadow_bins WHERE kind=? AND promoted=0 ORDER BY id",
            (SHADOW_KIND,),
        ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload"] or "{}")
            except json.JSONDecodeError:
                continue
            if payload.get("car_no") == car_no:
                hold = (row, payload)
                break
        if hold is None:
            return {"promoted": False, "car_no": car_no, "reason": "no_held_request"}
        row, payload = hold
        run_id = int(payload["run_id"])
        conn.execute(
            "UPDATE kiln_cars SET last_run_id=?, load_status='loaded', updated_at=? "
            "WHERE car_no=? AND cleaned=1",
            (run_id, _now(), car_no),
        )
        conn.execute("UPDATE shadow_bins SET promoted=1 WHERE id=?", (row["id"],))
        _log_load(conn, run_id, car_no, str(payload.get("lane", "A")), operator)
        return {
            "promoted": True,
            "car_no": car_no,
            "run_id": run_id,
            "bin_id": row["id"],
            "operator": operator,
        }


def load_button_state(conn: sqlite3.Connection, car_no: str) -> dict[str, Any]:
    """页上口径：清扫牌摘下之前，装车钮是灰的。"""
    row = conn.execute(
        "SELECT cleaned, sweep_note, load_status FROM kiln_cars WHERE car_no=?",
        (car_no,),
    ).fetchone()
    if row is None:
        return {"car_no": car_no, "enabled": False, "grey": True, "reason": "窑车未登记"}
    if not row["cleaned"]:
        return {
            "car_no": car_no,
            "enabled": False,
            "grey": True,
            "reason": "清扫牌未摘（牌面写着未扫），装车钮保持灰",
            "load_status": row["load_status"],
        }
    return {
        "car_no": car_no,
        "enabled": True,
        "grey": False,
        "reason": "清扫牌已摘，可装车",
        "load_status": row["load_status"],
    }


def handover_check(
    conn: sqlite3.Connection,
    car_no: str,
    previous_operator: str,
    new_operator: str,
) -> dict[str, Any]:
    """装车工换人后必须重新看牌，不能凭上一班口头说已扫。"""
    row = conn.execute(
        "SELECT cleaned FROM kiln_cars WHERE car_no=?", (car_no,)
    ).fetchone()
    cleaned = bool(row and row["cleaned"])
    changed = (new_operator or "") != (previous_operator or "")
    reread = changed
    return {
        "car_no": car_no,
        "reread_required": reread,
        "can_load": False if reread else cleaned,
        "cleaned_on_tag": cleaned,
        "note": "换人须重新核验清扫牌" if reread else "本班牌面可沿用",
    }
