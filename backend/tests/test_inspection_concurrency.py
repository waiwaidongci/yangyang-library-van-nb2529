"""并发压测：急件登记与确认拨号同时提交，验证串行化与席位不超卖。"""
from __future__ import annotations

import threading
from datetime import date

from src.enums import SlipState
from src.models import inspection as inspection_model
from tests.sqlite_adapters import make_input, new_urgent, patch_models

BOXES = [
    {"box_id": f"box-{i}", "population": 20, "sample_size": 10,
     "slip_codes": [f"{i}-{j}" for j in range(20)]}
    for i in range(4)
]


def test_concurrent_urgent_never_oversells_seats(wired, monkeypatch):
    patch_models(monkeypatch, inspection_model)
    capacity = 8
    detail = wired["service"].open_shift(
        make_input(date(2026, 12, 20), capacity, BOXES), wired["actor"])
    sid = detail["id"]
    slips = wired["service"].shift_slips(sid)
    seated = [s for s in slips if s["state"] == SlipState.SEATED]

    errors = []
    lock = threading.Lock()

    def worker(kind, index):
        try:
            if kind == "urgent":
                wired["service"].register_urgent(
                    sid, new_urgent(f"urg-{index}"), wired["actor"])
            else:
                target = seated[index % len(seated)]
                wired["service"].confirm_dial(sid, target["id"], wired["actor"])
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append((kind, index, getattr(exc, "code", str(exc))))

    threads = []
    for i in range(40):
        kind = "urgent" if i % 2 == 0 else "dial"
        threads.append(threading.Thread(target=worker, args=(kind, i)))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # 席位占用绝不超过容量，且每个席位唯一
    rows = wired["pool"].raw.execute(
        "SELECT seat_no, count(*) AS n FROM inspection_seat_occupancy "
        "WHERE shift_id=? GROUP BY seat_no HAVING count(*) > 1", (str(sid),)).fetchall()
    assert rows == [], "同一席位出现重复占席"
    occupied = wired["pool"].raw.execute(
        "SELECT count(*) AS n FROM inspection_seat_occupancy WHERE shift_id=?",
        (str(sid),)).fetchone()["n"]
    assert occupied <= capacity
    # 急件唯一键去重生效：40 个线程中 20 个急件使用了唯一键，无重复占席
    urgents = wired["service"].shift_urgents(sid)
    assert len(urgents) == len({u["urgent_key"] for u in urgents})
    # 失败只可能是业务拒绝（无可挤席位 / 目标已被挤下），不应出现数据损坏或事务异常
    acceptable = {"no_preemptable_seat", "slip_not_seated", "seat_unavailable"}
    assert all(code in acceptable for _, _, code in errors), errors
