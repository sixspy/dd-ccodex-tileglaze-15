#!/usr/bin/env python3
"""tileglaze-15 并发双请求脚本：两路同时往 K-11 码砖。

用法（先起服务）：

    uvicorn app:app --port 13811
    python3 race_tg_f15_sweep_load.py --base http://127.0.0.1:13811 --operator glaze01

两种赛道：
  --mode jia （默认）甲写法：两路并发 POST /api/mes/load；未清扫时两路都应被拒；
              已清扫时只应有一路成功，另一路 409 回地面。
  --mode yi          乙写法：两路并发 POST /api/mes/load/yi；未清扫时只应开一只影子匣，
              正式装车栏保持 idle。

退出码：0 表示赛道结果符合口径；1 表示出现假绿或双装。
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def _post(base: str, path: str, token: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        base + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Token": token},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            payload = {"error": str(exc)}
        return exc.code, payload


def _get(base: str, path: str, token: str) -> dict:
    req = urllib.request.Request(base + path, headers={"X-Token": token})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:13811")
    ap.add_argument("--car", default="K-11")
    ap.add_argument("--run-id", type=int, default=2)
    ap.add_argument("--operator", default="glaze01")
    ap.add_argument("--password", default=None)
    ap.add_argument("--mode", choices=["jia", "yi"], default="jia")
    args = ap.parse_args()
    password = args.password or args.operator

    status, login = _post(args.base, "/api/login",
                          "", {"username": args.operator, "password": password})
    if status != 200:
        print(f"登录失败：{login}", file=sys.stderr)
        return 2
    token = login["token"]

    cars = _get(args.base, "/api/mes/cars", token)["items"]
    car = next((c for c in cars if c["car_no"] == args.car), None)
    if not car:
        print(f"窑车{args.car}不在册", file=sys.stderr)
        return 2
    cleaned = bool(car.get("cleaned"))
    print(f"起跑：{args.car} cleaned={cleaned} load_status={car.get('load_status')}")

    path = "/api/mes/load" if args.mode == "jia" else "/api/mes/load/yi"
    barrier = threading.Barrier(2)
    results: list[tuple[str, int, dict]] = []

    def fire(lane: str) -> None:
        barrier.wait(timeout=20)  # 两路同时起跑
        st, body = _post(args.base, path, token,
                         {"car_no": args.car, "run_id": args.run_id, "lane": lane})
        results.append((lane, st, body))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(fire, ln) for ln in ("A", "B")]
        for f in futures:
            f.result(timeout=30)

    results.sort(key=lambda r: r[0])
    for lane, st, body in results:
        print(f"  车道{lane}: HTTP {st} -> {json.dumps(body, ensure_ascii=False)}")

    after = next(c for c in _get(args.base, "/api/mes/cars", token)["items"]
                 if c["car_no"] == args.car)
    print(f"收车：load_status={after.get('load_status')} cleaned={after.get('cleaned')}")

    ok_200 = [r for r in results if r[1] == 200]
    failures = [r for r in results if r[1] != 200]

    def fail(msg: str) -> int:
        print(f"FAIL：{msg}", file=sys.stderr)
        return 1

    if args.mode == "jia":
        if not cleaned:
            if ok_200:
                return fail("未清扫车出现成功装车（假绿）")
            if not all(r[2].get("returned_to_ground") for r in failures):
                return fail("失败结果未标记砖回地面")
            print("PASS：未清扫，两路均退回地面，正式装车行零改")
            return 0
        if len(ok_200) != 1 or len(failures) != 1:
            return fail(f"应恰好一路成功一路退地，实测成功{len(ok_200)}路")
        print("PASS：已清扫，两路争用只留一路，另一路回地面")
        return 0

    # 乙
    if not cleaned:
        held = [r for r in results if r[2].get("held")]
        if not held:
            return fail("未清扫请求未落影子扣留匣")
        if after.get("load_status") != "idle":
            return fail("装车栏在升正前被改写（假绿）")
        print("PASS：未清扫，请求停影子匣，装车栏保持空闲")
        return 0
    if len(ok_200) != 2 or after.get("load_status") != "loaded":
        return fail("已清扫乙路径未完成装载")
    print("PASS：已清扫，乙路径完成装载")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
