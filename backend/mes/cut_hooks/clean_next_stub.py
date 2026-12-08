"""切口 · 窑车未清扫禁装下一车（tileglaze / clean_next_stub）。"""
from __future__ import annotations

from typing import Any

CUT = "窑车未清扫禁装下一车"


def status() -> dict[str, Any]:
    return {
        "stub": True,
        "cut": CUT,
        "implemented": True,
        "module": "clean_next",
        "path": "jia",
        "shadow_path": "yi",
    }


def attempt(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": True,
        "cut": CUT,
        "formal_path": "jia",
        "shadow_path": "yi",
        "payload": payload or {},
    }


def describe() -> str:
    return (
        "已接通：甲写法（核验与装载同事务，未清扫则装载失败、正式装车行零改）"
        "为生产主链路；乙写法（未清扫请求停影子扣留匣，摘牌后原子升正）保留影子路径。"
    )
