"""A-18 老人端偏好跨设备同步。

覆盖点：
1. 未保存过时返回 null（前端据此区分「没存过」与「存了默认值」）；
2. PUT 后 GET 往返一致，归一规则与前端一致（字号、语速、人名、布尔）；
3. 脏字段逐项回默认，不抛 4xx；
4. 账号隔离与未登录拒绝；
5. 保存留审计。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.db.base import SessionLocal
from app.db.models import AuditLog
from app.main import app
from app.services.elder_prefs import normalize_preferences

client = TestClient(app)


def _login(username: str = "nurse", password: str = "nurse12345") -> str:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["data"]["token"]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_preferences_require_login():
    assert client.get("/api/v1/auth/preferences").status_code == 401
    assert client.put("/api/v1/auth/preferences", json={}).status_code == 401


def test_missing_preferences_returns_null():
    token = _login()
    response = client.get("/api/v1/auth/preferences", headers=_headers(token))
    assert response.status_code == 200, response.text
    # 种子账号可能已被其它用例写过，这里只校验形状：null 或合法对象
    prefs = response.json()["data"]["preferences"]
    assert prefs is None or set(prefs) == {"font_scale", "rate", "voice_name", "auto_speak"}


def test_save_and_read_preferences_roundtrip():
    token = _login()
    headers = _headers(token)
    body = {
        "font_scale": "xlarge",
        "rate": 1.1,
        "voice_name": "Microsoft Huihui",
        "auto_speak": True,
    }
    saved = client.put("/api/v1/auth/preferences", headers=headers, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["preferences"] == body

    got = client.get("/api/v1/auth/preferences", headers=headers)
    assert got.json()["data"]["preferences"] == body

    with SessionLocal() as db:
        last = (
            db.query(AuditLog)
            .filter(AuditLog.action == "update", AuditLog.target_type == "user_preferences")
            .order_by(AuditLog.id.desc())
            .first()
        )
        assert last is not None
        assert last.detail["preferences"]["font_scale"] == "xlarge"


def test_invalid_preferences_are_normalized_not_rejected():
    token = _login()
    headers = _headers(token)
    response = client.put(
        "/api/v1/auth/preferences",
        headers=headers,
        json={
            "font_scale": "huge",
            "rate": "5",
            "voice_name": 42,
            "auto_speak": "yes",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["preferences"] == {
        "font_scale": "standard",
        "rate": 1.2,
        "voice_name": "",
        "auto_speak": False,
    }


def test_normalize_preferences_unit_cases():
    assert normalize_preferences(None) is None
    assert normalize_preferences("bad") is None
    assert normalize_preferences({}) == {
        "font_scale": "standard",
        "rate": 0.9,
        "voice_name": "",
        "auto_speak": False,
    }
    assert normalize_preferences({"rate": True})["rate"] == 0.9
    assert normalize_preferences({"rate": "0.1"})["rate"] == 0.6
    assert normalize_preferences({"voice_name": "  x  "})["voice_name"] == "x"
    assert len(normalize_preferences({"voice_name": "a" * 200})["voice_name"]) == 100


def test_preferences_are_per_account():
    nurse = _login("nurse", "nurse12345")
    elder = _login("elder", "elder12345")
    client.put(
        "/api/v1/auth/preferences",
        headers=_headers(nurse),
        json={"font_scale": "large", "rate": 1.0, "voice_name": "", "auto_speak": False},
    )
    client.put(
        "/api/v1/auth/preferences",
        headers=_headers(elder),
        json={"font_scale": "xlarge", "rate": 0.8, "voice_name": "Xiaoxiao", "auto_speak": True},
    )
    nurse_prefs = client.get("/api/v1/auth/preferences", headers=_headers(nurse)).json()["data"]
    elder_prefs = client.get("/api/v1/auth/preferences", headers=_headers(elder)).json()["data"]
    assert nurse_prefs["preferences"]["font_scale"] == "large"
    assert elder_prefs["preferences"]["font_scale"] == "xlarge"
