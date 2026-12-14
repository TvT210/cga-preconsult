"""模型运行可观测：把 `model_runs` 表里的调用记录汇总成健康度指标（B-7）。

## 为什么需要它

`model_runs` 表在三个地方写入：`services/ai_review.py`（匹配复核）一处、
`services/dialogue.py`（预问诊对话、周期评估）两处。**写入方一直都在，但没有一处读它**——
数据在涨，没人看。计划表里 B-7「模型可观测」要的就是这个：推理模型可能空回复，
降级了必须看得见，而不是等老人说「它老让我再说一遍」才发现。

## 汇总什么

按 `task` 分组，每组给四个维度：

- **调用量**：`total`（总次数）、`error_count`（模型异常次数）。
- **空回复率**：`empty_reply_count / total`。模型返回空串或只有空白也算空回复。
- **降级率**：`degraded_count / total`。降级 = 这次调用没拿到模型自己的结论，
  走了兜底逻辑（对话的回退话术、复核的「无 AI 意见」）。
- **耗时分位**：`p50_ms` / `p95_ms` / `max_ms`。用最近插入的那批样本算，避免历史慢调用
  把当前配置的表现掩盖掉。

## 三个刻意的取舍

1. **不返回快照内容**。`input_snapshot` / `output_snapshot` 里是老人的原话、症状证据、
   模型给的意见，属患者数据。这个接口只给聚合数字，不给原文——想看某一次调用到底
   发生了什么，去查对应的业务表（`match_ai_reviews` / `dialogue_turns`）。
2. **分位数样本有上限**（`SAMPLE_LIMIT`）。`model_runs` 只增不减，跑久了全表扫分位会
   越来越慢。取最近 N 条算，并在结果里用 `latency_sample_size` 说明样本量，
   免得读的人把「样本内的 P95」当成「全量的 P95」。
3. **降级与空回复分开算，不合并成一个「失败率」**。两者处置不同：空回复要调提示词或换模型，
   降级是设计内的兜底（网络抖动、鉴权失败都走这条路），混成一个数会把「模型质量问题」
   和「基础设施问题」搅在一起。

## 降级怎么判

三处写入的快照形态不一样，所以认两种标记：

- `output_snapshot` 里有非空的 `model_error` 或 `interrupted`（对话与周期评估走这条）；
- `output_snapshot.notice` 里含「AI 复核未完成」——这是 `ai_review.py` 降级分支写下的标记。

判定依据写在 `DEGRADED_KEYS` 与 `DEGRADED_NOTICE_MARK` 里，**不按 `task` 名分支**：
任务名是写入方自己填的字符串，改一个字（或新增一个任务）就会让判定静默失效，
而症状是「降级率永远为 0」——这种失效没人会发现。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import ModelRun

# 分位数样本上限：只取最近这么多次调用，避免全表扫描
SAMPLE_LIMIT = 500

# `output_snapshot` 里出现这些键即视为降级（对话与周期评估）
DEGRADED_KEYS = ("model_error", "interrupted")

# 复核降级时 `notice` 里会带上这段文字（见 services/ai_review.py）
DEGRADED_NOTICE_MARK = "AI 复核未完成"

# 任务类型的中文名，前端直接展示
TASK_LABELS = {
    "dialogue": "预问诊对话",
    "match_ai_review": "匹配 AI 复核",
    "periodic_assessment": "周期补充评估",
}


def _label(task: str) -> str:
    return TASK_LABELS.get(task, task or "未标注任务")


def _is_degraded(task: str, snapshot: Any) -> bool:
    """这一次调用是否走了兜底逻辑（没拿到模型自己的结论）。"""
    if not isinstance(snapshot, dict):
        return False
    if any(key in snapshot and snapshot[key] for key in DEGRADED_KEYS):
        return True
    notice = snapshot.get("notice")
    return isinstance(notice, str) and DEGRADED_NOTICE_MARK in notice


def _is_empty_reply(task: str, snapshot: Any) -> bool:
    """模型是否返回了空内容。

    只看 `reply` 与 `raw_output` 这两个承载模型输出的字段，不看整个快照——
    快照里其他字段为空（`rerank: []`、`follow_ups: []`）不代表模型没说话。
    """
    if not isinstance(snapshot, dict):
        return False
    for key in ("reply", "raw_output"):
        if key in snapshot:
            value = snapshot[key]
            if value is None:
                continue
            if not str(value).strip():
                return True
    return False


def _percentile(sorted_values: list[int], ratio: float) -> int:
    """最近秩法取分位：样本量小时比线性插值更好懂——给的就是某个真实样本的耗时。"""
    if not sorted_values:
        return 0
    index = int(round(ratio * (len(sorted_values) - 1)))
    return sorted_values[max(0, min(index, len(sorted_values) - 1))]


def _ratio(numerator: int, denominator: int) -> float | None:
    if not denominator:
        return None
    return round(numerator / denominator, 4)


def summarize(db: Session, *, limit: int = SAMPLE_LIMIT) -> dict[str, Any]:
    """汇总模型调用健康度。

    :param limit: 每个任务参与统计的最近调用条数上限。`None` 视为取默认值；
        0 与负数钳到 1；超过 `SAMPLE_LIMIT` 钳到 `SAMPLE_LIMIT`。
    """
    if limit is None:
        limit = SAMPLE_LIMIT
    try:
        capped = max(1, min(int(limit), SAMPLE_LIMIT))
    except (TypeError, ValueError):
        capped = SAMPLE_LIMIT

    tasks = [row[0] for row in db.query(ModelRun.task).distinct().order_by(ModelRun.task).all()]

    groups: list[dict[str, Any]] = []
    grand_total = 0
    grand_error = 0
    grand_empty = 0
    grand_degraded = 0

    for task in tasks:
        rows = (
            db.query(ModelRun)
            .filter(ModelRun.task == task)
            .order_by(ModelRun.id.desc())
            .limit(capped)
            .all()
        )
        if not rows:
            continue

        total = len(rows)
        error_count = 0
        empty_count = 0
        degraded_count = 0
        latencies: list[int] = []
        by_model: dict[str, int] = {}
        by_prompt: dict[str, int] = {}

        for row in rows:
            snapshot = row.output_snapshot if isinstance(row.output_snapshot, dict) else {}
            if _is_degraded(task, snapshot):
                degraded_count += 1
                # `model_error` 才算模型异常；`interrupted` 是老人自己关掉的，不算故障
                if snapshot.get("model_error"):
                    error_count += 1
            if _is_empty_reply(task, snapshot):
                empty_count += 1
            if row.latency_ms:
                latencies.append(int(row.latency_ms))
            by_model[row.model or "未记录"] = by_model.get(row.model or "未记录", 0) + 1
            by_prompt[row.prompt_version or "未记录"] = (
                by_prompt.get(row.prompt_version or "未记录", 0) + 1
            )

        latencies.sort()
        groups.append(
            {
                "task": task,
                "label": _label(task),
                "total": total,
                "latency_sample_size": len(latencies),
                "error_count": error_count,
                "empty_reply_count": empty_count,
                "empty_reply_rate": _ratio(empty_count, total),
                "degraded_count": degraded_count,
                "degraded_rate": _ratio(degraded_count, total),
                "p50_ms": _percentile(latencies, 0.5),
                "p95_ms": _percentile(latencies, 0.95),
                "max_ms": latencies[-1] if latencies else 0,
                "by_model": dict(sorted(by_model.items())),
                "by_prompt_version": dict(sorted(by_prompt.items())),
                "latest_at": max(
                    (row.created_at for row in rows if row.created_at is not None),
                    default=None,
                ),
            }
        )

        grand_total += total
        grand_error += error_count
        grand_empty += empty_count
        grand_degraded += degraded_count

    for group in groups:
        latest = group.pop("latest_at", None)
        group["latest_at"] = latest.isoformat() if isinstance(latest, dt.datetime) else ""

    return {
        "tasks": groups,
        "overall": {
            "total": grand_total,
            "error_count": grand_error,
            "empty_reply_count": grand_empty,
            "empty_reply_rate": _ratio(grand_empty, grand_total),
            "degraded_count": grand_degraded,
            "degraded_rate": _ratio(grand_degraded, grand_total),
        },
        "sample_limit": capped,
        "note": (
            "只给聚合数字，不含调用快照——快照里是老人原话与症状证据，属患者数据。"
            "耗时与各比率按每个任务最近 sample_limit 次调用统计，"
            "降级与空回复分开计：前者是设计内的兜底，后者是模型质量问题。"
        ),
        "generated_at": dt.datetime.now().isoformat(),
    }
