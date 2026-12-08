"""tileglaze-15 测试夹具 · 每个用例独立种子库，互不污染。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """把默认库指向临时路径，并返回该路径。"""
    import backend.bootstrap.db as db

    path = tmp_path / "tileglaze.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    return path


@pytest.fixture
def seeded_path(db_path):
    """只建库播种，不在当前线程持有连接（供多连接争用测使用）。"""
    import backend.bootstrap.db as db

    conn = db.bootstrap(db_path)
    conn.close()
    return db_path


@pytest.fixture
def fresh_db(db_path):
    """给单线程用例一个连到独立种子库的连接；同时让 app 复用它。"""
    import backend.bootstrap.db as db
    from app import set_conn

    conn = db.bootstrap(db_path)
    set_conn(conn)
    try:
        yield conn
    finally:
        set_conn(None)
        conn.close()


@pytest.fixture
def api(fresh_db):
    """TestClient 复用 fresh_db 的独立库。"""
    from fastapi.testclient import TestClient
    import app as app_module

    return TestClient(app_module.app)


@pytest.fixture
def token(api):
    r = api.post("/api/login", json={"username": "glaze01", "password": "glaze01"})
    assert r.status_code == 200, r.text
    return r.json()["token"]
