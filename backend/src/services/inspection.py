"""错箱率抽查的事务化业务流程。

并发约定：所有改动席位的事务先对班次行加 FOR UPDATE 行锁，保证
“急件登记”与“确认拨号”两个同时提交的请求串行化，先入账的生效；
业务唯一约束兜底重试幂等，重试不重复占席。
"""
from __future__ import annotations

from uuid import UUID

from src.database import pool
from src.domain.inspection import sampling
from src.domain.inspection.estimation import estimate_shift
from src.enums import SlipState, UnreachedReason
from src.errors import Problem
from src.models import audit, inspection as model, urgent as urgent_model


def _open_shift(conn, data, actor_id):
    existing = model.shift_by_date(conn, data.shift_date)
    if existing is not None:
        raise Problem(409, "shift_date_conflict", "该日期已有抽查班次。")
    box_ids = [box.box_id for box in data.boxes]
    if len(set(box_ids)) != len(box_ids):
        raise Problem(422, "duplicate_box", "箱号在班次内必须唯一。")
    normalized = []
    for box in data.boxes:
        codes = list(dict.fromkeys(box.slip_codes))
        if len(codes) != len(box.slip_codes):
            raise Problem(422, "duplicate_slip_code", f"箱 {box.box_id} 的便笺编号重复。")
        if not 1 <= box.sample_size <= box.population:
            raise Problem(422, "sample_size_invalid", f"箱 {box.box_id} 样本量超出 1 至箱内件数。")
        if box.population != len(box.slip_codes):
            raise Problem(422, "population_mismatch",
                          f"箱 {box.box_id} 的 population 必须等于便笺编号数量。")
        normalized.append({
            "box_id": box.box_id, "population": box.population,
            "sample_size": box.sample_size, "slip_codes": codes,
        })
    manifest = [
        {
            "box_id": sample.box_id, "slip_code": sample.slip_code,
            "sample_index": sample.sample_index,
            "inclusion_probability": sample.inclusion_probability,
        }
        for sample in sampling.draw_manifest(normalized, data.rng_seed)
    ]
    boxes = [
        {
            "box_id": box["box_id"], "population": box["population"],
            "sample_size": box["sample_size"],
            "inclusion_probability": box["sample_size"] / box["population"],
        }
        for box in normalized
    ]
    shift_id = model.create_shift(conn, data.shift_date, data.capacity, data.rng_seed,
                                  manifest, boxes, actor_id)
    refill = model.fill_seats(conn, shift_id, data.capacity)
    audit.record(conn, actor_id, "inspection.opened", shift_id,
                 {"capacity": data.capacity, "boxes": len(boxes), "seated": len(refill)})
    return shift_id


def open_shift(data, actor_id):
    with pool.connection() as conn:
        with conn.transaction():
            shift_id = _open_shift(conn, data, actor_id)
        detail = _build_detail(conn, shift_id)
    return detail


def _require_open_shift(conn, shift_id: UUID):
    shift = model.get_shift(conn, shift_id, lock=True)
    if shift is None:
        raise Problem(404, "shift_missing", "抽查班次不存在。")
    if shift["status"] != "open":
        raise Problem(409, "shift_closed", "班次已关班，不能再改动席位或样本。")
    return shift


def _load_slip(conn, shift_id: UUID, slip_id: UUID):
    slip = model.slip_by_id(conn, shift_id, slip_id, lock=True)
    if slip is None:
        raise Problem(404, "slip_missing", "该样本不属于本抽查班次。")
    return slip


def confirm_dial(shift_id: UUID, slip_id: UUID, actor_id: UUID):
    """确认拨号：仅当样本已占席且尚未确认时生效；并发请求先入账者占住席位。"""
    with pool.connection() as conn:
        with conn.transaction():
            shift = _require_open_shift(conn, shift_id)
            slip = _load_slip(conn, shift_id, slip_id)
            if slip["state"] == SlipState.DIALING:
                # 重试不重复占席：直接回显当前状态。
                effect = {"action": "dial_already_confirmed", "seat_no": slip["current_seat"],
                          "slip": slip, "urgent": None, "refill": []}
            elif slip["state"] != SlipState.SEATED:
                raise Problem(409, "slip_not_seated",
                              "只有已占席且尚未确认拨号的样本可以确认拨号。")
            else:
                seat_no = model.mark_dialing(conn, shift_id, slip_id)
                if seat_no is None:
                    raise Problem(409, "seat_unavailable", "该样本的席位已被急件占用。")
                audit.record(conn, actor_id, "inspection.dial_confirmed", slip_id,
                             {"shift_id": str(shift_id), "seat_no": seat_no})
                effect = {"action": "dial_confirmed", "seat_no": seat_no,
                          "slip": model.slip_by_id(conn, shift_id, slip_id),
                          "urgent": None, "refill": []}
        return effect


