"""逐题作答的统一读取。

原本这段映射写在 `app/api/assessments.py` 里，采集质量校验也要用同一套口径：
`skipped` 与「有值」算不算已答、旧数据的 `answer_source` 为空时按什么推断。
两处各写一份迟早会漂移，所以收到服务层，接口只负责取用。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.db.models import AssessmentAnswer
from app.services.scoring import AnswerRecord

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
        )
    return records


@dataclass(frozen=True)
class AnswerTrace:
    """一题的「谁、什么时候、答了什么」，只保留质量校验要用的部分。"""

    value: str
    skipped: bool
    answered_at: dt.datetime | None
    answer_source: str


def answer_traces(db: Session, session_id: int) -> dict[str, AnswerTrace]:
    traces: dict[str, AnswerTrace] = {}
    for row in answer_rows(db, session_id):
        traces[row.question_code] = AnswerTrace(
            value=row.value,
            skipped=row.skipped,
            answered_at=row.answered_at,
            answer_source=(row.answer_source or "")
            or (RESPONDER_PROXY if row.proxy_flag else RESPONDER_SELF),
        )
    return traces
