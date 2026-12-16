"""采集质量校验接口：一次评估「答得靠不靠得住」。

- `GET /assessments/{session_id}/quality` 质量画像（等级、提示项、节奏指标）

与 `GET /admin/quality-metrics` 的区别需要说清，两者不是一件事：
- `quality-metrics` 是**组织级**质控看板（完成率、复核率、匹配效果），B 线，管理员看；
- 本接口是**单份问卷**的采集质量，A 线的采集侧，填卷的老人与复核者看。

本接口只读：不写库、不改总分、不改状态，也不阻止任何流程。

阈值的来源（A-12）：`CGA_QUALITY_*` 环境变量 > `config.yaml` > 代码默认值，
结果里用 `thresholds.source` 说明用的是哪一档。

按量表分档（A-16）：`config.yaml` 的 `quality_scale_overrides` 可以按量表 code
只覆盖要改的字段，命中时 `thresholds.source=scale`，`scale_code` 与 `overridden`
说明分档来自哪张量表、改了哪几个字段。
"""

from __future__ import annotations

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from app.api import new_router
from app.core.config import settings
from app.core.deps import ensure_patient_access, get_current_user
from app.db.base import get_db
from app.db.models import AssessmentScore, AssessmentSession, User
from app.services.answers import quality_samples
from app.services.collection_quality import review, thresholds_from_settings
from app.services.scales_store import get_scale

router = new_router()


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

    # 还没答完时，没轮到的题不是「漏填」：不计入缺项，只在 metrics.pending 里体现。
    # 阈值按量表装配（A-16）：该量表在配置里分档了就用分档值，否则沿用全局。
    result = review(
        quality_samples(db, session),
        thresholds=thresholds_from_settings(settings, session.scale_code),
        count_pending_as_missing=session.status != "in_progress",
    )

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
