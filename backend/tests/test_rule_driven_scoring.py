"""权重表驱动打分与可解释增强（B-13）。

分两层：
- **纯函数层**（`services.matching`）：权重规格、钳制、指纹、交叉校验、规则编号、
  匹配度拆解。这层是本次改动的核心——「规则编号」最容易错在列了没生效的规则，
  而这种错接口层测不出来：编号是个数组，多一个少一个都不影响接口能不能跑。
- **接口层**：权重全接表、快照落库、权重写接口的角色与审计。

三个刻意的口径：
1. `to_dict()` 必须覆盖 `MatchingWeights` 的**全部**字段。第一版手写字典漏了 `top_n`，
   契约里的示例也跟着漏，读的人拿到的「权重」是不全的。
2. 规则编号只列**真正生效**的规则。区分度加权关掉时不该出现 J-02；
   组合加分走疾病库自带值时不该出现 W-11。列了没生效的规则比不列更糟——
   它会让人去权重表里查一个跟这一分无关的值。
3. 交叉校验只告警不拦写入。`idf_floor > idf_cap` 这类配置单条合法、组合失效，
   症状是「区分度系数全是下限」——不报错、不像坏了。是否真要这么配由医师判断。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db.base import SessionLocal
from app.db.models import MatchCandidate, MatchingRule, MatchRun
from app.main import app
from app.services.matching import (
    ENGINE_RULE_VERSION,
    JUDGEMENT_RULES,
    WEIGHT_SPECS,
    MatchingWeights,
    base_weight,
    build_evidence,
    coerce_weight,
    run_matching,
    weight_conflicts,
    weights_fingerprint,
)

client = TestClient(app)

DISEASES = [
    {
        "code": "D1",
        "name": "病甲",
        "aliases": [],
        "system": "测试",
        "risk_level": "urgent",
        "review_status": "draft_pending_medical_review",
        "payload": {
            "risk_level": "urgent",
            "symptoms": [
                {"code": "chest_pain", "weight": "core"},
                {"code": "dyspnea", "weight": "core"},
                {"code": "palpitations", "weight": "secondary"},
            ],
            "protective_signs": [{"code": "fever", "term": "发热", "note": "更支持感染"}],
            "red_flags": [{"code": "syncope", "term": "晕厥", "note": "出现即需立即就医"}],
            "differentials": [
                {"vs_code": "D2", "features": ["cough"], "points": -10, "reason": "无咳嗽时更倾向病乙"}
            ],
            "advice": {"department": "内科", "urgency": "尽快就医", "text": "请尽快就医。"},
        },
    },
    {
        "code": "D2",
        "name": "病乙",
        "aliases": [],
        "system": "测试",
        "risk_level": "observe",
        "review_status": "draft_pending_medical_review",
        "payload": {
            "risk_level": "observe",
            "symptoms": [{"code": "cough", "weight": "core"}],
            "differentials": [],
            "advice": {},
        },
    },
]

WEIGHTS = MatchingWeights()


def _run(codes, conditions=None, weights=None, diseases=None):
    evidence = build_evidence([], [{"code": code} for code in codes], conditions or [])
    # `diseases or DISEASES` 会把「显式传空库」当成「没传」，空库用例测不到
    return run_matching(
        DISEASES if diseases is None else diseases,
        evidence,
        weights or WEIGHTS,
        {"global": 60.0},
    )


def _hit(outcome, code: str) -> dict:
    for item in outcome.candidates[0]["hit_symptoms"]:
        if item["code"] == code:
            return item
    raise AssertionError(f"候选里没有命中 {code}")


# ---------------------------------------------------------------------------
# 权重规格：规格表必须覆盖全部字段
# ---------------------------------------------------------------------------


def test_weight_specs_cover_every_field():
    """加了 `MatchingWeights` 字段却忘了登记规格，这一行会红。

    第一版的病就是：`MatchingWeights` 有 12 个字段，`_weights()` 只接了 5 个，
    剩下 7 个改配置完全无效，而默认值恰好与表里的值一样——症状是「改了没用」且不报错。
    """
    from dataclasses import fields

    declared = {spec.attr for spec in WEIGHT_SPECS}
    actual = {item.name for item in fields(MatchingWeights)}
    assert declared == actual, f"规格漏登：{sorted(actual - declared)}；规格多登：{sorted(declared - actual)}"


def test_rule_ids_and_keys_are_unique():
    ids = [spec.rule_id for spec in WEIGHT_SPECS]
    keys = [spec.rule_key for spec in WEIGHT_SPECS]
    assert len(ids) == len(set(ids)), "规则编号重复"
    assert len(keys) == len(set(keys)), "matching_rules.key 重复"


def test_to_dict_covers_every_field():
    """第一版 `to_dict()` 手写字典，漏了 `top_n`。"""
    from dataclasses import fields

    payload = WEIGHTS.to_dict()
    assert set(payload) == {item.name for item in fields(MatchingWeights)}
    assert payload["top_n"] == 5


def test_base_weight_falls_back_to_engine_default():
    """没有 `config_attr` 的规格取引擎默认值，不返回 0。"""
    spec = next(item for item in WEIGHT_SPECS if item.attr == "top_n")
    assert base_weight(spec, {}) == 5.0
    assert base_weight(spec, None) == 5.0


def test_base_weight_prefers_config_when_present():
    spec = next(item for item in WEIGHT_SPECS if item.attr == "core")
    assert base_weight(spec, {"core_symptom_weight": 7.5}) == 7.5


# ---------------------------------------------------------------------------
# 钳制与类型
# ---------------------------------------------------------------------------


def test_float_clamped_to_range():
    spec = next(item for item in WEIGHT_SPECS if item.attr == "core")
    value, clamped = coerce_weight(spec, 999.0)
    assert (value, clamped) == (20.0, True)


def test_value_inside_range_is_not_flagged_clamped():
    spec = next(item for item in WEIGHT_SPECS if item.attr == "core")
    assert coerce_weight(spec, 4.0) == (4.0, False)


def test_int_weight_is_rounded_not_kept_float():
    """`matching_rules.value` 是 Float 列，存进去是 5.0，不转会变成 `5.0` 参与切片。"""
    spec = next(item for item in WEIGHT_SPECS if item.attr == "top_n")
    value, _ = coerce_weight(spec, 5.6)
    assert value == 6
    assert isinstance(value, int)


def test_bool_weight_is_true_for_any_nonzero():
    """0.5 也算真：`distinctive_weighting` 只有开和关两态，不存在「开一半」。"""
    spec = next(item for item in WEIGHT_SPECS if item.attr == "distinctive_weighting")
    assert coerce_weight(spec, 0.5)[0] is True
    assert coerce_weight(spec, 0.0)[0] is False


def test_unparsable_value_falls_back_to_default():
    spec = next(item for item in WEIGHT_SPECS if item.attr == "core")
    assert coerce_weight(spec, "abc")[0] == 3.0
    assert coerce_weight(spec, None)[0] == 3.0


def test_nan_and_inf_fall_back_to_default():
    """NaN 参与比较恒为假，会一路穿过 `max/min` 静默变成某个值——必须先拦掉。"""
    spec = next(item for item in WEIGHT_SPECS if item.attr == "core")
    for bad in (float("nan"), float("inf"), float("-inf")):
        assert coerce_weight(spec, bad)[0] == 3.0


def test_top_n_cannot_be_clamped_below_three():
    """领域红线 3 要求至少 Top-3：下限是 3，不是 1。"""
    spec = next(item for item in WEIGHT_SPECS if item.attr == "top_n")
    assert spec.minimum == 3.0
    assert coerce_weight(spec, 1.0)[0] == 3


# ---------------------------------------------------------------------------
# 指纹与交叉校验
# ---------------------------------------------------------------------------


def test_fingerprint_is_stable_for_same_weights():
    assert weights_fingerprint(MatchingWeights()) == weights_fingerprint(MatchingWeights())


def test_fingerprint_changes_when_any_weight_changes():
    """算法版本不动但权重改了，必须能从指纹上看出来。"""
    base = weights_fingerprint(MatchingWeights())
    for spec in WEIGHT_SPECS:
        changed = MatchingWeights(**{**MatchingWeights().to_dict(), spec.attr: _different(spec)})
        assert weights_fingerprint(changed) != base, f"{spec.attr} 变了指纹却没变"


def _different(spec):
    current = getattr(MatchingWeights(), spec.attr)
    if spec.kind == "bool":
        return not current
    if spec.kind == "int":
        return int(current) + 1
    return float(current) + 0.5


def test_default_weights_have_no_conflicts():
    assert weight_conflicts(MatchingWeights()) == []


def test_idf_floor_above_cap_is_reported():
    """`max(floor, min(cap, x))` 恒等于 floor，区分度加权等于整体关闭。"""
    warnings = weight_conflicts(MatchingWeights(idf_floor=2.0, idf_cap=0.5))
    assert any("idf_floor" in item for item in warnings)


def test_core_below_secondary_is_reported():
    warnings = weight_conflicts(MatchingWeights(core=1.0, secondary=3.0))
    assert any("核心症状权重" in item for item in warnings)


def test_top_n_below_three_is_reported():
    """绕过钳制直接构造 `MatchingWeights` 时仍要能看出来。"""
    warnings = weight_conflicts(MatchingWeights(top_n=2))
    assert any("top_n" in item for item in warnings)


def test_idf_conflict_actually_silently_disables_weighting():
    """证明告警不是多余的：这条配置下所有症状的区分度系数确实都等于 floor。"""
    broken = MatchingWeights(idf_floor=2.0, idf_cap=0.5)
    outcome = _run(["chest_pain", "dyspnea"], weights=broken)
    for item in outcome.candidates[0]["hit_symptoms"]:
        assert item["distinctive"] == 2.0


# ---------------------------------------------------------------------------
# 规则编号
# ---------------------------------------------------------------------------


def test_hit_symptom_carries_weight_and_judgement_rules():
    hit = _hit(_run(["chest_pain"]), "chest_pain")
    assert hit["rule_ids"][0] == "J-01"
    assert "W-01" in hit["rule_ids"], "核心症状命中要指向 W-01"


def test_secondary_symptom_points_to_secondary_weight():
    hit = _hit(_run(["palpitations"]), "palpitations")
    assert "W-02" in hit["rule_ids"]


def test_distinctiveness_rules_listed_only_when_enabled():
    on = _hit(_run(["chest_pain"]), "chest_pain")
    assert "J-02" in on["rule_ids"]

    off = _hit(_run(["chest_pain"], weights=MatchingWeights(distinctive_weighting=False)), "chest_pain")
    assert "J-02" not in off["rule_ids"], "区分度加权关掉时不该出现 J-02"
    assert "W-09" not in off["rule_ids"] and "W-10" not in off["rule_ids"]


def test_rule_note_shows_the_actual_arithmetic():
    hit = _hit(_run(["chest_pain"]), "chest_pain")
    assert "W-01" in hit["rule_note"]
    assert "×" in hit["rule_note"]


def test_history_hit_points_to_history_weight():
    outcome = _run(["chest_pain"], conditions=["病甲"])
    history = _hit(outcome, "history:D1")
    assert history["rule_ids"] == ["J-03", "W-03"]


def test_differential_penalty_has_no_weight_rule():
    """疾病库条目自带扣分值，不走权重表——列 W-xx 会让人查错地方。"""
    outcome = _run(["chest_pain", "dyspnea"])
    penalty = next(item for item in outcome.candidates[0]["excluded_reasons"] if item["vs_code"] == "D2")
    assert penalty["rule_ids"] == ["J-04"]


def test_protective_sign_points_to_protective_weight():
    outcome = _run(["chest_pain", "dyspnea", "fever"])
    protective = next(item for item in outcome.candidates[0]["excluded_reasons"] if "保护性征象" in item["reason"])
    assert protective["rule_ids"] == ["J-05", "W-04"]


def test_penalty_cap_is_recorded_when_it_bites():
    """扣分被 50% 封顶时必须留一条 J-06，否则复盘时会以为分被算错了。"""
    outcome = _run(["chest_pain", "dyspnea", "fever"])
    capped = [item for item in outcome.candidates[0]["excluded_reasons"] if "封顶" in item["reason"]]
    assert capped and capped[0]["rule_ids"] == ["J-06"]


def test_pattern_bonus_points_to_weight_when_using_default():
    diseases = _diseases_with_pattern()
    outcome = _run(["chest_pain", "dyspnea"], diseases=diseases)
    pattern = outcome.candidates[0]["pattern_hits"][0]
    assert pattern["rule_ids"] == ["J-07", "W-11"]


def test_pattern_bonus_omits_weight_when_library_overrides():
    """疾病库条目自带 bonus 时 W-11 不参与，编号里不该有它。

    `rule_note` 里出现「不走 W-11」是**说明**它没参与，不是引用它——
    判定依据看 `rule_ids`。
    """
    diseases = _diseases_with_pattern(bonus=9.0)
    outcome = _run(["chest_pain", "dyspnea"], diseases=diseases)
    pattern = outcome.candidates[0]["pattern_hits"][0]
    assert pattern["rule_ids"] == ["J-07"]
    assert "不走 W-11" in pattern["rule_note"]


def _diseases_with_pattern(bonus=None):
    import copy

    diseases = copy.deepcopy(DISEASES)
    pattern = {"symptoms": ["chest_pain", "dyspnea"], "note": "组合命中"}
    if bonus is not None:
        pattern["bonus"] = bonus
    diseases[0]["payload"]["patterns"] = [pattern]
    return diseases


def test_every_rule_id_in_output_exists_in_catalog():
    """编号必须在目录里查得到，否则前端拿到一串无法解释的字符串。"""
    catalogue = {spec.rule_id for spec in WEIGHT_SPECS} | set(JUDGEMENT_RULES)
    outcome = _run(["chest_pain", "dyspnea", "fever", "syncope"], conditions=["病甲"])
    seen: set[str] = set()
    for candidate in outcome.candidates:
        for item in candidate["hit_symptoms"]:
            seen.update(item.get("rule_ids", []))
        for item in candidate["excluded_reasons"]:
            seen.update(item.get("rule_ids", []))
        for item in candidate["pattern_hits"]:
            seen.update(item.get("rule_ids", []))
    seen.update(outcome.alert.get("decision_rules", []))
    assert seen, "这条用例应当覆盖到若干规则编号"
    assert seen <= catalogue, f"输出里有目录中不存在的编号：{sorted(seen - catalogue)}"


# ---------------------------------------------------------------------------
# 提醒判定规则
# ---------------------------------------------------------------------------


def test_threshold_rule_recorded_when_above_threshold():
    outcome = _run(["chest_pain", "dyspnea"])
    assert "J-08" in outcome.alert["decision_rules"]


def test_threshold_rule_recorded_even_when_below_threshold():
    """观察级也是「判定为未达阈值」的结果，不是「没判定」。"""
    outcome = _run(["palpitations"], weights=MatchingWeights(min_core_hits=0))
    assert outcome.alert["level"] == "observe"
    assert "J-08" in outcome.alert["decision_rules"]


def test_threshold_rule_not_duplicated():
    """J-08 有两个分支，都命中时不能记两次。"""
    outcome = _run(["chest_pain", "dyspnea"])
    assert outcome.alert["decision_rules"].count("J-08") == 1


def test_red_flag_upgrade_recorded():
    outcome = _run(["syncope"])
    assert "J-09" in outcome.alert["decision_rules"]


def test_downgrade_records_rule_and_weight():
    """降级只在「等级本可更高」时发生，所以要先让匹配度过阈值。

    只命中一个核心症状时匹配度 21.4，到不了 60 的阈值，等级本就是观察级，
    降级分支根本不会进——用这个场景测降级是在测一条没走到的路径。
    加上既往病史把匹配度拉到 78.6，等级先取病种自身的 `urgent`，再降一级到 `elective`。
    """
    outcome = _run(["chest_pain"], conditions=["病甲"])
    assert outcome.alert["level"] == "elective", "应从 urgent 降一级到 elective"
    assert outcome.alert["downgrade_reason"]
    assert "J-10" in outcome.alert["decision_rules"]
    assert "W-12" in outcome.alert["decision_rules"], "降级依据的核心症状门槛要指向 W-12"


def test_red_flag_blocking_downgrade_still_records_j10():
    """红旗托底压过降级时，J-10 仍要记上——
    否则「为什么证据不足却还是尽快就医」在编号里查不到答案。"""
    outcome = _run(["chest_pain", "syncope"])
    assert outcome.alert["level"] == "urgent"
    assert "J-09" in outcome.alert["decision_rules"]
    assert "J-10" in outcome.alert["decision_rules"]


def test_no_downgrade_rule_when_evidence_is_enough():
    outcome = _run(["chest_pain", "dyspnea"], conditions=["病甲"])
    assert "J-10" not in outcome.alert["decision_rules"]


def test_min_core_hits_zero_disables_downgrade():
    outcome = _run(["chest_pain"], conditions=["病甲"], weights=MatchingWeights(min_core_hits=0))
    assert "J-10" not in outcome.alert["decision_rules"]


def test_min_core_hits_three_downgrades_two_core_hits():
    outcome = _run(["chest_pain", "dyspnea"], conditions=["病甲"], weights=MatchingWeights(min_core_hits=3))
    assert "J-10" in outcome.alert["decision_rules"]


def test_empty_candidate_list_has_no_decision_rules():
    """疾病库为空时没有候选可判，`decision_rules` 应为空。

    注意与「有候选但证据不足」区分：后者走补位逻辑，仍要记 J-08——
    「判定为未达阈值」也是一次判定结果。
    """
    outcome = _run([], diseases=[])
    assert outcome.candidates == []
    assert outcome.alert["decision_rules"] == []


def test_all_symptoms_missing_still_records_threshold_rule():
    outcome = _run([])
    assert outcome.candidates, "有疾病库时至少补位出候选"
    assert "J-08" in outcome.alert["decision_rules"]


# ---------------------------------------------------------------------------
# 红线 3：至少 Top-3
# ---------------------------------------------------------------------------


def _four_diseases() -> list[dict]:
    """四个病种各有一个独有核心症状，用来验证 top_n 的截断。"""
    return [
        {
            "code": f"D{index}",
            "name": f"病{index}",
            "aliases": [],
            "system": "测试",
            "risk_level": "urgent",
            "review_status": "draft_pending_medical_review",
            "payload": {
                "risk_level": "urgent",
                "symptoms": [{"code": f"sym{index}", "weight": "core"}],
                "differentials": [],
                "advice": {},
            },
        }
        for index in range(1, 5)
    ]


def test_top_n_below_three_still_keeps_scored_candidates():
    """绕过钳制直接构造 `MatchingWeights(top_n=1)` 时仍要按 3 兜底。

    否则截断会把有分的候选切掉，再被补位逻辑当成「证据不足」清零——分数被凭空抹掉。
    """
    outcome = _run(["chest_pain", "cough"], weights=MatchingWeights(top_n=1))
    assert [item["disease_code"] for item in outcome.candidates] == ["D1", "D2"]
    assert all(not item["evidence_insufficient"] for item in outcome.candidates)


def test_top_n_above_three_truncates():
    """`top_n` 生效时该截断就截断——兜底只在低于 3 时起作用。"""
    codes = [f"sym{index}" for index in range(1, 5)]
    outcome = _run(codes, weights=MatchingWeights(top_n=3), diseases=_four_diseases())
    assert len(outcome.candidates) == 3


def test_top_n_large_keeps_all_scored_candidates():
    codes = [f"sym{index}" for index in range(1, 5)]
    outcome = _run(codes, weights=MatchingWeights(top_n=10), diseases=_four_diseases())
    assert len(outcome.candidates) == 4


# ---------------------------------------------------------------------------
# 匹配度拆解
# ---------------------------------------------------------------------------


def test_breakdown_parts_sum_to_raw_score():
    outcome = _run(["chest_pain", "dyspnea", "fever"], conditions=["病甲"])
    breakdown = outcome.candidates[0]["score_breakdown"]
    total = (
        breakdown["symptom_points"]
        + breakdown["history_points"]
        + breakdown["pattern_points"]
        + breakdown["penalty_points"]
    )
    assert abs(total - breakdown["raw_score"]) < 0.01


def test_breakdown_matches_reported_match_score():
    outcome = _run(["chest_pain", "dyspnea"])
    breakdown = outcome.candidates[0]["score_breakdown"]
    expected = min(100.0, breakdown["raw_score"] / breakdown["max_possible"] * 100.0)
    assert abs(expected - outcome.candidates[0]["match_score"]) < 0.01


def test_breakdown_flags_clamp_when_raw_exceeds_max():
    """既往病史加分不计入分母，raw 可超 max_possible——此时必须标 clamped。"""
    outcome = _run(["chest_pain"], conditions=["病甲"])
    breakdown = outcome.candidates[0]["score_breakdown"]
    if breakdown["raw_score"] > breakdown["max_possible"]:
        assert breakdown["clamped"] is True
        assert breakdown["match_score"] == 100.0


def test_padded_candidate_breakdown_is_zeroed():
    outcome = _run(["cough"])
    padded = [item for item in outcome.candidates if item["evidence_insufficient"]]
    assert padded, "这条用例应当产生补位候选"
    for item in padded:
        assert item["score_breakdown"]["match_score"] == 0.0
        assert item["score_breakdown"]["raw_score"] == 0.0
        assert item["pad_rule_ids"] == ["J-11"]


# ---------------------------------------------------------------------------
# 结果元信息
# ---------------------------------------------------------------------------


def test_outcome_carries_rule_version_and_fingerprint():
    outcome = _run(["chest_pain"])
    assert outcome.rule_version == ENGINE_RULE_VERSION
    assert outcome.weights_fingerprint == weights_fingerprint(WEIGHTS)


def test_outcome_carries_weight_warnings():
    outcome = _run(["chest_pain"], weights=MatchingWeights(idf_floor=2.0, idf_cap=0.5))
    assert any("idf_floor" in item for item in outcome.weight_warnings)


def test_engine_version_is_not_draft():
    """引擎版本此前固定为 `0.1.0-draft`，写入每一批匹配却没人核对过。"""
    assert not ENGINE_RULE_VERSION.endswith("-draft")


# ---------------------------------------------------------------------------
# 接口层
# ---------------------------------------------------------------------------


def _login(username: str, password: str) -> str:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["data"]["token"]


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _set_rule(key: str, value: float) -> None:
    db = SessionLocal()
    try:
        row = db.query(MatchingRule).filter(MatchingRule.key == key).first()
        if row is None:
            db.add(MatchingRule(key=key, value=value, description="用例写入", updated_by="用例"))
        else:
            row.value = value
        db.commit()
    finally:
        db.close()


def _restore_rule(key: str, value: float) -> None:
    _set_rule(key, value)


@pytest.fixture()
def restore_weights():
    """改表前记下原值，用例结束后还原——否则会污染同库跑的其他用例。"""
    db = SessionLocal()
    try:
        original = {row.key: row.value for row in db.query(MatchingRule).all()}
    finally:
        db.close()
    yield
    for key, value in original.items():
        _set_rule(key, value)


def test_thresholds_endpoint_lists_every_weight():
    headers = _auth(_login("admin", "admin12345"))
    data = client.get("/api/v1/matching/thresholds", headers=headers).json()["data"]
    assert set(data["weights"]) == {spec.attr for spec in WEIGHT_SPECS}
    assert data["weights_fingerprint"] == weights_fingerprint(MatchingWeights())


def test_thresholds_endpoint_returns_rule_catalog():
    headers = _auth(_login("admin", "admin12345"))
    rules = client.get("/api/v1/matching/thresholds", headers=headers).json()["data"]["rules"]
    assert {item["rule_id"] for item in rules["weights"]} == {spec.rule_id for spec in WEIGHT_SPECS}
    assert {item["rule_id"] for item in rules["judgements"]} == set(JUDGEMENT_RULES)


def test_thresholds_endpoint_reports_conflicts(restore_weights):
    _set_rule("idf_floor", 2.0)
    _set_rule("idf_cap", 0.5)
    headers = _auth(_login("admin", "admin12345"))
    warnings = client.get("/api/v1/matching/thresholds", headers=headers).json()["data"]["weight_warnings"]
    assert any("idf_floor" in item for item in warnings)


def _stored_value(spec):
    """写进表里的取值：布尔项写 0/1 之外的值才能区分「没接表」与「接了但恒真」。

    若写 1.0 而默认值也是 True，漏接表时读出来还是 True，测不出问题。
    """
    if spec.kind == "bool":
        return 0.0
    return float(_different(spec))


def test_every_weight_is_read_from_the_table(restore_weights):
    """逐条证明 12 个权重都真的接了表。

    第一版只有 5 个接了表，剩下 7 个改表无效——这条用例把「改了表值是否生效」
    对每个参数各验一次，任何一个漏接都会红。
    """
    headers = _auth(_login("admin", "admin12345"))
    for spec in WEIGHT_SPECS:
        _set_rule(spec.rule_key, _stored_value(spec))
        payload = client.get("/api/v1/matching/thresholds", headers=headers).json()["data"]["weights"]
        if spec.kind == "bool":
            expected = False
        elif spec.kind == "int":
            expected = int(round(_stored_value(spec)))
        else:
            expected = _stored_value(spec)
        assert payload[spec.attr] == expected, f"{spec.rule_key} 改了表值却没生效"
        _restore_rule(spec.rule_key, base_weight(spec))


def test_run_persists_weight_snapshot():
    headers = _auth(_login("admin", "admin12345"))
    data = client.post("/api/v1/matching/run", json={"patient_id": 1}, headers=headers).json()["data"]

    db = SessionLocal()
    try:
        run = db.get(MatchRun, data["id"])
        assert run.weights_snapshot, "权重快照必须落库，否则复盘查不到当次取值"
        assert run.weights_fingerprint
        assert run.decision_rules is not None
    finally:
        db.close()


def test_run_response_carries_explainable_fields():
    headers = _auth(_login("admin", "admin12345"))
    data = client.post("/api/v1/matching/run", json={"patient_id": 1}, headers=headers).json()["data"]
    assert data["rule_version"] == ENGINE_RULE_VERSION
    assert data["weights_fingerprint"]
    assert data["weights"]
    assert isinstance(data["decision_rules"], list)
    assert data["candidates"][0]["score_breakdown"]


def test_historical_run_keeps_its_own_weights(restore_weights):
    """权重改了之后，回读历史批次必须还是当次的值——这正是快照的意义。"""
    headers = _auth(_login("admin", "admin12345"))
    created = client.post("/api/v1/matching/run", json={"patient_id": 1}, headers=headers).json()["data"]
    before = created["weights"]["core"]

    _set_rule("core_symptom_weight", 9.0)
    reread = client.get(f"/api/v1/matching/runs/{created['id']}", headers=headers).json()["data"]
    assert reread["weights"]["core"] == before, "历史批次的权重快照被当前表值覆盖了"


def test_candidate_breakdown_is_persisted():
    headers = _auth(_login("admin", "admin12345"))
    data = client.post("/api/v1/matching/run", json={"patient_id": 1}, headers=headers).json()["data"]

    db = SessionLocal()
    try:
        rows = db.query(MatchCandidate).filter(MatchCandidate.run_id == data["id"]).all()
        assert rows and all(row.score_breakdown for row in rows)
    finally:
        db.close()


def test_weight_update_writes_audit(restore_weights):
    headers = _auth(_login("admin", "admin12345"))
    response = client.put(
        "/api/v1/matching/weights/W-01",
        json={"value": 4.0, "comment": "用例：核心症状权重上调"},
        headers=headers,
    )
    assert response.status_code == 200, response.text

    logs = client.get("/api/v1/admin/audit-logs?action=update_weight", headers=headers)
    assert logs.status_code == 200
    rows = logs.json()["data"]
    rows = rows if isinstance(rows, list) else rows.get("items", [])
    assert any(item.get("target_id") == "W-01" for item in rows), "改权重必须留审计"


def test_weight_update_clamps_out_of_range(restore_weights):
    headers = _auth(_login("admin", "admin12345"))
    data = client.put("/api/v1/matching/weights/W-01", json={"value": 999}, headers=headers).json()["data"]
    assert data["value"] == 20.0
    assert data["clamped"] is True


def test_weight_update_rejects_unknown_rule():
    headers = _auth(_login("admin", "admin12345"))
    assert client.put("/api/v1/matching/weights/W-99", json={"value": 1}, headers=headers).status_code == 404


def test_weight_update_requires_value():
    headers = _auth(_login("admin", "admin12345"))
    assert client.put("/api/v1/matching/weights/W-01", json={}, headers=headers).status_code == 400


def test_weight_update_rejects_elder_and_staff():
    for username, password in (("elder", "elder12345"), ("nurse", "nurse12345")):
        headers = _auth(_login(username, password))
        response = client.put("/api/v1/matching/weights/W-01", json={"value": 4.0}, headers=headers)
        assert response.status_code == 403, f"{username} 不该能改权重"


def test_weight_update_requires_auth():
    assert client.put("/api/v1/matching/weights/W-01", json={"value": 4.0}).status_code == 401
