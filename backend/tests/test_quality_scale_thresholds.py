"""采集质量阈值按量表分档（A-16）。

覆盖点：
1. 装配：默认值 → 全局配置 → 量表条目，只覆盖条目里写到的字段；
2. 归一：量表 code 大小写与空白不敏感，撞车的键后者生效；
3. 容错：未知字段、非数值、布尔、NaN / inf、越界值逐个丢弃，其余字段照常生效；
4. 口径：条目全被过滤时退回全局 source，不出现「source=scale 却无字段来自量表」；
5. 接口：质量接口按会话的量表取阈值，分档能改变同一份问卷的判定；
6. 证据包：pace.thresholds 与 warnings 用同一套分档值；
7. 审计：分档表进快照，变了才写；
8. 校准脚本：按量表分组，每组独立判断样本量。
"""

from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.base import SessionLocal
from app.db.models import AuditLog
from app.main import app
from app.services.audit import QUALITY_THRESHOLD_ACTION, record_threshold_snapshot
from app.services.collection_quality import (
    ANSWERED,
    Sample,
    Thresholds,
    normalize_scale_overrides,
    review,
    thresholds_from_settings,
)
from app.tools.quality_threshold_scan import summarize_by_scale

client = TestClient(app)


class Cfg:
    """最小配置替身：只有全局五个阈值，不带宽表字段。"""

    quality_fast_item_seconds = 1.0
    quality_fast_average_seconds = 3.0
    quality_straight_run_limit = 5
    quality_proxy_ratio_limit = 0.8
    quality_max_gap_seconds = 900.0


# ---------------------------------------------------------------- 纯函数：装配


def test_without_override_table_behaves_like_global():
    result = thresholds_from_settings(Cfg(), "B.1")
    assert result.source == "default"
    assert result.scale_code == ""
    assert result.overridden == ()
    assert result.as_dict()["scale_code"] == ""
    assert result.as_dict()["overridden"] == []


def test_scale_override_only_changes_listed_fields():
    cfg = Cfg()
    cfg.quality_scale_overrides = {"B.9": {"straight_run_limit": 9, "fast_item_seconds": 0.5}}
    result = thresholds_from_settings(cfg, "B.9")

    assert result.source == "scale"
    assert result.scale_code == "B.9"
    # 固定顺序，与配置里的书写顺序无关
    assert result.overridden == ("fast_item_seconds", "straight_run_limit")
    assert result.straight_run_limit == 9
    assert result.fast_item_seconds == 0.5
    # 没写到的字段沿用全局
    assert result.fast_average_seconds == 3.0
    assert result.proxy_ratio_limit == 0.8
    assert result.max_gap_seconds == 900.0


def test_global_config_feeds_unspecified_fields():
    cfg = Cfg()
    cfg.quality_fast_average_seconds = 6.0
    cfg.quality_scale_overrides = {"B.13": {"straight_run_limit": 7}}
    result = thresholds_from_settings(cfg, "B.13")

    assert result.source == "scale"
    assert result.straight_run_limit == 7
    # 来自全局配置的 6.0，不是代码默认的 3.0
    assert result.fast_average_seconds == 6.0


def test_unknown_scale_falls_back_to_global():
    cfg = Cfg()
    cfg.quality_scale_overrides = {"B.9": {"straight_run_limit": 9}}
    result = thresholds_from_settings(cfg, "B.1")

    assert result.source == "default"
    assert result.scale_code == ""
    assert result.straight_run_limit == 5


def test_scale_code_is_normalized():
    cfg = Cfg()
    cfg.quality_scale_overrides = {" b.9 ": {"straight_run_limit": 9}}
    result = thresholds_from_settings(cfg, "  B.9")

    assert result.scale_code == "B.9"
    assert result.straight_run_limit == 9


def test_later_duplicate_key_wins():
    cleaned = normalize_scale_overrides(
        {"B.9": {"straight_run_limit": 9}, " b.9": {"straight_run_limit": 7}}
    )
    assert cleaned == {"B.9": {"straight_run_limit": 7}}


# ---------------------------------------------------------------- 纯函数：容错


