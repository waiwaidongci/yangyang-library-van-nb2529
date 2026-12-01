"""错箱率抽查的 HTTP 数据契约。"""
from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.enums import SlipOutcome, SlipState, UnreachedReason


class BoxManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    box_id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    population: int = Field(ge=1, le=100_000)
    sample_size: int = Field(ge=1, le=100_000)
    slip_codes: list[str] = Field(min_length=1, max_length=2_000)


class ShiftInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    shift_date: date
    capacity: int = Field(ge=1, le=500)
    rng_seed: int = Field(default=20261201, ge=-(2**63), le=2**63 - 1)
    boxes: list[BoxManifest] = Field(min_length=1, max_length=100)


class SlipItem(BaseModel):
    id: UUID
    box_id: str
    slip_code: str
    sample_index: int
    inclusion_probability: float
    state: SlipState
    outcome: SlipOutcome | None
    unreached_reason: UnreachedReason | None
    attempts: int
    bump_count: int
    current_seat: int | None
    dial_confirmed_at: datetime | None
    verified_at: datetime | None


class BoxEstimate(BaseModel):
    sample_size: int
    verified_count: int
    wrong_count: int
    correct_count: int
    unreached_count: int
    unreached_by_reason: dict[str, float]
    total_weight: float
    wrong_weight: float
    unreached_weight: float
    point_estimate: float | None
    lower_bound: float
    upper_bound: float


class ShiftEstimate(BaseModel):
    per_box: dict[str, BoxEstimate]
    shift: BoxEstimate


class ShiftItem(BaseModel):
    id: UUID
    shift_date: date
    capacity: int
    rng_seed: int
    status: str
    opened_at: datetime
    closed_at: datetime | None


class ShiftDetail(ShiftItem):
    boxes: list[dict[str, Any]]
    seat_usage: dict[str, Any]
    estimate: ShiftEstimate | None = None


class UrgentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    urgent_key: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$")
    contact: str = Field(min_length=1, max_length=120)
    note: str | None = Field(default=None, max_length=300)


class UrgentItem(BaseModel):
    id: UUID
    urgent_key: str
    contact: str
    note: str | None
    state: str
    current_seat: int | None
    bumped_slip_code: str | None
    created_at: datetime
    completed_at: datetime | None


class VerifyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    outcome: SlipOutcome | None = None
    unreached_reason: UnreachedReason | None = None


class SeatEffect(BaseModel):
    action: str
    seat_no: int | None
    slip: SlipItem | None = None
    urgent: UrgentItem | None = None
    refill: list[SlipItem]
