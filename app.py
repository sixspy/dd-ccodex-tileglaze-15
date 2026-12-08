"""瓷砖施釉窑台 · FastAPI（MES 查询串风格）。"""
from __future__ import annotations

import contextvars
import sqlite3
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.bootstrap.db import bootstrap, table_counts
from backend.bootstrap import operators
from backend.mes import (
    clean_next,
    glaze_line,
    kiln_cars,
    kiln_schedule,
    mutex_lane,
    qc_delta,
    reclaim,
    recipe_points,
    shadow_hold,
    spray_booth,
    tile_dispatch,
    formatters,
)
from backend.mes.cut_hooks import visc_glaze_stub
from backend.mes.cut_hooks import delta_sign_stub
from backend.mes.cut_hooks import gun_center_stub
from backend.mes.cut_hooks import glaze_seal_stub
from backend.mes.cut_hooks import scale_empty_stub
from backend.mes.cut_hooks import pressure_heat_stub
from backend.mes.cut_hooks import car_race_stub
from backend.mes.cut_hooks import trial_tile_stub
from backend.mes.cut_hooks import dual_tile_stub
from backend.mes.cut_hooks import mis_glaze_stub
from backend.mes.cut_hooks import delta_prefill_stub
from backend.mes.cut_hooks import pail_line_stub
from backend.mes.cut_hooks import booth_race_stub
from backend.mes.cut_hooks import wet_align_stub
from backend.mes.cut_hooks import clean_next_stub

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT / "frontend"

app = FastAPI(title="瓷砖施釉窑台", version="1.0.0")
_conn: sqlite3.Connection | None = None


class RuleError(Exception):
    pass


def set_conn(value: sqlite3.Connection | None) -> None:
    """允许测试注入隔离库连接。"""
    global _conn
    _conn = value


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is not None:  # 测试注入的单连接
        return _conn
    scoped = _request_conn.get()
    if scoped is not None:
        return scoped
    _conn = bootstrap()
    return _conn


_request_conn: contextvars.ContextVar[sqlite3.Connection | None] = contextvars.ContextVar(
    "tileglaze_request_conn", default=None
)


@app.middleware("http")
async def _db_scope(request: Request, call_next):
    """每请求独立连接：并发请求各自持事务，不让两路争用串到一个连接上。"""
    if _conn is not None:
        return await call_next(request)
    c = bootstrap()
    token = _request_conn.set(c)
    try:
        return await call_next(request)
    finally:
        _request_conn.reset(token)
        if c.in_transaction:
            c.rollback()
        c.close()


@app.on_event("startup")
def _startup() -> None:
    # 只把库建好/播种，不占住一根全局连接（否则并发请求会串到同一事务）。
    bootstrap().close()


def _token(authorization: str | None = None, x_token: str | None = None) -> str | None:
    if x_token:
        return x_token
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return None


def _user(authorization: str | None = None, x_token: str | None = None, write: bool = False):
    try:
        return operators.require(_token(authorization, x_token), write=write)
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e


@app.exception_handler(RuleError)
async def _rule(_: Request, exc: RuleError):
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


class LoginBody(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def api_login(body: LoginBody):
    try:
        return operators.login(conn(), body.username, body.password)
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e


@app.exception_handler(PermissionError)
async def _perm(_: Request, exc: PermissionError):
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=401)


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "line": "tileglaze",
        "title": "瓷砖施釉窑台",
        "port": 13811,
        "ui": formatters.export_meta(),
    }


