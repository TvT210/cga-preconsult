"""采集质量校验用例。

覆盖点：
1. 纯函数：节奏计算、最长连选段、四类提示的触发与分级、空卷不崩；
2. 阈值：`evidence` 与质量校验共用同一套常量，不能各定一个「过快」；
3. 接口：鉴权、404、字段结构、老人只能看自己的；
4. 口径：分支不适用的题**不算缺项**（这是与证据包最大的差别）；
5. 只读：查询不改进度、不改状态、不改总分；
6. 时长（A-11）：实测时长优先于时间戳、改答案不清旧值、坏值与超长值的收敛；
7. 阈值注入（A-12）：配置来源可辨、自定义阈值能改变判定、未答完不算缺项。
"""

from __future__ import annotations

import datetime as dt

from fastapi.testclient import TestClient

from app.db.base import SessionLocal
from app.db.models import AssessmentAnswer
from app.main import app
from app.services.collection_quality import (
    ANSWERED,
    FAST_AVERAGE_SECONDS,
    STRAIGHT_RUN_LIMIT,
    Sample,
    Thresholds,
    UNANSWERED,
    longest_same_run,
    pace,
    review,
    thresholds_from_settings,
)

client = TestClient(app)

SUM_SCALE = "B.1"  # 求和型，10 题，100 分
BRANCH_SCALE = "B.15"  # 5 题，其中 B15-03 / B15-04 二选一，另一题不适用
STRAIGHT_SCALE = "B.9"  # 居家环境筛查表，14 题共用「是 / 否」


# ---------------------------------------------------------------- 纯函数


def _stamp(offset: float) -> dt.datetime:
    base = dt.datetime(2026, 12, 1, 9, 0, 0)
    return base + dt.timedelta(seconds=offset)


def _sample(code: str, label: str, offset: float | None = None, **extra) -> Sample:
    return Sample(
        code=code,
        label=label,
        status=ANSWERED if label else UNANSWERED,
        answered_at=_stamp(offset) if offset is not None else None,
        selectable=True,
        **extra,
    )


def test_pace_needs_two_stamps():
    assert pace([])["average_seconds"] is None
    assert pace([_stamp(0)])["average_seconds"] is None


def test_pace_uses_gap_between_answers():
    # 三题间隔各 20 秒：平均 20 秒，跨度 40 秒
    result = pace([_stamp(0), _stamp(20), _stamp(40)])
    assert result["average_seconds"] == 20.0
    assert result["span_seconds"] == 40.0
    assert result["fast_items"] == 0


def test_pace_counts_sub_second_gaps():
    result = pace([_stamp(0), _stamp(0.4), _stamp(30)])
    assert result["fast_items"] == 1


def test_pace_sorts_before_measuring():
    # 断点续填时时间戳可能乱序入库，乱序不能让均值为负
    result = pace([_stamp(40), _stamp(0), _stamp(20)])
    assert result["average_seconds"] == 20.0


def test_longest_run_counts_consecutive_same_label():
    samples = [_sample(f"Q{i}", "否", i * 10) for i in range(STRAIGHT_RUN_LIMIT + 1)]
    length, label = longest_same_run(samples)
    assert (length, label) == (STRAIGHT_RUN_LIMIT + 1, "否")


def test_longest_run_breaks_on_different_answer():
    labels = ["否", "否", "是", "否", "否"]
    samples = [_sample(f"Q{i}", label, i * 10) for i, label in enumerate(labels)]
    assert longest_same_run(samples)[0] == 2


def test_longest_run_breaks_on_unanswered():
    # 中间空一题说明不是「一路点下去」，不该连成一段
    samples = [
        _sample("Q1", "否", 0),
        _sample("Q2", "否", 10),
        _sample("Q3", "", None),
        _sample("Q4", "否", 30),
        _sample("Q5", "否", 40),
    ]
    assert longest_same_run(samples)[0] == 2


def test_longest_run_ignores_number_inputs():
    # 实测题（number）没有选项，连着填一样的数字不算连点
    samples = [
        Sample(code="Q1", label="1", status=ANSWERED, answered_at=_stamp(0), selectable=False),
        Sample(code="Q2", label="1", status=ANSWERED, answered_at=_stamp(10), selectable=False),
        Sample(code="Q3", label="1", status=ANSWERED, answered_at=_stamp(20), selectable=False),
    ]
    assert longest_same_run(samples)[0] == 0


