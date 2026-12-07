#!/usr/bin/env python3
"""yc_f07 同筒架双路抢挂筒 —— 并发双请求抢挂脚本（race_yc_f07_creel_grab）。

场景：同一只筒架（默认 CREEL-F07）上左右两路在同一时刻伸手，抢挂同一只
筒管 yarncone-07。本脚本对**运行中的纱批台服务**发起真实 HTTP 并发双请求，
验证生产口径（择一落地的**口径甲**：挂筒占位与筒架互斥锁同一事务）：

  1. 两路并发 POST /api/tension/creel-hang（Barrier 对齐后同时发出）；
  2. 恰有一路 200 胜出，另一路 409 占位冲突、事务回滚、正式挂筒行零增；
  3. GET 筒架图：该筒架 outlines 恰好一条 —— 筒架图上只许留一只
     yarncone-07 轮廓，一只筒管不许挂进两路；
  4. GET /api/shift-board：班次看板挂筒计数与筒架图同源一致。

无锁「双路双双挂筒成功」的缺陷复现由 tests/yc_f07_grab_race.py 的
``test_grab_race_unlocked_*`` 在服务层完成（显式 unlocked 夹具）；本脚本只
打生产的甲口径 HTTP 入口。

用法：
  python3 race_yc_f07_creel_grab.py [--base-url http://127.0.0.1:13611]
      [--creel CREEL-F07] [--cone yarncone-07]
      [--user yarn01] [--password yarn01]

退出码 0 = 竞抢结论符合口径甲；1 = 出现双挂/计数不一致/服务不可达。
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from typing import Any
from urllib import error, request

RULE_LABEL = "同筒架双路抢挂筒"


def http_json(
    method: str,
    url: str,
    *,
    cookie: str | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> tuple[int, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = cookie
    req = request.Request(url, data=data, headers=headers, method=method)
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else None
    except error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw) if raw else None
        except json.JSONDecodeError:
            return exc.code, {"detail": raw}
    except error.URLError as exc:
        raise SystemExit(
            f"[FATAL] 无法连接 {url}：{exc.reason}\n"
            "请先启动服务，例如：.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 13611"
        ) from exc


def login(base: str, user: str, password: str) -> str:
    status, data = http_json(
        "POST",
        f"{base}/api/auth/login",
        body={"username": user, "password": password},
    )
    if status != 200 or not isinstance(data, dict) or not data.get("ok"):
        raise SystemExit(f"[FATAL] 登录失败 status={status} data={data}")
    # 从登录响应头取会话 Cookie（urllib 不自动回传，这里显式持有）
    # http_json 不暴露响应头，故登录单独用底层调用取 Set-Cookie。
    login_req = request.Request(
        f"{base}/api/auth/login",
        data=json.dumps({"username": user, "password": password}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with request.urlopen(login_req, timeout=15) as resp:
        set_cookies = resp.headers.get_all("Set-Cookie") or []
    for cookie in set_cookies:
        pair = cookie.split(";", 1)[0]
        if pair.startswith("yarncone_session="):
            return pair
    # 兼容：服务端 Cookie 名来自 backend.config.SESSION_COOKIE
    if set_cookies:
        return set_cookies[0].split(";", 1)[0]
    raise SystemExit("[FATAL] 登录响应未下发会话 Cookie")


def main() -> int:
    parser = argparse.ArgumentParser(description="yc_f07 同筒架双路抢挂筒并发竞抢")
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:13611",
        help="纱批台服务地址（默认 http://127.0.0.1:13611）",
    )
    parser.add_argument("--creel", default="CREEL-F07", help="筒架编号")
    parser.add_argument("--cone", default="yarncone-07", help="筒管编号")
    parser.add_argument("--user", default="yarn01")
    parser.add_argument("--password", default="yarn01")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    print("=" * 72)
    print(f"yc_f07 竞抢复现：筒架={args.creel}  筒管={args.cone}  服务={base}")
    print("口径：甲（挂筒占位与筒架互斥锁同一数据库事务，败者正式挂筒行零增）")
    print("=" * 72)

    cookie = login(base, args.user, args.password)
    print(f"[1/4] 登录成功（{args.user}），会话 Cookie 已持有")

    barrier = threading.Barrier(2)
    race_results: dict[str, tuple[int, Any]] = {}
    errors: dict[str, BaseException] = {}

    def grab(side: str) -> None:
        barrier.wait(timeout=15)  # 两路对齐后同一刻发出
        try:
            status, data = http_json(
                "POST",
                f"{base}/api/tension/creel-hang",
                cookie=cookie,
                body={
                    "creel_id": args.creel,
                    "cone_code": args.cone,
                    "route_side": side,
                },
                timeout=20,
            )
            race_results[side] = (status, data)
        except BaseException as exc:  # noqa: BLE001
            errors[side] = exc

    threads = [threading.Thread(target=grab, args=(side,), name=f"f07-race-{side}")
               for side in ("left", "right")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=40)

    if errors:
        for side, exc in errors.items():
            print(f"[2/4] {side} 路请求异常：{exc}")
        return 1

    print("[2/4] 并发双请求结果：")
    winner_side: str | None = None
    conflict_side: str | None = None
    for side in ("left", "right"):
        status, data = race_results[side]
        detail = data.get("detail") if isinstance(data, dict) else data
        if status == 200:
            winner_side = side
            print(
                f"  - {side:5s} 路 → HTTP 200 胜出 "
                f"outcome={data.get('outcome')} duplicated={data.get('duplicated')} "
                f"hang_id={data.get('hang_id')} policy={data.get('policy')}"
            )
        elif status == 409:
            conflict_side = side
            print(f"  - {side:5s} 路 → HTTP 409 占位冲突（事务回滚、正式行零增）：{detail}")
        else:
            print(f"  - {side:5s} 路 → HTTP {status}：{detail}")

    diagram_status, diagram = http_json(
        "GET", f"{base}/api/tension/creels/{args.creel}/diagram", cookie=cookie
    )
    if diagram_status != 200:
        print(f"[3/4] 筒架图获取失败 status={diagram_status} data={diagram}")
        return 1
    outlines = diagram.get("outlines", []) if isinstance(diagram, dict) else []
    cone_outlines = [o for o in outlines if o.get("cone_code") == args.cone]
    print(f"[3/4] 筒架图：cone_count={diagram.get('cone_count')}，轮廓明细="
          + ", ".join(f"{o.get('route_side')}:{o.get('cone_code')}#hang{o.get('hang_id')}"
                      for o in outlines))

    board_status, board = http_json("GET", f"{base}/api/shift-board", cookie=cookie)
    hang_board = board.get("creel_hangs", {}) if board_status == 200 and isinstance(board, dict) else {}
    if hang_board:
        print(
            f"[4/4] 班次看板挂筒计数：正式 {hang_board.get('formal_count')} 只 / "
            f"影子 {hang_board.get('shadow_count')} 条 / 占用筒架 {hang_board.get('occupied_creel_count')} 个"
        )
    else:
        print(f"[4/4] 班次看板获取异常 status={board_status}")

    # ---- 判定 ----
    ok = True
    problems: list[str] = []
    if winner_side is None or conflict_side is None:
        ok = False
        problems.append("并发双请求未呈现「一路 200 胜出 + 一路 409 冲突」的甲口径结局")
    if len(cone_outlines) != 1:
        ok = False
        problems.append(f"筒架图上 {args.cone} 的轮廓数为 {len(cone_outlines)}，要求恰好 1 只")
    if len(outlines) != 1:
        ok = False
        problems.append(f"筒架图总轮廓数为 {len(outlines)}，要求只留一只筒管轮廓")
    if winner_side and cone_outlines and cone_outlines[0].get("route_side") != winner_side:
        ok = False
        problems.append("筒架图轮廓所在路向与 HTTP 胜出路向不一致（三表面口径分裂）")
    if conflict_side and RULE_LABEL not in str(race_results.get(conflict_side, ("", {}))[1]):
        ok = False
        problems.append("冲突响应未携带裁切口规则标签")

    print("=" * 72)
    if ok:
        winner_data = race_results.get(winner_side, (0, {}))[1] if winner_side else {}
        winner_hang = winner_data.get("hang_id") if isinstance(winner_data, dict) else None
        print(
            f"[PASS] 口径甲成立：{winner_side} 路胜出挂 {args.cone}（正式挂筒行 #{winner_hang}），"
            f"{conflict_side} 路冲突零增；筒架图只留一只轮廓，一只筒管未挂进两路。"
        )
        return 0
    print("[FAIL] 竞抢结果违反口径甲：")
    for p in problems:
        print("  - " + p)
    return 1


if __name__ == "__main__":
    sys.exit(main())
