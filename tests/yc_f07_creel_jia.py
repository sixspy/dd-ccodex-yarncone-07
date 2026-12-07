"""yc_f07 失败测甲 —— 同筒架双路抢挂筒（主链路：同筒架双路抢挂筒 / yarncone-07）。

纪律：本文件先于任何生产实现写入，首次执行 ``pytest tests/yc_f07_creel_jia.py``
必须见红（``backend.tension.creel_grab`` 尚不存在）。见红之后才允许改生产代码。

正确性口径（本任务择一，不得与乙混用）：**口径甲** —— 挂筒占位与筒架互斥锁放进
同一数据库事务；左右两路并发抢挂同一只 ``yarncone-07`` 时，占位冲突的一路占位失败、
回滚，**正式挂筒行零增**；胜出一路在同一事务内原子写入占位栏与正式挂筒行。

本文件分两层断言：
1. 失败复现层（题面「失败测甲断言张力台服务给两路都插入正式挂筒行」）：
   显式无锁夹具 ``grab_cone_unlocked`` 下，并发双路双双挂上，张力台服务里
   left/right 各一条 ``formal`` 正式挂筒行 —— 先复现缺陷；
2. 修复验收层（口径甲）：生产入口 ``grab_cone`` 经 ``BEGIN IMMEDIATE`` +
   ``creel_occupancy`` 主键/唯一约束互斥后，并发双路恰有一路胜出、一路冲突，
   正式挂筒行恰好一条，败者零行（连影子条也不产生）。
"""

from __future__ import annotations

import threading
from typing import Any, Callable

import pytest

from backend.db import session
from backend.pending_cuts.dual_creel_route_contention import RULE_LABEL, CreelGrabConflict
from backend.tension import creel_grab as cg

CREEL = "CREEL-F07-JIA"
CREEL_OTHER = "CREEL-F07-JIA-OTHER"
CONE = "yarncone-07"


def _purge(creel_ids: tuple[str, ...] = (CREEL, CREEL_OTHER)) -> None:
    with session() as conn:
        for cid in creel_ids:
            conn.execute("DELETE FROM cone_hangs WHERE creel_id=?", (cid,))
            conn.execute("DELETE FROM creel_occupancy WHERE creel_id=?", (cid,))
            conn.execute("DELETE FROM creels WHERE creel_id=?", (cid,))


@pytest.fixture(autouse=True)
def _clean_f07_jia() -> Any:
    _purge()
    yield
    _purge()