def test_clean_paper_has_no_flags():
    samples = [
        _sample("Q1", "是", 0),
        _sample("Q2", "否", 30),
        _sample("Q3", "是", 60),
        _sample("Q4", "否", 90),
    ]
    result = review(samples)
    assert result["level"] == "ok"
    assert result["flags"] == []
    assert result["metrics"]["answered"] == 4


def test_empty_paper_does_not_crash():
    result = review([])
    assert result["level"] == "ok"
    assert result["metrics"]["total"] == 0
    assert result["metrics"]["average_seconds"] is None


def test_too_fast_by_average():
    samples = [_sample(f"Q{i}", "是" if i % 2 else "否", i * 2) for i in range(6)]
    result = review(samples)
    codes = [flag["code"] for flag in result["flags"]]
    assert "too_fast" in codes
    assert result["metrics"]["average_seconds"] == 2.0


def test_too_fast_when_average_half_of_threshold_is_suspect():
    samples = [_sample(f"Q{i}", "是" if i % 2 else "否", i * 0.5) for i in range(6)]
    result = review(samples)
    fast = next(flag for flag in result["flags"] if flag["code"] == "too_fast")
    assert fast["severity"] == "high"
    assert result["level"] == "suspect"


def test_too_fast_by_fast_item_ratio():
    # 平均被一次长停顿拉长，但多数题是秒答：仍要提示
    samples = [_sample(f"Q{i}", "是" if i % 2 else "否", i * 0.3) for i in range(4)]
    samples.append(_sample("Q9", "是", 20))
    result = review(samples)
    assert "too_fast" in [flag["code"] for flag in result["flags"]]


def test_straight_lining_needs_limit():
    four = [_sample(f"Q{i}", "否", i * 20) for i in range(STRAIGHT_RUN_LIMIT - 1)]
    assert "straight_lining" not in [flag["code"] for flag in review(four)["flags"]]

    five = [_sample(f"Q{i}", "否", i * 20) for i in range(STRAIGHT_RUN_LIMIT)]
    result = review(five)
    flag = next(item for item in result["flags"] if item["code"] == "straight_lining")
    assert flag["severity"] == "medium"
    assert "「否」" in flag["detail"]


def test_double_limit_straight_lining_is_suspect():
    samples = [_sample(f"Q{i}", "否", i * 20) for i in range(STRAIGHT_RUN_LIMIT * 2)]
    result = review(samples)
    assert result["level"] == "suspect"


def test_missing_items_reports_unanswered_and_skipped():
    samples = [
        _sample("Q1", "是", 0),
        _sample("Q2", "否", 30),
        Sample(code="Q3", label="", status="skipped", answered_at=_stamp(50)),
        Sample(code="Q4", label="", status=UNANSWERED),
        Sample(code="Q5", label="", status=UNANSWERED),
    ]
    result = review(samples)
    flag = next(item for item in result["flags"] if item["code"] == "missing_items")
    assert "共 3 题没有作答" in flag["detail"]
    assert "1 题是主动跳过" in flag["detail"]
    assert result["metrics"]["skipped"] == 1
    assert result["metrics"]["unanswered"] == 2


def test_missing_one_item_is_attention_not_suspect():
    samples = [_sample(f"Q{i}", "是" if i % 2 else "否", i * 20) for i in range(9)]
    samples.append(Sample(code="Q10", label="", status=UNANSWERED))
    result = review(samples)
    assert result["level"] == "attention"


def test_missing_over_fifth_is_suspect():
    samples = [_sample(f"Q{i}", "是" if i % 2 else "否", i * 20) for i in range(4)]
    samples += [Sample(code=f"X{i}", label="", status=UNANSWERED) for i in range(2)]
    assert review(samples)["level"] == "suspect"


def test_proxy_heavy_is_low_severity_only():
    samples = [_sample(f"Q{i}", "是" if i % 2 else "否", i * 20, source="proxy") for i in range(4)]
    result = review(samples)
    flag = next(item for item in result["flags"] if item["code"] == "proxy_heavy")
    assert flag["severity"] == "low"
    # 代答是合法情形，最多到 attention，不能因为代答就被判为可疑
    assert result["level"] == "attention"


def test_proxy_ratio_needs_three_answers():
    samples = [_sample("Q1", "是", 0, source="proxy"), _sample("Q2", "否", 20, source="proxy")]
    assert "proxy_heavy" not in [flag["code"] for flag in review(samples)["flags"]]


def test_thresholds_are_returned_for_transparency():
    result = review([_sample("Q1", "是", 0)])
    assert result["thresholds"]["fast_average_seconds"] == FAST_AVERAGE_SECONDS
    assert result["thresholds"]["straight_run_limit"] == STRAIGHT_RUN_LIMIT


