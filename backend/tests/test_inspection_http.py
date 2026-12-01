"""HTTP 层冒烟测试：鉴权、角色限制、请求体校验与响应序列化。"""
from __future__ import annotations

import uuid
from datetime import date

import pytest

from src.enums import Role
from src.models import inspection as inspection_model
from src.security import current_user
from tests.sqlite_adapters import patch_models

BOXES = [
    {"box_id": "box-a", "population": 10, "sample_size": 4,
     "slip_codes": [f"a{i}" for i in range(10)]},
    {"box_id": "box-b", "population": 8, "sample_size": 2,
     "slip_codes": [f"b{i}" for i in range(8)]},
]


def _user(wired, role: Role):
    row = dict(wired["pool"].raw.execute(
        "SELECT id, username, role FROM users WHERE role=?", (role.value,)).fetchone())
    return {"id": uuid.UUID(row["id"]), "username": row["username"], "role": role}


@pytest.fixture
def client(wired, monkeypatch):
    from fastapi.testclient import TestClient

    patch_models(monkeypatch, inspection_model)
    from src.app import app

    app.dependency_overrides[current_user] = lambda: _user(wired, Role.ANALYST)
    with TestClient(app) as test_client:
        yield test_client, app, wired
    app.dependency_overrides.clear()


def test_full_shift_workflow_over_http(client):
    test_client, app, wired = client
    payload = {
        "shift_date": date(2026, 12, 11).isoformat(),
        "capacity": 3,
        "rng_seed": 20261201,
        "boxes": BOXES,
    }
    resp = test_client.post("/api/inspection/shifts", json=payload)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "open"
    shift_id = body["id"]
    # 抽中机会按箱锁定并以 float 返回
    box_a = next(b for b in body["boxes"] if b["box_id"] == "box-a")
    assert isinstance(box_a["inclusion_probability"], float)
    assert abs(box_a["inclusion_probability"] - 0.4) < 1e-9

    slips = test_client.get(f"/api/inspection/shifts/{shift_id}/slips").json()
    assert len(slips) == 6
    seated = next(s for s in slips if s["state"] == "seated")

    # 确认拨号
    dial = test_client.post(f"/api/inspection/shifts/{shift_id}/slips/{seated['id']}/dial")
    assert dial.status_code == 200
    assert dial.json()["action"] == "dial_confirmed"

    # 登记急件
    urgent = test_client.post(
        f"/api/inspection/shifts/{shift_id}/urgents",
        json={"urgent_key": "urg-1", "contact": "reader-7", "note": "加急"})
    assert urgent.status_code == 201
    assert urgent.json()["action"] in {"urgent_bumped", "urgent_seated"}

    # 列表回读
    listing = test_client.get("/api/inspection/shifts").json()
    assert any(item["id"] == shift_id for item in listing)

    # 急件完成仍由 analyst 操作
    urgents = test_client.get(f"/api/inspection/shifts/{shift_id}/urgents").json()
    active = next(u for u in urgents if u["state"] == "active")
    done = test_client.post(f"/api/inspection/shifts/{shift_id}/urgents/{active['id']}/complete")
    assert done.status_code == 200

    # 关班需要 reviewer：切换依赖覆盖
    app.dependency_overrides[current_user] = lambda: _user(wired, Role.REVIEWER)
    closed = test_client.post(f"/api/inspection/shifts/{shift_id}/close")
    assert closed.status_code == 200
    estimate = closed.json()["estimate"]
    assert estimate is not None
    for box_id, stat in estimate["per_box"].items():
        assert stat["lower_bound"] <= stat["upper_bound"]


def test_invalid_body_rejected(client):
    test_client, _, _ = client
    bad = {
        "shift_date": date(2026, 12, 12).isoformat(), "capacity": 2,
        "boxes": [{"box_id": "x", "population": 3, "sample_size": 9,
                   "slip_codes": [f"x{i}" for i in range(3)]}],
    }
    resp = test_client.post("/api/inspection/shifts", json=bad)
    assert resp.status_code in {409, 422}


def test_reader_cannot_open_shift(wired, monkeypatch):
    from fastapi.testclient import TestClient

    patch_models(monkeypatch, inspection_model)
    from src.app import app

    reader_row = dict(wired["pool"].raw.execute(
        "SELECT id FROM users WHERE username='reviewer'").fetchone())
    app.dependency_overrides[current_user] = lambda: {
        "id": uuid.UUID(reader_row["id"]), "username": "reviewer", "role": Role.READER}
    with TestClient(app) as test_client:
        resp = test_client.post("/api/inspection/shifts", json={
            "shift_date": date(2026, 12, 13).isoformat(), "capacity": 1,
            "boxes": BOXES,
        })
        assert resp.status_code == 403
    app.dependency_overrides.clear()
