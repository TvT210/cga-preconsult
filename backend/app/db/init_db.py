"""数据库初始化与种子数据。

幂等：重复执行不会重复插入。种子数据包含预置账号、21 张量表题库、疾病库、
阈值与匹配权重、提示词模板，以及一位演示患者。
"""

from __future__ import annotations

import datetime as dt
import json

from sqlalchemy.orm import Session

from app.core.config import REPO_ROOT, settings
from app.core.security import hash_password
from app.db.base import Base, SessionLocal, engine
from app.db.models import (
    AlertThreshold,
    Consent,
    DiseaseDifferential,
    DiseaseProfile,
    DiseaseSymptom,
    MatchingRule,
    Patient,
    PatientMedicalProfile,
    Preconsult,
    PromptTemplate,
    ReportTemplate,
    ScaleTemplate,
    ScaleVersion,
    TemplateApproval,
    User,
)
from app.services.disease_library import load_disease_file
from app.services.matching import WEIGHT_SPECS, base_weight
from app.services.scales_store import load_scale_files


def _config_weights() -> dict[str, float]:
    """把 settings 上与权重同义的字段收成字典，交给 `base_weight` 决定基准值。

    口径只写在 `services.matching.base_weight` 一处；这里和 `api/matching._weights`
    都只负责喂配置值，不各自实现「有配置用配置、没配置用默认」。
    """
    return {
        spec.config_attr: float(getattr(settings, spec.config_attr, 0) or 0)
        for spec in WEIGHT_SPECS
        if spec.config_attr
    }


DEFAULT_USERS = [
    ("admin", "admin12345", "系统管理员", "admin", "信息科"),
    ("doctor", "doctor12345", "李医生", "doctor", "老年医学科"),
    ("nurse", "nurse12345", "王护士", "staff", "护理部"),
    ("elder", "elder12345", "张桂芳（演示）", "elder", ""),
]

PROMPT_TEMPLATES = [
    (
        "dialogue_guide",
        "预问诊引导式对话",
        "你是老年人就医前预问诊助手。任务是用通俗、简短、关心的语气，围绕以下话题引导式提问："
        "主诉与症状变化、用药情况与调整、饮食与胃口、睡眠、活动与走路、情绪与记忆、家庭与照护。"
        "每次只问一个问题。不得诊断、不得建议加药减药停药、不得承诺疗效。"
        "若老人描述急症表现，立即提示其立即就医并转人工。"
        "回答使用简体中文，不超过 80 字。",
    ),
    (
        "periodic_assessment",
        "定期自动评估（AI 补充）",
        "你是老年综合评估的辅助分析助手。仅依据给定信息，按躯体功能、精神心理、社会与环境、"
        "老年综合征四个维度给出补充性结论与变化趋势。不得虚构未采集的内容，不得输出诊断，"
        "并标注信息来源为「AI 补充评估」。用简体中文，输出 JSON。",
    ),
    (
        "match_explain",
        "候选疾病通俗说明",
        "用通俗语言解释候选疾病，表述使用「匹配度」「参考概率」，"
        "禁止使用「确诊概率」「患病概率」，不得给出治疗方案。",
    ),
    (
        "match_ai_review",
        "匹配结果 AI 语义复核",
        "你是老年综合评估系统的辅助复核助手，负责在规则引擎给出的候选基础上做**语义消歧**。\n"
        "严格遵守：\n"
        "1. 不得给出诊断结论，不得使用「确诊」「患XX病」「一定是XX病」等表述；\n"
        "2. 不得修改任何分值、阈值或提醒等级，只给建议；\n"
        "3. 只依据给出的证据作答，证据不足时必须明说「证据不足」；\n"
        "4. 用简体中文，输出严格 JSON，不要任何额外文字或 Markdown 代码块。\n"
        "输出 JSON 结构：\n"
        '{"rerank":[{"disease_code":"...","ai_rank":1,"rationale":"...","confidence":"high|medium|low"}],'
        '"follow_ups":[{"question":"向老人追问的原话问题","reason":"为什么需要问","priority":"high|medium|low"}],'
        '"explanations":{"disease_code":"给老人听的通俗说明"},"disagreements":[{"disease_code":"...",'
        '"rule_view":"规则引擎怎么看","ai_view":"你补充的判断","note":"..."}]}',
    ),
]


def create_tables() -> None:
    Base.metadata.create_all(bind=engine)
    _sync_missing_columns()


