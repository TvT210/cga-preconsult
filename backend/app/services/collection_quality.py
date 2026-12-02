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

阈值集中在本文件顶部，`evidence` 也引用同一套，避免两处各定一个「过快」。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

# 单题作答快于该秒数视为秒答；整卷平均每题快于该值视为整体过快。
FAST_ITEM_SECONDS = 1.0
FAST_AVERAGE_SECONDS = 3.0
# 连续多少题选同一选项才算「一路点同一个」。
# 取 5 是尺度权衡：3 题在「是/否」型量表里太常见，8 题又会漏掉真正连点一半的情况。
STRAIGHT_RUN_LIMIT = 5
# 代答占比达到该值说明结论基本来自转述。
PROXY_RATIO_LIMIT = 0.8

ANSWERED = "answered"
SKIPPED = "skipped"
UNANSWERED = "unanswered"

LEVEL_LABEL = {"ok": "未见异常", "attention": "建议留意", "suspect": "建议先核实"}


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


def option_label(options: list[dict], value: str) -> str:
    """把存下来的原始值翻回选项文本；匹配不到时返回空串，不猜。"""
    for option in options:
        if str(option.get("value", "")) == str(value):
            return str(option.get("label", ""))
    return ""


def pace(stamps: list[dt.datetime]) -> dict:
    """作答节奏：整卷平均每题秒数与「秒答」题数。

    用相邻作答时间差算单题耗时，而不是「总时长 ÷ 题数」——后者在断点续填
    （隔天再答）时会算出几万秒，完全没有参考价值。
    """
    ordered = sorted(stamp for stamp in stamps if stamp is not None)
    if len(ordered) < 2:
        return {"average_seconds": None, "fast_items": 0, "span_seconds": None}

    gaps = [(later - earlier).total_seconds() for earlier, later in zip(ordered, ordered[1:])]
    span = (ordered[-1] - ordered[0]).total_seconds()
    return {
        "average_seconds": round(span / len(gaps), 1),
        "fast_items": sum(1 for gap in gaps if gap < FAST_ITEM_SECONDS),
        "span_seconds": round(span, 1),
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


def review(samples: list[Sample]) -> dict:
    """算出一份问卷的采集质量画像。

    `level` 只有三档，且**不参与计分**：`ok` 无提示、`attention` 有线索可留意、
    `suspect` 建议医护先核实。三条都是给人看的话，不是机器判定。
    """
    total = len(samples)
    answered = [item for item in samples if item.status == ANSWERED]
    skipped = [item for item in samples if item.status == SKIPPED]
    unanswered = [item for item in samples if item.status == UNANSWERED]
    proxy = [item for item in answered if item.source == "proxy"]

    stamps = [item.answered_at for item in answered if item.answered_at is not None]
    rhythm = pace(stamps)
    run_length, run_label = longest_same_run(samples)

    proxy_ratio = round(len(proxy) / len(answered), 3) if answered else 0.0
    missing = len(skipped) + len(unanswered)
    flags: list[dict] = []
    levels: list[str] = []

    # 1. 作答过快
    average = rhythm["average_seconds"]
    fast_items = rhythm["fast_items"]
    fast_ratio = fast_items / len(answered) if answered else 0.0
    too_fast = (average is not None and average < FAST_AVERAGE_SECONDS) or (
        len(answered) >= 5 and fast_ratio >= 0.3
    )
    if too_fast:
        severe = (average is not None and average < FAST_AVERAGE_SECONDS / 2) or fast_ratio >= 0.5
        bits: list[str] = []
        if average is not None:
            bits.append(f"整卷平均每题 {_num(average)} 秒")
        if fast_items:
            bits.append(f"其中 {fast_items} 题间隔不足 {_num(FAST_ITEM_SECONDS)} 秒")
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
    if run_length >= STRAIGHT_RUN_LIMIT:
        flags.append(
            _flag(
                "straight_lining",
                "high" if run_length >= STRAIGHT_RUN_LIMIT * 2 else "medium",
                "连续几题选了同一个答案",
                f"有连续 {run_length} 题都选了「{run_label}」。",
                "一路点同一个选项时，真正有问题的题容易被带过去。如果有题是随手点的，"
                "现在说一声还来得及。",
            )
        )
        levels.append("high" if run_length >= STRAIGHT_RUN_LIMIT * 2 else "medium")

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
    if len(answered) >= 3 and proxy_ratio >= PROXY_RATIO_LIMIT:
        flags.append(
            _flag(
                "proxy_heavy",
                "low",
                "这份问卷主要由家属回答",
                f"{len(proxy)} 题由家属代答，占已答部分的 {round(proxy_ratio * 100)}%。",
                "家属转述和老人自己说会有出入，医生会把这一点考虑进去。",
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
        },
        # 阈值随结果一起返回，前端与报告可以直接说明「按什么标准算的」，
        # 免得看到提示的人以为是拍脑袋定的。
        "thresholds": {
            "fast_item_seconds": FAST_ITEM_SECONDS,
            "fast_average_seconds": FAST_AVERAGE_SECONDS,
            "straight_run_limit": STRAIGHT_RUN_LIMIT,
            "proxy_ratio_limit": PROXY_RATIO_LIMIT,
        },
    }