def register_urgent(shift_id: UUID, data, actor_id: UUID):
    """急件登记：空闲席位直接占用；满席时挤下最晚占席且未确认拨号的抽查。"""
    with pool.connection() as conn:
        with conn.transaction():
            shift = _require_open_shift(conn, shift_id)
            duplicate = urgent_model.get_urgent_by_key(conn, shift_id, data.urgent_key)
            if duplicate is not None:
                # 幂等重试：不重复占席，回显首次入账结果。
                effect = {
                    "action": "urgent_duplicate", "seat_no": duplicate["current_seat"],
                    "slip": None, "urgent": urgent_model.urgent_detail(conn, duplicate), "refill": [],
                }
                return effect
            free = model.first_free_seat(conn, shift_id, shift["capacity"])
            bumped = None
            if free is not None:
                seat_no = free["seat_no"]
                action = "urgent_seated"
            else:
                victim = model.unmarked_victim(conn, shift_id)
                if victim is None:
                    raise Problem(409, "no_preemptable_seat",
                                  "席位已满且全部已确认拨号，无法挤下任何抽查。")
                seat_no = model.bump_slip(conn, shift_id, victim["id"])
                bumped = victim["id"]
                action = "urgent_bumped"
            urgent_id = urgent_model.insert_urgent(conn, shift_id, data.urgent_key,
                                                   data.contact, data.note, seat_no,
                                                   bumped, actor_id)
            audit.record(conn, actor_id, "inspection.urgent_registered", urgent_id,
                         {"shift_id": str(shift_id), "seat_no": seat_no, "action": action,
                          "bumped_slip_id": str(bumped) if bumped else None})
            # 挤下场景下腾出席位已由急件占据，无空席可补；空席直入场景同样无需补席。
            urgent = urgent_model.urgent_detail(conn, urgent_model.get_urgent(conn, urgent_id))
            effect = {"action": action, "seat_no": seat_no, "slip": None,
                      "urgent": urgent, "refill": []}
        return effect


def complete_urgent(shift_id: UUID, urgent_id: UUID, actor_id: UUID):
    with pool.connection() as conn:
        with conn.transaction():
            shift = _require_open_shift(conn, shift_id)
            urgent = urgent_model.get_urgent(conn, urgent_id)
            if urgent is None or urgent["shift_id"] != shift_id:
                raise Problem(404, "urgent_missing", "急件不存在或不属于本班次。")
            if urgent["state"] != "active":
                effect = {"action": "urgent_already_completed", "seat_no": None,
                          "slip": None, "urgent": urgent_model.urgent_detail(conn, urgent),
                          "refill": []}
            else:
                urgent_model.complete_urgent(conn, shift_id, urgent_id)
                audit.record(conn, actor_id, "inspection.urgent_completed", urgent_id,
                             {"shift_id": str(shift_id)})
                refill = model.fill_seats(conn, shift_id, shift["capacity"])
                effect = {"action": "urgent_completed", "seat_no": None, "slip": None,
                          "urgent": urgent_model.urgent_detail(conn, urgent_model.get_urgent(conn, urgent_id)),
                          "refill": refill}
        return effect


def verify_slip(shift_id: UUID, slip_id: UUID, data, actor_id: UUID):
    with pool.connection() as conn:
        with conn.transaction():
            shift = _require_open_shift(conn, shift_id)
            slip = _load_slip(conn, shift_id, slip_id)
            if data.outcome is not None and data.unreached_reason is not None:
                raise Problem(422, "verify_conflict", "核实结论与未核原因不能同时填写。")
            if data.outcome is None and data.unreached_reason is None:
                raise Problem(422, "verify_missing", "必须给出核实结论或未核原因。")
            if data.unreached_reason == UnreachedReason.BUMPED:
                raise Problem(422, "reason_managed", "被挤下由席位抢占自动登记，不能手工填写。")
            if data.unreached_reason == UnreachedReason.UNSEATED:
                raise Problem(422, "reason_managed", "关班未占席由关班流程自动登记。")
            if slip["state"] not in (SlipState.DIALING, SlipState.SEATED):
                raise Problem(409, "slip_not_callable",
                              "只有当前占席中的样本可以登记核实；被挤下样本请先重试重新占席。")
            model.release_seat(conn, shift_id, slip_id)
            model.verify_slip(conn, slip_id,
                              data.outcome.value if data.outcome else None,
                              data.unreached_reason.value if data.unreached_reason else None)
            audit.record(conn, actor_id, "inspection.verified", slip_id,
                         {"outcome": data.outcome, "unreached_reason": data.unreached_reason})
            refill = model.fill_seats(conn, shift_id, shift["capacity"])
            saved = model.slip_by_id(conn, shift_id, slip_id)
            effect = {"action": "verified", "seat_no": None, "slip": saved,
                      "urgent": None, "refill": refill}
        return effect


