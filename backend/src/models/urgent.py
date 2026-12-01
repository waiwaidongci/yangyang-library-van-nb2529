"""急件占席的数据库访问。"""
from __future__ import annotations

from uuid import UUID, uuid4


def insert_urgent(conn, shift_id: UUID, urgent_key: str, contact: str, note: str | None,
                  seat_no: int, bumped_slip_id: UUID | None, actor_id: UUID):
    urgent_id = uuid4()
    conn.execute(
        """INSERT INTO inspection_urgent_calls(id, shift_id, urgent_key, contact, note,
        current_seat, bumped_slip_id, registered_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (urgent_id, shift_id, urgent_key, contact, note, seat_no, bumped_slip_id, actor_id),
    )
    conn.execute(
        """INSERT INTO inspection_seat_occupancy(shift_id, seat_no, urgent_id, marked)
        VALUES (%s,%s,%s,true)""",
        (shift_id, seat_no, urgent_id),
    )
    return urgent_id


def get_urgent_by_key(conn, shift_id: UUID, urgent_key: str):
    return conn.execute(
        "SELECT * FROM inspection_urgent_calls WHERE shift_id=%s AND urgent_key=%s",
        (shift_id, urgent_key),
    ).fetchone()


def get_urgent(conn, urgent_id: UUID):
    return conn.execute("SELECT * FROM inspection_urgent_calls WHERE id=%s", (urgent_id,)).fetchone()


def list_urgent(conn, shift_id: UUID):
    return conn.execute(
        "SELECT * FROM inspection_urgent_calls WHERE shift_id=%s ORDER BY created_at, id",
        (shift_id,),
    ).fetchall()


def complete_urgent(conn, shift_id: UUID, urgent_id: UUID):
    deleted = conn.execute(
        """DELETE FROM inspection_seat_occupancy WHERE shift_id=%s AND urgent_id=%s
        RETURNING seat_no""",
        (shift_id, urgent_id),
    ).fetchone()
    conn.execute(
        """UPDATE inspection_urgent_calls SET state='completed', current_seat=NULL,
        completed_at=now() WHERE id=%s AND state='active'""",
        (urgent_id,),
    )
    return deleted["seat_no"] if deleted else None


def urgent_detail(conn, urgent: dict):
    bumped_code = None
    if urgent["bumped_slip_id"] is not None:
        row = conn.execute("SELECT slip_code FROM inspection_slips WHERE id=%s",
                           (urgent["bumped_slip_id"],)).fetchone()
        bumped_code = row["slip_code"] if row else None
    return {
        "id": urgent["id"], "urgent_key": urgent["urgent_key"], "contact": urgent["contact"],
        "note": urgent["note"], "state": urgent["state"], "current_seat": urgent["current_seat"],
        "bumped_slip_code": bumped_code, "created_at": urgent["created_at"],
        "completed_at": urgent["completed_at"],
    }
