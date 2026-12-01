"""抽查班次、样本与席位的数据库访问。"""
from __future__ import annotations

from datetime import date
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from src.enums import SlipState

SHIFT_SUMMARY = "id, shift_date, capacity, rng_seed, status, opened_at, closed_at"


def create_shift(conn, shift_date: date, capacity: int, rng_seed: int,
                 manifest: list[dict], boxes: list[dict], actor_id: UUID):
    shift_id = uuid4()
    conn.execute(
        """INSERT INTO inspection_shifts(id, shift_date, capacity, rng_seed, manifest, opened_by)
        VALUES (%s,%s,%s,%s,%s,%s)""",
        (shift_id, shift_date, capacity, rng_seed, Jsonb(manifest), actor_id),
    )
    conn.executemany(
        """INSERT INTO inspection_boxes(shift_id, box_id, population, sample_size, inclusion_probability)
        VALUES (%s,%s,%s,%s,%s)""",
        [(shift_id, box["box_id"], box["population"], box["sample_size"], box["inclusion_probability"])
         for box in boxes],
    )
    for sample in manifest:
        conn.execute(
            """INSERT INTO inspection_slips(id, shift_id, box_id, slip_code, sample_index,
            inclusion_probability, state)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (uuid4(), shift_id, sample["box_id"], sample["slip_code"], sample["sample_index"],
             sample["inclusion_probability"], SlipState.QUEUED.value),
        )
    return shift_id


def get_shift(conn, shift_id: UUID, lock: bool = False):
    statement = f"SELECT {SHIFT_SUMMARY} FROM inspection_shifts WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (shift_id,)).fetchone()


def shift_by_date(conn, shift_date: date):
    return conn.execute(
        f"SELECT {SHIFT_SUMMARY} FROM inspection_shifts WHERE shift_date=%s", (shift_date,),
    ).fetchone()


def latest_shifts(conn, limit: int, offset: int):
    return conn.execute(
        f"SELECT {SHIFT_SUMMARY} FROM inspection_shifts ORDER BY shift_date DESC, id DESC "
        "LIMIT %s OFFSET %s", (limit, offset),
    ).fetchall()


def _serialize(row):
    if row is None:
        return None
    converted = dict(row)
    if "inclusion_probability" in converted and converted["inclusion_probability"] is not None:
        converted["inclusion_probability"] = float(converted["inclusion_probability"])
    return converted


def box_rows(conn, shift_id: UUID):
    rows = conn.execute(
        "SELECT box_id, population, sample_size, inclusion_probability "
        "FROM inspection_boxes WHERE shift_id=%s ORDER BY box_id", (shift_id,),
    ).fetchall()
    return [_serialize(row) for row in rows]


def slip_by_id(conn, shift_id: UUID, slip_id: UUID, lock: bool = False):
    statement = "SELECT * FROM inspection_slips WHERE id=%s AND shift_id=%s"
    if lock:
        statement += " FOR UPDATE"
    return _serialize(conn.execute(statement, (slip_id, shift_id)).fetchone())


def list_slips(conn, shift_id: UUID):
    rows = conn.execute(
        "SELECT * FROM inspection_slips WHERE shift_id=%s ORDER BY box_id, sample_index",
        (shift_id,),
    ).fetchall()
    return [_serialize(row) for row in rows]


def take_seat(conn, shift_id: UUID, slip_id: UUID, seat_no: int):
    """占席但尚未确认拨号：席位不稳固，可被急件挤下。"""
    conn.execute(
        "INSERT INTO inspection_seat_occupancy(shift_id, seat_no, slip_id, marked) "
        "VALUES (%s,%s,%s,false)",
        (shift_id, seat_no, slip_id),
    )
    conn.execute(
        """UPDATE inspection_slips SET state=%s, current_seat=%s, attempts=attempts+1,
        unreached_reason=NULL WHERE id=%s""",
        (SlipState.SEATED.value, seat_no, slip_id),
    )


def fill_seats(conn, shift_id: UUID, capacity: int):
    """用仍在排队的样本按 (box_id, sample_index) 顺序补齐空席，返回新占席样本。"""
    free_seats = conn.execute(
        """SELECT seat_no FROM generate_series(1, %s) AS seat_no
        WHERE seat_no NOT IN (SELECT seat_no FROM inspection_seat_occupancy WHERE shift_id=%s)
        ORDER BY seat_no""",
        (capacity, shift_id),
    ).fetchall()
    if not free_seats:
        return []
    queued = conn.execute(
        """SELECT id FROM inspection_slips
        WHERE shift_id=%s AND state=%s ORDER BY box_id, sample_index FOR UPDATE SKIP LOCKED
        LIMIT %s""",
        (shift_id, SlipState.QUEUED.value, len(free_seats)),
    ).fetchall()
    seated = []
    for seat, row in zip(free_seats, queued, strict=False):
        take_seat(conn, shift_id, row["id"], seat["seat_no"])
        seated.append(slip_by_id(conn, shift_id, row["id"]))
    return seated


def first_free_seat(conn, shift_id: UUID, capacity: int):
    return conn.execute(
        """SELECT seat_no FROM generate_series(1, %s) AS seat_no
        WHERE seat_no NOT IN (
            SELECT seat_no FROM inspection_seat_occupancy WHERE shift_id=%s
        ) ORDER BY seat_no LIMIT 1""",
        (capacity, shift_id),
    ).fetchone()


def unmarked_victim(conn, shift_id: UUID):
    """最晚占席、且尚未确认拨号的抽查样本，即晚到急件可挤下的对象。"""
    return conn.execute(
        """SELECT s.* FROM inspection_seat_occupancy o
        JOIN inspection_slips s ON s.id=o.slip_id
        WHERE o.shift_id=%s AND o.marked=false
        ORDER BY o.assigned_at DESC, o.seat_no DESC LIMIT 1 FOR UPDATE OF s""",
        (shift_id,),
    ).fetchone()


def bump_slip(conn, shift_id: UUID, slip_id: UUID):
    seat = conn.execute(
        "SELECT seat_no FROM inspection_seat_occupancy WHERE shift_id=%s AND slip_id=%s",
        (shift_id, slip_id),
    ).fetchone()
    seat_no = seat["seat_no"]
    conn.execute("DELETE FROM inspection_seat_occupancy WHERE shift_id=%s AND slip_id=%s",
                 (shift_id, slip_id))
    conn.execute(
        """UPDATE inspection_slips SET state=%s, current_seat=NULL, bump_count=bump_count+1,
        unreached_reason='bumped' WHERE id=%s""",
        (SlipState.BUMPED.value, slip_id),
    )
    return seat_no


def mark_dialing(conn, shift_id: UUID, slip_id: UUID):
    """确认拨号：占席记录转为稳固，样本进入 dialing。"""
    updated = conn.execute(
        """UPDATE inspection_seat_occupancy SET marked=true
        WHERE shift_id=%s AND slip_id=%s AND marked=false RETURNING seat_no""",
        (shift_id, slip_id),
    ).fetchone()
    if updated is None:
        return None
    conn.execute(
        "UPDATE inspection_slips SET state=%s, dial_confirmed_at=now() WHERE id=%s",
        (SlipState.DIALING.value, slip_id),
    )
    return updated["seat_no"]


def release_seat(conn, shift_id: UUID, slip_id: UUID):
    deleted = conn.execute(
        "DELETE FROM inspection_seat_occupancy WHERE shift_id=%s AND slip_id=%s RETURNING seat_no",
        (shift_id, slip_id),
    ).fetchone()
    conn.execute(
        "UPDATE inspection_slips SET current_seat=NULL WHERE id=%s", (slip_id,),
    )
    return deleted["seat_no"] if deleted else None


def verify_slip(conn, slip_id: UUID, outcome: str | None, reason: str | None):
    conn.execute(
        """UPDATE inspection_slips SET state='verified', outcome=%s, unreached_reason=%s,
        current_seat=NULL, verified_at=now() WHERE id=%s""",
        (outcome, reason, slip_id),
    )
    conn.execute(
        "DELETE FROM inspection_seat_occupancy WHERE slip_id=%s", (slip_id,),
    )


def unseal_open_slips(conn, shift_id: UUID):
    """关班：所有未出结论的样本记为未核（未占席），释放残留席位。"""
    conn.execute("DELETE FROM inspection_seat_occupancy WHERE shift_id=%s", (shift_id,))
    conn.execute(
        """UPDATE inspection_slips SET state='unseated', current_seat=NULL,
        unreached_reason='unseated'
        WHERE shift_id=%s AND state IN ('queued','seated','dialing','bumped')""",
        (shift_id,),
    )
    conn.execute("UPDATE inspection_urgent_calls SET state='completed', completed_at=now() "
                 "WHERE shift_id=%s AND state='active'", (shift_id,))
    conn.execute(
        "UPDATE inspection_shifts SET status='closed', closed_at=now() WHERE id=%s",
        (shift_id,),
    )


def seat_usage(conn, shift_id: UUID):
    rows = conn.execute(
        """SELECT
        count(*) AS occupied,
        count(*) FILTER (WHERE marked=false) AS unmarked,
        count(*) FILTER (WHERE urgent_id IS NOT NULL) AS urgent,
        count(*) FILTER (WHERE slip_id IS NOT NULL) AS sample
        FROM inspection_seat_occupancy WHERE shift_id=%s""",
        (shift_id,),
    ).fetchone()
    queued = conn.execute(
        "SELECT count(*) AS n FROM inspection_slips WHERE shift_id=%s AND state=%s",
        (shift_id, SlipState.QUEUED.value),
    ).fetchone()["n"]
    return {**rows, "queued": queued}