def test_flag_text_is_written_for_patients():
    samples = [_sample(f"Q{i}", "是" if i % 2 else "否", i * 0.4) for i in range(6)]
    for flag in review(samples)["flags"]:
        # 每条提示都要有给老人看的做法，不能只有一句「异常」
        assert flag["advice"].strip()
        assert flag["title"].strip()


# ---------------------------------------------------------------- 接口


def _token(username: str = "nurse", password: str = "nurse12345") -> str:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["data"]["token"]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _new_patient(token: str, name: str = "质量测试患者") -> int:
    response = client.post(
        "/api/v1/patients",
        headers=_headers(token),
        json={"name": name, "gender": "女", "birth_date": "1941-06-12", "phone": "13700000077"},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["id"]


def _new_session(token: str, patient_id: int, scale_code: str = SUM_SCALE) -> int:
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


def _space_out(session_id: int, gap: float = 20.0) -> None:
    """把作答时间戳拉开，模拟正常人答题节奏。

    测试里所有作答都在同一秒内完成，若不铺开，每份问卷都会被判「答得比较快」。
    """
    with SessionLocal() as db:
        rows = (
            db.query(AssessmentAnswer)
            .filter(AssessmentAnswer.session_id == session_id)
            .order_by(AssessmentAnswer.id)
            .all()
        )
        if not rows:
            return
        base = rows[0].answered_at
        for index, row in enumerate(rows):
            row.answered_at = base + dt.timedelta(seconds=gap * index)
        db.commit()


def _quality(token: str, session_id: int) -> dict:
    response = client.get(f"/api/v1/assessments/{session_id}/quality", headers=_headers(token))
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _filled(token: str, scale_code: str = SUM_SCALE, gap: float = 20.0) -> tuple[int, int, dict]:
    patient_id = _new_patient(token)
    session_id = _new_session(token, patient_id, scale_code)
    for question in _questions(token, session_id):
        _answer(token, session_id, question["code"], question["options"][0]["value"])
    _space_out(session_id, gap)
    return patient_id, session_id, _quality(token, session_id)


def test_quality_requires_login():
    assert client.get("/api/v1/assessments/1/quality").status_code == 401


def test_quality_unknown_session_is_404():
    token = _token()
    response = client.get("/api/v1/assessments/999902/quality", headers=_headers(token))
    assert response.status_code == 404


def test_quality_payload_shape():
    token = _token()
    _, _, payload = _filled(token)
    for key in ("level", "level_label", "summary", "flags", "metrics", "thresholds", "session", "score"):
        assert key in payload
    assert payload["session"]["scale_code"] == SUM_SCALE
    assert payload["metrics"]["total"] > 0


def test_fast_filling_is_flagged():
    token = _token()
    _, session_id, _ = _filled(token, gap=60.0)
    # 密集作答：全部压进两秒内
    _space_out(session_id, 0.2)
    payload = _quality(token, session_id)
    codes = [flag["code"] for flag in payload["flags"]]
    assert "too_fast" in codes
    assert payload["level"] == "suspect"


def test_straight_lining_detected_on_real_scale():
    token = _token()
    patient_id = _new_patient(token)
    # B.9 居家环境筛查表是「是 / 否」型，14 题共用同一套选项，
    # 连点同一项才有可能被判成「一路点同一个」。
    session_id = _new_session(token, patient_id, STRAIGHT_SCALE)
    for question in _questions(token, session_id)[: STRAIGHT_RUN_LIMIT + 1]:
        _answer(token, session_id, question["code"], "no")
    _space_out(session_id, 20.0)
    payload = _quality(token, session_id)
    flag = next(item for item in payload["flags"] if item["code"] == "straight_lining")
    assert str(STRAIGHT_RUN_LIMIT + 1) in flag["detail"]
    assert "「否」" in flag["detail"]


def test_inapplicable_question_is_not_counted_as_missing():
    token = _token()
    patient_id = _new_patient(token)
    session_id = _new_session(token, patient_id, BRANCH_SCALE)
    questions = {item["code"]: item for item in _questions(token, session_id)}
    # B15-00 选「未插管」→ B15-03 不适用、B15-04 适用
    _answer(token, session_id, "B15-00", "non_vent")
    for code in ("B15-01", "B15-02", "B15-04"):
        _answer(token, session_id, code, questions[code]["options"][0]["value"])
    _space_out(session_id, 20.0)

    payload = _quality(token, session_id)
    metrics = payload["metrics"]
    # 量表现有 5 题，其中 1 题不适用：只算 4 题的账，且没有缺项
    assert metrics["total"] == 4
    assert metrics["answered"] == 4
    assert metrics["unanswered"] == 0
    assert "missing_items" not in [flag["code"] for flag in payload["flags"]]


def test_quality_is_read_only():
    token = _token()
    patient_id = _new_patient(token)
    session_id = _new_session(token, patient_id)
    for question in _questions(token, session_id):
        _answer(token, session_id, question["code"], question["options"][-1]["value"])
    _space_out(session_id, 20.0)

    before = client.get(f"/api/v1/assessments/{session_id}", headers=_headers(token)).json()["data"]
    _quality(token, session_id)
    after = client.get(f"/api/v1/assessments/{session_id}", headers=_headers(token)).json()["data"]
    assert before["status"] == after["status"]
    assert before["progress"] == after["progress"]


def test_patient_cannot_read_others_quality():
    nurse = _token()
    _, session_id, _ = _filled(nurse)
    elder = _token("elder", "elder12345")
    response = client.get(f"/api/v1/assessments/{session_id}/quality", headers=_headers(elder))
    assert response.status_code in (403, 404)


# ---------------------------------------------------------------- 时长口径（A-11）


def test_pace_prefers_measured_durations():
    """有逐题实测时长就以它为准：时间戳只说明「什么时候交的」。"""
    result = pace([_stamp(0), _stamp(1), _stamp(2)], [8.0, 12.0, 10.0])
    assert result["source"] == "duration"
    assert result["average_seconds"] == 10.0
    assert result["measured_items"] == 3


def test_pace_counts_fast_items_by_duration():
    result = pace([_stamp(0), _stamp(30), _stamp(60)], [0.4, 12.0, 9.0])
    assert result["source"] == "duration"
    assert result["fast_items"] == 1


def test_pace_falls_back_when_durations_are_too_few():
    # 只测到一题，代表不了整卷：退回时间戳口径，并把口径写清楚
    result = pace([_stamp(index * 20) for index in range(10)], [9.0])
    assert result["source"] == "timestamp"
    assert result["average_seconds"] == 20.0


def test_pace_excludes_long_gaps_from_resume():
    """断点续填的间隔不是思考时长：隔了一夜的 40000 秒必须剔除。"""
    result = pace([_stamp(0), _stamp(20), _stamp(40000)])
    assert result["average_seconds"] == 20.0
    assert result["excluded_gaps"] == 1
    assert result["span_seconds"] == 40000.0


def test_pace_reports_none_when_nothing_measured():
    result = pace([])
    assert result["average_seconds"] is None
    assert result["source"] == "none"


def test_custom_thresholds_can_silence_default_verdict():
    samples = [_sample(f"Q{i}", "是" if i % 2 else "否", i * 2) for i in range(6)]
    relaxed = Thresholds(fast_item_seconds=0.1, fast_average_seconds=0.5)
    assert "too_fast" not in [flag["code"] for flag in review(samples, relaxed)["flags"]]


def test_thresholds_from_settings_marks_source():
    class Cfg:
        quality_fast_item_seconds = 1.0
        quality_fast_average_seconds = 3.0
        quality_straight_run_limit = 5
        quality_proxy_ratio_limit = 0.8
        quality_max_gap_seconds = 900.0

    assert thresholds_from_settings(Cfg()).source == "default"
    Cfg.quality_fast_average_seconds = 6.0
    adjusted = thresholds_from_settings(Cfg())
    assert adjusted.source == "config"
    assert adjusted.fast_average_seconds == 6.0


def test_config_defaults_match_service_constants():
    """配置里的默认值和服务层常量必须一致，否则 `source` 会永远显示 config。"""
    from app.core.config import Settings

    cfg = Settings()
    assert cfg.quality_fast_item_seconds == 1.0
    assert cfg.quality_fast_average_seconds == FAST_AVERAGE_SECONDS
    assert cfg.quality_straight_run_limit == STRAIGHT_RUN_LIMIT
    assert thresholds_from_settings(cfg).source == "default"


def test_duration_is_stored_and_used():
    token = _token()
    patient_id = _new_patient(token)
    session_id = _new_session(token, patient_id)
    questions = _questions(token, session_id)
    for question in questions:
        _answer(token, session_id, question["code"], question["options"][0]["value"], duration_ms=8000)

    payload = _quality(token, session_id)
    metrics = payload["metrics"]
    assert metrics["average_source"] == "duration"
    assert metrics["measured_items"] == len(questions)
    assert metrics["average_seconds"] == 8.0
    # 8 秒一题是正常速度，即便所有作答都发生在同一秒内也不该提示
    assert "too_fast" not in [flag["code"] for flag in payload["flags"]]


def test_short_duration_flags_even_when_timestamps_are_spread():
    """回归：原来只看时间戳，把时间戳铺开就永远不报「答得快」。"""
    token = _token()
    _, session_id, _ = _filled(token, gap=60.0)
    questions = _questions(token, session_id)
    for question in questions:
        _answer(token, session_id, question["code"], question["options"][0]["value"], duration_ms=500)

    payload = _quality(token, session_id)
    assert payload["metrics"]["average_seconds"] == 0.5
    assert "too_fast" in [flag["code"] for flag in payload["flags"]]


def test_duration_is_clamped_to_ten_minutes():
    from app.api.assessments import MAX_DURATION_MS

    token = _token()
    patient_id = _new_patient(token)
    session_id = _new_session(token, patient_id)
    code = _questions(token, session_id)[0]["code"]
    _answer(token, session_id, code, _questions(token, session_id)[0]["options"][0]["value"], duration_ms=10**9)

    with SessionLocal() as db:
        row = (
            db.query(AssessmentAnswer)
            .filter(AssessmentAnswer.session_id == session_id, AssessmentAnswer.question_code == code)
            .first()
        )
        assert row.duration_ms == MAX_DURATION_MS


def test_invalid_duration_does_not_block_answer():
    """计时字段不该拦住作答：坏值当没测到，答案照样落库。"""
    token = _token()
    patient_id = _new_patient(token)
    session_id = _new_session(token, patient_id)
    question = _questions(token, session_id)[0]
    _answer(token, session_id, question["code"], question["options"][0]["value"], duration_ms="abc")

    with SessionLocal() as db:
        row = (
            db.query(AssessmentAnswer)
            .filter(AssessmentAnswer.session_id == session_id)
            .first()
        )
        assert row.duration_ms is None


def test_reediting_answer_keeps_old_duration_when_not_reported():
    token = _token()
    patient_id = _new_patient(token)
    session_id = _new_session(token, patient_id)
    question = _questions(token, session_id)[0]
    _answer(token, session_id, question["code"], question["options"][0]["value"], duration_ms=30000)
    # 改答案但前端没报时长：保留原来测到的，不能清成 None（更不能变成 0）
    _answer(token, session_id, question["code"], question["options"][-1]["value"])

    with SessionLocal() as db:
        row = (
            db.query(AssessmentAnswer)
            .filter(AssessmentAnswer.session_id == session_id)
            .first()
        )
        assert row.duration_ms == 30000


def test_in_progress_session_does_not_flag_missing():
    """填到一半时，「还没轮到的题」不是漏填。"""
    token = _token()
    patient_id = _new_patient(token)
    session_id = _new_session(token, patient_id)
    question = _questions(token, session_id)[0]
    _answer(token, session_id, question["code"], question["options"][0]["value"], duration_ms=8000)

    payload = _quality(token, session_id)
    assert payload["metrics"]["pending"] > 0
    assert payload["metrics"]["unanswered"] > 0
    assert "missing_items" not in [flag["code"] for flag in payload["flags"]]


def test_finished_session_counts_pending_as_missing():
    token = _token()
    patient_id = _new_patient(token)
    session_id = _new_session(token, patient_id)
    question = _questions(token, session_id)[0]
    _answer(token, session_id, question["code"], question["options"][0]["value"], duration_ms=8000)
    client.post(f"/api/v1/assessments/{session_id}/finish", headers=_headers(token))

    payload = _quality(token, session_id)
    assert payload["metrics"]["pending"] == 0
    assert "missing_items" in [flag["code"] for flag in payload["flags"]]


def test_session_detail_exposes_per_question_duration():
    """A-15：复核页要能看到「这一题用了多久」，不必只靠整卷平均值。"""
    token = _token()
    patient_id = _new_patient(token)
    session_id = _new_session(token, patient_id)
    question = _questions(token, session_id)[0]
    _answer(token, session_id, question["code"], question["options"][0]["value"], duration_ms=12000)

    detail = client.get(f"/api/v1/assessments/{session_id}", headers=_headers(token))
    assert detail.status_code == 200, detail.text
    answer = detail.json()["data"]["answers"][0]
    assert answer["duration_ms"] == 12000