def retry_slip(shift_id: UUID, slip_id: UUID, actor_id: UUID):
    """被挤下样本的重试：重新排队并在有空席时占席；重试不重复占席。"""
    with pool.connection() as conn:
        with conn.transaction():
            shift = _require_open_shift(conn, shift_id)
            slip = _load_slip(conn, shift_id, slip_id)
            if slip["state"] in (SlipState.QUEUED, SlipState.SEATED, SlipState.DIALING):
                effect = {"action": "retry_already_pending", "seat_no": slip["current_seat"],
                          "slip": slip, "urgent": None, "refill": []}
            elif slip["state"] in (SlipState.VERIFIED, SlipState.UNSEATED):
                raise Problem(409, "slip_finalized", "样本已有最终结论，不能重试。")
            else:
                conn.execute(
                    "UPDATE inspection_slips SET state=%s, unreached_reason=NULL WHERE id=%s",
                    (SlipState.QUEUED.value, slip_id),
                )
                refill = model.fill_seats(conn, shift_id, shift["capacity"])
                audit.record(conn, actor_id, "inspection.retry_queued", slip_id,
                             {"shift_id": str(shift_id)})
                effect = {"action": "retry_queued", "seat_no": None,
                          "slip": model.slip_by_id(conn, shift_id, slip_id),
                          "urgent": None, "refill": refill}
        return effect


def close_shift(shift_id: UUID, actor_id: UUID):
    with pool.connection() as conn:
        with conn.transaction():
            shift = _require_open_shift(conn, shift_id)
            active_urgent = conn.execute(
                "SELECT count(*) AS n FROM inspection_urgent_calls WHERE shift_id=%s AND state='active'",
                (shift_id,),
            ).fetchone()["n"]
            if active_urgent:
                raise Problem(409, "urgent_active", "仍有在效急件，请先完成急件再关班。")
            model.unseal_open_slips(conn, shift_id)
            audit.record(conn, actor_id, "inspection.closed", shift_id, {})
        detail = _build_detail(conn, shift_id)
    return detail


def _build_detail(conn, shift_id: UUID):
    shift = model.get_shift(conn, shift_id)
    if shift is None:
        raise Problem(404, "shift_missing", "抽查班次不存在。")
    boxes = [dict(row) for row in model.box_rows(conn, shift_id)]
    slips = [dict(row) for row in model.list_slips(conn, shift_id)]
    by_box: dict[str, list[dict]] = {}
    for slip in slips:
        by_box.setdefault(slip["box_id"], []).append(slip)
    estimate = estimate_shift(by_box) if shift["status"] == "closed" else None
    return {
        **shift, "boxes": boxes, "seat_usage": model.seat_usage(conn, shift_id),
        "estimate": estimate,
    }


def shift_detail(shift_id: UUID):
    with pool.connection() as conn:
        return _build_detail(conn, shift_id)


def list_shifts(limit: int, offset: int):
    with pool.connection() as conn:
        return model.latest_shifts(conn, limit, offset)


def shift_slips(shift_id: UUID):
    with pool.connection() as conn:
        shift = model.get_shift(conn, shift_id)
        if shift is None:
            raise Problem(404, "shift_missing", "抽查班次不存在。")
        return model.list_slips(conn, shift_id)


def shift_urgents(shift_id: UUID):
    with pool.connection() as conn:
        shift = model.get_shift(conn, shift_id)
        if shift is None:
            raise Problem(404, "shift_missing", "抽查班次不存在。")
        return [urgent_model.urgent_detail(conn, row) for row in urgent_model.list_urgent(conn, shift_id)]
