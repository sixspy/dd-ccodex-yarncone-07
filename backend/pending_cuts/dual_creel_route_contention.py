"""裁切 07：同筒架双路抢挂筒（yc_f07，编号筒管 yarncone-07）。

本任务在两种写法中**择一落地，不得混用**：

- **口径甲（本仓库生产链路采用）**：挂筒占位与筒架互斥锁放进同一数据库事务。
  左右两路并发抢挂同一只筒管时，``BEGIN IMMEDIATE`` 把抢挂事务串行化，
  先到者在同一事务内写入 ``creel_occupancy`` 占位栏与 ``cone_hangs`` 正式挂筒行；
  后到者判定占位冲突并抛 :class:`CreelGrabConflict`，事务整体回滚，
  **正式挂筒行零增**。
- 口径乙（败者只记 ``shadow`` 影子挂筒条、占位栏升正前零改、胜者原子升正）
  仅作为题面备选口径保留在测试叙述中，不接入生产 API / 筒架图 / 班次计数，
  避免两种正确性口径混用导致「占位栏和挂筒条都写上，筒架显示两只筒」。

等价硬闸位置：``backend/tension/creel_grab.py:grab_cone``
（事务内占位判定 + ``creel_occupancy`` 主键 ``creel_id`` 与唯一键 ``cone_code``
双重约束兜底）。
"""

from __future__ import annotations

from typing import Any

RULE_LABEL = "同筒架双路抢挂筒"
MODULE_ID = "dual_creel_route_contention"

# 口径标识（写入服务结果与筒架图载荷，供三层表面核对同一口径）
POLICY_JIA_TX_MUTEX = "jia_tx_mutex"
POLICY_YI_SHADOW_PROMOTE = "yi_shadow_promote"


class CreelGrabConflict(Exception):
    """同筒架双路抢挂冲突 —— 口径甲硬闸抛出，路由映射为 HTTP 409。"""

    def __init__(
        self,
        message: str = RULE_LABEL,
        *,
        creel_id: str,
        cone_code: str,
        route_side: str,
        winner_route: str | None = None,
        winner_hang_id: int | None = None,
    ) -> None:
        super().__init__(message)
        self.creel_id = creel_id
        self.cone_code = cone_code
        self.route_side = route_side
        self.winner_route = winner_route
        self.winner_hang_id = winner_hang_id

    def to_payload(self) -> dict[str, Any]:
        return {
            "rule": RULE_LABEL,
            "module": MODULE_ID,
            "policy": POLICY_JIA_TX_MUTEX,
            "creel_id": self.creel_id,
            "cone_code": self.cone_code,
            "route_side": self.route_side,
            "winner_route": self.winner_route,
            "winner_hang_id": self.winner_hang_id,
        }


def check(context: dict[str, Any] | None = None) -> dict[str, Any]:
    """裁切口状态：空桩已替换为口径甲事务互斥硬闸。"""
    return {
        "status": "enforced",
        "rule": RULE_LABEL,
        "module": MODULE_ID,
        "policy": POLICY_JIA_TX_MUTEX,
        "context": context or {},
    }


def enforce(context: dict[str, Any]) -> dict[str, Any]:
    """规则入口硬闸：调用方在事务内确认 ``conflict=True`` 时据此抛冲突。

    原子性本身由 ``creel_grab.grab_cone`` 的单事务 + 约束保证；本函数让
    裁切口登记处保持「生产路径必须 enforce 或等价硬闸、禁止静默放行」的约定。
    """
    if context.get("conflict"):
        raise CreelGrabConflict(
            str(context.get("reason") or RULE_LABEL),
            creel_id=str(context.get("creel_id", "")),
            cone_code=str(context.get("cone_code", "")),
            route_side=str(context.get("route_side", "")),
            winner_route=context.get("winner_route"),
            winner_hang_id=context.get("winner_hang_id"),
        )
    return {"enforced": True, "status": "enforced", "policy": POLICY_JIA_TX_MUTEX, "context": context}