def _concurrent_dual_routes(
    grab: Callable[..., dict[str, Any]],
    creel_id: str = CREEL,
    cone_code: str = CONE,
) -> tuple[list[tuple[str, dict[str, Any]]], list[tuple[str, BaseException]]]:
    """Barrier 对齐后让 left/right 两个真实线程同时发起抢挂。"""
    barrier = threading.Barrier(2)
    outcomes: list[tuple[str, dict[str, Any]]] = []
    errors: list[tuple[str, BaseException]] = []

    def worker(side: str) -> None:
        barrier.wait(timeout=10)
        try:
            result = grab(creel_id, cone_code, side, actor=f"route-{side}")
            outcomes.append((side, result))
        except BaseException as exc:  # noqa: BLE001 - 测试需要收集两路各自结局
            errors.append((side, exc))

    threads = [threading.Thread(target=worker, args=(side,), name=f"f07-{side}")
               for side in ("left", "right")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(t.is_alive() for t in threads), "并发抢挂线程超时未结束"
    return outcomes, errors


def _formal_hangs(creel_id: str = CREEL, cone_code: str = CONE) -> list[Any]:
    with session() as conn:
        return conn.execute(
            "SELECT id, creel_id, cone_code, route_side, state, outcome, race_id "
            "FROM cone_hangs WHERE creel_id=? AND cone_code=? AND state='formal' "
            "ORDER BY route_side, id",
            (creel_id, cone_code),
        ).fetchall()


# ---------------------------------------------------------------------------
# 第一层：失败测甲原样口径 —— 无锁双路，张力台服务给两路都插入正式挂筒行
# ---------------------------------------------------------------------------

def test_jia_failure_repro_tension_inserts_formal_rows_for_both_routes() -> None:
    outcomes, errors = _concurrent_dual_routes(cg.grab_cone_unlocked)

    assert errors == [], f"无锁复现不应抛错: {errors}"
    assert len(outcomes) == 2
    assert {side for side, _ in outcomes} == {"left", "right"}
    assert all(result.get("ok") is True for _, result in outcomes)

    rows = _formal_hangs()
    # 题面断言：张力台服务给两路都插入正式挂筒行
    assert [row["route_side"] for row in rows] == ["left", "right"]
    assert len(rows) == 2
    assert all(row["cone_code"] == CONE for row in rows)
    assert all(row["state"] == "formal" for row in rows)


def test_jia_unlocked_fixture_is_explicitly_unguarded() -> None:
    """复现夹具必须确实绕过互斥：顺序两次也能给同架同筒两路各插一条。"""
    left = cg.grab_cone_unlocked(CREEL, CONE, "left", actor="route-left")
    right = cg.grab_cone_unlocked(CREEL, CONE, "right", actor="route-right")
    assert left["hang_id"] != right["hang_id"]
    assert len(_formal_hangs()) == 2


# ---------------------------------------------------------------------------
# 第二层：口径甲修复验收 —— 同事务占位互斥，败者正式挂筒行零增
# ---------------------------------------------------------------------------

def test_jia_guarded_race_exactly_one_formal_hang_row() -> None:
    outcomes, errors = _concurrent_dual_routes(cg.grab_cone)

    won = [(side, result) for side, result in outcomes if result.get("outcome") == "won"]
    conflicts = [(side, exc) for side, exc in errors if isinstance(exc, CreelGrabConflict)]

    assert len(won) == 1, f"应恰有一路胜出，实际 outcomes={outcomes!r} errors={errors!r}"
    assert len(conflicts) == 1, f"应恰有一路占位冲突，实际 errors={errors!r}"

    winner_side, winner_result = won[0]
    loser_side, conflict_exc = conflicts[0]
    assert winner_side != loser_side
    assert winner_result["policy"] == "jia_tx_mutex"
    assert RULE_LABEL in str(conflict_exc)
    assert conflict_exc.creel_id == CREEL
    assert conflict_exc.cone_code == CONE
    assert conflict_exc.route_side == loser_side
    assert conflict_exc.winner_route == winner_side

    rows = _formal_hangs()
    # 甲口径核心：正式挂筒行零增（败者事务回滚，一行都不留）
    assert len(rows) == 1
    assert rows[0]["route_side"] == winner_side
    assert rows[0]["outcome"] == "won"

    with session() as conn:
        all_rows = conn.execute(
            "SELECT COUNT(*) AS c FROM cone_hangs WHERE creel_id=? AND cone_code=?",
            (CREEL, CONE),
        ).fetchone()["c"]
        occupancy = conn.execute(
            "SELECT creel_id, cone_code, route_side, hang_id FROM creel_occupancy WHERE creel_id=?",
            (CREEL,),
        ).fetchone()

    assert all_rows == 1, "败者不得留下 shadow 或任何挂筒条（口径甲不产生影子条）"
    assert occupancy is not None
    assert occupancy["cone_code"] == CONE
    assert occupancy["route_side"] == winner_side
    assert occupancy["hang_id"] == rows[0]["id"]


def test_jia_guard_holds_across_three_concurrent_rounds() -> None:
    """多轮并发：每轮清理后都必须是一胜一冲突、一条正式行。"""
    for round_index in range(3):
        _purge()
        outcomes, errors = _concurrent_dual_routes(cg.grab_cone)
        won = [o for o in outcomes if o[1].get("outcome") == "won"]
        conflicts = [e for _, e in errors if isinstance(e, CreelGrabConflict)]
        assert len(won) == 1, f"round {round_index}: outcomes={outcomes!r}"
        assert len(conflicts) == 1, f"round {round_index}: errors={errors!r}"
        assert len(_formal_hangs()) == 1


def test_jia_same_cone_cannot_occupy_two_creels() -> None:
    """一只筒管不许挂进两路/两架：yarncone-07 已占 CREEL 后，另一架再抢同一筒必须失败。"""
    first = cg.grab_cone(CREEL, CONE, "left", actor="route-left")
    assert first["outcome"] == "won"
    with pytest.raises(CreelGrabConflict) as exc_info:
        cg.grab_cone(CREEL_OTHER, CONE, "right", actor="route-right")
    assert exc_info.value.cone_code == CONE
    assert exc_info.value.creel_id == CREEL_OTHER
    assert len(_formal_hangs(CREEL)) == 1
    assert len(_formal_hangs(CREEL_OTHER)) == 0


def test_jia_repeated_winning_route_is_idempotent() -> None:
    """胜出同一路重复提交不重复落行（幂等重入），且不影响互斥结论。"""
    first = cg.grab_cone(CREEL, CONE, "left", actor="route-left")
    again = cg.grab_cone(CREEL, CONE, "left", actor="route-left")
    assert first["outcome"] == "won"
    assert again.get("duplicated") is True
    assert len(_formal_hangs()) == 1
    with pytest.raises(CreelGrabConflict):
        cg.grab_cone(CREEL, CONE, "right", actor="route-right")
    assert len(_formal_hangs()) == 1