@app.get("/api/mes/runs")
def api_mes_runs(
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
    car: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    items = glaze_line.list_runs(conn(), status=status, q=q, car=car)
    summary = glaze_line.status_summary(conn())
    return {
        "items": formatters.format_run_list(items),
        "summary": summary,
        "summary_text": formatters.brief_summary(summary),
        "filters": {"status": status, "q": q, "car": car},
    }


@app.get("/api/mes/runs/{run_id}")
def api_mes_run_detail(
    run_id: int,
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    try:
        return glaze_line.get_run_detail(conn(), run_id)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e


@app.get("/api/mes/cars")
def api_mes_cars(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {"items": formatters.format_car_list(kiln_cars.list_cars(conn()))}


@app.get("/api/mes/reclaim")
def api_mes_reclaim(
    q: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {"items": formatters.format_reclaim_list(reclaim.list_reclaim(conn(), q=q))}


@app.get("/api/mes/booths")
def api_mes_booths(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {"items": spray_booth.list_booths(conn())}


@app.get("/api/mes/schedule")
def api_mes_schedule(
    car: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    zones = kiln_schedule.all_profiles()
    timeline = kiln_schedule.timeline_for_car(car or "K-00", 5) if car else []
    return {"zones": zones, "timeline": timeline, "cuts": kiln_schedule.CUTS}


@app.get("/api/mes/mutex")
def api_mes_mutex(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {"items": mutex_lane.recent(conn())}


@app.get("/api/mes/recipes")
def api_mes_recipes(
    car: str = Query(...),
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    try:
        return recipe_points.describe_points(conn(), car)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e


@app.get("/api/mes/dispatch")
def api_mes_dispatch(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {
        "rules": tile_dispatch.scan_all(False, "draft"),
        "trial_gate": tile_dispatch.retail_tag_gate(True, True),
        "table_counts": table_counts(conn()),
    }


@app.get("/api/mes/shadow")
def api_mes_shadow(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {"items": shadow_hold.list_bins(conn())}


@app.get("/api/mes/stubs")
def api_mes_stubs():
    return {
        "items": [
            {'module': 'visc_glaze_stub', **visc_glaze_stub.status()},
            {'module': 'delta_sign_stub', **delta_sign_stub.status()},
            {'module': 'gun_center_stub', **gun_center_stub.status()},
            {'module': 'glaze_seal_stub', **glaze_seal_stub.status()},
            {'module': 'scale_empty_stub', **scale_empty_stub.status()},
            {'module': 'pressure_heat_stub', **pressure_heat_stub.status()},
            {'module': 'car_race_stub', **car_race_stub.status()},
            {'module': 'trial_tile_stub', **trial_tile_stub.status()},
            {'module': 'dual_tile_stub', **dual_tile_stub.status()},
            {'module': 'mis_glaze_stub', **mis_glaze_stub.status()},
            {'module': 'delta_prefill_stub', **delta_prefill_stub.status()},
            {'module': 'pail_line_stub', **pail_line_stub.status()},
            {'module': 'booth_race_stub', **booth_race_stub.status()},
            {'module': 'wet_align_stub', **wet_align_stub.status()},
            {'module': 'clean_next_stub', **clean_next_stub.status()}
        ]
    }

@app.get("/api/mes/cut_hooks/visc_glaze_stub")
def hook_visc_glaze_stub():
    return visc_glaze_stub.status()


@app.get("/api/mes/cut_hooks/delta_sign_stub")
def hook_delta_sign_stub():
    return delta_sign_stub.status()


@app.get("/api/mes/cut_hooks/gun_center_stub")
def hook_gun_center_stub():
    return gun_center_stub.status()


@app.get("/api/mes/cut_hooks/glaze_seal_stub")
def hook_glaze_seal_stub():
    return glaze_seal_stub.status()


@app.get("/api/mes/cut_hooks/scale_empty_stub")
def hook_scale_empty_stub():
    return scale_empty_stub.status()


@app.get("/api/mes/cut_hooks/pressure_heat_stub")
def hook_pressure_heat_stub():
    return pressure_heat_stub.status()


@app.get("/api/mes/cut_hooks/car_race_stub")
def hook_car_race_stub():
    return car_race_stub.status()


@app.get("/api/mes/cut_hooks/trial_tile_stub")
def hook_trial_tile_stub():
    return trial_tile_stub.status()


@app.get("/api/mes/cut_hooks/dual_tile_stub")
def hook_dual_tile_stub():
    return dual_tile_stub.status()


@app.get("/api/mes/cut_hooks/mis_glaze_stub")
def hook_mis_glaze_stub():
    return mis_glaze_stub.status()


@app.get("/api/mes/cut_hooks/delta_prefill_stub")
def hook_delta_prefill_stub():
    return delta_prefill_stub.status()


@app.get("/api/mes/cut_hooks/pail_line_stub")
def hook_pail_line_stub():
    return pail_line_stub.status()


@app.get("/api/mes/cut_hooks/booth_race_stub")
def hook_booth_race_stub():
    return booth_race_stub.status()


@app.get("/api/mes/cut_hooks/wet_align_stub")
def hook_wet_align_stub():
    return wet_align_stub.status()


@app.get("/api/mes/cut_hooks/clean_next_stub")
def hook_clean_next_stub():
    return clean_next_stub.status()


@app.exception_handler(clean_next.CleanNextBlocked)
async def _clean_blocked(_: Request, exc: clean_next.CleanNextBlocked):
    return JSONResponse(
        {"ok": False, "error": str(exc), "car_no": exc.car_no, "stage": exc.stage,
         "returned_to_ground": True},
        status_code=409,
    )


@app.exception_handler(kiln_cars.CarNotCleaned)
@app.exception_handler(glaze_line.CarNotCleaned)
@app.exception_handler(spray_booth.CarNotCleaned)
async def _car_not_cleaned(_: Request, exc: Exception):
    return JSONResponse(
        {"ok": False, "error": str(exc), "car_no": getattr(exc, "car_no", None),
         "returned_to_ground": True},
        status_code=409,
    )


@app.exception_handler(mutex_lane.MutexLaneLost)
async def _lane_lost(_: Request, exc: mutex_lane.MutexLaneLost):
    return JSONResponse(
        {"ok": False, "error": str(exc), "car_no": exc.car_no, "lock": exc.lock_name,
         "winner": exc.winner, "returned_to_ground": True},
        status_code=409,
    )


class LoadBody(BaseModel):
    car_no: str
    run_id: int
    lane: str = "A"


@app.get("/api/mes/clean_next/status")
def api_clean_next_status(
    car: str = Query(default="K-11"),
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {
        "car": car,
        "button": clean_next.load_button_state(conn(), car),
        "cleaned": kiln_cars.get_car(conn(), car)["cleaned"],
    }


@app.post("/api/mes/load")
def api_mes_load(
    body: LoadBody,
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    """甲写法主链路：核验清扫牌与装载同事务。"""
    user = _user(authorization, x_token, write=True)
    return clean_next.attempt_load_jia(
        conn(), body.car_no, body.run_id, operator=user["username"], lane=body.lane
    )


@app.post("/api/mes/load/yi")
def api_mes_load_yi(
    body: LoadBody,
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    """乙写法：未清扫请求只停影子扣留匣。"""
    user = _user(authorization, x_token, write=True)
    return clean_next.attempt_load_yi(
        conn(), body.car_no, body.run_id, operator=user["username"], lane=body.lane
    )


@app.post("/api/mes/load/promote")
def api_mes_load_promote(
    body: LoadBody,
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    user = _user(authorization, x_token, write=True)
    return clean_next.promote_held_yi(conn(), body.car_no, operator=user["username"])


@app.post("/api/mes/cars/{car_no}/sweep")
def api_mes_mark_swept(
    car_no: str,
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    """清扫工摘牌：明确动作，不由装车路径代写。"""
    _user(authorization, x_token, write=True)
    return kiln_cars.mark_cleaned(conn(), car_no, "上一车釉点铲净")


@app.get("/api/mes/clean_next/handover")
def api_clean_next_handover(
    car: str = Query(...),
    prev: str = Query(default=""),
    new: str = Query(default=""),
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return clean_next.handover_check(conn(), car, previous_operator=prev, new_operator=new)


@app.get("/api/mes/clean_next/waste")
def api_clean_next_waste(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    rows = conn().execute(
        "SELECT * FROM waste_weighings ORDER BY id DESC LIMIT 100"
    ).fetchall()
    return {"items": [dict(r) for r in rows], "reclaim_total_g": reclaim.total_reclaim_g(conn())}


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/assets", StaticFiles(directory=str(FRONTEND / "assets")), name="assets")