def _sync_missing_columns() -> None:
    """轻量迁移：为已存在的库补齐新增字段（Alembic 落地前的过渡方案）。

    create_all 不会给既有表加列，这里比对模型与实际列，缺失的补上。
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as connection:
        for table in Base.metadata.tables.values():
            if table.name not in existing_tables:
                continue
            actual = {column["name"] for column in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in actual:
                    continue
                ddl = f"ALTER TABLE {table.name} ADD COLUMN {column.name} {column.type.compile(dialect=engine.dialect)}"
                try:
                    connection.execute(text(ddl))
                except Exception:  # pragma: no cover - 权限或方言差异时忽略
                    pass


def seed_users(db: Session) -> None:
    if db.query(User).count() > 0:
        return
    demo_patient = db.query(Patient).filter(Patient.code == "P0001").first()
    for username, password, full_name, role, department in DEFAULT_USERS:
        user = User(
            username=username,
            password_hash=hash_password(password),
            full_name=full_name,
            role=role,
            department=department,
        )
        if role == "elder" and demo_patient:
            user.patient_id = demo_patient.id
        db.add(user)
    db.commit()


def seed_patient(db: Session) -> None:
    if db.query(Patient).count() > 0:
        return
    patient = Patient(
        code="P0001",
        name="张桂芳",
        gender="女",
        birth_date=_date(1948, 5, 12),
        phone="13800000001",
        id_card_masked="440***********1234",
        address="示例社区幸福里 3 号楼 201",
        emergency_contact="邱某（女儿） 13900000002",
    )
    db.add(patient)
    db.commit()
    db.add(
        Preconsult(
            patient_id=patient.id,
            payload={
                "basic": {
                    "gender": "女",
                    "birth_date": "1948-05-12",
                    "marital_status": "丧偶",
                    "education": "小学",
                    "living_status": "独居",
                    "medical_insurance": "职工医保",
                    "contact_name": "邱某",
                    "contact_phone": "13900000002",
                },
                "chief_complaint": {
                    "text": "反复头晕 3 天，伴走路不稳",
                    "onset": "3 天前",
                    "site": "头部",
                    "nature": "昏沉",
                    "severity": 3,
                    "course": "间断",
                    "associated": ["乏力", "走路摇晃"],
                },
                "history": {
                    "conditions": ["高血压", "2 型糖尿病"],
                    "medications": [
                        {"name": "氨氯地平", "dose": "5mg 每日一次", "since": "2023-05"},
                        {"name": "二甲双胍", "dose": "0.5g 每日两次", "since": "2022-11"},
                    ],
                    "allergies": [{"name": "青霉素", "reaction": "皮疹"}],
                },
                "lifestyle": {
                    "smoking": False,
                    "drinking": False,
                    "diet": "普通饮食",
                    "activity": "每日散步 20 分钟",
                    "sleep": "入睡困难，约 4 小时",
                    "falls": [
                        {"time": "2026-10-20", "place": "卫生间", "cause": "地面湿滑", "injury": "轻微擦伤"}
                    ],
                },
                "proxy": {"is_proxy": False, "proxy_name": "", "proxy_relation": ""},
            },
        )
    )
    db.add(PatientMedicalProfile(patient_id=patient.id, symptoms=[], conditions=["高血压", "2 型糖尿病"], medications=[], lifestyle={}, chief_complaint={}))
    db.add(Consent(patient_id=patient.id, agreed=True, scope="评估、报告生成与就医提醒", ai_involved=True))
    db.commit()


def _date(year: int, month: int, day: int):
    import datetime as dt

    return dt.date(year, month, day)


def seed_scales(db: Session) -> None:
    for code, payload in load_scale_files().items():
        row = db.query(ScaleTemplate).filter(ScaleTemplate.code == code).first()
        if row is None:
            row = ScaleTemplate(
                code=code,
                name=payload.get("name", code),
                dimension=payload.get("dimension", ""),
                method=payload.get("method", ""),
                standard_ref=payload.get("standard_ref", ""),
                version=payload.get("version", "0.1.0-draft"),
                review_status=payload.get("review_status", "draft_pending_medical_review"),
                payload=payload,
            )
            db.add(row)
        if not db.query(ScaleVersion).filter(ScaleVersion.scale_code == code).first():
            db.add(
                ScaleVersion(
                    scale_code=code,
                    version=payload.get("version", "0.1.0-draft"),
                    payload=payload,
                    reviewer="系统导入",
                    comment="从 docs/structured 导入的基线版本（待评审）",
                )
            )
    db.commit()


def seed_diseases(db: Session) -> None:
    """播种疾病库。

    以 `docs/structured/disease-library/diseases.json` 为基线：
    已存在的病种**更新** payload 与元信息（否则改了题库却进不了系统），
    但保留数据库里的人工评审状态（approved 不被草稿覆盖）。
    """
    data = load_disease_file()
    for item in data.get("diseases", []):
        code = item.get("code")
        if not code:
            continue
        row = db.query(DiseaseProfile).filter(DiseaseProfile.code == code).first()
        if row is None:
            row = DiseaseProfile(
                code=code,
                name=item.get("name", code),
                aliases=item.get("aliases", []),
                system=item.get("system", ""),
                risk_level=item.get("risk_level", "observe"),
                review_status=data.get("review_status", "draft_pending_medical_review"),
                payload=item,
            )
            db.add(row)
            db.flush()
        else:
            # 更新基线内容，但人工评审状态优先保留
            row.name = item.get("name", row.name)
            row.aliases = item.get("aliases", row.aliases)
            row.system = item.get("system", row.system)
            row.risk_level = item.get("risk_level", row.risk_level)
            row.payload = item
            if row.review_status == "draft_pending_medical_review":
                row.review_status = data.get("review_status", row.review_status)

        # 症状权重与鉴别要点按基线重建
        db.query(DiseaseSymptom).filter(DiseaseSymptom.disease_code == code).delete()
        for symptom in item.get("symptoms", []) or []:
            db.add(
                DiseaseSymptom(
                    disease_code=code,
                    symptom_code=symptom.get("code", ""),
                    weight=symptom.get("weight", "secondary"),
                )
            )
        db.query(DiseaseDifferential).filter(DiseaseDifferential.disease_code == code).delete()
        for differential in item.get("differentials", []) or []:
            db.add(
                DiseaseDifferential(
                    disease_code=code,
                    vs_code=differential.get("vs_code", ""),
                    features=differential.get("features", []) or [],
                    points=float(differential.get("points", 0) or 0),
                    reason=differential.get("reason", ""),
                )
            )
    db.commit()


def seed_thresholds(db: Session) -> None:
    if db.query(AlertThreshold).count() > 0:
        return
    db.add(
        AlertThreshold(
            scope="global",
            threshold=60.0,
            level="urgent",
            review_status="draft_pending_medical_review",
            comment="全局默认阈值（草稿，待审批）",
            updated_by="系统初始化",
        )
    )
    for code, value, comment in [
        ("I21", 55.0, "急性心肌梗死阈值可更低，误报代价高"),
        ("I63", 50.0, "急性脑卒中阈值可更低"),
        ("A41", 50.0, "脓毒症阈值可更低"),
        ("E16", 45.0, "严重低血糖阈值可更低"),
    ]:
        db.add(
            AlertThreshold(
                scope="disease",
                disease_code=code,
                threshold=value,
                level="immediate",
                review_status="draft_pending_medical_review",
                comment=comment,
                updated_by="系统初始化",
            )
        )
    db.commit()


def seed_matching_rules(db: Session) -> None:
    """按 key 补齐权重行：已有的不动，缺的才插。

    原来写的是「表非空就整批跳过」，结果只要库里已有那 5 条历史键，
    后续新增的权重 key 在**任何已存在的库**里都永远不会被播种——
    演示库是启动时 `init_db(seed=True)` 建的，不会重建，所以新 key 永远读不到，
    新参数永远走默认值，而默认值和表里的值恰好一样，症状是「改了没用」且不报错。
    改成按 key 逐条判断后，新增权重项在老库上也能补齐。

    只补不改：管理员在表里调过的值一律保留，不被种子覆盖。
    """
    existing = {row.key for row in db.query(MatchingRule).all()}
    config_values = _config_weights()
    added = False
    for spec in WEIGHT_SPECS:
        if spec.rule_key in existing:
            continue
        db.add(
            MatchingRule(
                key=spec.rule_key,
                value=float(base_weight(spec, config_values)),
                description=f"{spec.label}（{spec.rule_id}，合法区间 {spec.minimum}~{spec.maximum}）",
                updated_by="系统初始化",
            )
        )
        added = True
    if added:
        db.commit()


def seed_report_templates(db: Session) -> None:
    """播种报告模板（来自 docs/structured/report-templates/*.json）。"""
    directory = REPO_ROOT / "docs" / "structured" / "report-templates"
    if not directory.exists():
        return
    for path in sorted(directory.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        code = payload.get("code")
        if not code:
            continue
        row = db.query(ReportTemplate).filter(ReportTemplate.code == code).first()
        if row is None:
            row = ReportTemplate(
                code=code,
                name=payload.get("name", code),
                version=payload.get("version", "0.1.0-draft"),
                scene=payload.get("scene", "professional"),
                review_status=payload.get("review_status", "draft_pending_medical_review"),
                payload=payload.get("template", payload),
                active=True,
            )
            db.add(row)
        else:
            row.name = payload.get("name", row.name)
            row.version = payload.get("version", row.version)
            row.scene = payload.get("scene", row.scene)
            row.payload = payload.get("template", row.payload)
    db.commit()


PROMPT_SEED_VERSION = "0.1.0-draft"


def seed_prompts(db: Session) -> None:
    """播种提示词模板。

    规则：**只刷新仍处于种子版本（`0.1.0-draft`）的行**。
    运营通过 `PUT /admin/prompt-templates/{id}` 发布过的行版本号不同，
    不会被这里覆盖——避免代码升级把运营调好的提示词冲掉。
    """
    for code, name, content in PROMPT_TEMPLATES:
        row = (
            db.query(PromptTemplate)
            .filter(PromptTemplate.code == code)
            .order_by(PromptTemplate.id.desc())
            .first()
        )
        if row is None:
            db.add(
                PromptTemplate(
                    code=code,
                    name=name,
                    version=PROMPT_SEED_VERSION,
                    content=content,
                    active=True,
                )
            )
        elif row.version == PROMPT_SEED_VERSION and (row.content or "") != content:
            row.name = name
            row.content = content
    db.commit()


def seed_scale_approvals(db: Session) -> None:
    """按 `docs/structured/scale-approvals.json` 应用量表评审结论（A-1）。

    评审状态原本只存在数据库里，换一台机器部署就没了——A-1 的结论必须
    和题库一样可版本化，所以单独存一份审批台账，启动时应用。

    两条保护：
    1. 只对**仍为草稿**的量表应用；已有结论（包括后续改为 deprecated）一律不覆盖，
       否则每次重启都会把人工的后续决定改回台账里的旧值；
    2. 审批记录按「量表 + 结论 + 签字人 + 凭据」去重，重复启动不会堆记录。
    """
    path = REPO_ROOT / "docs" / "structured" / "scale-approvals.json"
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # pragma: no cover - 台账损坏时不让服务起不来
        return
    for item in data.get("approvals") or []:
        code = (item.get("code") or "").strip()
        if not code:
            continue
        reviewer = (item.get("reviewer") or "").strip()
        if not reviewer:
            # 签字人没填的条目跳过：宁可不应用，也不写一条查不到责任人的审批记录
            continue
        row = db.query(ScaleTemplate).filter(ScaleTemplate.code == code).first()
        if row is None:
            continue
        if row.review_status != "draft_pending_medical_review":
            continue
        status = item.get("review_status", "approved")
        evidence = (item.get("evidence_type") or "").strip()
        signed_at = None
        raw_date = (item.get("reviewed_at") or "").strip()
        if raw_date:
            try:
                signed_at = dt.datetime.strptime(raw_date, "%Y-%m-%d")
            except ValueError:
                signed_at = None
        row.review_status = status
        row.reviewer_name = reviewer
        row.reviewer_title = (item.get("reviewer_title") or "").strip()
        row.review_evidence = evidence
        row.reviewed_at = signed_at

        exists = (
            db.query(TemplateApproval)
            .filter(
                TemplateApproval.target_type == "scale",
                TemplateApproval.target_id == code,
                TemplateApproval.action == status,
                TemplateApproval.reviewer == reviewer,
                TemplateApproval.evidence_type == evidence,
            )
            .first()
        )
        if exists is None:
            db.add(
                TemplateApproval(
                    target_type="scale",
                    target_id=code,
                    action=status,
                    reviewer=reviewer,
                    reviewer_title=row.reviewer_title,
                    evidence_type=evidence,
                    operator="系统导入（评审台账）",
                    reviewed_at=signed_at,
                    comment=(item.get("comment") or "").strip(),
                )
            )
    db.commit()


def init_db(seed: bool = True) -> None:
    # 表结构归 Alembic 管；这里只在显式允许时兜底建表（本地/测试）。
    if settings.auto_create_tables:
        create_tables()
    if not seed:
        return
    db = SessionLocal()
    try:
        seed_patient(db)
        seed_users(db)
        seed_scales(db)
        seed_scale_approvals(db)
        seed_diseases(db)
        seed_thresholds(db)
        seed_matching_rules(db)
        seed_report_templates(db)
        seed_prompts(db)
    finally:
        db.close()


if __name__ == "__main__":
    init_db()
    print("数据库初始化完成。")
