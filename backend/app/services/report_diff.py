"""报告多版本差异比对：把两份报告的 11 个章节逐章对齐，输出「哪章变了」。

## 为什么需要它

`POST /reports` 每次调用都新建一个版本（v1、v2、v3…），不幂等。医生拿到 v2 时
只知道「和 v1 不一样」，但看不出**哪里**不一样：量表重做了？匹配重跑了？
还是只补了一段病史？逐章翻两份报告对比要几分钟，而报告有 11 章、每章还嵌着
候选病种与阳性清单这类结构化数据，人工比对容易漏掉「某一项从无到有」。

本模块只做**差异**，不做判断：不评价哪个版本更准、不推断变化原因、不合并两份报告。

## 比对的三个层次

`sections` 里每章的形态不同（字典 / 列表 / 列表套字典），所以按三层递归比：

1. **标量**：值不等即变化，直接给出变前变后。
2. **列表**：区分三种情况——新增项、删除项、同一项内部变了。
   列表项若是字典且带 `scale_code` / `disease_code` / `id` 之一，就以它为**身份键**
   做对齐（量表结果、匹配候选、随访计划都属此类）；否则按位置对齐。
3. **字典**：逐键递归，键只在一侧出现即为新增或删除。

## 刻意不比对的两类字段

`basic.assessment_time`、`archive.generated_at` 这类**生成时刻**每份报告必然不同，
把它们算成「差异」会让每次对比都满屏噪声，真正重要的变化反而被淹没。默认排除，
调用方可传 `include_volatile=True` 拿回完整差异。

## 路径表示

差异位置用 `.` 与 `[]` 拼出来，例如 `scale_results[B.1].total`、
`disease_match.candidates[I21].match_score`，便于前端直接定位到具体字段。
"""

from __future__ import annotations

from typing import Any

# 身份键按优先级排列：列表项是字典时，用第一个命中的键做对齐
IDENTITY_KEYS = ("scale_code", "disease_code", "id", "code", "key")

# 每份报告必然不同的生成时刻字段，默认排除
VOLATILE_PATHS = frozenset(
    {
        "basic.assessment_time",
        "basic.report_code",
        "basic.report_version",
        "archive.generated_at",
        "archive.report_code",
        "archive.report_version",
    }
)

# 章节顺序与中文名，与 docs/structured/report-templates/professional_v1.json 的 toc 对齐
SECTION_ORDER = (
    ("basic", "基本信息"),
    ("history", "疾病与用药摘要"),
    ("scale_results", "量表评估结果"),
    ("dimension_summary", "维度小结"),
    ("positive_list", "阳性与风险项"),
    ("ai_supplement", "AI 补充评估"),
    ("disease_match", "疾病匹配与就医紧急度"),
    ("interventions", "个性化干预计划"),
    ("mdt_opinions", "多学科意见"),
    ("followup_plan", "随访计划"),
    ("archive", "归档与声明"),
)

MAX_DEPTH = 12


class _Change:
    """一条差异记录。"""

    __slots__ = ("path", "kind", "before", "after")

    def __init__(self, path: str, kind: str, before: Any, after: Any) -> None:
        self.path = path
        self.kind = kind
        self.before = before
        self.after = after

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "kind": self.kind, "before": self.before, "after": self.after}


def _identity_of(item: Any) -> str | None:
    """列表项的身份键；拿不到就返回 None（改用位置对齐）。"""
    if not isinstance(item, dict):
        return None
    for key in IDENTITY_KEYS:
        value = item.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _join(path: str, part: str) -> str:
    return f"{path}.{part}" if path else part


def _same_scalar(before: Any, after: Any) -> bool:
    """标量是否相同。

    不能直接用 `==`：Python 里 `0 == False`、`1 == True` 都为真，而报告里
    `total` 是数值、`abnormal` 是布尔，语义完全不同，混过去等于漏报一处变化。
    所以先比类型，类型不同一律算变化。
    """
    if isinstance(before, bool) != isinstance(after, bool):
        return False
    return before == after


def _walk(before: Any, after: Any, path: str, out: list[_Change], depth: int) -> None:
    """递归比较两个值，把差异写进 out。"""
    if depth > MAX_DEPTH:
        out.append(_Change(path, "changed", before, after))
        return

    if isinstance(before, dict) and isinstance(after, dict):
        for key in before:
            child = _join(path, str(key))
            if key not in after:
                out.append(_Change(child, "removed", before[key], None))
            else:
                _walk(before[key], after[key], child, out, depth + 1)
        for key in after:
            if key not in before:
                out.append(_Change(_join(path, str(key)), "added", None, after[key]))
        return

    if isinstance(before, list) and isinstance(after, list):
        _walk_list(before, after, path, out, depth)
        return

    if not _same_scalar(before, after):
        out.append(_Change(path, "changed", before, after))


