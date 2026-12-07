"""张力台 · 同筒架双路抢挂筒服务（yc_f07）。

主链路：同一只筒架（``creel_id``）上左右两路（``route_side`` = left/right）
同时伸手抢挂同一只筒管（编号 ``yarncone-07``）。

本模块同时提供两条路径，**正确性口径不得混用**：

- :func:`grab_cone` —— **生产路径，口径甲**。挂筒占位（``creel_occupancy``）
  与筒架互斥锁（``BEGIN IMMEDIATE``）放进同一数据库事务：冲突一路抛
  :class:`~backend.pending_cuts.dual_creel_route_contention.CreelGrabConflict`
  并回滚，正式挂筒行（``cone_hangs`` state='formal'）零增；胜出一路原子写入
  占位栏与正式挂筒行。API、纱批工作台筒架图、班次看板计数只读本路径产物。
- :func:`grab_cone_unlocked` —— **无锁复现夹具**（仅用于 yc_f07 失败测试与
  争用复现）。先插挂筒条、不做占位互斥，稳定复现「双路无锁双双挂筒成功」
  与「筒架图画出两只筒」。它不被任何 HTTP 路由或前端调用。

读模型 :func:`creel_diagram` 以正式挂筒条为筒管轮廓数据源，与班次挂筒计数
:func:`creel_hang_summary` 同源，保证三个红面（张力台挂筒行 / 工作台筒架图 /
班次看板计数）口径一致，杜绝单点假绿。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from backend.db import immediate_txn, row_to_dict, session, utc_now
from backend.pending_cuts import dual_creel_route_contention as cut
from backend.pending_cuts.dual_creel_route_contention import CreelGrabConflict, RULE_LABEL

CREEL_F07 = "CREEL-F07"
CONE_YARNCONE_07 = "yarncone-07"
ROUTE_SIDES = ("left", "right")


def _validate(creel_id: str, cone_code: str, route_side: str) -> None:
    if not isinstance(creel_id, str) or not creel_id.strip():
        raise ValueError("筒架编号不能为空")
    if not isinstance(cone_code, str) or not cone_code.strip():
        raise ValueError("筒管编号不能为空")
    if route_side not in ROUTE_SIDES:
        raise ValueError("抢挂路向只能是 left 或 right")


def _insert_creel_ledger(conn: sqlite3.Connection, creel_id: str, now: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO creels(creel_id, label, created_at) VALUES(?, ?, ?)",
        (creel_id, creel_id, now),
    )


def grab_cone_unlocked(
    creel_id: str,
    cone_code: str,
    route_side: str,
    *,
    actor: str = "络筒一线",
    race_id: str | None = None,
) -> dict[str, Any]:
    """无锁抢挂复现夹具：不串行化、不判占位，每次都落一条正式挂筒行。

    仅用于复现争用缺陷（``yc_f07_grab_race`` / ``yc_f07_creel_jia`` 的
    失败复现层）。生产 HTTP 入口不得调用本函数。
    """
    _validate(creel_id, cone_code, route_side)
    rid = race_id or f"UNLOCKED-{creel_id}-{cone_code}-{route_side}-{utc_now()}"
    now = utc_now()
    with session() as conn:
        _insert_creel_ledger(conn, creel_id, now)
        cur = conn.execute(
            "INSERT INTO cone_hangs(creel_id, cone_code, route_side, state, outcome, "
            "race_id, actor, created_at) VALUES(?, ?, ?, 'formal', 'hung', ?, ?, ?)",
            (creel_id, cone_code, route_side, rid, actor, now),
        )
        hang_id = int(cur.lastrowid)
    return {
        "ok": True,
        "policy": "unlocked_repro",
        "outcome": "hung",
        "locked": False,
        "creel_id": creel_id,
        "cone_code": cone_code,
        "route_side": route_side,
        "hang_id": hang_id,
        "race_id": rid,
        "actor": actor,
    }


def grab_cone(
    creel_id: str,
    cone_code: str,
    route_side: str,
    *,
    actor: str = "络筒一线",
    race_id: str | None = None,
) -> dict[str, Any]:
    """口径甲生产抢挂：占位 + 互斥锁同一事务，冲突败者零正式行。"""
    _validate(creel_id, cone_code, route_side)
    rid = race_id or f"JIA-{creel_id}-{cone_code}-{utc_now()}"
    now = utc_now()

    try:
        with immediate_txn() as conn:
            _insert_creel_ledger(conn, creel_id, now)

            occupancy = conn.execute(
                "SELECT creel_id, cone_code, route_side, hang_id "
                "FROM creel_occupancy WHERE creel_id=?",
                (creel_id,),
            ).fetchone()
            cone_occupancy = conn.execute(
                "SELECT creel_id, route_side, hang_id "
                "FROM creel_occupancy WHERE cone_code=?",
                (cone_code,),
            ).fetchone()

            # 幂等重入：同架、同筒、同一路已是胜出方，不重复落行。
            if (
                occupancy is not None
                and occupancy["cone_code"] == cone_code
                and occupancy["route_side"] == route_side
            ):
                existing = conn.execute(
                    "SELECT id FROM cone_hangs WHERE creel_id=? AND cone_code=? "
                    "AND route_side=? AND state='formal' ORDER BY id LIMIT 1",
                    (creel_id, cone_code, route_side),
                ).fetchone()
                return {
                    "ok": True,
                    "policy": cut.POLICY_JIA_TX_MUTEX,
                    "outcome": "won",
                    "duplicated": True,
                    "locked": True,
                    "creel_id": creel_id,
                    "cone_code": cone_code,
                    "route_side": route_side,
                    "hang_id": int(existing["id"]) if existing else occupancy["hang_id"],
                    "race_id": rid,
                    "actor": actor,
                }

            winner_route: str | None = None
            winner_hang_id: int | None = None
            if occupancy is not None:
                winner_route = occupancy["route_side"]
                winner_hang_id = occupancy["hang_id"]
            elif cone_occupancy is not None:
                winner_route = cone_occupancy["route_side"]
                winner_hang_id = cone_occupancy["hang_id"]

            # 同架已被（同筒另一路 / 另一只筒）占据 → 占位失败。
            if occupancy is not None and not (
                occupancy["cone_code"] == cone_code
                and occupancy["route_side"] == route_side
            ):
                raise CreelGrabConflict(
                    RULE_LABEL,
                    creel_id=creel_id,
                    cone_code=cone_code,
                    route_side=route_side,
                    winner_route=winner_route,
                    winner_hang_id=winner_hang_id,
                )

            # 同一只筒管已占在别的筒架 → 一只筒不许挂进两架/两路。
            if cone_occupancy is not None and cone_occupancy["creel_id"] != creel_id:
                raise CreelGrabConflict(
                    RULE_LABEL,
                    creel_id=creel_id,
                    cone_code=cone_code,
                    route_side=route_side,
                    winner_route=winner_route,
                    winner_hang_id=winner_hang_id,
                )

            # 占位成功：同一事务内先写正式挂筒行，再写占位栏（互斥锁载体）。
            cur = conn.execute(
                "INSERT INTO cone_hangs(creel_id, cone_code, route_side, state, outcome, "
                "race_id, actor, created_at) VALUES(?, ?, ?, 'formal', 'won', ?, ?, ?)",
                (creel_id, cone_code, route_side, rid, actor, now),
            )
            hang_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO creel_occupancy(creel_id, cone_code, route_side, hang_id, "
                "locked_at, updated_at) VALUES(?, ?, ?, ?, ?, ?)",
                (creel_id, cone_code, route_side, hang_id, now, now),
            )
            return {
                "ok": True,
                "policy": cut.POLICY_JIA_TX_MUTEX,
                "outcome": "won",
                "duplicated": False,
                "locked": True,
                "creel_id": creel_id,
                "cone_code": cone_code,
                "route_side": route_side,
                "hang_id": hang_id,
                "race_id": rid,
                "actor": actor,
            }
    except CreelGrabConflict:
        # 冲突路径上 immediate_txn 已 ROLLBACK：败者正式挂筒行零增。
        raise
    except sqlite3.IntegrityError as exc:
        # 约束兜底（极端调度下唯一键先于显式判定触发）：同样按占位冲突处理，
        # 连接上下文已回滚，不会留下半截挂筒行。
        raise CreelGrabConflict(
            RULE_LABEL,
            creel_id=creel_id,
            cone_code=cone_code,
            route_side=route_side,
        ) from exc


def creel_diagram(creel_id: str) -> dict[str, Any]:
    """纱批工作台筒架图读模型：outlines 即页面要画的筒管轮廓（来自正式挂筒条）。"""
    with session() as conn:
        hangs = conn.execute(
            "SELECT id, creel_id, cone_code, route_side, state, outcome, race_id, actor, "
            "created_at FROM cone_hangs WHERE creel_id=? AND state='formal' "
            "ORDER BY CASE route_side WHEN 'left' THEN 0 ELSE 1 END, id ASC",
            (creel_id,),
        ).fetchall()
        occupancy = conn.execute(
            "SELECT creel_id, cone_code, route_side, hang_id, locked_at, updated_at "
            "FROM creel_occupancy WHERE creel_id=?",
            (creel_id,),
        ).fetchone()

    outlines = [
        {
            "hang_id": int(r["id"]),
            "cone_code": r["cone_code"],
            "route_side": r["route_side"],
            "state": r["state"],
            "outcome": r["outcome"],
            "race_id": r["race_id"],
            "actor": r["actor"],
            "created_at": r["created_at"],
        }
        for r in hangs
    ]
    routes: list[dict[str, Any]] = []
    for side in ROUTE_SIDES:
        match = next((item for item in outlines if item["route_side"] == side), None)
        routes.append(
            {
                "side": side,
                "occupied": match is not None,
                "cone_code": match["cone_code"] if match else None,
                "hang_id": match["hang_id"] if match else None,
                "state": match["state"] if match else None,
            }
        )
    return {
        "creel_id": creel_id,
        "policy": cut.POLICY_JIA_TX_MUTEX,
        "occupancy": row_to_dict(occupancy),
        "routes": routes,
        "outlines": outlines,
        "cone_count": len(outlines),
    }


def creel_hang_summary() -> dict[str, Any]:
    """班次看板挂筒计数（与筒架图、张力台挂筒行同一张权威表）。"""
    with session() as conn:
        formal_count = int(
            conn.execute("SELECT COUNT(*) AS c FROM cone_hangs WHERE state='formal'").fetchone()["c"]
        )
        shadow_count = int(
            conn.execute("SELECT COUNT(*) AS c FROM cone_hangs WHERE state='shadow'").fetchone()["c"]
        )
        occupied_creel_count = int(
            conn.execute("SELECT COUNT(*) AS c FROM creel_occupancy").fetchone()["c"]
        )
        latest_rows = conn.execute(
            "SELECT id, creel_id, cone_code, route_side, state, outcome, race_id, actor, "
            "created_at FROM cone_hangs ORDER BY id DESC LIMIT 8"
        ).fetchall()
    return {
        "policy": cut.POLICY_JIA_TX_MUTEX,
        "formal_count": formal_count,
        "shadow_count": shadow_count,
        "occupied_creel_count": occupied_creel_count,
        "latest": [row_to_dict(r) for r in latest_rows],  # type: ignore[misc]
    }
