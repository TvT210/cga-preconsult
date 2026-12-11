"""报告多版本差异比对（`GET /reports/{id}/diff/{other_id}`）。

分两层测：
- **纯函数层**（`services.report_diff`）：比对规则本身，构造 sections 直接调，不碰数据库。
- **接口层**：越权、跨患者、报告不存在、只读性、走审计。

纯函数层的用例是这一组的核心——比对规则里最容易错的是「列表怎么对齐」和
「哪些字段不该算差异」，这两处错了接口层测不出来。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.services.report_diff import VOLATILE_PATHS, diff_sections

client = TestClient(app)


# ---------------------------------------------------------------------------
# 纯函数层：比对规则
# ---------------------------------------------------------------------------


def _sections(**overrides):
    """一份最小可用的 sections，测试里按需覆盖。"""
    base = {
        "basic": {"patient_id": 2, "name": "张桂芳", "age": 78, "assessment_time": "2026-12-01 10:00"},
        "history": {"conditions": ["高血压"], "medications": [], "allergies": []},
        "scale_results": [
            {"scale_code": "B.1", "total": 45.0, "level": "中度依赖"},
            {"scale_code": "B.2", "total": 10.0, "level": "正常"},
        ],
        "positive_list": [],
        "mdt_opinions": [],
    }
    base.update(overrides)
    return base


def test_identical_sections_report_no_change():
    left = _sections()
    right = _sections()
    result = diff_sections(left, right)
    assert result["changed"] is False
    assert result["changed_sections"] == []
    assert result["summary"] == {"added": 0, "removed": 0, "changed": 0}
    assert all(item["status"] == "unchanged" for item in result["sections"])


def test_scalar_change_reports_before_and_after():
    left = _sections()
    right = _sections(
        scale_results=[
            {"scale_code": "B.1", "total": 60.0, "level": "轻度依赖"},
            {"scale_code": "B.2", "total": 10.0, "level": "正常"},
        ]
    )
    result = diff_sections(left, right)
    assert result["changed"] is True
    assert result["changed_sections"] == ["scale_results"]
    changes = {item["path"]: item for item in result["sections"][2]["changes"]}
    assert changes["scale_results[B.1].total"]["kind"] == "changed"
    assert changes["scale_results[B.1].total"]["before"] == 45.0
    assert changes["scale_results[B.1].total"]["after"] == 60.0
    assert changes["scale_results[B.1].level"]["after"] == "轻度依赖"


def test_list_aligned_by_identity_key_not_position():
    """量表结果按 scale_code 对齐：顺序变了不算差异，新量表算 added。

    这条是比对规则的关键。按位置对齐的话，两份报告只要量表顺序不同，
    就会报出「每张量表的每一项都变了」，把真实变化淹掉。
    """
    left = _sections()
    right = _sections(
        scale_results=[
            {"scale_code": "B.2", "total": 10.0, "level": "正常"},
            {"scale_code": "B.1", "total": 45.0, "level": "中度依赖"},
            {"scale_code": "B.3", "total": 5.0, "level": "正常"},
        ]
    )
    result = diff_sections(left, right)
    assert result["changed"] is True
    paths = {item["path"]: item["kind"] for item in result["sections"][2]["changes"]}
    assert paths == {"scale_results[B.3]": "added"}
    assert result["summary"] == {"added": 1, "removed": 0, "changed": 0}


def test_list_item_removed_reports_removed():
    left = _sections()
    right = _sections(
        scale_results=[{"scale_code": "B.1", "total": 45.0, "level": "中度依赖"}]
    )
    result = diff_sections(left, right)
    changes = {item["path"]: item["kind"] for item in result["sections"][2]["changes"]}
    assert changes == {"scale_results[B.2]": "removed"}
    assert result["summary"]["removed"] == 1


def test_position_aligned_when_no_identity_key():
    """列表项没有身份键时退回按位置对齐。"""
    left = _sections(mdt_opinions=[{"text": "第一版意见"}])
    right = _sections(mdt_opinions=[{"text": "第二版意见"}, {"text": "新增意见"}])
    result = diff_sections(left, right)
    section = next(item for item in result["sections"] if item["key"] == "mdt_opinions")
    paths = {item["path"]: item["kind"] for item in section["changes"]}
    assert paths["mdt_opinions[0].text"] == "changed"
    assert paths["mdt_opinions[1]"] == "added"


def test_volatile_fields_excluded_by_default():
    """生成时刻与报告编号每份必然不同，默认不算差异。

    算进去的话，任何两份报告对比都会显示「基本信息变了」，
    真正重要的量表变化反而被淹没。
    """
    left = _sections()
    right = _sections(
        basic={
            "patient_id": 2,
            "name": "张桂芳",
            "age": 78,
            "assessment_time": "2026-12-11 15:30",
            "report_code": "CGA-20261211-0007",
            "report_version": "v2.0",
        }
    )
    result = diff_sections(left, right)
    assert result["changed"] is False
    assert result["changed_sections"] == []


def test_volatile_fields_included_on_request():
    left = _sections()
    right = _sections(
        basic={
            "patient_id": 2,
            "name": "张桂芳",
            "age": 78,
            "assessment_time": "2026-12-11 15:30",
            "report_code": "CGA-20261211-0007",
            "report_version": "v2.0",
        }
    )
    result = diff_sections(left, right, include_volatile=True)
    assert result["changed"] is True
    assert result["changed_sections"] == ["basic"]
    section = next(item for item in result["sections"] if item["key"] == "basic")
    paths = {item["path"] for item in section["changes"]}
    assert "basic.assessment_time" in paths
    assert "basic.report_code" in paths


def test_real_change_in_volatile_section_still_reported():
    """排除生成时刻不等于整章放过：同一章里的真实变化必须报出来。"""
    left = _sections()
    right = _sections(
        basic={
            "patient_id": 2,
            "name": "张桂芳",
            "age": 79,
            "assessment_time": "2026-12-11 15:30",
        }
    )
    result = diff_sections(left, right)
    assert result["changed_sections"] == ["basic"]
    section = next(item for item in result["sections"] if item["key"] == "basic")
    assert [item["path"] for item in section["changes"]] == ["basic.age"]


def test_section_only_on_one_side():
    left = _sections()
    right = _sections(disease_match={"candidates": [{"disease_code": "I21", "match_score": 75.0}]})
    result = diff_sections(left, right)
    section = next(item for item in result["sections"] if item["key"] == "disease_match")
    assert section["status"] == "added"
    assert section["changes"][0]["kind"] == "added"
    assert "disease_match" in result["changed_sections"]


def test_unknown_section_not_dropped():
    """模板新增章节时不能被丢掉，按出现顺序补在末尾。"""
    left = _sections(new_block={"value": 1})
    right = _sections(new_block={"value": 2})
    result = diff_sections(left, right)
    section = next(item for item in result["sections"] if item["key"] == "new_block")
    assert section["status"] == "changed"
    assert section["changes"][0]["path"] == "new_block.value"


def test_section_order_follows_report_template():
    result = diff_sections(_sections(), _sections())
    keys = [item["key"] for item in result["sections"]]
    # 与 professional_v1.json 的 toc 顺序一致
    assert keys.index("basic") < keys.index("history") < keys.index("scale_results")
    assert keys.index("scale_results") < keys.index("positive_list") < keys.index("mdt_opinions")


def test_duplicate_identity_key_falls_back_to_position():
    """身份键重复时必须退回位置对齐，不能静默丢数据。

    审核时发现：按键对齐用 dict 装，两条同为 B.1 的记录只剩后一条，
    丢掉的差异会让人以为「这一项没变」。宁可多报，也不能少报。
    当前报告数据不会产生重复键（`_latest_scores` 按 scale_code 去重），
    但接口对外，模板一改就可能踩到。
    """
    left = _sections(
        scale_results=[
            {"scale_code": "B.1", "total": 45.0},
            {"scale_code": "B.1", "total": 50.0},
        ]
    )
    right = _sections(scale_results=[{"scale_code": "B.1", "total": 60.0}])
    result = diff_sections(left, right)
    paths = {item["path"]: item["kind"] for item in result["sections"][2]["changes"]}
    # 按位置对齐：第 0 项变了，第 1 项没了——两条都要报出来
    assert paths["scale_results[0].total"] == "changed"
    assert paths["scale_results[1]"] == "removed"
    assert result["summary"]["removed"] == 1


def test_bool_and_number_not_confused():
    """`0` 与 `False` 语义不同，不能因为 `0 == False` 就当成没变。

    报告里 `total` 是数值、`abnormal` 是布尔，类型不同就是变了。
    """
    assert diff_sections({"x": 0}, {"x": False})["changed"] is True
    assert diff_sections({"x": 1}, {"x": True})["changed"] is True
    # 同类型同值仍然不算变化
    assert diff_sections({"x": 0}, {"x": 0})["changed"] is False
    assert diff_sections({"x": True}, {"x": True})["changed"] is False


def test_none_sections_treated_as_empty():
    result = diff_sections(None, _sections())
    assert result["changed"] is True
    assert "basic" in result["changed_sections"]


# ---------------------------------------------------------------------------
# 接口层
# ---------------------------------------------------------------------------


def _login(username: str, password: str) -> dict:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _make_patient(headers: dict, name: str) -> int:
    created = client.post(
        "/api/v1/patients",
        headers=headers,
        json={"name": name, "gender": "女", "birth_date": "1946-03-01", "phone": "13700000000"},
    )
    assert created.status_code == 200, created.text
    return created.json()["data"]["id"]


def _make_report(headers: dict, patient_id: int) -> dict:
    response = client.post("/api/v1/reports", headers=headers, json={"patient_id": patient_id})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_diff_endpoint_returns_no_change_for_two_fresh_reports():
    """同一患者连续生成两份报告，除生成时刻外内容一致。"""
    token = _login("nurse", "nurse12345")["token"]
    headers = _auth(token)
    patient_id = _make_patient(headers, "差异测试老人")
    first = _make_report(headers, patient_id)
    second = _make_report(headers, patient_id)

    response = client.get(
        f"/api/v1/reports/{first['id']}/diff/{second['id']}", headers=headers
    )
    assert response.status_code == 200, response.text
    body = response.json()["data"]
    assert body["changed"] is False
    assert body["base"]["id"] == first["id"]
    assert body["other"]["id"] == second["id"]
    assert body["base"]["version"] == first["version"]
    assert body["other"]["version"] == second["version"]
    assert body["sections"], "必须按章节给出结果，不能只给一个布尔值"


def test_diff_endpoint_reports_real_change_after_new_scale():
    """中间补做一张量表后，差异必须落在量表与阳性清单上。"""
    token = _login("nurse", "nurse12345")["token"]
    headers = _auth(token)
    patient_id = _make_patient(headers, "差异测试老人二")
    first = _make_report(headers, patient_id)

    scales = client.get("/api/v1/scales", headers=headers).json()["data"]
    ready = [item for item in scales if item.get("item_count", 0) > 0]
    assert ready, "题库中应至少有一张量表含条目"
    detail = client.get(f"/api/v1/scales/{ready[0]['code']}", headers=headers).json()["data"]
    questions = [q for section in detail["sections"] for q in section["questions"]]

    session = client.post(
        "/api/v1/assessments",
        headers=headers,
        json={"patient_id": patient_id, "scale_code": ready[0]["code"], "mode": "staff"},
    ).json()["data"]
    for question in questions:
        value = question["options"][0]["value"] if question.get("input_type") in {"single", "multi"} else 1
        client.post(
            f"/api/v1/assessments/{session['id']}/answers",
            headers=headers,
            json={"question_code": question["code"], "value": value, "answered_by": "测试护士"},
        )
    client.post(f"/api/v1/assessments/{session['id']}/finish", headers=headers)

    second = _make_report(headers, patient_id)
    response = client.get(
        f"/api/v1/reports/{first['id']}/diff/{second['id']}", headers=headers
    )
    assert response.status_code == 200, response.text
    body = response.json()["data"]
    assert body["changed"] is True
    assert "scale_results" in body["changed_sections"]
    section = next(item for item in body["sections"] if item["key"] == "scale_results")
    assert any(item["kind"] == "added" for item in section["changes"])

    # basic 确实会变（scale_count、量表版本集、近期会话都是真实变化），
    # 但生成时刻与报告编号这类每份必然不同的字段不能出现在差异里。
    basic = next(item for item in body["sections"] if item["key"] == "basic")
    paths = {item["path"] for item in basic["changes"]}
    assert "basic.scale_count" in paths, "补做量表后量表计数必须体现为差异"
    assert not (paths & VOLATILE_PATHS), f"生成时刻类字段不应算差异：{paths & VOLATILE_PATHS}"


def test_diff_endpoint_rejects_cross_patient():
    token = _login("nurse", "nurse12345")["token"]
    headers = _auth(token)
    one = _make_report(headers, _make_patient(headers, "跨患者甲"))
    two = _make_report(headers, _make_patient(headers, "跨患者乙"))
    response = client.get(f"/api/v1/reports/{one['id']}/diff/{two['id']}", headers=headers)
    assert response.status_code == 400
    assert "同一患者" in response.json()["message"]


def test_diff_endpoint_404_when_report_missing():
    token = _login("nurse", "nurse12345")["token"]
    headers = _auth(token)
    report = _make_report(headers, _make_patient(headers, "缺报告老人"))
    assert client.get(f"/api/v1/reports/{report['id']}/diff/999999", headers=headers).status_code == 404
    assert client.get(f"/api/v1/reports/999999/diff/{report['id']}", headers=headers).status_code == 404


def test_diff_endpoint_checks_access_on_both_reports():
    """对照报告也必须过越权校验，只校验基准会被绕过。"""
    nurse = _login("nurse", "nurse12345")
    elder = _login("elder", "elder12345")
    nurse_headers = _auth(nurse["token"])
    elder_headers = _auth(elder["token"])

    own_id = elder["user"]["patient_id"]
    other_id = _make_patient(nurse_headers, "他人患者")
    own_report = _make_report(nurse_headers, own_id)
    other_report = _make_report(nurse_headers, other_id)

    # 基准是本人的、对照是别人的 → 必须拒
    response = client.get(
        f"/api/v1/reports/{own_report['id']}/diff/{other_report['id']}", headers=elder_headers
    )
    assert response.status_code == 403


def test_diff_endpoint_is_read_only_and_writes_audit():
    token = _login("nurse", "nurse12345")["token"]
    headers = _auth(token)
    patient_id = _make_patient(headers, "只读测试老人")
    first = _make_report(headers, patient_id)
    second = _make_report(headers, patient_id)

    before = client.get(f"/api/v1/reports/{first['id']}", headers=headers).json()["data"]
    client.get(f"/api/v1/reports/{first['id']}/diff/{second['id']}", headers=headers)
    after = client.get(f"/api/v1/reports/{first['id']}", headers=headers).json()["data"]
    assert before["sections"] == after["sections"], "比对不得改动报告内容"
    assert before["locked"] == after["locked"], "比对不得改动锁状态"

    logs = client.get("/api/v1/admin/audit-logs", headers=headers)
    if logs.status_code == 200:
        rows = logs.json()["data"]
        rows = rows if isinstance(rows, list) else rows.get("items", [])
        assert any(
            item.get("action") == "diff" and str(item.get("target_id")) == str(first["id"])
            for item in rows
        ), "比对要留审计，便于回答谁在什么时候对比过哪两份"


def test_diff_endpoint_requires_auth():
    assert client.get("/api/v1/reports/1/diff/2").status_code == 401
