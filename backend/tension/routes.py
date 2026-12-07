"""张力仪 HTTP。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from backend.auth import require_user
from backend.pending_cuts.dual_creel_route_contention import CreelGrabConflict
from backend.tension import creel_grab
from backend.tension import service as tension_svc

router = APIRouter(prefix="/api/tension", tags=["tension"])


class ReadingBody(BaseModel):
    lot_id: int
    creel_side: str = Field(pattern="^(left|right)$")
    reading_cn: float | None = None
    shift_estimate: bool = False


class CreelBody(BaseModel):
    creel_id: str
    route_a: str
    route_b: str


class CreelHangBody(BaseModel):
    creel_id: str = Field(min_length=1, max_length=64)
    cone_code: str = Field(default=creel_grab.CONE_YARNCONE_07, min_length=1, max_length=64)
    route_side: Literal["left", "right"]
    actor: str | None = Field(default=None, max_length=64)


@router.get("/lots/{lot_id}")
def lot_readings(lot_id: int, _user=Depends(require_user)):
    return {
        "readings": tension_svc.readings_for_lot(lot_id),
        "stats": tension_svc.tension_stats(lot_id),
    }


@router.post("/readings")
def post_reading(body: ReadingBody, _user=Depends(require_user)):
    try:
        return tension_svc.record_reading(
            body.lot_id,
            body.creel_side,
            body.reading_cn,
            shift_estimate=body.shift_estimate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/creel-contention/preview")
def creel_preview(body: CreelBody, _user=Depends(require_user)):
    return tension_svc.creel_contention_preview(body.creel_id, body.route_a, body.route_b)


@router.post("/creel-hang")
def post_creel_hang(body: CreelHangBody, request: Request, _user=Depends(require_user)):
    """同筒架左右两路抢挂同一只筒管（yc_f07，口径甲事务互斥）。

    胜出一路 200 且携带最新筒架图；冲突一路 409，败者正式挂筒行零增。
    """
    user = require_user(request)
    actor = body.actor or user.get("display_name") or "络筒一线"
    try:
        result = creel_grab.grab_cone(
            body.creel_id,
            body.cone_code,
            body.route_side,
            actor=actor,
        )
    except CreelGrabConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    result["diagram"] = creel_grab.creel_diagram(body.creel_id)
    return result


@router.get("/creels/{creel_id}/diagram")
def get_creel_diagram(creel_id: str, _user=Depends(require_user)):
    """纱批工作台筒架图：outlines 为筒管轮廓数据源（只含正式挂筒行）。"""
    return creel_grab.creel_diagram(creel_id)
