"""模型运行可观测（`GET /admin/model-runs`，B-7）。

分两层测：
- **纯函数层**（`services.model_runs`）：汇总规则本身，直接往 `model_runs` 插记录再调
  `summarize`，不经过接口。
- **接口层**：角色越权、只读性、走审计、不泄露快照。

纯函数层的用例是这一组的核心——汇总最容易错的是「什么算空回复」「什么算降级」：
把 `rerank: []` 当成空回复，会把「模型正常说话但没重排」误报成模型故障；
把 `interrupted`（老人自己关掉页面）算成模型异常，会让故障率虚高。
这两处错了接口层测不出来。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.db.base import SessionLocal
from app.db.models import ModelRun
from app.main import app
from app.services.model_runs import SAMPLE_LIMIT, summarize

client = TestClient(app)

TASK = "test_task_观测"

# 哨兵字符串必须不可能出现在汇总结果的任何固定文案里（note 说明里就有「老人原话」四个字），
# 否则测的是「说明文字里有没有这个词」，不是「快照有没有泄露」。
SENTINEL_INPUT = "ZZSENTINEL_INPUT_7f3a"
SENTINEL_OUTPUT = "ZZSENTINEL_OUTPUT_9c1e"


def _clear() -> None:
    db = SessionLocal()
    try:
        db.query(ModelRun).filter(ModelRun.task == TASK).delete()
        db.commit()
    finally:
        db.close()


def _summarize(**kwargs) -> dict:
    """调 summarize 并确保会话关闭。

    直接写 `summarize(SessionLocal())` 会泄漏连接——本文件调用它二十多次，
    跑全量时会把连接池（5 + 溢出 10）耗尽，报 QueuePool timeout。
    """
    db = SessionLocal()
    try:
        return summarize(db, **kwargs)
    finally:
        db.close()


def _add(
    *,
    task: str = TASK,
    model: str = "mock-v1",
    prompt_version: str = "0.1.0",
    latency_ms: int = 1000,
    output: dict | None = None,
) -> None:
    db = SessionLocal()
    try:
        db.add(
            ModelRun(
                task=task,
                model=model,
                prompt_version=prompt_version,
                latency_ms=latency_ms,
                input_snapshot={"user_text": SENTINEL_INPUT},
                output_snapshot=output if output is not None else {"reply": "正常回复"},
            )
        )
        db.commit()
    finally:
        db.close()


def _group(result: dict, task: str = TASK) -> dict:
    for item in result["tasks"]:
        if item["task"] == task:
            return item
    raise AssertionError(f"任务 {task} 没出现在汇总里")


# ---------------------------------------------------------------------------
# 纯函数层：汇总规则
# ---------------------------------------------------------------------------


def test_normal_runs_report_zero_empty_and_degraded():
    _clear()
    for _ in range(3):
        _add(output={"reply": "正常回复"})
    group = _group(_summarize())

    assert group["total"] == 3
    assert group["empty_reply_count"] == 0
    assert group["degraded_count"] == 0
    assert group["error_count"] == 0
    assert group["empty_reply_rate"] == 0.0
    assert group["degraded_rate"] == 0.0
    assert group["latency_sample_size"] == 3


def test_empty_reply_counted_when_reply_is_blank():
    """模型返回空串或只有空白都算空回复——这是 B-7 要盯的首要问题。"""
    _clear()
    _add(output={"reply": "正常回复"})
    _add(output={"reply": ""})
    _add(output={"reply": "   \n  "})
    group = _group(_summarize())

    assert group["total"] == 3
    assert group["empty_reply_count"] == 2
    assert group["empty_reply_rate"] == round(2 / 3, 4)
    # 空回复不是降级：模型说话了，只是内容为空
    assert group["degraded_count"] == 0


def test_empty_list_fields_are_not_empty_reply():
    """`rerank: []`、`follow_ups: []` 是模型正常输出的一部分，不算空回复。

    复核任务返回的快照里这两个字段常年为空数组，若按「整个快照没内容」判断，
    会把所有正常复核都报成空回复。
    """
    _clear()
    _add(
        task=TASK,
        output={"rerank": [], "follow_ups": [], "explanations": {}, "raw_output": '{"rerank":[]}'},
    )
    group = _group(_summarize())
    assert group["empty_reply_count"] == 0, "列表字段为空不代表模型没说话"


def test_degraded_counted_by_model_error():
    _clear()
    _add(output={"reply": "正常回复"})
    _add(output={"reply": "兜底话术", "model_error": "TimeoutError: timed out"})
    group = _group(_summarize())

    assert group["degraded_count"] == 1
    assert group["error_count"] == 1
    assert group["degraded_rate"] == 0.5


def test_interrupted_is_degraded_but_not_error():
    """老人中途关掉页面：走了兜底，但模型本身没故障。

    混进 error_count 会让故障率虚高——运维看到 30% 故障率去查模型，
    实际是老人嫌慢自己关了页面。
    """
    _clear()
    _add(output={"reply": "说到一半", "interrupted": True})
    group = _group(_summarize())

    assert group["degraded_count"] == 1
    assert group["error_count"] == 0, "interrupted 不该算模型故障"


def test_match_review_degraded_by_notice_mark():
    """复核降级不带 `model_error`，只在 notice 里留标记。"""
    _clear()
    task = "match_ai_review_观测"
    db = SessionLocal()
    try:
        db.query(ModelRun).filter(ModelRun.task == task).delete()
        db.add(
            ModelRun(
                task=task,
                model="mock",
                prompt_version="0.1.0",
                latency_ms=10,
                output_snapshot={
                    "rerank": [],
                    "notice": "AI 复核意见仅供参考，不构成诊断，请以医师判断为准。（AI 复核未完成：TimeoutError）",
                },
            )
        )
        db.commit()
    finally:
        db.close()

    group = _group(_summarize(), task)
    assert group["degraded_count"] == 1
    # 正常免责声明里没有这段标记，不该被误判
    db = SessionLocal()
    try:
        db.query(ModelRun).filter(ModelRun.task == task).delete()
        db.add(
            ModelRun(
                task=task,
                model="mock",
                prompt_version="0.1.0",
                latency_ms=10,
                output_snapshot={"notice": "AI 复核意见仅供参考，不构成诊断，请以医师判断为准。"},
            )
        )
        db.commit()
    finally:
        db.close()

    group = _group(_summarize(), task)
    assert group["degraded_count"] == 0, "正常免责声明不该算降级"


def test_latency_percentiles_use_real_samples():
    _clear()
    for value in (100, 200, 300, 400, 5000):
        _add(latency_ms=value)
    group = _group(_summarize())

    assert group["latency_sample_size"] == 5
    assert group["p50_ms"] == 300
    assert group["p95_ms"] == 5000
    assert group["max_ms"] == 5000


def test_zero_latency_excluded_from_percentiles():
    """降级调用的 latency 记为 0（没真正调模型），不该拉低分位数。"""
    _clear()
    _add(latency_ms=1000)
    _add(latency_ms=2000)
    _add(latency_ms=0, output={"reply": "兜底", "model_error": "TimeoutError"})
    group = _group(_summarize())

    assert group["total"] == 3
    assert group["latency_sample_size"] == 2
    assert group["p50_ms"] == 1000, "0 耗时不该参与分位计算"


def test_grouped_by_model_and_prompt_version():
    _clear()
    _add(model="mock-v1", prompt_version="0.1.0")
    _add(model="mock-v1", prompt_version="0.1.0")
    _add(model="mock-v2", prompt_version="0.2.0")
    group = _group(_summarize())

    assert group["by_model"] == {"mock-v1": 2, "mock-v2": 1}
    assert group["by_prompt_version"] == {"0.1.0": 2, "0.2.0": 1}


def test_missing_model_and_prompt_labelled():
    """空字符串要有个明确的名字，不能在分组里变成看不见的空键。"""
    _clear()
    _add(model="", prompt_version="")
    group = _group(_summarize())
    assert group["by_model"] == {"未记录": 1}
    assert group["by_prompt_version"] == {"未记录": 1}


def test_limit_caps_samples_and_is_reported():
    _clear()
    for _ in range(8):
        _add(latency_ms=100)
    result = _summarize(limit=3)
    group = _group(result)

    assert group["total"] == 3
    assert result["sample_limit"] == 3


def test_limit_is_clamped_to_sample_limit():
    """调用方传一个超大的 limit 不能突破上限，否则全表扫分位会越来越慢。"""
    _clear()
    _add()
    result = _summarize(limit=10**9)
    assert result["sample_limit"] == SAMPLE_LIMIT


def test_limit_below_one_is_clamped():
    _clear()
    _add()
    result = _summarize(limit=0)
    assert result["sample_limit"] == 1
    assert _group(result)["total"] == 1


def test_non_dict_snapshot_does_not_crash():
    """快照字段是 JSON 列，历史数据可能是 None 或列表，不能抛异常。"""
    _clear()
    db = SessionLocal()
    try:
        db.add(
            ModelRun(
                task=TASK,
                model="mock",
                prompt_version="0.1.0",
                latency_ms=10,
                output_snapshot=None,
            )
        )
        db.commit()
    finally:
        db.close()

    group = _group(_summarize())
    assert group["total"] == 1
    assert group["empty_reply_count"] == 0
    assert group["degraded_count"] == 0


def test_overall_sums_across_tasks():
    _clear()
    other = "test_task_观测二"
    _add(output={"reply": "正常"})
    _add(output={"reply": "", "model_error": "TimeoutError"})
    _add(task=other, output={"reply": "正常"})

    result = _summarize()
    overall = result["overall"]
    assert overall["total"] >= 3
    assert overall["error_count"] >= 1
    assert overall["empty_reply_count"] >= 1


def test_summary_never_exposes_snapshots():
    """快照里是老人原话与症状证据，汇总结果里不能出现。"""
    _clear()
    _add(output={"reply": SENTINEL_OUTPUT})
    result = _summarize()
    blob = str(result)
    assert SENTINEL_INPUT not in blob, "input_snapshot 不该出现在汇总里"
    assert SENTINEL_OUTPUT not in blob, "output_snapshot 不该出现在汇总里"


def test_empty_table_returns_zero_tasks():
    _clear()
    result = _summarize()
    assert isinstance(result["tasks"], list)
    assert "overall" in result
    assert result["sample_limit"] == SAMPLE_LIMIT


def test_unknown_task_gets_fallback_label():
    _clear()
    _add(task="某个没登记的任务")
    result = _summarize()
    for item in result["tasks"]:
        if item["task"] == "某个没登记的任务":
            assert item["label"] == "某个没登记的任务"
            return
    raise AssertionError("未知任务没出现在汇总里")


# ---------------------------------------------------------------------------
# 接口层
# ---------------------------------------------------------------------------


def _login(username: str, password: str) -> dict:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_endpoint_returns_aggregates():
    _clear()
    _add(output={"reply": "正常回复"})
    headers = _auth(_login("admin", "admin12345")["token"])
    response = client.get("/api/v1/admin/model-runs", headers=headers)
    assert response.status_code == 200, response.text

    data = response.json()["data"]
    assert "tasks" in data and "overall" in data
    assert data["sample_limit"] == SAMPLE_LIMIT
    assert "generated_at" in data


def test_endpoint_never_returns_snapshots():
    _clear()
    _add(output={"reply": SENTINEL_OUTPUT})
    headers = _auth(_login("admin", "admin12345")["token"])
    body = client.get("/api/v1/admin/model-runs", headers=headers).text
    assert SENTINEL_INPUT not in body
    assert SENTINEL_OUTPUT not in body
    assert "input_snapshot" not in body
    assert "output_snapshot" not in body


def test_endpoint_rejects_non_admin():
    for username, password in (("nurse", "nurse12345"), ("doctor", "doctor12345"), ("elder", "elder12345")):
        headers = _auth(_login(username, password)["token"])
        response = client.get("/api/v1/admin/model-runs", headers=headers)
        assert response.status_code == 403, f"{username} 不该能看模型健康度"


def test_endpoint_requires_auth():
    assert client.get("/api/v1/admin/model-runs").status_code == 401


def test_endpoint_is_read_only_and_writes_audit():
    _clear()
    _add()
    headers = _auth(_login("admin", "admin12345")["token"])

    before = client.get("/api/v1/admin/model-runs", headers=headers).json()["data"]["overall"]["total"]
    client.get("/api/v1/admin/model-runs?limit=10", headers=headers)
    after = client.get("/api/v1/admin/model-runs", headers=headers).json()["data"]["overall"]["total"]
    assert before == after, "查询不得改动 model_runs"

    logs = client.get("/api/v1/admin/audit-logs?action=view", headers=headers)
    assert logs.status_code == 200
    rows = logs.json()["data"]
    rows = rows if isinstance(rows, list) else rows.get("items", [])
    assert any(
        item.get("target_type") == "model_runs" for item in rows
    ), "看过模型健康度要留审计"


def test_endpoint_limit_parameter_takes_effect():
    _clear()
    for _ in range(6):
        _add()
    headers = _auth(_login("admin", "admin12345")["token"])
    data = client.get("/api/v1/admin/model-runs?limit=2", headers=headers).json()["data"]
    assert data["sample_limit"] == 2
    assert _group(data)["total"] == 2
