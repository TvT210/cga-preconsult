"""采集质量校验：判断一份问卷「答得靠不靠得住」。

A 线负责采集与判读，判读的可信度取决于采集本身。量表总分是算出来的，
算得对不对有 `evidence` 的自洽校验兜着；但「这份问卷是不是认真答的」没人看：
老人手快连点、家属全程代答、中途跳过一半题目，总分照样算得出一个漂亮数字，
复核的人却看不出任何异常。

本模块只做提示，不做判废——任何一条命中都不改总分、不改判读等级，
也不阻止提交。理由很实在：老人手速快是常态，家属代答在临床上完全合法，
把「快」直接当成「假」是越界的。这里给出的是「建议核实」的线索，
最终判断留给人。

四个检查点：

- 作答过快：整卷平均每题过短，或秒答题占比过高；
- 连点同一个：连续多题选了同一选项，容易把有问题的题一路点过去；
- 缺项与跳过：没答的题不会计分，结论的覆盖范围因此变窄；
- 代答为主：结论建立在转述而非本人陈述上，复核时要打折看。

节奏怎么算（A-11 起）：优先用老人端逐题计时上报的 `duration_ms`；
没有实测时长的历史数据退回相邻时间戳差值，并把「超过 15 分钟」的间隔
排除在外——断点续填隔天接着答，那不是思考时长。

阈值（A-12 起）：可以由 `CGA_QUALITY_*` 环境变量或 `config.yaml` 覆盖，
`source` 字段说明本次用的是默认值还是配置值，避免看到提示的人
以为标准是拍脑袋定的。

按量表分档（A-16 起）：不同量表的作答节奏差得很远——B.9 居家环境筛查表
14 题全是「是/否」，连选「否」是常态；B.14 / B.17 只有 1 题，「连续几题」
根本无从谈起。全局一套阈值做不到两头合适，所以 `config.yaml` 的
`quality_scale_overrides` 可以按量表 code 只覆盖要改的字段，
装配顺序是「默认值 → 全局配置 → 量表条目」，命中分档时 `source=scale`。
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

# 默认阈值。改这里会改变全系统的判定口径，因此运行期请优先用配置覆盖。
# 单题作答快于该秒数视为秒答；整卷平均每题快于该值视为整体过快。
FAST_ITEM_SECONDS = 1.0
FAST_AVERAGE_SECONDS = 3.0
# 连续多少题选同一选项才算「一路点同一个」。
# 取 5 是尺度权衡：3 题在「是/否」型量表里太常见，8 题又会漏掉真正连点一半的情况。
STRAIGHT_RUN_LIMIT = 5
# 代答占比达到该值说明结论基本来自转述。
PROXY_RATIO_LIMIT = 0.8
# 时间戳兜底时，超过该值的间隔视为「中途离开了」，不计入平均。
# 15 分钟：一道量表题认真想再久也到不了这个量级，超过了多半是接电话、吃饭、
# 第二天接着填（A-5 断点续填）。不剔除的话，一次续填就能把平均值拉到几万秒，
# 「答得比较快」永远不触发。
MAX_GAP_SECONDS = 900.0

ANSWERED = "answered"
SKIPPED = "skipped"
UNANSWERED = "unanswered"

# 用实测时长还是时间戳兜底，至少要有这么多题测到，且覆盖到已答的一半，
# 否则「平均每题」只代表一小撮题，不如退回时间戳口径。
DURATION_MIN_ITEMS = 2
DURATION_MIN_COVERAGE = 0.5

LEVEL_LABEL = {"ok": "未见异常", "attention": "建议留意", "suspect": "建议先核实"}


@dataclass(frozen=True)
class Thresholds:
    """一套判定阈值。

    单独成一个对象而不是读模块常量，是为了让「按机构校准」成为可能：
    接口从配置装配一套、单测自己造一套，两边都不用改源码。
    """

    fast_item_seconds: float = FAST_ITEM_SECONDS
    fast_average_seconds: float = FAST_AVERAGE_SECONDS
    straight_run_limit: int = STRAIGHT_RUN_LIMIT
    proxy_ratio_limit: float = PROXY_RATIO_LIMIT
    max_gap_seconds: float = MAX_GAP_SECONDS
    # default / config / scale，随结果回传，说明这套数字从哪来。
    source: str = "default"
    # 分档生效的量表 code（大写）；没走分档时为空串（A-16）。
    scale_code: str = ""
    # 由量表分档条目指定的字段，按固定顺序；没走分档时为空元组（A-16）。
    overridden: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "fast_item_seconds": self.fast_item_seconds,
            "fast_average_seconds": self.fast_average_seconds,
            "straight_run_limit": self.straight_run_limit,
            "proxy_ratio_limit": self.proxy_ratio_limit,
            "max_gap_seconds": self.max_gap_seconds,
            "source": self.source,
            "scale_code": self.scale_code,
            "overridden": list(self.overridden),
        }


DEFAULT_THRESHOLDS = Thresholds()

# 量表分档能覆盖的字段（A-16）。顺序固定：`overridden` 与归一化输出都按它排，
# 这样同一条配置不管写在前还是在后，回传的字段顺序都一样。
OVERRIDABLE_FIELDS = (
    "fast_item_seconds",
    "fast_average_seconds",
    "straight_run_limit",
    "proxy_ratio_limit",
    "max_gap_seconds",
)
_INT_FIELDS = {"straight_run_limit"}


def _valid_override(field: str, value):
    """校验单个分档值；不合法返回 None，调用方丢弃该字段、退回全局值。

    这里刻意不抛异常：分档表是手写进 `config.yaml` 的，写错一个字段
    不该让服务起不来，更不该把其余写对的字段一起作废。
    """
    if isinstance(value, bool):
        # bool 是 int 的子类，不先拦掉的话 true 会被当成 1
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        # NaN 与任何数比较都是 False，放进去会让「答得比较快」静默失效
        return None
    if field in _INT_FIELDS:
        if not number.is_integer():
            return None
        count = int(number)
        # 连选 1 题不构成「连续」，下限取 2
        return count if count >= 2 else None
    if number <= 0:
        return None
    if field == "proxy_ratio_limit" and number > 1:
        return None
    return number


def normalize_scale_overrides(raw) -> dict[str, dict]:
    """把配置里的分档表归一成 `{量表 code: {字段: 值}}`（A-16）。

    - 量表 code 去首尾空白、转大写（`b.9`、` B.9 ` 与 `B.9` 等价）；
    - 只认 `OVERRIDABLE_FIELDS` 里的五个字段，未知字段忽略；
    - 非法值逐个丢弃，同一段里的其余合法字段照常保留；
    - 清洗后一个字段都不剩的条目直接丢掉，避免「有条目却没有任何字段生效」；
    - 归一后撞车的键，后出现的覆盖先出现的（与 dict 字面量的直觉一致）。
    """
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, dict] = {}
    for key, entry in raw.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            continue
        code = key.strip().upper()
        if not code:
            continue
        values: dict = {}
        for field in OVERRIDABLE_FIELDS:
            if field not in entry:
                continue
            value = _valid_override(field, entry[field])
            if value is not None:
                values[field] = value
        if values:
            cleaned[code] = values
    return cleaned


def thresholds_from_settings(cfg, scale_code: str | None = None) -> Thresholds:
    """从应用配置装配阈值；给了量表 code 且配置了分档时叠加量表条目（A-16）。

    装配顺序：代码默认值 → 全局配置 → 量表条目。

    `cfg` 只要求有同名属性，不 import `app.core.config`——服务层保持可单测，
    也不会因为配置模块加载顺序闹出循环引用。

    只有**有效**覆盖才把 `source` 标成 `scale`：量表条目被过滤空了就退回全局口径，
    不出现「source=scale 却没有任何字段来自量表」。
    """
    values = {
        "fast_item_seconds": float(getattr(cfg, "quality_fast_item_seconds", FAST_ITEM_SECONDS)),
        "fast_average_seconds": float(
            getattr(cfg, "quality_fast_average_seconds", FAST_AVERAGE_SECONDS)
        ),
        "straight_run_limit": int(getattr(cfg, "quality_straight_run_limit", STRAIGHT_RUN_LIMIT)),
        "proxy_ratio_limit": float(getattr(cfg, "quality_proxy_ratio_limit", PROXY_RATIO_LIMIT)),
        "max_gap_seconds": float(getattr(cfg, "quality_max_gap_seconds", MAX_GAP_SECONDS)),
    }
    defaults = {
        "fast_item_seconds": FAST_ITEM_SECONDS,
        "fast_average_seconds": FAST_AVERAGE_SECONDS,
        "straight_run_limit": STRAIGHT_RUN_LIMIT,
        "proxy_ratio_limit": PROXY_RATIO_LIMIT,
        "max_gap_seconds": MAX_GAP_SECONDS,
    }
    source = "default" if values == defaults else "config"
    code = (scale_code or "").strip().upper()
    overrides = normalize_scale_overrides(getattr(cfg, "quality_scale_overrides", None))
    if code and code in overrides:
        entry = overrides[code]
        values.update(entry)
        return Thresholds(
            **values,
            source="scale",
            scale_code=code,
            overridden=tuple(field for field in OVERRIDABLE_FIELDS if field in entry),
        )
    # 传了量表 code 但没有对应分档（或条目全被过滤）时，返回的仍是全局那套，
    # scale_code 留空——避免读的人以为分档生效了。
    return Thresholds(**values, source=source)


@dataclass(frozen=True)
class Sample:
    """一题在质量校验里的全部已知信息。

    刻意不直接吃 ORM 行：这一层是纯计算，能脱离数据库单测，
    也让「什么算一题」的口径写在接口里而不是散在判断里。
    """

    code: str
    # 选项文字。跳题、未答时为空——提示语里要能说清「连选了哪个答案」。
    label: str
    status: str
    answered_at: dt.datetime | None = None
    # self / proxy / staff
    source: str = "self"
    # 是否为「选一个」的题型：连点检查只对这类题有意义，
    # 填空题连着填一样的数字不算异常。
    selectable: bool = False
    # 老人端计时上报的单题停留时长；历史数据没有，保持 None。
    duration_ms: int | None = None

    @property
    def duration_seconds(self) -> float | None:
        if self.duration_ms is None:
            return None
        return self.duration_ms / 1000.0


def option_label(options: list[dict], value: str) -> str:
    """把存下来的原始值翻回选项文本；匹配不到时返回空串，不猜。"""
    for option in options:
        if str(option.get("value", "")) == str(value):
            return str(option.get("label", ""))
    return ""


def pace(
    stamps: list[dt.datetime],
    durations: list[float] | None = None,
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
) -> dict:
    """作答节奏：整卷平均每题秒数与「秒答」题数。

    两条口径，可信度不同：

    1. `durations`（逐题实测停留秒数）够用时以它为准——改答案不会把这一题的
       时长冲掉，断点续填也不会算出几万秒；
    2. 不够用时退回相邻时间戳差值，但**剔除超过 `max_gap_seconds` 的间隔**，
       并把它记进 `excluded_gaps`，让人看得出平均值不是拿满卷算的。

    返回里的 `source` 说明这份平均数是哪一种口径算出来的。
    """
    measured = [round(float(value), 3) for value in (durations or []) if value is not None]
    ordered = sorted(stamp for stamp in stamps if stamp is not None)
    span = round((ordered[-1] - ordered[0]).total_seconds(), 1) if len(ordered) >= 2 else None

    coverage = len(measured) / (len(ordered) or len(measured)) if (ordered or measured) else 0.0
    if len(measured) >= DURATION_MIN_ITEMS and coverage >= DURATION_MIN_COVERAGE:
        average = round(sum(measured) / len(measured), 1)
        return {
            "average_seconds": average,
            "fast_items": sum(1 for value in measured if value < thresholds.fast_item_seconds),
            # 有实测时长时，跨度用「累计作答时长」；它比墙上时钟更接近真实投入。
            "span_seconds": round(sum(measured), 1),
            "source": "duration",
            "measured_items": len(measured),
            "excluded_gaps": 0,
        }

    if len(ordered) < 2:
        return {
            "average_seconds": None,
            "fast_items": 0,
            "span_seconds": span,
            "source": "none",
            "measured_items": len(measured),
            "excluded_gaps": 0,
        }

    gaps = [(later - earlier).total_seconds() for earlier, later in zip(ordered, ordered[1:])]
    kept = [gap for gap in gaps if gap <= thresholds.max_gap_seconds]
    excluded = len(gaps) - len(kept)
    if not kept:
        return {
            "average_seconds": None,
            "fast_items": 0,
            "span_seconds": span,
            "source": "timestamp",
            "measured_items": len(measured),
            "excluded_gaps": excluded,
        }
    return {
        # 用相邻差值而不是「总时长 ÷ 题数」：后者在断点续填时会算出几万秒。
        "average_seconds": round(sum(kept) / len(kept), 1),
        "fast_items": sum(1 for gap in kept if gap < thresholds.fast_item_seconds),
        "span_seconds": span,
        "source": "timestamp",
        "measured_items": len(measured),
        "excluded_gaps": excluded,
    }


def longest_same_run(samples: list[Sample]) -> tuple[int, str]:
    """最长的一段「连续选同一选项」，返回 (题数, 那个选项的文字)。

    未作答、跳题、非选一题型都算断点：它们本身就说明这一段不是「一路点下去」。
    """
    best_len = 0
    best_label = ""
    run_len = 0
    run_value = ""
    run_label = ""

    for sample in samples:
        if sample.status != ANSWERED or not sample.selectable or sample.label == "":
            run_len = 0
            run_value = ""
            run_label = ""
            continue
        if run_len and sample.label == run_value:
            run_len += 1
        else:
            run_len = 1
            run_value = sample.label
            run_label = sample.label
        if run_len > best_len:
            best_len = run_len
            best_label = run_label
    return best_len, best_label


def _num(value: float) -> str:
    """去掉多余的小数尾巴：3.0 说成「3 秒」比「3.0 秒」像人话。"""
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _flag(code: str, severity: str, title: str, detail: str, advice: str) -> dict:
    return {"code": code, "severity": severity, "title": title, "detail": detail, "advice": advice}


def review(
    samples: list[Sample],
    thresholds: Thresholds = DEFAULT_THRESHOLDS,
    count_pending_as_missing: bool = True,
) -> dict:
    """算出一份问卷的采集质量画像。

    `level` 只有三档，且**不参与计分**：`ok` 无提示、`attention` 有线索可留意、
    `suspect` 建议医护先核实。三条都是给人看的话，不是机器判定。

    `count_pending_as_missing=False` 用于还没答完的问卷：没轮到的题不是「漏填」，
    算成缺项会让每一份填到一半的问卷都挂着一条「有题目没有填」。
    """
    total = len(samples)
    answered = [item for item in samples if item.status == ANSWERED]
    skipped = [item for item in samples if item.status == SKIPPED]
    unanswered = [item for item in samples if item.status == UNANSWERED]
    proxy = [item for item in answered if item.source == "proxy"]

    stamps = [item.answered_at for item in answered if item.answered_at is not None]
    durations = [
        item.duration_seconds for item in answered if item.duration_seconds is not None
    ]
    rhythm = pace(stamps, durations, thresholds)
    run_length, run_label = longest_same_run(samples)

    proxy_ratio = round(len(proxy) / len(answered), 3) if answered else 0.0
    missing = len(skipped) + (len(unanswered) if count_pending_as_missing else 0)
    flags: list[dict] = []
    levels: list[str] = []

    # 1. 作答过快
    average = rhythm["average_seconds"]
    fast_items = rhythm["fast_items"]
    fast_ratio = fast_items / len(answered) if answered else 0.0
    too_fast = (average is not None and average < thresholds.fast_average_seconds) or (
        len(answered) >= 5 and fast_ratio >= 0.3
    )
    if too_fast:
        severe = (average is not None and average < thresholds.fast_average_seconds / 2) or (
            fast_ratio >= 0.5
        )
        bits: list[str] = []
        if average is not None:
            bits.append(f"整卷平均每题 {_num(average)} 秒")
        if fast_items:
            bits.append(f"其中 {fast_items} 题间隔不足 {_num(thresholds.fast_item_seconds)} 秒")
        flags.append(
            _flag(
                "too_fast",
                "high" if severe else "medium",
                "答得比较快",
                "，".join(bits) + "。",
                "如果刚才有题目没看完就点了，可以告诉工作人员，请他陪你核对一遍。",
            )
        )
        levels.append("high" if severe else "medium")

    # 2. 连续选同一个
    if run_length >= thresholds.straight_run_limit:
        flags.append(
            _flag(
                "straight_lining",
                "high" if run_length >= thresholds.straight_run_limit * 2 else "medium",
                "连续几题选了同一个答案",
                f"有连续 {run_length} 题都选了「{run_label}」。",
                "一路点同一个选项时，真正有问题的题容易被带过去。如果有题是随手点的，"
                "现在说一声还来得及。",
            )
        )
        levels.append("high" if run_length >= thresholds.straight_run_limit * 2 else "medium")

    # 3. 缺项与跳过
    if missing:
        rate = missing / total if total else 0.0
        detail = f"共 {missing} 题没有作答"
        if skipped:
            detail += f"，其中 {len(skipped)} 题是主动跳过"
        flags.append(
            _flag(
                "missing_items",
                "high" if rate >= 0.2 else "medium",
                "有题目没有填",
                detail + "。",
                "没填的题不算分，医生看结果时会知道哪些方面是空的，可能请你补答。",
            )
        )
        levels.append("high" if rate >= 0.2 else "medium")

    # 4. 代答为主。代答本身合法，只提示「结论基于转述」，不降级为异常。
    if len(answered) >= 3 and proxy_ratio >= thresholds.proxy_ratio_limit:
        flags.append(
            _flag(
                "proxy_heavy",
                "low",
                "这份问卷主要由家属回答",
                f"{len(proxy)} 题由家属代答，占已答部分的 {round(proxy_ratio * 100)}%。",
                "家属转述和老人自己说会有差别，医生会把这一点考虑进去。",
            )
        )
        levels.append("low")

    if "high" in levels:
        level = "suspect"
        summary = "这份问卷的填写情况有些特别，医生会先核实再下结论。"
    elif flags:
        level = "attention"
        summary = f"有 {len(flags)} 处建议留意，医生看结果时会一并看到。"
    else:
        level = "ok"
        summary = "这份问卷填得比较完整，没有发现需要留意的地方。"

    return {
        "level": level,
        "level_label": LEVEL_LABEL[level],
        "summary": summary,
        "flags": flags,
        "metrics": {
            "total": total,
            "answered": len(answered),
            "skipped": len(skipped),
            "unanswered": len(unanswered),
            "proxy_answered": len(proxy),
            "proxy_ratio": proxy_ratio,
            "average_seconds": rhythm["average_seconds"],
            "span_seconds": rhythm["span_seconds"],
            "fast_items": fast_items,
            "longest_run": run_length,
            "longest_run_label": run_label,
            # 平均数是「实测时长」还是「时间戳兜底」算出来的，一并给出：
            # 两种口径的可信度不同，看数字的人有权知道。
            "average_source": rhythm["source"],
            "measured_items": rhythm["measured_items"],
            "excluded_gaps": rhythm["excluded_gaps"],
            "pending": 0 if count_pending_as_missing else len(unanswered),
        },
        # 阈值随结果一起返回，前端与报告可以直接说明「按什么标准算的」，
        # 免得看到提示的人以为是拍脑袋定的。
        "thresholds": thresholds.as_dict(),
    }
