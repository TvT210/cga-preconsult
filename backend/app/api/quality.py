"""采集质量校验接口：一次评估「答得靠不靠得住」。

- `GET /assessments/{session_id}/quality` 质量画像（等级、提示项、节奏指标）

与 `GET /admin/quality-metrics` 的区别需要说清，两者不是一件事：
- `quality-metrics` 是**组织级**质控看板（完成率、复核率、匹配效果），B 线，管理员看；
- 本接口是**单份问卷**的采集质量，A 线的采集侧，填卷的老人与复核者看。

本接口只读：不写库、不改总分、不改状态，也不阻止任何流程。
"""

from __future__ import annotations

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from app.api import new_router
from app.core.deps import ensure_patient_access, get_current_user
from app.db.base import get_db
from app.db.models import AssessmentScore, AssessmentSession, User
from app.services.answers import answer_records, answer_traces
from app.services.collection_quality import (
    ANSWERED,
    SKIPPED,
    UNANSWERED,
    Sample,
    option_label,
    review,
)
from app.services.scales_store import get_scale
from app.services.scoring import question_applies

router = new_router()


def _samples(db: Session, session: AssessmentSession) -> list[Sample]:
    """按问卷顺序把「本次路径上应该答的题」整理成质量校验的输入。

    分支不适用的题直接剔除：B.15 未插管时的通气项、B.18 初筛全阴时的终筛项，
    本来就不该答，算成缺项会让每份正常问卷都挂着「有题目没有填」。
    这与证据包不同——证据包要如实列出所有缺口，质量校验只关心路径内的题。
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
                )
            )
    return samples


@router.get("/assessments/{session_id}/quality")
def assessment_quality(
    session_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    session = db.get(AssessmentSession, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="评估任务不存在")
    ensure_patient_access(user, session.patient_id)

    result = review(_samples(db, session))

    score = db.query(AssessmentScore).filter(AssessmentScore.session_id == session.id).first()
    result["session"] = {
        "id": session.id,
        "patient_id": session.patient_id,
        "scale_code": session.scale_code,
        "scale_name": (get_scale(db, session.scale_code) or {}).get("name") or session.scale_code,
        "status": session.status,
        "responder": session.responder or "self",
    }
    # 质量等级与判读等级分开给：前者说「这份问卷可不可信」，后者说「这个人怎么样」。
    # 合在一起看容易被当成「质量差 = 病情轻」。
    result["score"] = (
        {
            "total": score.total,
            "level": score.level,
            "needs_manual_review": score.needs_manual_review,
        }
        if score is not None
        else None
    )
    return result
