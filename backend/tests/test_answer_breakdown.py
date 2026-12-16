"""A-17 复核页秒答标记与用时扣除明细。

覆盖点：
1. 作答上报 `speaking_ms` / `hidden_ms` 落库，会话详情逐题返回；
2. `fast` 由后端按当前量表阈值判定（净用时 < 阈值秒数），跳过题不标；
3. 重复改答案没带暂停字段时保留原值；非法负数 / 字符串当没测到；
4. 跳过接口同样记录暂停明细。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.db.base import SessionLocal
from app.db.models import AssessmentAnswer
from app.main import app

client = TestClient(app)

SUM_SCALE = "B.1"


def _login(username: str = "nurse", password: str = "nurse12345") -> str:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["data"]["token"]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _new_patient(token: str) -> int:
    response = client.post(
        "/api/v1/patients",
        headers=_headers(token),
        json={"name": "暂停明细测试", "gender": "女", "birth_date": "1942-01-01", "phone": "13700000117"},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["id"]


def _new_session(token: str, patient_id: int) -> int:
    response = client.post(
        "/api/v1/assessments",
        headers=_headers(token),
        json={"patient_id": patient_id, "scale_code": SUM_SCALE, "mode": "staff"},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["id"]


def _questions(token: str, session_id: int) -> list[dict]:
    response = client.get(f"/api/v1/assessments/{session_id}", headers=_headers(token))
    assert response.status_code == 200, response.text
    return response.json()["data"]["questions"]


def _answer(token: str, session_id: int, code: str, value, **extra) -> None:
    response = client.post(
        f"/api/v1/assessments/{session_id}/answers",
        headers=_headers(token),
        json={"question_code": code, "value": value, **extra},
    )
    assert response.status_code == 200, response.text


def _detail(token: str, session_id: int) -> dict:
    response = client.get(f"/api/v1/assessments/{session_id}", headers=_headers(token))
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_breakdown_is_saved_and_returned():
    token = _login()
    session_id = _new_session(token, _new_patient(token))
    question = _questions(token, session_id)[0]

    _answer(
        token,
        session_id,
        question["code"],
        question["options"][0]["value"],
        duration_ms=5_000,
        speaking_ms=1_200,
        hidden_ms=800,
    )

    payload = _detail(token, session_id)
    answer = next(item for item in payload["answers"] if item["question_code"] == question["code"])
    assert answer["duration_ms"] == 5_000
    assert answer["speaking_ms"] == 1_200
    assert answer["hidden_ms"] == 800
    assert answer["fast"] is False


def test_fast_flag_uses_threshold_and_skips_marked_not_fast():
    token = _login()
    session_id = _new_session(token, _new_patient(token))
    first, second = _questions(token, session_id)[:2]

    # 默认 fast_item_seconds=1.0：500ms 标秒答，1000ms 不标（严格小于）
    _answer(token, session_id, first["code"], first["options"][0]["value"], duration_ms=500)
    _answer(token, session_id, second["code"], second["options"][0]["value"], duration_ms=1_000)

    payload = _detail(token, session_id)
    by_code = {item["question_code"]: item for item in payload["answers"]}
    assert by_code[first["code"]]["fast"] is True
    assert by_code[second["code"]]["fast"] is False


def test_skip_keeps_breakdown_and_is_never_fast():
    token = _login()
    session_id = _new_session(token, _new_patient(token))
    question = _questions(token, session_id)[0]

    response = client.post(
        f"/api/v1/assessments/{session_id}/skip",
        headers=_headers(token),
        json={
            "question_code": question["code"],
            "reason": "老人听不清",
            "duration_ms": 400,
            "speaking_ms": 200,
            "hidden_ms": 100,
        },
    )
    assert response.status_code == 200, response.text

    payload = _detail(token, session_id)
    answer = next(item for item in payload["answers"] if item["question_code"] == question["code"])
    assert answer["skipped"] is True
    assert answer["duration_ms"] == 400
    assert answer["speaking_ms"] == 200
    assert answer["hidden_ms"] == 100
    assert answer["fast"] is False


def test_reediting_keeps_breakdown_when_not_reported_and_ignores_invalid_values():
    token = _login()
    session_id = _new_session(token, _new_patient(token))
    first, second = _questions(token, session_id)[:2]

    _answer(
        token,
        session_id,
        first["code"],
        first["options"][0]["value"],
        duration_ms=3_000,
        speaking_ms=1_500,
        hidden_ms=1_200,
    )
    # 改答案不带暂停字段：保留原值（与 duration_ms 规则一致）
    _answer(token, session_id, first["code"], first["options"][-1]["value"])

    with SessionLocal() as db:
        row = (
            db.query(AssessmentAnswer)
            .filter(
                AssessmentAnswer.session_id == session_id,
                AssessmentAnswer.question_code == first["code"],
            )
            .first()
        )
        assert row.duration_ms == 3_000
        assert row.speaking_ms == 1_500
        assert row.hidden_ms == 1_200

    # 首次作答就传非法暂停值：当没测到（None），不报 4xx；合法字段仍生效
    _answer(
        token,
        session_id,
        second["code"],
        second["options"][0]["value"],
        duration_ms=2_000,
        speaking_ms=-1,
        hidden_ms="abc",
    )
    with SessionLocal() as db:
        row = (
            db.query(AssessmentAnswer)
            .filter(
                AssessmentAnswer.session_id == session_id,
                AssessmentAnswer.question_code == second["code"],
            )
            .first()
        )
        assert row.speaking_ms is None
        assert row.hidden_ms is None
        assert row.duration_ms == 2_000
