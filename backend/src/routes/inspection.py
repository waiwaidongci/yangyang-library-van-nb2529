"""错箱率抽查路由：开班、席位抢占、核实、关班与按班回读。"""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.enums import Role
from src.schemas.inspection import (
    SeatEffect, ShiftDetail, ShiftInput, ShiftItem, SlipItem, UrgentInput, UrgentItem,
    VerifyInput,
)
from src.security import current_user, require
from src.services import inspection


router = APIRouter(prefix="/inspection/shifts", tags=["Wrong-box inspection"])


@router.post("", response_model=ShiftDetail, status_code=201)
def open_shift(data: ShiftInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"inspection-open:{user['id']}", 20):
        from src.errors import Problem
        raise Problem(429, "inspection_limited", "开班请求过于频繁。")
    return inspection.open_shift(data, user["id"])


@router.get("", response_model=list[ShiftItem])
def list_shifts(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return inspection.list_shifts(limit, offset)


@router.get("/{shift_id}", response_model=ShiftDetail)
def read_shift(shift_id: UUID, _user=Depends(current_user)):
    return inspection.shift_detail(shift_id)


@router.get("/{shift_id}/slips", response_model=list[SlipItem])
def read_slips(shift_id: UUID, _user=Depends(current_user)):
    return inspection.shift_slips(shift_id)


@router.get("/{shift_id}/urgents", response_model=list[UrgentItem])
def read_urgents(shift_id: UUID, _user=Depends(current_user)):
    return inspection.shift_urgents(shift_id)


@router.post("/{shift_id}/slips/{slip_id}/dial", response_model=SeatEffect)
def confirm_dial(shift_id: UUID, slip_id: UUID, user=Depends(require(Role.ANALYST))):
    return inspection.confirm_dial(shift_id, slip_id, user["id"])


@router.post("/{shift_id}/urgents", response_model=SeatEffect, status_code=201)
def register_urgent(shift_id: UUID, data: UrgentInput, user=Depends(require(Role.ANALYST))):
    return inspection.register_urgent(shift_id, data, user["id"])


@router.post("/{shift_id}/urgents/{urgent_id}/complete", response_model=SeatEffect)
def complete_urgent(shift_id: UUID, urgent_id: UUID, user=Depends(require(Role.ANALYST))):
    return inspection.complete_urgent(shift_id, urgent_id, user["id"])


@router.post("/{shift_id}/slips/{slip_id}/verify", response_model=SeatEffect)
def verify_slip(shift_id: UUID, slip_id: UUID, data: VerifyInput, user=Depends(require(Role.ANALYST))):
    return inspection.verify_slip(shift_id, slip_id, data, user["id"])


@router.post("/{shift_id}/slips/{slip_id}/retry", response_model=SeatEffect)
def retry_slip(shift_id: UUID, slip_id: UUID, user=Depends(require(Role.ANALYST))):
    return inspection.retry_slip(shift_id, slip_id, user["id"])


@router.post("/{shift_id}/close", response_model=ShiftDetail)
def close_shift(shift_id: UUID, user=Depends(require(Role.REVIEWER))):
    return inspection.close_shift(shift_id, user["id"])
