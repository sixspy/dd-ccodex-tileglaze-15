"""装车/喷釉位争用痕（互斥车道 + 只读列出）。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any


class MutexLaneLost(Exception):
    """同一车道已有他路持锁；本路砖回地面。"""

    def __init__(self, lock_name: str, car_no: str, lane: str, winner: str):
        super().__init__(f"互斥车道{lock_name}已被{winner}占住，车道{lane}退回地面")
        self.lock_name = lock_name
        self.car_no = car_no
        self.lane = lane
        self.winner = winner
        self.returned_to_ground = True


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_lock_name(car_no: str) -> str:
    return f"load:{car_no}"


def acquire_load(
    conn: sqlite3.Connection, car_no: str, lane: str, run_id: int
) -> str:
    """按窑车号独占本次装载（同一批次只许一路成功）。

    互斥由两个条件共同保证：调用方处在 BEGIN IMMEDIATE 写事务中（SQLite 串行化
    写者），且事务内复核该车该批次尚未装载。第二路等第一路提交后读到已装，
    抛 MutexLaneLost，砖回地面。锁痕只作争用留痕，不作持久锁用。
    """
    lock_name = load_lock_name(car_no)
    row = conn.execute(
        "SELECT load_status, last_run_id FROM kiln_cars WHERE car_no=?", (car_no,)
    ).fetchone()
    already = (
        row is not None
        and row["load_status"] == "loaded"
        and row["last_run_id"] == run_id
    )
    if already:
        raise MutexLaneLost(lock_name, car_no, lane, f"run:{run_id}")
    token = f"{lane}:{run_id}:{_now()}"
    conn.execute(
        """INSERT INTO mutex_marks(lock_name, winner, loser, created_at)
        VALUES (?,?,?,?)""",
        (lock_name, token, "", _now()),
    )
    return token


def record_race(
    conn: sqlite3.Connection, lock_name: str, winner: str, loser: str
) -> dict[str, Any]:
    conn.execute(
        """INSERT INTO mutex_marks(lock_name, winner, loser, created_at)
        VALUES (?,?,?,?)""",
        (lock_name, winner, loser, _now()),
    )
    conn.commit()
    return {"lock": lock_name, "winner": winner, "loser": loser, "recorded": True}


def recent(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT * FROM mutex_marks ORDER BY id DESC LIMIT ?", (limit,)
    )
    return [dict(r) for r in cur.fetchall()]


def locks_for_car(conn: sqlite3.Connection, car_no: str) -> list[dict[str, Any]]:
    like = f"%{car_no}%"
    cur = conn.execute(
        "SELECT * FROM mutex_marks WHERE lock_name LIKE ? ORDER BY id DESC LIMIT 20",
        (like,),
    )
    return [dict(r) for r in cur.fetchall()]


def locks_for_booth(conn: sqlite3.Connection, booth: str) -> list[dict[str, Any]]:
    like = f"%{booth}%"
    cur = conn.execute(
        "SELECT * FROM mutex_marks WHERE lock_name LIKE ? ORDER BY id DESC LIMIT 20",
        (like,),
    )
    return [dict(r) for r in cur.fetchall()]