@pytest.mark.parametrize(
    "field,value",
    [
        ("fast_item_seconds", 0),
        ("fast_item_seconds", -1),
        ("fast_item_seconds", float("nan")),
        ("fast_item_seconds", float("inf")),
        ("fast_item_seconds", True),
        ("fast_item_seconds", "很快"),
        ("fast_item_seconds", None),
        ("straight_run_limit", 1),
        ("straight_run_limit", 5.7),
        ("proxy_ratio_limit", 1.5),
    ],
)
def test_invalid_override_value_is_dropped(field, value):
    cleaned = normalize_scale_overrides({"B.9": {field: value, "fast_average_seconds": 2.5}})
    assert field not in cleaned["B.9"]
    # 同一段里写对的字段不受牵连
    assert cleaned["B.9"]["fast_average_seconds"] == 2.5


def test_all_invalid_entry_falls_back_to_global_source():
    cfg = Cfg()
    cfg.quality_scale_overrides = {"B.9": {"unknown_field": 3, "fast_item_seconds": -1}}
    result = thresholds_from_settings(cfg, "B.9")

    assert result.source == "default"
    assert result.scale_code == ""
    assert result.overridden == ()


def test_unknown_field_is_ignored_but_others_kept():
    cleaned = normalize_scale_overrides(
        {"B.9": {"unknown_field": 3, "straight_run_limit": "9"}}
    )
    assert cleaned == {"B.9": {"straight_run_limit": 9}}


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "B.9",
        ["B.9"],
        {"B.9": 5},
        {1: {"straight_run_limit": 9}},
        {"": {"straight_run_limit": 9}},
    ],
)
def test_malformed_override_table_is_ignored(raw):
    assert normalize_scale_overrides(raw) == {}


# ---------------------------------------------------------------- 纯函数：判定


def _samples(seconds: float, count: int = 6) -> list[Sample]:
    base = dt.datetime(2026, 12, 16, 9, 0, 0)
    return [
        Sample(
            code=f"Q{i}",
            label="是" if i % 2 else "否",
            status=ANSWERED,
            answered_at=base + dt.timedelta(seconds=seconds * i),
            selectable=True,
            duration_ms=int(seconds * 1000),
        )
        for i in range(count)
    ]


def test_scale_thresholds_change_verdict_for_same_paper():
    """同一份 2 秒/题的问卷：全局阈值报过快，B.9 分档后不再报。"""
    cfg = Cfg()
    cfg.quality_scale_overrides = {"B.9": {"fast_average_seconds": 1.0}}
    paper = _samples(2.0)

    global_codes = [flag["code"] for flag in review(paper, thresholds_from_settings(cfg))["flags"]]
    scale_codes = [
        flag["code"] for flag in review(paper, thresholds_from_settings(cfg, "B.9"))["flags"]
    ]

    assert "too_fast" in global_codes
    assert "too_fast" not in scale_codes


# ---------------------------------------------------------------- 接口


