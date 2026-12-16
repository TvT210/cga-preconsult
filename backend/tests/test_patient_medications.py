"""A-19 医护端用药画像录入。

覆盖点：
1. 新患者默认空列表；staff 保存后 GET 往返，去空白与去重；
2. 权限：老人不可写（403），老人不可读别的患者（403），未登录 401；
3. 边界：条目数 / 单条长度 / 非字符串 / 缺少字段一律 400，不落库；
4. 审计：有变化写 `update_medications` 前后值；重复保存同一列表不重复写；
5. 画像 source 标 staff。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.db.base import SessionLocal
from app.db.models import AuditLog, PatientMedicalProfile
from app.main import app

client = TestClient(app)


def _login(username: str = "nurse", password: str = "nurse12345") -> dict:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _new_patient(token: str, name: str = "用药测试患者") -> int:
    response = client.post(
        "/api/v1/patients",
        headers=_headers(token),
        json={"name": name, "gender": "男", "birth_date": "1940-05-01", "phone": "13700000119"},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["id"]


def test_medications_start_empty_and_roundtrip():
    nurse = _login()
    token = nurse["token"]
    patient_id = _new_patient(token)

    empty = client.get(f"/api/v1/patients/{patient_id}/medications", headers=_headers(token))
    assert empty.status_code == 200, empty.text
    assert empty.json()["data"]["medications"] == []

    saved = client.put(
        f"/api/v1/patients/{patient_id}/medications",
        headers=_headers(token),
        json={"medications": [" 氨氯地平 ", "", "二甲双胍", "氨氯地平", "  阿司匹林  "]},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()["data"]
    assert body["medications"] == ["氨氯地平", "二甲双胍", "阿司匹林"]
    assert body["source"] == "staff"

    got = client.get(f"/api/v1/patients/{patient_id}/medications", headers=_headers(token))
    assert got.json()["data"]["medications"] == ["氨氯地平", "二甲双胍", "阿司匹林"]


def test_medications_permissions():
    elder = _login("elder", "elder12345")
    nurse = _login()
    own_patient = elder["user"]["patient_id"]
    # 老人不能写（即使写自己）
    denied = client.put(
        f"/api/v1/patients/{own_patient}/medications",
        headers=_headers(elder["token"]),
        json={"medications": ["氨氯地平"]},
    )
    assert denied.status_code == 403
    # 未登录不可读
    assert client.get(f"/api/v1/patients/{own_patient}/medications").status_code == 401
    # 医护可读、可写
    other = _new_patient(nurse["token"])
    # 老人不能读别人的
    assert (
        client.get(f"/api/v1/patients/{other}/medications", headers=_headers(elder["token"])).status_code
        == 403
    )


def test_medications_validation_rejects_without_writing():
    token = _login()["token"]
    headers = _headers(token)
    patient_id = _new_patient(token, "用药边界患者")

    cases = [
        {},
        {"medications": "氨氯地平"},
        {"medications": [1, 2]},
        {"medications": ["a" * 41]},
        {"medications": [f"药{i}" for i in range(31)]},
    ]
    for payload in cases:
        response = client.put(
            f"/api/v1/patients/{patient_id}/medications", headers=headers, json=payload
        )
        assert response.status_code == 400, (payload, response.text)

    with SessionLocal() as db:
        row = (
            db.query(PatientMedicalProfile)
            .filter(PatientMedicalProfile.patient_id == patient_id)
            .first()
        )
        assert row is None


def test_medications_audit_only_when_changed():
    token = _login()["token"]
    headers = _headers(token)
    patient_id = _new_patient(token, "用药审计患者")

    first = client.put(
        f"/api/v1/patients/{patient_id}/medications",
        headers=headers,
        json={"medications": ["氨氯地平"]},
    )
    assert first.status_code == 200
    second = client.put(
        f"/api/v1/patients/{patient_id}/medications",
        headers=headers,
        json={"medications": ["氨氯地平"]},
    )
    assert second.status_code == 200

    with SessionLocal() as db:
        logs = (
            db.query(AuditLog)
            .filter(
                AuditLog.action == "update_medications",
                AuditLog.target_type == "patient_medical_profile",
                AuditLog.target_id == str(patient_id),
            )
            .all()
        )
        assert len(logs) == 1
        assert logs[0].detail["before"] == []
        assert logs[0].detail["after"] == ["氨氯地平"]
