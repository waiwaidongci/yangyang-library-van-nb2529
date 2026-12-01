"""服务层端到端测试：席位抢占、并发先入账、幂等、核实与按班区间回读。"""
from __future__ import annotations

import threading
from datetime import date

import pytest

from src.enums import SlipOutcome, SlipState, UnreachedReason
from src.models import inspection as inspection_model
from tests.sqlite_adapters import make_input, new_urgent, new_verify, patch_models


BOXES = [
    {"box_id": "box-a", "population": 10, "sample_size": 4,
     "slip_codes": [f"a{i}" for i in range(10)]},
    {"box_id": "box-b", "population": 8, "sample_size": 2,
     "slip_codes": [f"b{i}" for i in range(8)]},
]


def _patch(wired, monkeypatch):
    patch_models(monkeypatch, inspection_model)


def _slips(wired):
    return wired["service"].shift_slips(wired["shift_id"])


def _by_state(wired, state):
    return [s for s in _slips(wired) if s["state"] == state]


def test_open_locks_manifest_probabilities_and_fills_seats(wired, monkeypatch):
    _patch(wired, monkeypatch)
    data = make_input(date(2026, 12, 1), capacity=3, boxes=BOXES, rng_seed=99)
    detail = wired["service"].open_shift(data, wired["actor"])
    assert detail["status"] == "open"
    assert detail["capacity"] == 3
    # 样本量与抽中机会按箱锁定
    box_a = next(b for b in detail["boxes"] if b["box_id"] == "box-a")
    box_b = next(b for b in detail["boxes"] if b["box_id"] == "box-b")
    assert box_a["sample_size"] == 4 and abs(float(box_a["inclusion_probability"]) - 0.4) < 1e-9
    assert box_b["sample_size"] == 2 and abs(float(box_b["inclusion_probability"]) - 0.25) < 1e-9
    slips = wired["service"].shift_slips(detail["id"])
    assert len(slips) == 6
    # 容量 3，开班即占满 3 个席位
    assert len([s for s in slips if s["state"] == SlipState.SEATED]) == 3
    assert len([s for s in slips if s["state"] == SlipState.QUEUED]) == 3
    # 重新开班（同日期）被拒绝
    with pytest.raises(Exception):
        wired["service"].open_shift(data, wired["actor"])


def test_dial_confirmation_makes_seat_immune_to_bump(wired, monkeypatch):
    _patch(wired, monkeypatch)
    # 容量等于样本量 6：无排队样本，被挤者停在 bumped，便于观察席位状态
    data = make_input(date(2026, 12, 2), capacity=6, boxes=BOXES)
    detail = wired["service"].open_shift(data, wired["actor"])
    sid = detail["id"]
    seated = [s for s in wired["service"].shift_slips(sid) if s["state"] == SlipState.SEATED]
    first = seated[0]
    # 确认第一张拨号 -> dialing，席位稳固
    effect = wired["service"].confirm_dial(sid, first["id"], wired["actor"])
    assert effect["action"] == "dial_confirmed"
    assert effect["seat_no"] == first["current_seat"]
    # 连续登记急件，挤下的始终是未确认占席者，first 永不被挤
    bumped_codes = set()
    for key in ("u1", "u2", "u3", "u4", "u5"):
        eff = wired["service"].register_urgent(sid, new_urgent(key), wired["actor"])
        assert eff["action"] == "urgent_bumped"
        assert eff["refill"] == []
        bumped_codes.add(eff["urgent"]["bumped_slip_code"])
    saved_first = next(s for s in wired["service"].shift_slips(sid) if s["id"] == first["id"])
    assert saved_first["state"] == SlipState.DIALING
    assert saved_first["slip_code"] not in bumped_codes
    assert len(bumped_codes) == 5  # 其余 5 个未确认占席者依次被挤
    # 仅剩已确认拨号的稳固席位，再挤必失败
    with pytest.raises(Exception) as exc:
        wired["service"].register_urgent(sid, new_urgent("u6"), wired["actor"])
    assert getattr(exc.value, "code", "") == "no_preemptable_seat"