def _token(username: str = "nurse", password: str = "nurse12345") -> str:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["data"]["token"]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _new_patient(token: str, name: str = "分档测试患者") -> int:
    response = client.post(
        "/api/v1/patients",
        headers=_headers(token),
        json={"name": name, "gender": "女", "birth_date": "1942-03-05", "phone": "13700000088"},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["id"]


def _new_session(token: str, patient_id: int, scale_code: str) -> int:
    body = {"patient_id": patient_id, "scale_code": scale_code, "mode": "staff"}
    response = client.post("/api/v1/assessments", headers=_headers(token), json=body)
    assert response.status_code == 200, response.text
    return response.json()["data"]["id"]


def _questions(token: str, session_id: int) -> list[dict]:
    response = client.get(f"/api/v1/assessments/{session_id}", headers=_headers(token))
    assert response.status_code == 200, response.text
    return response.json()["data"]["questions"]


def _answer(token: str, session_id: int, code: str, value: str, **extra) -> None:
    body = {"question_code": code, "value": value, **extra}
    response = client.post(
        f"/api/v1/assessments/{session_id}/answers",
        headers=_headers(token),
        json=body,
    )
    assert response.status_code == 200, response.text


def _quality(token: str, session_id: int) -> dict:
    response = client.get(f"/api/v1/assessments/{session_id}/quality", headers=_headers(token))
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _fill(token: str, scale_code: str, duration_ms: int, finish: bool = False) -> int:
    patient_id = _new_patient(token)
    session_id = _new_session(token, patient_id, scale_code)
    for question in _questions(token, session_id):
        _answer(
            token,
            session_id,
            question["code"],
            question["options"][0]["value"],
            duration_ms=duration_ms,
        )
    if finish:
        response = client.post(
            f"/api/v1/assessments/{session_id}/finish", headers=_headers(token), json={}
        )
        assert response.status_code == 200, response.text
    return session_id


def _evidence(token: str, session_id: int) -> dict:
    response = client.get(f"/api/v1/assessments/{session_id}/evidence", headers=_headers(token))
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_quality_api_uses_scale_override(monkeypatch):
    monkeypatch.setattr(settings, "quality_scale_overrides", {"B.1": {"fast_average_seconds": 1.0}})
    token = _token()
    session_id = _fill(token, "B.1", 2000)

    payload = _quality(token, session_id)
    thresholds = payload["thresholds"]

    assert thresholds["source"] == "scale"
    assert thresholds["scale_code"] == "B.1"
    assert thresholds["overridden"] == ["fast_average_seconds"]
    assert thresholds["fast_average_seconds"] == 1.0
    # 没写到的字段仍是全局值
    assert thresholds["fast_item_seconds"] == 1.0
    assert "too_fast" not in [flag["code"] for flag in payload["flags"]]


def test_quality_api_without_override_flags_fast(monkeypatch):
    """对照：同一份 2 秒/题的问卷，全局阈值下会报过快。"""
    monkeypatch.setattr(settings, "quality_scale_overrides", {})
    token = _token()
    session_id = _fill(token, "B.1", 2000)

    payload = _quality(token, session_id)

    assert payload["thresholds"]["source"] == "default"
    assert payload["thresholds"]["scale_code"] == ""
    assert "too_fast" in [flag["code"] for flag in payload["flags"]]


def test_override_for_one_scale_does_not_leak_to_another(monkeypatch):
    monkeypatch.setattr(settings, "quality_scale_overrides", {"B.1": {"fast_average_seconds": 1.0}})
    token = _token()
    session_id = _fill(token, "B.10", 2000)

    payload = _quality(token, session_id)

    assert payload["thresholds"]["source"] == "default"
    assert payload["thresholds"]["scale_code"] == ""
    assert payload["thresholds"]["fast_average_seconds"] == 3.0
    assert "too_fast" in [flag["code"] for flag in payload["flags"]]


# ---------------------------------------------------------------- 证据包


def test_evidence_warning_follows_scale_threshold(monkeypatch):
    token = _token()

    # 全局默认：0.5 秒/题，不足 1 秒，证据包要提示
    monkeypatch.setattr(settings, "quality_scale_overrides", {})
    global_session = _fill(token, "B.1", 500, finish=True)
    global_warnings = _evidence(token, global_session)["integrity"]["warnings"]
    assert any("不足 1 秒" in warning for warning in global_warnings)

    # B.1 分档到 0.2 秒：0.5 秒不再算秒答；平均 0.5 秒仍偏快（fast_average 没被覆盖）
    monkeypatch.setattr(
        settings, "quality_scale_overrides", {"B.1": {"fast_item_seconds": 0.2}}
    )
    scale_session = _fill(token, "B.1", 500, finish=True)
    data = _evidence(token, scale_session)
    pace = data["integrity"]["pace"]

    assert pace["thresholds"]["source"] == "scale"
    assert pace["thresholds"]["scale_code"] == "B.1"
    assert pace["thresholds"]["overridden"] == ["fast_item_seconds"]
    assert pace["fast_items"] == 0
    warnings = data["integrity"]["warnings"]
    assert not any("不足" in warning for warning in warnings)
    assert any("偏快" in warning for warning in warnings)


# ---------------------------------------------------------------- 审计


def _clear(db) -> None:
    db.query(AuditLog).filter(AuditLog.action == QUALITY_THRESHOLD_ACTION).delete()
    db.commit()


def _count(db) -> int:
    return db.query(AuditLog).filter(AuditLog.action == QUALITY_THRESHOLD_ACTION).count()


def test_snapshot_records_scale_table():
    db = SessionLocal()
    try:
        _clear(db)
        scales = {"B.9": {"straight_run_limit": 9}}
        first = record_threshold_snapshot(db, Thresholds(), scale_overrides=scales)

        assert first is not None
        assert first.detail["scales"] == scales
        assert record_threshold_snapshot(db, Thresholds(), scale_overrides=scales) is None
        assert _count(db) == 1
    finally:
        db.close()


def test_changed_scale_table_writes_new_snapshot():
    db = SessionLocal()
    try:
        _clear(db)
        record_threshold_snapshot(db, Thresholds(), scale_overrides={"B.9": {"straight_run_limit": 9}})
        changed = record_threshold_snapshot(
            db, Thresholds(), scale_overrides={"B.9": {"straight_run_limit": 12}}
        )

        assert changed is not None
        assert changed.detail["scales"] == {"B.9": {"straight_run_limit": 12}}
        assert _count(db) == 2
    finally:
        db.close()


def test_old_snapshot_without_scales_triggers_upgrade_entry():
    """A-14 写的老记录没有 scales 字段：升级后首次启动要补一条，而不是当作没变。"""
    db = SessionLocal()
    try:
        _clear(db)
        db.add(
            AuditLog(
                action=QUALITY_THRESHOLD_ACTION,
                target_type="settings",
                target_id="quality",
                detail={
                    "fast_item_seconds": 1.0,
                    "fast_average_seconds": 3.0,
                    "straight_run_limit": 5,
                    "proxy_ratio_limit": 0.8,
                    "max_gap_seconds": 900.0,
                    "source": "default",
                },
            )
        )
        db.commit()

        upgraded = record_threshold_snapshot(db, Thresholds(), scale_overrides={})
        assert upgraded is not None
        assert upgraded.detail["scales"] == {}
        assert record_threshold_snapshot(db, Thresholds(), scale_overrides={}) is None
        assert _count(db) == 2
    finally:
        db.close()


# ---------------------------------------------------------------- 校准脚本


def _scan_row(average: float, scale_code: str) -> dict:
    metrics = {
        "total": 10,
        "answered": 10,
        "skipped": 0,
        "unanswered": 0,
        "average_seconds": average,
        "longest_run": 2,
        "proxy_ratio": 0.0,
    }
    samples = [
        Sample(code="Q1", label="是", status=ANSWERED, duration_ms=12000, selectable=True),
        Sample(code="Q2", label="否", status=ANSWERED, duration_ms=6000, selectable=True),
    ]
    return {
        "session": None,
        "scale_code": scale_code,
        "samples": samples,
        "result": {"metrics": metrics, "flags": []},
        "measured": 2,
    }


def test_summarize_by_scale_groups_independently(monkeypatch):
    monkeypatch.setattr(settings, "quality_scale_overrides", {"B.9": {"straight_run_limit": 9}})
    rows = [_scan_row(2.0, "B.9") for _ in range(3)] + [_scan_row(20.0, "B.1") for _ in range(2)]

    grouped = summarize_by_scale(rows, min_sessions=3)

    assert set(grouped) == {"B.1", "B.9"}
    # B.9 够 3 份，给建议；B.1 只有 2 份，只出分布
    assert grouped["B.9"]["enough_samples"] is True
    assert grouped["B.9"]["suggestions"]
    assert grouped["B.1"]["enough_samples"] is False
    assert grouped["B.1"]["suggestions"] == {}
    # 每组的 thresholds 用的是该量表自己的分档口径
    assert grouped["B.9"]["thresholds"]["source"] == "scale"
    assert grouped["B.9"]["thresholds"]["straight_run_limit"] == 9
    assert grouped["B.1"]["thresholds"]["source"] == "default"
