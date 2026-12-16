"""逐题作答的统一读取。

原本这段映射写在 `app/api/assessments.py` 里，采集质量校验也要用同一套口径：
`skipped` 与「有值」算不算已答、旧数据的 `answer_source` 为空时按什么推断。
两处各写一份迟早会漂移，所以收到服务层，接口只负责取用。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.db.models import AssessmentAnswer, AssessmentSession
from app.services.collection_quality import (
    ANSWERED,
    SKIPPED,
    UNANSWERED,
    Sample,
    option_label,
)
from app.services.scales_store import get_scale
from app.services.scoring import AnswerRecord, question_applies

RESPONDER_SELF = "self"
RESPONDER_PROXY = "proxy"
RESPONDER_STAFF = "staff"


def answer_rows(db: Session, session_id: int) -> list[AssessmentAnswer]:
    """按题码索引的一次评估原始作答行。"""
    return db.query(AssessmentAnswer).filter(AssessmentAnswer.session_id == session_id).all()


def answer_records(db: Session, session_id: int) -> dict[str, AnswerRecord]:
    records: dict[str, AnswerRecord] = {}
    for row in answer_rows(db, session_id):
        records[row.question_code] = AnswerRecord(
            value=row.value,
            score=row.score,
            measured=row.measured,
            skipped=row.skipped,
            skip_reason=row.skip_reason,
            proxy_flag=row.proxy_flag,
            answered_by=row.answered_by,
            # 旧数据的 answer_source 为空：有 proxy_flag 视为代答，否则视为本人
            answer_source=(row.answer_source or "")
            or (RESPONDER_PROXY if row.proxy_flag else RESPONDER_SELF),
            # 复核页要看「这一题答了多久」，与质量校验用同一个数
            duration_ms=row.duration_ms,
            speaking_ms=row.speaking_ms,
            hidden_ms=row.hidden_ms,
        )
    return records


@dataclass(frozen=True)
class AnswerTrace:
    """一题的「谁、什么时候、答了什么」，只保留质量校验要用的部分。"""

    value: str
    skipped: bool
    answered_at: dt.datetime | None
    answer_source: str
    # 单题停留时长（毫秒）；本列上线前的数据为 None，表示「没测到」。
    duration_ms: int | None = None


def answer_traces(db: Session, session_id: int) -> dict[str, AnswerTrace]:
    traces: dict[str, AnswerTrace] = {}
    for row in answer_rows(db, session_id):
        traces[row.question_code] = AnswerTrace(
            value=row.value,
            skipped=row.skipped,
            answered_at=row.answered_at,
            answer_source=(row.answer_source or "")
            or (RESPONDER_PROXY if row.proxy_flag else RESPONDER_SELF),
            duration_ms=row.duration_ms,
        )
    return traces


def quality_samples(db: Session, session: AssessmentSession) -> list[Sample]:
    """按问卷顺序，把「本次路径上应该答的题」整理成质量校验的输入。

    分支不适用的题直接剔除：B.15 未插管时的通气项、B.18 初筛全阴时的终筛项，
    本来就不该答，算成缺项会让每份正常问卷都挂着「有题目没有填」。
    这与证据包不同——证据包要如实列出所有缺口，质量校验只关心路径内的题。

    放在服务层而不是接口里，是因为校准脚本也要按同一口径取样本：
    两边各写一份，「平均每题几秒」迟早会对不上。
    """
    scale = get_scale(db, session.scale_code) or {}
    records = answer_records(db, session.id)
    traces = answer_traces(db, session.id)

    samples: list[Sample] = []
    for section in scale.get("sections", []):
        for question in section.get("questions", []):
            code = str(question.get("code") or "")
            if not code:
                continue
            if not question_applies(question, records):
                continue

            trace = traces.get(code)
            if trace is None:
                status = UNANSWERED
            elif trace.skipped:
                status = SKIPPED
            else:
                status = ANSWERED

            options = question.get("options") or []
            samples.append(
                Sample(
                    code=code,
                    label=option_label(options, trace.value) if status == ANSWERED else "",
                    status=status,
                    answered_at=trace.answered_at if trace is not None else None,
                    source=trace.answer_source if trace is not None else "self",
                    # 连点检查只对「选一个」的题成立；多选题的 value 是逗号串，
                    # 实测题（number）根本没有选项。
                    selectable=question.get("input_type") == "single" and bool(options),
                    duration_ms=trace.duration_ms if trace is not None else None,
                )
            )
    return samples