def test_concurrent_urgent_and_dial_first_commit_wins(wired, monkeypatch):
    _patch(wired, monkeypatch)
    data = make_input(date(2026, 12, 3), capacity=1, boxes=BOXES)
    detail = wired["service"].open_shift(data, wired["actor"])
    sid = detail["id"]
    only = next(s for s in wired["service"].shift_slips(sid) if s["state"] == SlipState.SEATED)

    barrier = threading.Barrier(2)
    results = {}

    def dial():
        barrier.wait()
        try:
            results["dial"] = wired["service"].confirm_dial(sid, only["id"], wired["actor"])
        except Exception as exc:  # noqa: BLE001
            results["dial"] = exc

    def urgent():
        barrier.wait()
        try:
            results["urgent"] = wired["service"].register_urgent(
                sid, new_urgent("race-1"), wired["actor"])
        except Exception as exc:  # noqa: BLE001
            results["urgent"] = exc

    t1, t2 = threading.Thread(target=dial), threading.Thread(target=urgent)
    t1.start(); t2.start(); t1.join(); t2.join()

    slips = wired["service"].shift_slips(sid)
    after = next(s for s in slips if s["id"] == only["id"])
    # 先入账者生效：要么拨号稳固（急件失败），要么急件挤下（拨号失败），二者恰一
    dial_ok = isinstance(results["dial"], dict) and results["dial"]["action"] == "dial_confirmed"
    urgent_ok = isinstance(results["urgent"], dict) and results["urgent"]["action"] in {
        "urgent_bumped", "urgent_seated"}
    assert dial_ok != urgent_ok
    if dial_ok:
        assert after["state"] == SlipState.DIALING
        assert isinstance(results["urgent"], Exception)
    else:
        assert after["state"] in {SlipState.BUMPED, SlipState.SEATED}
        assert isinstance(results["dial"], Exception)


def test_idempotent_retry_does_not_double_occupy(wired, monkeypatch):
    _patch(wired, monkeypatch)
    # 容量等于样本总量 6：没有排队样本，挤下后席位留给急件，被挤者真正停在 bumped
    data = make_input(date(2026, 12, 4), capacity=6, boxes=BOXES)
    detail = wired["service"].open_shift(data, wired["actor"])
    sid = detail["id"]
    # 急件挤下最晚占席且未确认拨号的样本，且无排队样本可补
    bumped_effect = wired["service"].register_urgent(sid, new_urgent("u1"), wired["actor"])
    assert bumped_effect["action"] == "urgent_bumped"
    assert bumped_effect["refill"] == []
    target_code = bumped_effect["urgent"]["bumped_slip_code"]
    target = next(s for s in wired["service"].shift_slips(sid) if s["slip_code"] == target_code)
    assert target["state"] == SlipState.BUMPED
    # 重复急件键 -> 幂等回显，不新增占席
    again = wired["service"].register_urgent(sid, new_urgent("u1"), wired["actor"])
    assert again["action"] == "urgent_duplicate"
    # 确认拨号的重复提交 -> 不重复占席
    other = next(s for s in wired["service"].shift_slips(sid) if s["state"] == SlipState.SEATED)
    wired["service"].confirm_dial(sid, other["id"], wired["actor"])
    repeat = wired["service"].confirm_dial(sid, other["id"], wired["actor"])
    assert repeat["action"] == "dial_already_confirmed"
    # 完成急件释放席位；此时无 queued 样本，target 仍停在 bumped
    completed = wired["service"].complete_urgent(sid, bumped_effect["urgent"]["id"], wired["actor"])
    assert completed["refill"] == []
    # 手工重试被挤下样本：回到排队并占上空席
    retry = wired["service"].retry_slip(sid, target["id"], wired["actor"])
    assert retry["action"] == "retry_queued"
    saved = next(s for s in wired["service"].shift_slips(sid) if s["id"] == target["id"])
    assert saved["state"] in {SlipState.QUEUED, SlipState.SEATED}
    # 再点一次重试：已在排队/占席，不重复占席
    retry2 = wired["service"].retry_slip(sid, target["id"], wired["actor"])
    assert retry2["action"] == "retry_already_pending"
    # 席位总数永不超过容量
    occupied = wired["pool"].raw.execute(
        "SELECT count(*) AS n FROM inspection_seat_occupancy WHERE shift_id=?", (str(sid),)
    ).fetchone()["n"]
    assert occupied <= 6


