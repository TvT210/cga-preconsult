"""审计日志与质控指标。

质控指标分三类：
1. **可从业务数据直接计算**（完成率、复核率、异常检出率、待确认率、提醒响应率、误报率…）——现在就有数；
2. **需要工作流喂数据**（计分一致率靠「复核是否改分」、误报率靠「标记误报」）——随业务推进自动积累；
3. **必须有人工标注集**（匹配准确率、召回率）——在标注集建成前保持 null，不编造。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import (
    Alert,
    AssessmentScore,
    AssessmentSession,
    AssistanceRequest,
    AuditLog,
    CgaReport,
    MatchAiReview,
    MatchCandidate,
    MatchRun,
    Patient,
    User,
)


def record(
    db: Session,
    actor: User | None,
    action: str,
    target_type: str = "",
    target_id: str | int = "",
    detail: dict[str, Any] | None = None,
) -> AuditLog:
    """写审计日志（查看、修改、导出、阈值变更、发布）。"""
    entry = AuditLog(
        actor_id=actor.id if actor else None,
        actor_name=actor.full_name or actor.username if actor else "system",
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        detail=detail or {},
    )
    db.add(entry)
    return entry


def _ratio(numerator: float, denominator: float) -> float | None:
    if not denominator:
        return None
    return round(numerator / denominator, 4)


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def _elapsed_seconds(start: dt.datetime | None, end: dt.datetime | None) -> float | None:
    """两次时间的秒差；任一为空返回 None，负数按 0（时钟回拨不产生负响应时长）。"""
    if start is None or end is None:
        return None
    # SQLite 取出来是 naive，而运行期写 handled_at 用 aware UTC；统一去掉时区再相减
    if (start.tzinfo is None) != (end.tzinfo is None):
        start = start.replace(tzinfo=None)
        end = end.replace(tzinfo=None)
    return max((end - start).total_seconds(), 0.0)


def quality_metrics(db: Session) -> dict[str, Any]:
    """质控指标看板数据。"""
    scores = db.query(AssessmentScore).all()
    sessions = db.query(AssessmentSession).all()
    alerts = db.query(Alert).all()
    assistance = db.query(AssistanceRequest).all()
    runs = db.query(MatchRun).all()
    candidates = db.query(MatchCandidate).all()
    ai_reviews = db.query(MatchAiReview).all()

    # ---- 评估过程 ----
    total_scores = len(scores)
    total_sessions = len(sessions)
    finished_sessions = sum(1 for item in sessions if item.status in {"finished", "reviewed"})
    reviewed_scores = [item for item in scores if item.reviewed]
    abnormal_scores = [item for item in scores if item.abnormal]
    pending_scores = [item for item in scores if item.needs_manual_review and not item.reviewed]

    # 计分一致率：复核后分值与复核前分值不一致的样本视为「计分不一致」
    consistency_samples = [
        item for item in reviewed_scores if item.pre_review_total is not None
    ]
    changed_samples = [
        item
        for item in consistency_samples
        if abs(float(item.total) - float(item.pre_review_total or 0)) > 1e-9
        or (item.pre_review_level or "") != (item.level or "")
    ]

    # ---- 提醒闭环 ----
    handled = sum(1 for item in alerts if item.status in {"ack", "closed", "escalated"})
    escalated = sum(1 for item in alerts if item.status == "escalated")
    triggered = [item for item in alerts if item.level in {"immediate", "urgent"}]
    false_positives = [item for item in alerts if item.is_false_positive]

    # ---- 老人求助闭环（A-20）----
    # 响应率分母是全部协助请求；平均耗时只算已经处理过的，重复点处理保留首次时间，
    # 否则「多久有人到床边」会被第二次点击洗成 0。
    handled_assistance = [item for item in assistance if item.status == "handled"]
    assistance_waits = [
        seconds
        for seconds in (
            _elapsed_seconds(item.created_at, item.handled_at) for item in handled_assistance
        )
        if seconds is not None
    ]

    # ---- 匹配效果 ----
    top_scores: list[float] = []
    gaps: list[float] = []
    by_run: dict[int, list[Any]] = {}
    for candidate in candidates:
        by_run.setdefault(candidate.run_id, []).append(candidate)
    for rows in by_run.values():
        ordered = sorted(rows, key=lambda item: item.rank)
        if ordered:
            top_scores.append(float(ordered[0].match_score or 0))
            if len(ordered) > 1:
                gaps.append(round(float(ordered[0].match_score or 0) - float(ordered[1].match_score or 0), 2))
    hit_diseases = {candidate.disease_code for candidate in candidates}

    # ---- 疾病库覆盖 ----
    from app.services.disease_library import list_diseases

    library_size = len(list_diseases(db))

    # ---- 量表维度分布 ----
    scale_stats: dict[str, dict[str, int]] = {}
    for score in scores:
        bucket = scale_stats.setdefault(score.scale_code, {"total": 0, "abnormal": 0, "pending": 0})
        bucket["total"] += 1
        if score.abnormal:
            bucket["abnormal"] += 1
        if score.needs_manual_review and not score.reviewed:
            bucket["pending"] += 1

    stats = {
        "patients": db.query(Patient).count(),
        "users": db.query(User).count(),
        "assessments": total_scores,
        "abnormal_assessments": len(abnormal_scores),
        "reports": db.query(CgaReport).count(),
        "match_runs": len(runs),
        "alerts": len(alerts),
        "assistance_requests": len(assistance),
        "pending_review": len(pending_scores),
        "ai_reviews": len(ai_reviews),
    }

    return {
        # 评估过程
        "assessment_completion_rate": _ratio(finished_sessions, total_sessions),
        "review_rate": _ratio(len(reviewed_scores), total_scores),
        "abnormal_detection_rate": _ratio(len(abnormal_scores), total_scores),
        "pending_confirmation_rate": _ratio(len(pending_scores), total_scores),
        # 计分一致率（由「复核是否改分」喂养）
        "scoring_consistency": (
            _ratio(len(consistency_samples) - len(changed_samples), len(consistency_samples))
            if consistency_samples
            else None
        ),
        "scoring_consistency_samples": len(consistency_samples),
        # 提醒闭环
        "alert_response_rate": _ratio(handled, len(alerts)),
        "alert_escalation_rate": _ratio(escalated, len(alerts)),
        "high_level_alert_ratio": _ratio(len(triggered), len(alerts)),
        # 误报率（由医护「标记误报」喂养）
        "false_alert_rate": _ratio(len(false_positives), len(triggered)),
        "false_alert_samples": len(false_positives),
        # 老人一键呼叫的响应（A-20）：待处理数 + 响应率 + 平均响应耗时（秒）
        "assistance_requests": len(assistance),
        "assistance_pending_count": sum(1 for item in assistance if item.status == "pending"),
        "assistance_response_rate": _ratio(len(handled_assistance), len(assistance)),
        "assistance_response_avg_seconds": _mean(assistance_waits),
        # 匹配效果
        "match_accuracy": None,  # 需要人工标注集，暂不编造
        "match_recall": None,  # 需要人工标注集，暂不编造
        "top1_match_score_avg": _mean(top_scores),
        "top1_top2_gap_avg": _mean(gaps),
        "ai_review_coverage": _ratio(len(ai_reviews), len(runs)),
        "disease_library_coverage": _ratio(len(hit_diseases), library_size),
        "disease_library_size": library_size,
        "disease_hit_count": len(hit_diseases),
        "scale_stats": scale_stats,
        "stats": stats,
        "note": (
            "计分一致率、误报率随「复核改分」与「标记误报」自动积累；"
            "匹配准确率与召回率需要人工标注集，暂无数据故留空。"
        ),
        "generated_at": dt.datetime.now().isoformat(),
    }


QUALITY_THRESHOLD_ACTION = "quality_threshold"


def record_threshold_snapshot(db: Session, thresholds, scale_overrides: dict | None = None) -> AuditLog | None:
    """阈值快照：与上一条记录不同才写（A-14）。

    采集质量的判定标准（单题几秒算秒答、平均几秒算偏快）是可配置项，
    改一次配置，全系统的判定口径就变了；但配置本身在 `config.yaml` 或环境变量里，
    没有版本、没有时间，事后无法回答「这份报告当时是按哪套标准判的」。

    所以启动时把当前阈值写一条审计：只在**与上次不同**时写，避免每次重启都刷一条。
    这样改阈值这件事在审计列表里就有了时间点与前后值，报告里的「按 X 秒/题判定」
    也能对上当时的那一条记录。

    分档表（A-16）：传了 `scale_overrides` 就一并写进 `detail["scales"]`。
    只改分档表、全局五个数没动，同样会触发一条新记录——分档表也是判定口径的一部分。

    返回新写入的日志；未变化时返回 None。
    """
    current = thresholds.as_dict()
    if scale_overrides is not None:
        current["scales"] = scale_overrides
    last = (
        db.query(AuditLog)
        .filter(AuditLog.action == QUALITY_THRESHOLD_ACTION)
        .order_by(AuditLog.id.desc())
        .first()
    )
    if last is not None and (last.detail or {}) == current:
        return None
    entry = record(db, None, QUALITY_THRESHOLD_ACTION, "settings", "quality", current)
    db.commit()
    return entry
