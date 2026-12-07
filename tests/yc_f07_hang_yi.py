"""yc_f07 失败测乙 —— 纱批工作台筒架图（挂筒条 → 筒管轮廓）。

纪律：本文件先于实现写入，首次 pytest 必须见红。

题面两层口径不得混用，本任务生产口径择**甲**（见 ``yc_f07_creel_jia.py``）：
- 失败复现层（题面「失败测乙断言纱批工作台筒架图画出两只筒」）：无锁夹具双路
  抢挂后，筒架图数据 ``creel_diagram`` 的 ``outlines`` 同时含 left/right 两条
  正式挂筒条，工作台据此渲染出**两只** yarncone-07 轮廓 —— 证明该红面可被复现；
- 修复验收层（口径甲）：生产抢挂入口走同事务占位互斥后，同一筒架的
  ``outlines`` 恰好一条，筒架图上只许留**一只**筒管轮廓，且一只 yarncone-07
  不得出现在两路。

另含前后端接线契约测试：纱批工作台视图必须真的消费 ``diagram.outlines`` 并使用
``cone-outline`` 轮廓样式，api 层必须接通筒架图端点 —— 防止只修服务端、页面仍
画两只的「单点假绿」。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.db import session
from backend.main import app
from backend.tension import creel_grab as cg

ROOT = Path(__file__).resolve().parent.parent
CREEL_REPRO = "CREEL-F07-YI-REPRO"
CREEL_FIXED = "CREEL-F07-YI-FIXED"
CONE = "yarncone-07"

client = TestClient(app)


def _login() -> None:
    r = client.post("/api/auth/login", json={"username": "yarn01", "password": "yarn01"})
    assert r.status_code == 200, r.text


def _purge() -> None:
    with session() as conn:
        for cid in (CREEL_REPRO, CREEL_FIXED):
            conn.execute("DELETE FROM cone_hangs WHERE creel_id=?", (cid,))
            conn.execute("DELETE FROM creel_occupancy WHERE creel_id=?", (cid,))
            conn.execute("DELETE FROM creels WHERE creel_id=?", (cid,))


@pytest.fixture(autouse=True)
def _clean_f07_yi() -> Any:
    _purge()
    yield
    _purge()


def _dual_unlocked(creel_id: str) -> None:
    barrier = threading.Barrier(2)

    def worker(side: str) -> None:
        barrier.wait(timeout=10)
        cg.grab_cone_unlocked(creel_id, CONE, side, actor=f"route-{side}")

    threads = [threading.Thread(target=worker, args=(s,)) for s in ("left", "right")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads)


# ---------------------------------------------------------------------------
# 第一层：失败测乙原样断言 —— 筒架图画出两只筒
# ---------------------------------------------------------------------------

def test_yi_failure_repro_creel_diagram_draws_two_cones() -> None:
    _dual_unlocked(CREEL_REPRO)

    diagram = cg.creel_diagram(CREEL_REPRO)
    # 题面断言：纱批工作台筒架图画出两只筒
    assert diagram["cone_count"] == 2
    assert len(diagram["outlines"]) == 2
    assert {o["route_side"] for o in diagram["outlines"]} == {"left", "right"}
    assert all(o["cone_code"] == CONE for o in diagram["outlines"])
    assert all(o["state"] == "formal" for o in diagram["outlines"])

    # 页面消费的是同一个 HTTP 筒架图端点（api.js creelDiagram → 此路由）
    _login()
    r = client.get(f"/api/tension/creels/{CREEL_REPRO}/diagram")
    assert r.status_code == 200, r.text
    payload = r.json()
    assert payload["cone_count"] == 2
    assert [o["route_side"] for o in payload["outlines"]] == ["left", "right"]


# ---------------------------------------------------------------------------
# 第二层：口径甲修复后 —— 筒架图只许留一只筒管轮廓
# ---------------------------------------------------------------------------

def test_yi_jia_fixed_diagram_shows_exactly_one_cone_outline() -> None:
    barrier = threading.Barrier(2)

    def worker(side: str, bucket: list[Any]) -> None:
        barrier.wait(timeout=10)
        try:
            bucket.append(("ok", cg.grab_cone(CREEL_FIXED, CONE, side, actor=f"route-{side}")))
        except Exception as exc:  # noqa: BLE001
            bucket.append(("conflict", exc))

    bucket: list[tuple[str, Any]] = []
    threads = [threading.Thread(target=worker, args=(s, bucket)) for s in ("left", "right")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    wins = [item for item in bucket if item[0] == "ok" and item[1].get("outcome") == "won"]
    assert len(wins) == 1

    diagram = cg.creel_diagram(CREEL_FIXED)
    # 最终口径：筒架图上只许留一只 yarncone-07 轮廓
    assert diagram["cone_count"] == 1
    assert len(diagram["outlines"]) == 1
    outline = diagram["outlines"][0]
    assert outline["cone_code"] == CONE
    present_side = outline["route_side"]
    assert present_side in {"left", "right"}

    route_by_side = {r["side"]: r for r in diagram["routes"]}
    assert route_by_side[present_side]["occupied"] is True
    empty_side = "right" if present_side == "left" else "left"
    assert route_by_side[empty_side]["occupied"] is False
    assert route_by_side[empty_side]["cone_code"] is None
    assert diagram["occupancy"]["route_side"] == present_side

    _login()
    r = client.get(f"/api/tension/creels/{CREEL_FIXED}/diagram")
    assert r.status_code == 200, r.text
    payload = r.json()
    assert payload["cone_count"] == 1
    assert len(payload["outlines"]) == 1
    assert payload["outlines"][0]["route_side"] == present_side


def test_yi_diagram_endpoint_requires_login() -> None:
    client.cookies.clear()
    r = client.get(f"/api/tension/creels/{CREEL_FIXED}/diagram")
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# 接线契约：三个红面不得单点假绿 —— 工作台视图必须真的画筒架图
# ---------------------------------------------------------------------------

def test_bench_view_wires_creel_diagram_outlines() -> None:
    view = (ROOT / "frontend" / "assets" / "js" / "views" / "MasterDetailBench.js").read_text(
        encoding="utf-8"
    )
    api_js = (ROOT / "frontend" / "assets" / "js" / "api.js").read_text(encoding="utf-8")
    css = (ROOT / "frontend" / "assets" / "css" / "theme.css").read_text(encoding="utf-8")

    # 视图必须渲染筒架图、按 outlines 逐条产出轮廓、调用并发抢挂
    assert "creel" in view.lower()
    assert "cone-outline" in view
    assert "outlines" in view
    assert "raceBoth" in view or "creelHang" in view
    # api 层必须接通挂筒与筒架图端点
    assert "/api/tension/creel-hang" in api_js
    assert "/api/tension/creels/" in api_js
    # 样式层必须有筒管轮廓样式（SVG/CSS 轮廓可见）
    assert ".cone-outline" in css


def test_shift_digest_wires_hang_count() -> None:
    shift_view = (ROOT / "frontend" / "assets" / "js" / "views" / "ShiftDigest.js").read_text(
        encoding="utf-8"
    )
    assert "creel_hangs" in shift_view
    assert "挂筒" in shift_view