def test_bumped_slip_must_retry_before_verify(wired, monkeypatch):
    _patch(wired, monkeypatch)
    data = make_input(date(2026, 12, 14), capacity=6, boxes=BOXES)
    detail = wired["service"].open_shift(data, wired["actor"])
    sid = detail["id"]
    effect = wired["service"].register_urgent(sid, new_urgent("u1"), wired["actor"])
    bumped_code = effect["urgent"]["bumped_slip_code"]
    target = next(s for s in wired["service"].shift_slips(sid) if s["slip_code"] == bumped_code)
    assert target["state"] == SlipState.BUMPED
    # 被挤下样本不能直接核实
    with pytest.raises(Exception) as exc:
        wired["service"].verify_slip(
            sid, target["id"], new_verify(outcome=SlipOutcome.WRONG), wired["actor"])
    assert getattr(exc.value, "code", "") == "slip_not_callable"
    # 完成急件释放席位后重试，重新占席才能核实
    wired["service"].complete_urgent(sid, effect["urgent"]["id"], wired["actor"])
    wired["service"].retry_slip(sid, target["id"], wired["actor"])
    seated = next(s for s in wired["service"].shift_slips(sid) if s["id"] == target["id"])
    assert seated["state"] in {SlipState.SEATED, SlipState.DIALING}
    verified = wired["service"].verify_slip(
        sid, target["id"], new_verify(outcome=SlipOutcome.CORRECT), wired["actor"])
    assert verified["slip"]["state"] == SlipState.VERIFIED


def test_verify_outcomes_and_unreached_reasons_close_the_sample(wired, monkeypatch):
    _patch(wired, monkeypatch)
    data = make_input(date(2026, 12, 5), capacity=4, boxes=BOXES)
    detail = wired["service"].open_shift(data, wired["actor"])
    sid = detail["id"]
    slips = wired["service"].shift_slips(sid)
    seated = [s for s in slips if s["state"] == SlipState.SEATED]
    wrong, correct, disconnected = seated[0], seated[1], seated[2]
    # 空号/没接通必须先确认拨号进入 dialing 才可核实
    wired["service"].confirm_dial(sid, disconnected["id"], wired["actor"])
    wired["service"].verify_slip(
        sid, wrong["id"], new_verify(outcome=SlipOutcome.WRONG), wired["actor"])
    wired["service"].verify_slip(
        sid, correct["id"], new_verify(outcome=SlipOutcome.CORRECT), wired["actor"])
    wired["service"].verify_slip(
        sid, disconnected["id"],
        new_verify(unreached_reason=UnreachedReason.DISCONNECTED), wired["actor"])
    saved = {s["id"]: s for s in wired["service"].shift_slips(sid)}
    assert saved[wrong["id"]]["state"] == SlipState.VERIFIED
    assert saved[wrong["id"]]["outcome"] == SlipOutcome.WRONG
    assert saved[disconnected["id"]]["unreached_reason"] == UnreachedReason.DISCONNECTED
    # 已核实样本不能再核实或重试
    with pytest.raises(Exception):
        wired["service"].verify_slip(
            sid, wrong["id"], new_verify(outcome=SlipOutcome.CORRECT), wired["actor"])
    with pytest.raises(Exception):
        wired["service"].retry_slip(sid, wrong["id"], wired["actor"])
    # 手工填 bumped/unseated 被拒绝（bumped/unseated 只能由系统登记）
    pending = next(s for s in wired["service"].shift_slips(sid) if s["state"] in {
        SlipState.QUEUED, SlipState.SEATED, SlipState.BUMPED})
    with pytest.raises(Exception):
        wired["service"].verify_slip(
            sid, pending["id"], new_verify(unreached_reason=UnreachedReason.BUMPED), wired["actor"])
    with pytest.raises(Exception):
        wired["service"].verify_slip(
            sid, pending["id"], new_verify(unreached_reason=UnreachedReason.UNSEATED), wired["actor"])