def _walk_list(before: list, after: list, path: str, out: list[_Change], depth: int) -> None:
    """列表比较：能对上身份键就按身份对齐，否则按位置对齐。"""
    before_ids = [_identity_of(item) for item in before]
    after_ids = [_identity_of(item) for item in after]

    # 身份键齐全**且不重复**才按键对齐。
    # 重复时用 dict 装会静默覆盖——两条同为 B.1 的记录只剩后一条，丢掉的差异
    # 会让读的人以为「这一项没变」。宁可退回位置对齐把两条都报出来，也不能少报。
    keys_unique = len(set(before_ids)) == len(before_ids) and len(set(after_ids)) == len(after_ids)
    if (
        keys_unique
        and all(value is not None for value in before_ids)
        and all(value is not None for value in after_ids)
    ):
        before_map = dict(zip(before_ids, before))
        after_map = dict(zip(after_ids, after))
        for key in before_map:
            child = f"{path}[{key}]"
            if key not in after_map:
                out.append(_Change(child, "removed", before_map[key], None))
            else:
                _walk(before_map[key], after_map[key], child, out, depth + 1)
        for key in after_map:
            if key not in before_map:
                out.append(_Change(f"{path}[{key}]", "added", None, after_map[key]))
        return

    # 身份键拿不全或有重复 → 按位置对齐，同一位置递归
    common = min(len(before), len(after))
    for index in range(common):
        _walk(before[index], after[index], f"{path}[{index}]", out, depth + 1)
    for index in range(common, len(before)):
        out.append(_Change(f"{path}[{index}]", "removed", before[index], None))
    for index in range(common, len(after)):
        out.append(_Change(f"{path}[{index}]", "added", None, after[index]))


def _is_volatile(path: str) -> bool:
    """路径是否命中「生成时刻」字段。"""
    if path in VOLATILE_PATHS:
        return True
    # 列表项内部的同名字段也算（如 recent_sessions[0].started_at 不算，只认固定路径）
    return False


def diff_sections(
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    *,
    include_volatile: bool = False,
) -> dict[str, Any]:
    """比对两份报告的 sections。

    返回：
        {
          "changed": bool,                # 排除生成时刻字段后是否真有差异
          "changed_sections": [key, …],   # 有差异的章节 key，按报告章节顺序
          "unchanged_sections": [key, …],
          "sections": [
            {
              "key": "scale_results",
              "label": "量表评估结果",
              "status": "changed" | "added" | "removed" | "unchanged",
              "changes": [ {path, kind, before, after}, … ]
            }, …
          ],
          "summary": { "added": n, "removed": n, "changed": n }
        }

    `before` 或 `after` 为 None 时，对应侧按空字典处理，该章整体记为 removed / added。
    """
    left = before or {}
    right = after or {}

    ordered: list[tuple[str, str]] = list(SECTION_ORDER)
    known = {key for key, _ in ordered}
    # 模板若新增了章节，这里不丢：按出现顺序补到末尾
    for key in list(left.keys()) + list(right.keys()):
        if key not in known:
            ordered.append((key, key))
            known.add(key)

    result_sections: list[dict[str, Any]] = []
    changed_sections: list[str] = []
    unchanged_sections: list[str] = []
    counts = {"added": 0, "removed": 0, "changed": 0}

    for key, label in ordered:
        in_before = key in left
        in_after = key in right

        if not in_before and not in_after:
            continue

        if not in_before:
            result_sections.append(
                {
                    "key": key,
                    "label": label,
                    "status": "added",
                    "changes": [_Change(key, "added", None, right[key]).to_dict()],
                }
            )
            changed_sections.append(key)
            counts["added"] += 1
            continue

        if not in_after:
            result_sections.append(
                {
                    "key": key,
                    "label": label,
                    "status": "removed",
                    "changes": [_Change(key, "removed", left[key], None).to_dict()],
                }
            )
            changed_sections.append(key)
            counts["removed"] += 1
            continue

        collected: list[_Change] = []
        _walk(left[key], right[key], key, collected, 0)
        if not include_volatile:
            collected = [item for item in collected if not _is_volatile(item.path)]

        if collected:
            result_sections.append(
                {
                    "key": key,
                    "label": label,
                    "status": "changed",
                    "changes": [item.to_dict() for item in collected],
                }
            )
            changed_sections.append(key)
            for item in collected:
                counts[item.kind] += 1
        else:
            result_sections.append(
                {"key": key, "label": label, "status": "unchanged", "changes": []}
            )
            unchanged_sections.append(key)

    return {
        "changed": bool(changed_sections),
        "changed_sections": changed_sections,
        "unchanged_sections": unchanged_sections,
        "sections": result_sections,
        "summary": counts,
    }
