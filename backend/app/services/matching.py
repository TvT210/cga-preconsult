"""症状—疾病综合匹配引擎。

流程（对应需求 §5.8）：
归一化 → 候选召回（症状倒排）→ 加权打分 → 同症多病鉴别 → Top-N 输出（匹配度 + 参考概率 + 依据）→ 阈值判定分级提醒。

- 「匹配度」= 0~100 的可解释规则分（命中症状加权得分 / 该病最高可能得分）
- 「参考概率」= 候选之间的归一化相对可能性（softmax），**不是**患病概率
- 至少返回 Top-3 候选；证据不足时降级提醒，不直接触发最高级别
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from app.services.disease_library import symptom_probe, symptom_term

DISCLAIMER = "结果仅供参考，不构成诊断，请及时咨询医生。"

LEVEL_LABELS = {
    "immediate": "立即就医",
    "urgent": "尽快就医",
    "elective": "择期就诊",
    "observe": "居家观察",
}

# 提醒等级顺序（用于红旗征托底与降级比较）
LEVEL_ORDER = {"observe": 0, "elective": 1, "urgent": 2, "immediate": 3}

# 误报控制：核心症状命中数低于该值时，提醒等级下调一级
MIN_CORE_HITS_FOR_ALERT = 2

# 引擎算法版本。**只随打分逻辑变化**，权重取值变化不动它——
# 权重变了看 `weights_fingerprint`，两者分开才不会把「调了参数」误读成「换了算法」。
ENGINE_RULE_VERSION = "0.2.0"


@dataclass(frozen=True)
class WeightSpec:
    """一条可配置权重：`matching_rules.key` ↔ `MatchingWeights` 字段的唯一映射。

    这里是权重的**单一事实来源**。加参数时只加一行，读表、播种、规则快照三处
    都会自动跟上——第一版就是因为在 `MatchingWeights` 里加了字段却忘了接表，
    导致 12 个参数里只有 5 个真正受 `matching_rules` 驱动。
    """

    rule_id: str  # 稳定编号，命中项里引用它，前端与报告按它对齐文案
    rule_key: str  # matching_rules.key
    attr: str  # MatchingWeights 字段名
    kind: str  # "float" | "int" | "bool"
    label: str
    minimum: float
    maximum: float
    config_attr: str = ""  # settings 上的同义字段（只有历史 5 项有），空表示无


WEIGHT_SPECS: tuple[WeightSpec, ...] = (
    WeightSpec("W-01", "core_symptom_weight", "core", "float", "核心症状权重", 0.0, 20.0, "core_symptom_weight"),
    WeightSpec("W-02", "secondary_symptom_weight", "secondary", "float", "次要症状权重", 0.0, 20.0, "secondary_symptom_weight"),
    WeightSpec("W-03", "history_bonus", "history_bonus", "float", "既往病史命中加分", 0.0, 100.0, "history_bonus"),
    WeightSpec("W-04", "protective_penalty", "protective_penalty", "float", "保护性征象扣分", 0.0, 100.0),
    WeightSpec("W-05", "probability_temperature", "temperature", "float", "参考概率归一化温度", 0.1, 100.0, "probability_temperature"),
    WeightSpec("W-06", "global_alert_threshold", "global_threshold", "float", "全局提醒阈值", 0.0, 100.0, "global_alert_threshold"),
    WeightSpec("W-07", "top_n", "top_n", "int", "候选返回条数", 3.0, 20.0),
    WeightSpec("W-08", "distinctive_weighting", "distinctive_weighting", "bool", "区分度加权开关", 0.0, 1.0),
    WeightSpec("W-09", "idf_floor", "idf_floor", "float", "区分度系数下限", 0.0, 10.0),
    WeightSpec("W-10", "idf_cap", "idf_cap", "float", "区分度系数上限", 0.0, 10.0),
    WeightSpec("W-11", "pattern_bonus", "pattern_bonus", "float", "症状组合默认加分", 0.0, 100.0),
    WeightSpec("W-12", "min_core_hits_for_alert", "min_core_hits", "int", "触发提醒所需核心症状命中数", 0.0, 20.0),
)

# 引擎内置的判定规则：不可配置，但同样给编号，否则「为什么降级了」在报告里无处可查。
JUDGEMENT_RULES: dict[str, str] = {
    "J-01": "症状命中加权",
    "J-02": "区分度系数调整",
    "J-03": "既往病史加分",
    "J-04": "鉴别特征缺失扣分",
    "J-05": "保护性征象扣分",
    "J-06": "扣分按命中得分 50% 封顶",
    "J-07": "症状组合加分",
    "J-08": "阈值判定提醒等级",
    "J-09": "红旗征托底升级",
    "J-10": "核心症状不足降级",
    "J-11": "证据不足补位候选",
}


def coerce_weight(spec: WeightSpec, raw: float) -> tuple[float | int | bool, bool]:
    """按 spec 把表里的浮点值转成目标类型并钳到合法区间。

    返回 `(值, 是否被钳制)`。`matching_rules.value` 是 Float 列，
    `top_n` / `min_core_hits` 存进去是 5.0，`distinctive_weighting` 是 1.0，
    不转类型会让 `top_n` 变成 `5.0` 参与切片（能跑但读起来像 bug）。
    """
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return _default_for(spec), True
    if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
        return _default_for(spec), True

    clamped = max(spec.minimum, min(spec.maximum, value))
    was_clamped = clamped != value

    if spec.kind == "bool":
        # 布尔项也要先钳再判真：直接 `value != 0` 会把 -1 判成 True——
        # 写「-1」本意多半是关掉，结果打开了，方向正好相反。
        # 区间内的 0.5 仍算真：只有开和关两态，不存在「开一半」。
        return clamped != 0, was_clamped
    if spec.kind == "int":
        rounded = float(round(clamped))
        return int(rounded), was_clamped or rounded != clamped
    return clamped, was_clamped


def _default_for(spec: WeightSpec):
    return getattr(MatchingWeights(), spec.attr)


def parse_weight_input(spec: WeightSpec, raw) -> tuple[float | int | bool, bool]:
    """写入口专用的取值解析：**不兜底**，非数值直接抛 `ValueError`。

    与 `coerce_weight` 的区别正是要不要兜底。`coerce_weight` 给读表用——
    库里出现脏数据时不能让整次匹配 500，回落默认是合理的。但写入口不能这样：
    医生传 `"abc"` 却被静默改成默认值 3.0 并返回 200，他看到的「改成了 3.0」
    其实是他的输入被丢掉了。这正是 `base_weight` 注释里警告过的那类静默参数变更，
    而它会出现在最需要留痕的地方——权重写接口。

    越界值仍然钳制而不报错：那是有意的输入（想调到 999），钳到上限并
    告知是合理的；非数值是手滑，应当拒绝而不是猜他的意思。
    """
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{spec.label}（{spec.rule_id}）必须是数值，收到 {raw!r}") from exc
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError(f"{spec.label}（{spec.rule_id}）不能是 NaN 或无穷大")

    clamped = max(spec.minimum, min(spec.maximum, value))
    was_clamped = clamped != value

    if spec.kind == "bool":
        return clamped != 0, was_clamped
    if spec.kind == "int":
        rounded = float(round(clamped))
        return int(rounded), was_clamped or rounded != clamped
    return clamped, was_clamped


def base_weight(spec: WeightSpec, config_values: dict | None = None) -> float:
    """权重基准值：历史 5 项认配置（环境变量可覆盖），其余取引擎默认值。

    播种（`init_db.seed_matching_rules`）与读表兜底（`api/matching._weights`）
    必须用同一口径——两处各写一遍的话，种子值与兜底值一旦不同，
    「把这一行从表里删掉」就会变成一次静默的参数变更，而且不报错。
    """
    if spec.config_attr and config_values and spec.config_attr in config_values:
        return float(config_values[spec.config_attr] or 0)
    return float(_default_for(spec))


def weights_fingerprint(weights: "MatchingWeights") -> str:
    """生效权重的指纹：同一组取值 → 同一个串，与字段顺序、调用时间无关。

    回答「这两次打分用的权重是不是同一套」。算法版本回答不了这个问题——
    权重改了算法版本不变，没有指纹就只剩「看起来一样」。
    """
    import hashlib

    parts = [f"{spec.rule_key}={getattr(weights, spec.attr)!r}" for spec in WEIGHT_SPECS]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]


def weight_conflicts(weights: "MatchingWeights") -> list[str]:
    """交叉校验：单条合法但组合起来会静默失效的配置。

    `idf_floor > idf_cap` 时 `_idf_multiplier` 里的 `max(floor, min(cap, x))`
    恒等于 `floor`，区分度加权等于整体关闭——症状是「系数全是 0.5」，
    既不报错也不像坏了。这类失效必须有人主动查，所以在这里列出来。

    注意这里的入参是**已钳制**的权重。钳制之前的问题（如 `top_n` 写到 1）
    由 `coerce_weight` 在写入口挡下，写入口也会把钳制事实返回给调用方；
    这里只管钳制之后仍然危险、且无法靠单条区间拦住的组合。
    """
    warnings: list[str] = []
    if weights.idf_cap <= 0 and weights.idf_floor <= 0:
        # 系数公式是 `max(floor, min(cap, x))`，两者都为 0 时系数恒为 0：
        # 所有症状得分归零，匹配永远返回 0 分，整台引擎静默关掉。
        # 而这套配置落在 W-09 / W-10 各自的合法区间里，单条校验拦不住。
        warnings.append(
            f"idf_cap（{weights.idf_cap}）与 idf_floor（{weights.idf_floor}）都不大于 0："
            "区分度系数恒为 0，所有症状得分归零，匹配将永远返回 0 分"
        )
    elif weights.idf_floor > weights.idf_cap:
        warnings.append(
            f"idf_floor（{weights.idf_floor}）大于 idf_cap（{weights.idf_cap}）："
            "区分度系数恒等于 idf_floor，区分度加权实际已失效"
        )
    elif weights.idf_cap <= 0:
        # cap 为 0 时 `min(cap, x)` 恒为 0，系数退化成常数 floor，不再区分任何症状。
        warnings.append(
            f"idf_cap（{weights.idf_cap}）不大于 0：区分度系数恒等于 idf_floor"
            f"（{weights.idf_floor}），区分度加权不再区分任何症状，实际已失效"
        )
    if weights.core < weights.secondary:
        warnings.append(
            f"核心症状权重（{weights.core}）低于次要症状权重（{weights.secondary}）："
            "核心与次要的症状学主次关系被反转"
        )
    if weights.top_n < 3:
        # 只在直接构造 `MatchingWeights`（绕过钳制）时才可能出现；
        # 走接口写入的值已被 `coerce_weight` 钳到 3 以上。
        warnings.append(
            f"top_n（{weights.top_n}）小于 3：领域红线 3 要求至少返回 Top-3 候选，"
            "打分时已按 3 兜底，但排序截断会先丢掉本该入选的候选"
        )
    return warnings


@dataclass
class MatchingWeights:
    core: float = 3.0
    secondary: float = 1.0
    history_bonus: float = 15.0
    protective_penalty: float = 2.0
    temperature: float = 10.0
    global_threshold: float = 60.0
    top_n: int = 5
    # 区分度加权：共享症状（很多病都有）权重下调，独有症状上调
    distinctive_weighting: bool = True
    idf_floor: float = 0.5
    idf_cap: float = 2.0
    # 症状组合命中时的额外加分（以一个核心症状的权重量级计）
    pattern_bonus: float = 3.0
    # 误报控制：核心症状命中数低于该值时，提醒等级下调一级
    min_core_hits: int = MIN_CORE_HITS_FOR_ALERT

    def to_dict(self) -> dict[str, float | int | bool]:
        # 走 dataclasses 而不是手写字典：手写清单加字段必漏，
        # 契约里 `GET /matching/thresholds` 的 weights 就漏过 top_n。
        from dataclasses import asdict

        return asdict(self)


@dataclass
class MatchOutcome:
    candidates: list[dict] = field(default_factory=list)
    alert: dict = field(default_factory=dict)
    thresholds: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)
    # 本次打分用的算法版本与权重指纹（缺省值仅供单测构造，不参与生产路径）
    rule_version: str = ENGINE_RULE_VERSION
    weights_fingerprint: str = ""
    # 交叉校验告警：单条合法但组合失效的配置，接口层原样透出
    weight_warnings: list[str] = field(default_factory=list)


def _normalize_text(text: str) -> str:
    return (text or "").strip().lower().replace(" ", "")


def build_evidence(
    scale_flags: list[dict],
    extracted_symptoms: list[dict],
    conditions: list[str],
) -> dict[str, Any]:
    """把量表阳性标记、抽取症状、既往病史汇总成证据集合。

    extracted_symptoms 元素需带 `source`（dialogue / preconsult），用于前端区分证据来源。
    """
    symptoms: dict[str, dict] = {}
    for flag in scale_flags:
        for code in flag.get("symptom_codes", []):
            entry = symptoms.setdefault(
                code, {"code": code, "term": symptom_term(code), "sources": [], "weight": "secondary"}
            )
            entry["sources"].append("scale")
    for item in extracted_symptoms:
        code = item.get("code")
        if not code:
            continue
        source = item.get("source", "dialogue")
        entry = symptoms.setdefault(
            code, {"code": code, "term": symptom_term(code), "sources": [], "weight": "secondary"}
        )
        if source not in entry["sources"]:
            entry["sources"].append(source)
    return {
        "symptoms": list(symptoms.values()),
        "symptom_codes": set(symptoms.keys()),
        "conditions": [_normalize_text(c) for c in conditions if c],
    }


def _history_match(disease: dict, conditions: set[str]) -> bool:
    names = [disease.get("name", "")] + list(disease.get("aliases", []) or [])
    for name in names:
        normalized = _normalize_text(name)
        if not normalized:
            continue
        for condition in conditions:
            if normalized and (normalized == condition or normalized in condition or condition in normalized):
                return True
    return False


def _document_frequency(diseases: list[dict]) -> dict[str, int]:
    """统计每个症状出现在多少个病种里（区分度的分母）。"""
    counter: dict[str, int] = {}
    for disease in diseases:
        payload = disease.get("payload") or disease
        codes = {item.get("code", "") for item in payload.get("symptoms", []) or []}
        for code in codes:
            if code:
                counter[code] = counter.get(code, 0) + 1
    return counter


def _idf_multiplier(code: str, df: dict[str, int], total: int, floor: float, cap: float) -> float:
    """区分度系数：出现在越多病种的症状，权重越低。

    命中 1 个病种 → cap（2.0，独有症状，说明力强）；
    命中全部病种 → floor（0.5，共享症状，说明力弱）。
    """
    if total <= 0:
        return 1.0
    seen = df.get(code, 0)
    if seen <= 0:
        return cap
    raw = math.log(1 + total / seen)
    normalized = raw / math.log(1 + total)
    return max(floor, min(cap, normalized * cap))


def _spec_by_attr() -> dict[str, WeightSpec]:
    return {spec.attr: spec for spec in WEIGHT_SPECS}


_SPEC_BY_ATTR = _spec_by_attr()


def _weight_rule_id(attr: str) -> str:
    """取某个权重字段对应的规则编号；未登记的字段返回空串而不是抛错。

    返回空串而不是 KeyError：加权重字段时忘了登记 `WeightSpec`，不该让整次
    匹配 500，而该让这一项少个编号——缺失是可见的，崩溃是看不见的。
    """
    spec = _SPEC_BY_ATTR.get(attr)
    return spec.rule_id if spec else ""


def _explain(judgement: str, *weight_attrs: str) -> list[str]:
    """组装一条可解释项的规则编号：判定规则在前，取值来源在后。"""
    ids = [judgement]
    for attr in weight_attrs:
        rule_id = _weight_rule_id(attr)
        if rule_id and rule_id not in ids:
            ids.append(rule_id)
    return ids


def _hit_rule_note(weight: str, base: float, multiplier: float, weights: "MatchingWeights") -> str:
    """命中症状的算式说明：写清算式，别只给编号。

    编号能查表，但查表要跨文件；算式直接写在命中项旁边，复盘时不用来回跳。
    """
    rule_id = _weight_rule_id("core" if weight == "core" else "secondary")
    if weights.distinctive_weighting:
        return f"{rule_id} 基准 {base} × 区分度系数 {round(multiplier, 2)} = {round(base * multiplier, 2)}"
    return f"{rule_id} 基准 {base}（区分度加权已关闭，系数取 1.0）"


def _score_breakdown(
    *,
    hit: list[dict],
    excluded: list[dict],
    pattern_total: float,
    raw: float,
    max_possible: float,
    match_score: float,
) -> dict:
    """把匹配度拆成可核对的加总项。

    单独给这一块是因为 `match_score` 有个容易被忽略的性质：分母 `max_possible`
    只含症状项，不含既往病史加分与症状组合加分。所以这两项一旦命中，
    `raw` 可以超过 `max_possible`，匹配度被 `min(100, …)` 截断——截断之后
    各分项加起来**对不上** 100。不把这一点显式写出来，复盘的人会以为算错了。
    """
    symptom_points = round(sum(item.get("points", 0) for item in hit if item.get("weight") != "history"), 2)
    history_points = round(sum(item.get("points", 0) for item in hit if item.get("weight") == "history"), 2)
    penalty_points = round(sum(item.get("points", 0) for item in excluded), 2)
    pattern_points = round(pattern_total, 2)
    unclamped = 0.0 if max_possible <= 0 else raw / max_possible * 100.0
    return {
        "symptom_points": symptom_points,
        "history_points": history_points,
        "penalty_points": penalty_points,
        "pattern_points": pattern_points,
        "raw_score": round(raw, 2),
        "max_possible": round(max_possible, 2),
        "match_score": round(match_score, 2),
        "clamped": bool(max_possible > 0 and unclamped > 100.0),
        "formula": "匹配度 = (症状得分 + 病史加分 + 组合加分 + 扣分) ÷ 症状满分 × 100，上限 100",
        "note": (
            "分母只含症状项，不含既往病史与症状组合加分；这两项命中时分子可超分母，"
            "匹配度按 100 封顶，此时各分项之和大于 100 属正常。"
        ),
    }


def _annotate_distinctiveness(candidates: list[dict]) -> None:
    """标注区分性症状与共享症状，回答「为什么是它而不是别的」。

    同一症状若被多个候选同时命中，说明该症状区分度低（很多病都有）；
    只被本候选命中，则是该病的区分性线索。
    """
    owners: dict[str, list[str]] = {}
    for candidate in candidates:
        for item in candidate.get("hit_symptoms", []):
            code = item.get("code", "")
            if not code or code.startswith(("history:", "pattern:")):
                continue
            owners.setdefault(code, []).append(candidate["disease_code"])

    for candidate in candidates:
        distinctive: list[dict] = []
        shared: list[dict] = []
        for item in candidate.get("hit_symptoms", []):
            code = item.get("code", "")
            if not code or code.startswith(("history:", "pattern:")):
                continue
            others = [owner for owner in owners.get(code, []) if owner != candidate["disease_code"]]
            if others:
                item["shared_with"] = others
                shared.append(
                    {
                        "code": code,
                        "term": item.get("term", code),
                        "shared_with": others,
                        "probe": symptom_probe(code),
                        "note": f"该症状在 {len(others) + 1} 个候选中同时出现，区分度低",
                    }
                )
            else:
                distinctive.append(
                    {
                        "code": code,
                        "term": item.get("term", code),
                        "weight": item.get("weight"),
                        "distinctive": item.get("distinctive"),
                        "probe": symptom_probe(code),
                        "note": "仅本候选命中，是支持本病的关键线索",
                    }
                )
        candidate["distinctive_symptoms"] = distinctive
        candidate["shared_symptoms"] = shared


def run_matching(
    diseases: list[dict],
    evidence: dict,
    weights: MatchingWeights,
    thresholds: dict[str, float],
) -> MatchOutcome:
    """执行匹配，返回 Top-N 候选与分级提醒。

    每个命中项、扣分项、组合项都带 `rule_ids`，指向本次打分实际用到的规则编号
    （判定规则 J-xx 在前，取值来源 W-xx 在后）。复盘时按编号查权重表即可还原
    「这一分是怎么来的」，不必再去比对快照猜。
    """
    symptom_codes: set[str] = evidence.get("symptom_codes", set())
    conditions: set[str] = evidence.get("conditions", set())

    # 区分度系数：共享症状（很多病都有）权重下调，独有症状上调
    df = _document_frequency(diseases)
    total_diseases = len(diseases)

    scored: list[dict] = []
    for disease in diseases:
        payload = disease.get("payload") or disease
        symptom_list = payload.get("symptoms", []) or []
        if not symptom_list:
            continue
        hit: list[dict] = []
        missing: list[dict] = []
        raw = 0.0
        max_possible = 0.0
        core_hits = 0
        for symptom in symptom_list:
            code = symptom.get("code", "")
            weight = symptom.get("weight", "secondary")
            base = weights.core if weight == "core" else weights.secondary
            multiplier = (
                _idf_multiplier(code, df, total_diseases, weights.idf_floor, weights.idf_cap)
                if weights.distinctive_weighting
                else 1.0
            )
            score = base * multiplier
            max_possible += score
            if code in symptom_codes:
                raw += score
                if weight == "core":
                    core_hits += 1
                # 区分度加权关掉时系数恒为 1.0，此时 J-02 不该出现在规则编号里——
                # 列一个没生效的规则会让人以为它参与了这一分。
                weight_attr = "core" if weight == "core" else "secondary"
                rule_ids = _explain("J-01", weight_attr)
                if weights.distinctive_weighting:
                    rule_ids = _explain("J-01", weight_attr, "idf_floor", "idf_cap")
                    rule_ids.insert(1, "J-02")
                hit.append(
                    {
                        "code": code,
                        "term": symptom_term(code),
                        "weight": weight,
                        "points": round(score, 2),
                        "distinctive": round(multiplier, 2),
                        "shared_with": [],
                        "rule_ids": rule_ids,
                        "rule_note": _hit_rule_note(weight, base, multiplier, weights),
                    }
                )
            else:
                missing.append({"code": code, "term": symptom_term(code), "weight": weight})

        history_hit = _history_match(disease, conditions)
        if history_hit:
            raw += weights.history_bonus
            matched_names = [
                condition
                for condition in conditions
                if any(
                    _normalize_text(alias) in condition or condition in _normalize_text(alias)
                    for alias in [disease.get("name", "")] + list(disease.get("aliases", []) or [])
                    if _normalize_text(alias)
                )
            ]
            hit.append(
                {
                    "code": f"history:{disease.get('code', '')}",
                    "term": "既往病史：" + "、".join(matched_names or [disease.get("name", "")]),
                    "weight": "history",
                    "points": weights.history_bonus,
                    "rule_ids": _explain("J-03", "history_bonus"),
                    "rule_note": f"既往病史命中，按 W-03 加 {weights.history_bonus} 分",
                }
            )

        # 同症多病鉴别：缺少鉴别特征时扣分
        excluded: list[dict] = []
        penalty_total = 0.0
        for differential in payload.get("differentials", []) or []:
            features = differential.get("features", []) or []
            if features and not any(feature in symptom_codes for feature in features):
                points = float(differential.get("points", 0) or 0)
                if points < 0:
                    penalty_total += points
                excluded.append(
                    {
                        "vs_code": differential.get("vs_code", ""),
                        "reason": differential.get("reason", ""),
                        "points": points,
                        "rule_ids": ["J-04"],
                        "rule_note": "疾病库条目自带扣分值，不走权重表",
                    }
                )

        # 保护性征象：命中则直接削弱本病可能（比鉴别扣分更直接）
        protective_hits = [
            item
            for item in payload.get("protective_signs", []) or []
            if item.get("code") in symptom_codes
        ]
        for item in protective_hits:
            points = -weights.protective_penalty
            penalty_total += points
            excluded.append(
                {
                    "vs_code": "",
                    "reason": f"出现保护性征象「{item.get('term', '')}」：{item.get('note', '')}",
                    "points": points,
                    "rule_ids": _explain("J-05", "protective_penalty"),
                    "rule_note": f"命中保护性征象，按 W-04 扣 {weights.protective_penalty} 分",
                }
            )

        # 扣分封顶：不超过命中得分的 50%，避免把已有证据完全抹掉
        capped_penalty = max(penalty_total, -raw * 0.5) if raw > 0 else 0.0
        if capped_penalty != penalty_total:
            excluded.append(
                {
                    "vs_code": "",
                    "reason": "鉴别与保护征象扣分已按命中得分的 50% 封顶，保留证据可见性",
                    "points": round(capped_penalty - penalty_total, 2),
                    "rule_ids": ["J-06"],
                    "rule_note": f"原始扣分 {round(penalty_total, 2)}，按命中得分 {round(raw, 2)} 的 50% 封顶",
                }
            )
        raw = raw + capped_penalty

        # 红旗征：命中即高度提示急症，提醒等级不得被降级
        red_flag_hits = [
            item for item in payload.get("red_flags", []) or [] if item.get("code") in symptom_codes
        ]

        # 高危因素：条目带 code 且命中时，标记为该老人已具备的高危因素
        risk_factor_hits = [
            item
            for item in payload.get("risk_factors", []) or []
            if item.get("code") and item.get("code") in symptom_codes
        ]

        # 症状组合模式：医生看的是「组合」而非单个症状，组合全中额外加分
        pattern_hits: list[dict] = []
        pattern_total = 0.0
        for pattern in payload.get("patterns", []) or []:
            codes = [code for code in pattern.get("symptoms", []) or [] if code]
            if len(codes) < 2:
                continue
            if all(code in symptom_codes for code in codes):
                # 疾病库条目自带 bonus 时以条目为准，此时 W-11 不参与，
                # 规则编号里就不该列它——列了会让人以为去权重表能查到这一分。
                explicit = pattern.get("bonus")
                bonus = float(explicit if explicit is not None else weights.pattern_bonus)
                raw += bonus
                pattern_total += bonus
                pattern_hits.append(
                    {
                        "code": f"pattern:{disease.get('code', '')}:{len(codes)}",
                        "term": pattern.get("note", "症状组合命中"),
                        "weight": "pattern",
                        "points": bonus,
                        "symptoms": codes,
                        "rule_ids": _explain("J-07", "pattern_bonus") if explicit is None else ["J-07"],
                        "rule_note": (
                            f"组合全中，按 W-11 加 {weights.pattern_bonus} 分"
                            if explicit is None
                            else f"组合全中，按疾病库条目自带加分 {bonus}（不走 W-11）"
                        ),
                    }
                )

        match_score = 0.0 if max_possible <= 0 else max(0.0, min(100.0, raw / max_possible * 100.0))
        scored.append(
            {
                "disease_code": disease.get("code", ""),
                "disease_name": disease.get("name", ""),
                "system": disease.get("system", ""),
                "risk_level": payload.get("risk_level", "observe"),
                "raw_score": round(raw, 2),
                "match_score": round(match_score, 2),
                "hit_symptoms": hit,
                "pattern_hits": pattern_hits,
                "missing_symptoms": missing,
                "excluded_reasons": excluded,
                "red_flags": red_flag_hits,
                "protective_signs": protective_hits,
                "risk_factor_hits": risk_factor_hits,
                "risk_factors": payload.get("risk_factors", []),
                "core_hits": core_hits,
                "history_hit": history_hit,
                "advice": payload.get("advice", {}),
                "review_status": disease.get("review_status", "draft_pending_medical_review"),
                "evidence_insufficient": False,
                "score_breakdown": _score_breakdown(
                    hit=hit,
                    excluded=excluded,
                    pattern_total=pattern_total,
                    raw=raw,
                    max_possible=max_possible,
                    match_score=match_score,
                ),
            }
        )

    scored.sort(key=lambda item: item["raw_score"], reverse=True)

    # 参考概率：softmax 归一化（相对可能性，不是患病概率）
    temperature = max(weights.temperature, 0.1)
    positives = [item for item in scored if item["raw_score"] > 0]
    if positives:
        max_raw = max(item["raw_score"] for item in positives)
        exps = {item["disease_code"]: math.exp((item["raw_score"] - max_raw) / temperature) for item in positives}
        total = sum(exps.values()) or 1.0
        for item in scored:
            item["ref_probability"] = round(exps.get(item["disease_code"], 0.0) / total * 100.0, 2)
    else:
        for item in scored:
            item["ref_probability"] = 0.0

    # 红线 3「至少返回 Top-3」是硬约束：MatchingWeights 可被直接构造（如评测脚本、
    # 单测），绕过 coerce_weight 的钳制把 top_n 设成 1~2 时，截断会把本来有分的
    # 第三名切掉，再被补位逻辑当成「证据不足」拉回来并清零——分数被凭空抹掉。
    # 这里按 3 兜底，与权重表的钳制形成两道防线。
    effective_top_n = max(3, int(weights.top_n or 0))
    candidates = [item for item in scored if item["raw_score"] > 0][:effective_top_n]

    # 至少返回 Top-3：证据不足时用库内其它疾病补位并标注证据不足
    if len(candidates) < 3:
        seen = {item["disease_code"] for item in candidates}
        for item in scored:
            if len(candidates) >= 3:
                break
            if item["disease_code"] in seen:
                continue
            padded = dict(item)
            padded["evidence_insufficient"] = True
            padded["match_score"] = 0.0
            padded["ref_probability"] = 0.0
            # 补位候选的分值被清零了，原来的 score_breakdown 不能直接留着——
            # 它记的是清零之前的 raw 与匹配度，与展示的 0 分对不上。
            padded["score_breakdown"] = {
                **item.get("score_breakdown", {}),
                "match_score": 0.0,
                "raw_score": 0.0,
                "clamped": False,
                "note": "本候选为证据不足补位，分值已清零，不参与阈值判定。",
            }
            padded["pad_rule_ids"] = ["J-11"]
            candidates.append(padded)
            seen.add(item["disease_code"])

    for rank, item in enumerate(candidates, start=1):
        item["rank"] = rank

    _annotate_distinctiveness(candidates)

    alert = _decide_alert(candidates, thresholds, weights)
    return MatchOutcome(
        candidates=candidates,
        alert=alert,
        thresholds=dict(thresholds),
        evidence={"symptom_codes": sorted(symptom_codes), "conditions": sorted(conditions)},
        rule_version=ENGINE_RULE_VERSION,
        weights_fingerprint=weights_fingerprint(weights),
        weight_warnings=weight_conflicts(weights),
    )


def _decide_alert(candidates: list[dict], thresholds: dict[str, float], weights: MatchingWeights) -> dict:
    """分级提醒判定，含误报控制。

    返回体带 `decision_rules`：本次等级实际走到了哪几条判定规则。
    只列**真正生效**的——没触发降级就不列 J-10，否则读的人会以为降过级。
    """
    global_threshold = float(thresholds.get("global", weights.global_threshold))
    if not candidates:
        return {
            "level": "observe",
            "level_label": LEVEL_LABELS["observe"],
            "message": "本次未匹配到明显风险，纳入随访观察，下次评估重点跟踪。",
            "department": "",
            "disclaimer": DISCLAIMER,
            "triggered": False,
            "threshold": global_threshold,
            "decision_rules": [],
        }

    top = candidates[0]
    threshold = float(thresholds.get(top["disease_code"], global_threshold))
    level = "observe"
    decision_rules: list[str] = []
    if top["match_score"] >= threshold:
        level = top.get("risk_level", "urgent")
        decision_rules.append("J-08")
    elif top["match_score"] >= threshold * 0.8:
        # 0.8 倍阈值进「择期就诊」是 J-08 的第二个分支，不是独立规则。
        # 两个分支都命中时（如 match_score 刚好过阈值且病种 risk_level 是 observe）
        # 编号必须去重，否则读的人会以为有两套阈值判定。
        level = "elective"
        decision_rules.append("J-08")
    else:
        # 没过阈值也是判定结果：观察级是「判定为未达阈值」，不是「没判定」。
        decision_rules.append("J-08")

    # 红旗征托底：命中即高度提示急症，提醒等级不得低于 urgent（病种本身为急症则直接 immediate）
    red_flags = top.get("red_flags") or []
    upgrade_reason = ""
    if red_flags:
        floor = "immediate" if top.get("risk_level") == "immediate" else "urgent"
        if LEVEL_ORDER.get(level, 0) < LEVEL_ORDER.get(floor, 0):
            upgrade_reason = f"命中急症红旗征，提醒等级提升为「{LEVEL_LABELS[floor]}」"
            level = floor
            decision_rules.append("J-09")

    # 误报控制：核心症状证据不足 → 降级一级；但命中红旗征时不得降级
    if level in {"immediate", "urgent", "elective"}:
        insufficient = top.get("evidence_insufficient") or top.get("core_hits", 0) < weights.min_core_hits
        if insufficient and not red_flags:
            level = {"immediate": "urgent", "urgent": "elective", "elective": "observe"}.get(level, level)
            downgrade_reason = "核心症状证据不足，提醒等级已下调一级"
            decision_rules.extend(["J-10", _weight_rule_id("min_core_hits")])
        elif insufficient and red_flags:
            downgrade_reason = "核心症状证据不足，但命中红旗征，提醒等级不予下调"
            # 红旗托底压过了降级：J-10 被 J-09 拦住，这里必须记上，
            # 否则「为什么证据不足却还是尽快就医」在规则编号里查不到答案。
            decision_rules.append("J-10")
        else:
            downgrade_reason = ""
    else:
        downgrade_reason = ""

    advice = top.get("advice") or {}
    department = advice.get("department", "")
    message = advice.get("text") or f"本次评估提示需要关注「{top['disease_name']}」，建议尽快到{department or '相关科室'}就诊。"
    if red_flags:
        flag_text = "、".join(item.get("term", "") for item in red_flags if item.get("term"))
        message = f"命中急症红旗征（{flag_text}）。{message}"
    if upgrade_reason:
        message = f"{message}（{upgrade_reason}）"
    if downgrade_reason:
        message = f"{message}（{downgrade_reason}）"

    return {
        "level": level,
        "level_label": LEVEL_LABELS.get(level, "居家观察"),
        "message": message,
        "department": department,
        "disclaimer": DISCLAIMER,
        "triggered": level in {"immediate", "urgent"},
        "threshold": threshold,
        "top_disease": top["disease_name"],
        "match_score": top["match_score"],
        "ref_probability": top["ref_probability"],
        "red_flags": red_flags,
        "decision_rules": decision_rules,
        "downgrade_reason": downgrade_reason,
    }