def test_close_shift_marks_remainders_unseated_and_returns_bounds(wired, monkeypatch):
    _patch(wired, monkeypatch)
    data = make_input(date(2026, 12, 6), capacity=2, boxes=BOXES, rng_seed=7)
    detail = wired["service"].open_shift(data, wired["actor"])
    sid = detail["id"]
    slips = wired["service"].shift_slips(sid)
    seated = [s for s in slips if s["state"] == SlipState.SEATED]
    # 一张核实为错箱，一张挤下后不重试
    wired["service"].verify_slip(
        sid, seated[0]["id"], new_verify(outcome=SlipOutcome.WRONG), wired["actor"])
    wired["service"].register_urgent(sid, new_urgent("u1"), wired["actor"])
    # 关班前需完成急件
    urgent = wired["service"].shift_urgents(sid)[0]
    wired["service"].complete_urgent(sid, urgent["id"], wired["actor"])
    closed = wired["service"].close_shift(sid, wired["reviewer"])
    assert closed["status"] == "closed"
    # 所有未结论样本 -> unseated 未核
    states = {s["state"] for s in wired["service"].shift_slips(sid)}
    assert states <= {SlipState.VERIFIED, SlipState.UNSEATED}
    estimate = closed["estimate"]
    assert estimate is not None
    for box_id, stat in estimate["per_box"].items():
        assert 0.0 <= stat["lower_bound"] <= stat["upper_bound"] <= 1.0
        assert stat["lower_bound"] <= (stat["point_estimate"] or 0) + 1e-9 <= \
            stat["upper_bound"] + 1e-9
        # 上下界之差恰为未核权重占比
        assert stat["sample_size"] == stat["verified_count"] + stat["unreached_count"]
    # 关班后禁止任何改动
    with pytest.raises(Exception):
        wired["service"].register_urgent(sid, new_urgent("u2"), wired["actor"])
    with pytest.raises(Exception):
        wired["service"].confirm_dial(sid, seated[0]["id"], wired["actor"])


def test_bounds_treat_unreached_as_all_correct_then_all_wrong(wired, monkeypatch):
    _patch(wired, monkeypatch)
    # 单箱：4 张样本，容量仅 1，制造 1 核实错箱 + 3 未核
    one_box = [{"box_id": "only", "population": 8, "sample_size": 4,
                "slip_codes": [f"c{i}" for i in range(8)]}]
    data = make_input(date(2026, 12, 7), capacity=1, boxes=one_box)
    detail = wired["service"].open_shift(data, wired["actor"])
    sid = detail["id"]
    seated = next(s for s in wired["service"].shift_slips(sid) if s["state"] == SlipState.SEATED)
    wired["service"].verify_slip(
        sid, seated["id"], new_verify(outcome=SlipOutcome.WRONG), wired["actor"])
    closed = wired["service"].close_shift(sid, wired["reviewer"])
    stat = closed["estimate"]["per_box"]["only"]
    # 抽中机会 pi=4/8=0.5，每张权重 2；总权重 8
    assert stat["total_weight"] == 8.0
    assert stat["wrong_weight"] == 2.0
    assert stat["unreached_weight"] == 6.0
    # 未核按全对 -> 下界 2/8；按全错 -> 上界 8/8
    assert stat["lower_bound"] == 0.25
    assert stat["upper_bound"] == 1.0
    assert stat["point_estimate"] == 1.0
    assert stat["unreached_by_reason"]["unseated"] == 6.0


def test_rejected_inputs(wired, monkeypatch):
    _patch(wired, monkeypatch)
    # 样本量超过箱内件数
    bad = [{"box_id": "x", "population": 3, "sample_size": 5,
            "slip_codes": [f"x{i}" for i in range(3)]}]
    with pytest.raises(Exception):
        wired["service"].open_shift(make_input(date(2026, 12, 8), 2, bad), wired["actor"])
    # population 与便笺数不一致
    mismatch = [{"box_id": "x", "population": 4, "sample_size": 1,
                 "slip_codes": [f"x{i}" for i in range(3)]}]
    with pytest.raises(Exception):
        wired["service"].open_shift(make_input(date(2026, 12, 9), 2, mismatch), wired["actor"])
    # 重复箱号
    dup = [
        {"box_id": "x", "population": 4, "sample_size": 1, "slip_codes": ["a", "b", "c", "d"]},
        {"box_id": "x", "population": 4, "sample_size": 1, "slip_codes": ["e", "f", "g", "h"]},
    ]
    with pytest.raises(Exception):
        wired["service"].open_shift(make_input(date(2026, 12, 10), 2, dup), wired["actor"])
