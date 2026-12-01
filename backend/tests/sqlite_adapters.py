"""SQLite 方言下的模型函数替身，供集成测试 monkeypatch 使用。

业务 SQL 以 PostgreSQL 为准；这里仅改写 PG 专有语法，状态机语义保持一致。
"""
from __future__ import annotations

from src.enums import SlipState


def sqlite_take_seat(conn, shift_id, slip_id, seat_no):
    conn.execute(
        "INSERT INTO inspection_seat_occupancy(shift_id, seat_no, slip_id, marked) "
        "VALUES (?,?,?,0)",
        (shift_id, seat_no, slip_id),
    )
    conn.execute(
        "UPDATE inspection_slips SET state=?, current_seat=?, attempts=attempts+1, "
        "unreached_reason=NULL WHERE id=?",
        (SlipState.SEATED.value, seat_no, slip_id),
    )


def sqlite_fill_seats(conn, shift_id, capacity):
    occupied = {
        row["seat_no"]
        for row in conn.execute(
            "SELECT seat_no FROM inspection_seat_occupancy WHERE shift_id=?", (shift_id,)
        ).fetchall()
    }
    free_seats = [seat for seat in range(1, capacity + 1) if seat not in occupied]
    queued = conn.execute(
        "SELECT id FROM inspection_slips WHERE shift_id=? AND state=? "
        "ORDER BY box_id, sample_index LIMIT ?",
        (shift_id, SlipState.QUEUED.value, len(free_seats)),
    ).fetchall()
    seated = []
    for seat_no, row in zip(free_seats, queued, strict=False):
        sqlite_take_seat(conn, shift_id, row["id"], seat_no)
        seated.append(conn.execute(
            "SELECT * FROM inspection_slips WHERE id=? AND shift_id=?",
            (row["id"], shift_id),
        ).fetchone())
    return seated


def sqlite_first_free_seat(conn, shift_id, capacity):
    occupied = {
        row["seat_no"]
        for row in conn.execute(
            "SELECT seat_no FROM inspection_seat_occupancy WHERE shift_id=?", (shift_id,)
        ).fetchall()
    }
    for seat_no in range(1, capacity + 1):
        if seat_no not in occupied:
            return {"seat_no": seat_no}
    return None


def sqlite_unmarked_victim(conn, shift_id):
    return conn.execute(
        "SELECT s.* FROM inspection_seat_occupancy o "
        "JOIN inspection_slips s ON s.id=o.slip_id "
        "WHERE o.shift_id=? AND o.marked=0 "
        "ORDER BY o.assigned_at DESC, o.seat_no DESC LIMIT 1",
        (shift_id,),
    ).fetchone()


def sqlite_seat_usage(conn, shift_id):
    rows = conn.execute(
        "SELECT count(*) AS occupied, "
        "sum(CASE WHEN marked=0 THEN 1 ELSE 0 END) AS unmarked, "
        "sum(CASE WHEN urgent_id IS NOT NULL THEN 1 ELSE 0 END) AS urgent, "
        "sum(CASE WHEN slip_id IS NOT NULL THEN 1 ELSE 0 END) AS sample "
        "FROM inspection_seat_occupancy WHERE shift_id=?",
        (shift_id,),
    ).fetchone()
    queued = conn.execute(
        "SELECT count(*) AS n FROM inspection_slips WHERE shift_id=? AND state=?",
        (shift_id, SlipState.QUEUED.value),
    ).fetchone()["n"]
    return {**rows, "queued": queued}


def patch_models(monkeypatch, inspection_model):
    monkeypatch.setattr(inspection_model, "fill_seats", sqlite_fill_seats)
    monkeypatch.setattr(inspection_model, "first_free_seat", sqlite_first_free_seat)
    monkeypatch.setattr(inspection_model, "unmarked_victim", sqlite_unmarked_victim)
    monkeypatch.setattr(inspection_model, "seat_usage", sqlite_seat_usage)
    monkeypatch.setattr(inspection_model, "take_seat", sqlite_take_seat)


def make_input(shift_date, capacity, boxes, rng_seed=20261201):
    from src.schemas.inspection import BoxManifest, ShiftInput
    return ShiftInput(
        shift_date=shift_date, capacity=capacity, rng_seed=rng_seed,
        boxes=[BoxManifest(**box) for box in boxes],
    )


def new_urgent(key, contact="reader-1", note=None):
    from src.schemas.inspection import UrgentInput
    return UrgentInput(urgent_key=key, contact=contact, note=note)


def new_verify(outcome=None, unreached_reason=None):
    from src.schemas.inspection import VerifyInput
    return VerifyInput(outcome=outcome, unreached_reason=unreached_reason)
