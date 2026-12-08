"""淋釉线批次 · MES 主表数据源。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

STATUSES = ("draft", "spraying", "kiln_wait", "kiln_in", "kiln_out", "qc_pass", "qc_hold", "closed")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_dict(cur: sqlite3.Cursor, row: sqlite3.Row) -> dict[str, Any]:
    return dict(zip([d[0] for d in cur.description], row))


def list_runs(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    q: str | None = None,
    car: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM glaze_runs WHERE 1=1"
    params: list[Any] = []
    if status:
        sql += " AND status=?"
        params.append(status)
    if car:
        sql += " AND car_no=?"
        params.append(car)
    if q:
        sql += " AND (run_no LIKE ? OR glaze_code LIKE ? OR note LIKE ?)"
        like = f"%{q}%"
        params.extend([like, like, like])
    sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def get_run(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    cur = conn.execute("SELECT * FROM glaze_runs WHERE id=?", (run_id,))
    row = cur.fetchone()
    if not row:
        raise KeyError(f"批次#{run_id}不存在")
    return dict(row)


def get_run_detail(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    from backend.mes import mes_validators

    run = get_run(conn, run_id)
    stamps = conn.execute("SELECT * FROM stamp_rows WHERE run_id=?", (run_id,)).fetchall()
    events = conn.execute(
        "SELECT * FROM run_events WHERE run_id=? ORDER BY id DESC LIMIT 50", (run_id,)
    ).fetchall()
    samples = conn.execute(
        "SELECT * FROM delta_e_samples WHERE run_id=?", (run_id,)
    ).fetchall()
    align = conn.execute(
        "SELECT * FROM align_pairs WHERE run_id=? ORDER BY id DESC LIMIT 5", (run_id,)
    ).fetchall()
    checks = mes_validators.assemble_panel_checks(conn, run)
    return {
        "run": run,
        "stamps": [dict(r) for r in stamps],
        "events": [dict(r) for r in events],
        "delta_samples": [dict(r) for r in samples],
        "align_pairs": [dict(r) for r in align],
        "panel_checks": checks,
        "panel_summary": mes_validators.summarize_checks(checks),
    }


def log_event(conn: sqlite3.Connection, run_id: int, event_type: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO run_events(run_id, event_type, detail, created_at) VALUES (?,?,?,?)",
        (run_id, event_type, detail, _now()),
    )
    conn.commit()


def create_run(conn: sqlite3.Connection, **fields: Any) -> dict[str, Any]:
    fields.setdefault("created_at", _now())
    fields.setdefault("updated_at", fields["created_at"])
    fields.setdefault("status", "draft")
    keys = list(fields.keys())
    vals = [fields[k] for k in keys]
    cur = conn.execute(
        f"INSERT INTO glaze_runs ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
        vals,
    )
    conn.commit()
    return get_run(conn, int(cur.lastrowid))


def update_run(conn: sqlite3.Connection, run_id: int, **fields: Any) -> dict[str, Any]:
    fields["updated_at"] = _now()
    sets = ", ".join(f"{k}=?" for k in fields)
    conn.execute(
        f"UPDATE glaze_runs SET {sets} WHERE id=?",
        [*fields.values(), run_id],
    )
    conn.commit()
    return get_run(conn, run_id)


def status_summary(conn: sqlite3.Connection) -> dict[str, int]:
    cur = conn.execute("SELECT status, COUNT(*) FROM glaze_runs GROUP BY status")
    return {row[0]: row[1] for row in cur.fetchall()}


class CarNotCleaned(Exception):
    """淋釉线服务不得为未清扫的车开淋。"""

    def __init__(self, car_no: str):
        super().__init__(f"窑车{car_no}未清扫，淋釉线不为它开淋")
        self.car_no = car_no


def _clean_tag(conn: sqlite3.Connection, car_no: str) -> bool:
    row = conn.execute("SELECT cleaned FROM kiln_cars WHERE car_no=?", (car_no,)).fetchone()
    if row is None:
        raise CarNotCleaned(car_no)
    return bool(row["cleaned"])


def start_spray(
    conn: sqlite3.Connection, car_no: str, booth: str, operator: str
) -> dict[str, Any]:
    """开淋入口：未清扫的车不得开淋；也不得因车靠近就开阀。"""
    if not _clean_tag(conn, car_no):
        raise CarNotCleaned(car_no)
    booth_row = conn.execute(
        "SELECT * FROM spray_booths WHERE booth_code=?", (booth,)
    ).fetchone()
    if booth_row is None:
        raise KeyError(booth)
    if not booth_row["gun_centered"]:
        return {"opened": False, "reason": "gun_off", "car_no": car_no}
    conn.execute("UPDATE spray_booths SET holder=? WHERE booth_code=?", (operator, booth))
    conn.execute(
        "UPDATE glaze_runs SET spray_booth=?, status='spraying', updated_at=? WHERE car_no=? AND status='draft'",
        (booth, _now(), car_no),
    )
    conn.commit()
    return {"opened": True, "reason": "clean_and_centered", "car_no": car_no, "booth": booth}


def proximity_probe(conn: sqlite3.Connection, car_no: str, booth: str) -> dict[str, Any]:
    """车靠近不等于开阀：只报告阀态，未清扫则阀保持关闭。"""
    clean = _clean_tag(conn, car_no)
    if not clean:
        return {"car_no": car_no, "booth": booth, "valve_open": False, "reason": "car_dirty"}
    booth_row = conn.execute(
        "SELECT * FROM spray_booths WHERE booth_code=?", (booth,)
    ).fetchone()
    if booth_row is None:
        return {"car_no": car_no, "booth": booth, "valve_open": False, "reason": "booth_unknown"}
    if not booth_row["gun_centered"]:
        return {"car_no": car_no, "booth": booth, "valve_open": False, "reason": "gun_off"}
    return {"car_no": car_no, "booth": booth, "valve_open": False, "reason": "proximity_only"}


def sort_key_for(field: str) -> str:
    allowed = {"run_no", "car_no", "status", "viscosity_cp", "wet_g", "created_at"}
    return field if field in allowed else "id"

def viscosity_hint_0(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #0，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 0, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def spray_hint_1(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #1，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 1, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def kiln_hint_2(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #2，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 2, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def batch_hint_3(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #3，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 3, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def viscosity_hint_4(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #4，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 4, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def spray_hint_5(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #5，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 5, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def kiln_hint_6(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #6，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 6, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def batch_hint_7(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #7，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 7, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def viscosity_hint_8(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #8，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 8, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def spray_hint_9(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #9，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 9, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def kiln_hint_10(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #10，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 10, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def batch_hint_11(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #11，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 11, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def viscosity_hint_12(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #12，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 12, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def spray_hint_13(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #13，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 13, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def kiln_hint_14(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #14，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 14, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def batch_hint_15(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #15，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 15, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def viscosity_hint_16(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #16，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 16, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def spray_hint_17(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #17，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 17, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def kiln_hint_18(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #18，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 18, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def batch_hint_19(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #19，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 19, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def viscosity_hint_20(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #20，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 20, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def spray_hint_21(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #21，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 21, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def kiln_hint_22(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #22，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 22, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def batch_hint_23(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #23，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 23, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def viscosity_hint_24(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #24，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 24, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def spray_hint_25(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #25，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 25, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def kiln_hint_26(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #26，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 26, "ctx_keys": list(base.keys()), "domain": "tileglaze"}


def batch_hint_27(ctx: dict[str, object] | None = None) -> dict[str, object]:
    """glaze_line 领域提示 #27，供 policy/总览引用。"""
    base = ctx or {}
    return {"module": "glaze_line", "hint": 27, "ctx_keys": list(base.keys()), "domain": "tileglaze"}
