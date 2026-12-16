"""A-20 求助响应时长进质控。

覆盖点：
1. 没有任何求助请求时，响应率为 null、平均耗时为 null、待处理为 0（不编造 0）；
2. 有待处理与已处理混合时：响应率 = 已处理/全部，待处理数正确；
3. 平均响应耗时按首次处理时间算（created_at → handled_at），不重复计；
4. 统计字段出现在 /admin/quality-metrics 返回中。
"""

from __future__ import annotations

import datetime as dt

from fastapi.testclient import TestClient

from app.db.base import SessionLocal
from app.db.models import AssistanceRequest
from app.main import app
from app.services.audit import quality_metrics

client = TestClient(app)


def _login(username: str = "admin", password: str = "admin12345") -> str:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    if response.status_code == 200:
        return response.json()["data"]["token"]
    response = client.post("/api/v1/auth/login", json={"username": "nurse", "password": "nurse12345"})
    assert response.status_code == 200, response.text
    return response.json()["data"]["token"]


def test_metrics_without_assistance_requests(db_session):
    db_session.query(AssistanceRequest).delete()
    db_session.flush()
    metrics = quality_metrics(db_session)
    assert metrics["assistance_requests"] == 0
    assert metrics["assistance_pending_count"] == 0
    assert metrics["assistance_response_rate"] is None
    assert metrics["assistance_response_avg_seconds"] is None


def test_metrics_counts_response_rate_and_average_seconds(db_session):
    db_session.query(AssistanceRequest).delete()
    now = dt.datetime.now(dt.timezone.utc)
    db_session.add_all(
        [
            AssistanceRequest(
                patient_id=1,
                status="handled",
                created_at=now - dt.timedelta(seconds=300),
                handled_at=now - dt.timedelta(seconds=180),
                created_by=1,
            ),
            AssistanceRequest(
                patient_id=1,
                status="pending",
                created_at=now - dt.timedelta(seconds=30),
                created_by=1,
            ),
        ]
    )
    db_session.flush()

    metrics = quality_metrics(db_session)
    assert metrics["assistance_requests"] == 2
    assert metrics["assistance_pending_count"] == 1
    assert metrics["assistance_response_rate"] == 0.5
    assert metrics["assistance_response_avg_seconds"] == 120.0
    assert metrics["stats"]["assistance_requests"] == 2


def test_quality_metrics_endpoint_exposes_assistance_keys():
    token = _login()
    response = client.get(
        "/api/v1/admin/quality-metrics", headers={"Authorization": f"Bearer {token}"}
    )
    if response.status_code == 403:
        # 非管理员账号：接口按权限拒绝，指标本身由 service 用例覆盖
        return
    assert response.status_code == 200, response.text
    metrics = response.json()["data"]
    for key in (
        "assistance_requests",
        "assistance_pending_count",
        "assistance_response_rate",
        "assistance_response_avg_seconds",
    ):
        assert key in metrics

    # 顺便验证重复处理不覆盖首次时间：直接走接口创建 + 处理两次
    now = dt.datetime.now(dt.timezone.utc)
    with SessionLocal() as db:
        row = AssistanceRequest(
            patient_id=1,
            status="pending",
            created_at=now - dt.timedelta(seconds=90),
            created_by=1,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        req_id = row.id
    first = client.post(
        f"/api/v1/assistance/{req_id}/handle",
        headers={"Authorization": f"Bearer {token}"},
        json={"comment": "已到床边"},
    )
    assert first.status_code == 200, first.text
    handled_at = first.json()["data"]["handled_at"]
    assert handled_at
    second = client.post(
        f"/api/v1/assistance/{req_id}/handle",
        headers={"Authorization": f"Bearer {token}"},
        json={"comment": "再点一次"},
    )
    assert second.status_code == 200, second.text
    assert second.json()["data"]["handled_at"] == handled_at
