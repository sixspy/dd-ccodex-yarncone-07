"""yc_f07 争用失败测 —— 同筒架左右两路并发抢挂 yarncone-07。

与仓库根目录 ``race_yc_f07_creel_grab.py``（真实 HTTP 并发双请求脚本）同源，
本文件在 pytest 内固定两条事实：

1. 争用失败复现（题面「争用失败测断言双路无锁双双挂筒成功」）：
   显式无锁入口 ``grab_cone_unlocked`` + Barrier 对齐的真实线程并发，
   左右两路都返回成功、各落一条正式挂筒行 —— 没有互斥时竞态必然双挂；
2. 择一口径甲后的并发/HTTP 验收：生产入口 ``grab_cone`` 同事务互斥，
   服务层多轮并发始终一胜一冲突；HTTP 顺序契约下首路 200、次路 409，
   筒架图轮廓数与班次看板 ``creel_hangs.formal_count`` 一致为 1。

三个红面（张力台挂筒行 / 工作台筒架图 / 班次挂筒计数）共用
``cone_hangs`` + ``creel_occupancy`` 权威表，任何单点补丁都无法同时满足
本文件与 ``yc_f07_creel_jia.py``、``yc_f07_hang_yi.py``。
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.db import session
from backend.main import app
from backend.pending_cuts.dual_creel_route_contention import RULE_LABEL, CreelGrabConflict
from backend.reports.shift_board import full_shift_board
from backend.tension import creel_grab as cg

CREEL_RACE = "CREEL-F07-RACE"
CONE = "yarncone-07"

client = TestClient(app)


def _purge_all_f07() -> None:
    with session() as conn:
        conn.execute("DELETE FROM cone_hangs")
        conn.execute("DELETE FROM creel_occupancy")
        conn.execute("DELETE FROM creels")


@pytest.fixture(autouse=True)
def _clean_grab_race() -> Any:
    _purge_all_f07()
    yield
    _purge_all_f07()


def _barrier_race(grab: Any, creel_id: str = CREEL_RACE) -> tuple[list[Any], list[Any]]:
    barrier = threading.Barrier(2)
    results: list[Any] = []
    errors: list[Any] = []

    def worker(side: str) -> None:
        barrier.wait(timeout=10)
        try:
            results.append((side, grab(creel_id, CONE, side, actor=f"race-{side}")))
        except BaseException as exc:  # noqa: BLE001
            errors.append((side, exc))

    threads = [threading.Thread(target=worker, args=(side,), name=f"race-{side}")
               for side in ("left", "right")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads)
    return results, errors


# ---------------------------------------------------------------------------
# 争用失败测：双路无锁，双双挂筒成功
# ---------------------------------------------------------------------------

def test_grab_race_unlocked_dual_routes_both_hang_successfully() -> None:
    results, errors = _barrier_race(cg.grab_cone_unlocked)

    assert errors == [], errors
    assert len(results) == 2
    assert {side for side, _ in results} == {"left", "right"}
    assert all(payload.get("ok") is True for _, payload in results)
    assert all(payload.get("policy") == "unlocked_repro" for _, payload in results)

    with session() as conn:
        rows = conn.execute(
            "SELECT route_side, state FROM cone_hangs WHERE creel_id=? AND cone_code=? "
            "ORDER BY route_side",
            (CREEL_RACE, CONE),
        ).fetchall()
    # 题面断言：双路无锁双双挂筒成功（两条正式挂筒行）
    assert [r["route_side"] for r in rows] == ["left", "right"]
    assert len(rows) == 2
    assert all(r["state"] == "formal" for r in rows)


def test_grab_race_unlocked_reproduces_via_repeated_concurrent_bursts() -> None:
    """连续 5 轮无锁并发，每轮都必须双挂（证明夹具稳定复现，而非偶然）。"""
    for round_index in range(5):
        _purge_all_f07()
        results, errors = _barrier_race(cg.grab_cone_unlocked, creel_id=f"{CREEL_RACE}-U{round_index}")
        assert errors == []
        assert len(results) == 2
        with session() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM cone_hangs WHERE creel_id=? AND cone_code=?",
                (f"{CREEL_RACE}-U{round_index}", CONE),
            ).fetchone()["c"]
        assert count == 2, f"unlocked round {round_index} 未能复现双挂"


# ---------------------------------------------------------------------------
# 口径甲：服务层并发始终一胜一冲突
# ---------------------------------------------------------------------------

def test_grab_race_guarded_service_concurrent_single_winner() -> None:
    results, errors = _barrier_race(cg.grab_cone)

    won = [item for item in results if item[1].get("outcome") == "won"]
    conflicted = [item for item in errors if isinstance(item[1], CreelGrabConflict)]
    assert len(won) == 1, results
    assert len(conflicted) == 1, errors
    loser_side, exc = conflicted[0]
    assert RULE_LABEL in str(exc)
    assert exc.winner_route == won[0][0]

    with session() as conn:
        hang_count = conn.execute(
            "SELECT COUNT(*) AS c FROM cone_hangs WHERE creel_id=? AND cone_code=? AND state='formal'",
            (CREEL_RACE, CONE),
        ).fetchone()["c"]
        occ = conn.execute(
            "SELECT route_side FROM creel_occupancy WHERE creel_id=?", (CREEL_RACE,)
        ).fetchone()
    assert hang_count == 1
    assert occ["route_side"] == won[0][0]
    assert loser_side != won[0][0]


# ---------------------------------------------------------------------------
# HTTP 契约 + 三表面一致性：真实路由登录态下首路 200 / 次路 409，
# 筒架图轮廓数与班次看板挂筒计数都等于 1
# ---------------------------------------------------------------------------

def _login_client() -> None:
    r = client.post("/api/auth/login", json={"username": "yarn01", "password": "yarn01"})
    assert r.status_code == 200, r.text


def test_grab_race_http_contract_and_shift_count_coherence() -> None:
    _login_client()

    first = client.post(
        "/api/tension/creel-hang",
        json={"creel_id": CREEL_RACE, "cone_code": CONE, "route_side": "left"},
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["ok"] is True
    assert body["outcome"] == "won"
    assert body["diagram"]["cone_count"] == 1

    second = client.post(
        "/api/tension/creel-hang",
        json={"creel_id": CREEL_RACE, "cone_code": CONE, "route_side": "right"},
    )
    assert second.status_code == 409
    assert RULE_LABEL in second.json()["detail"]

    diagram = client.get(f"/api/tension/creels/{CREEL_RACE}/diagram")
    assert diagram.status_code == 200
    diag = diagram.json()
    assert diag["cone_count"] == 1
    assert len(diag["outlines"]) == 1
    assert diag["outlines"][0]["route_side"] == "left"
    assert diag["outlines"][0]["cone_code"] == CONE

    board = full_shift_board()
    hang_board = board["creel_hangs"]
    # 班次看板服务的挂筒计数必须与筒架图/挂筒行同源同口径
    assert hang_board["formal_count"] == 1
    assert hang_board["shadow_count"] == 0

    shift_http = client.get("/api/shift-board")
    assert shift_http.status_code == 200
    assert shift_http.json()["creel_hangs"]["formal_count"] == 1


def test_grab_race_http_rejects_bad_route_side() -> None:
    _login_client()
    r = client.post(
        "/api/tension/creel-hang",
        json={"creel_id": CREEL_RACE, "cone_code": CONE, "route_side": "middle"},
    )
    assert r.status_code == 422


def test_grab_race_shift_count_tracks_repro_double_hang() -> None:
    """无锁复现产生两条正式行时，班次计数（同一权威表）如实为 2 —— 证明计数面不是写死的 1。"""
    _barrier_race(cg.grab_cone_unlocked)
    board = full_shift_board()
    assert board["creel_hangs"]["formal_count"] >= 2
    assert cg.creel_diagram(CREEL_RACE)["cone_count"] == 2
