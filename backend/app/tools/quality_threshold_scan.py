"""采集质量阈值校准参考（A-12）。

采集质量的四个检查点各有一个阈值，默认值写在 `collection_quality.py` 里。
默认值是按量表作答的一般经验定的，不是本地实测出来的：某个科室的老人
普遍答得快、或者普遍由家属代答，沿用默认值就会天天弹提示，最后没人看。

这个脚本**只读**，做两件事：

1. 把库里已完成问卷的真实分布打出来（逐题时长、每题平均、最长连选、代答占比、缺项占比）；
2. 用「经验分位法」给一版参考阈值——目标是让大约 10% 的问卷被提示，
   而不是让所有人都不被提示。

它不改配置、不写库。确认后把建议值写进 `config.yaml`（或设 `CGA_QUALITY_*`），
重启生效；结果里 `thresholds.source` 会变成 `config`，留痕可查。

```bash
# 看分布与建议
python -m app.tools.quality_threshold_scan

# 机器可读（便于写进报告附表）
python -m app.tools.quality_threshold_scan --json

# 样本不足时仍要建议（默认 20 份以下只出分布）
python -m app.tools.quality_threshold_scan --min-sessions 5

# 按量表分组出建议（A-16）：不同量表节奏差得远，一组一套数
python -m app.tools.quality_threshold_scan --by-scale
```

注意：样本量小的时候分位数没有统计意义，脚本会拒绝给建议而不是硬凑一个数。
`--by-scale` 时每组**单独**判断样本量，样本不够的那一组只出分布。
"""

from __future__ import annotations

import argparse
import json
import math
import sys

from app.core.config import settings
from app.db.base import SessionLocal
from app.db.init_db import init_db
from app.db.models import AssessmentSession
from app.services.answers import quality_samples
from app.services.collection_quality import (
    review,
    thresholds_from_settings,
)

# 低于这个样本量，分位数只是在描述这批人，不能拿来当阈值依据。
MIN_SESSIONS = 20


def percentile(values: list[float], ratio: float) -> float | None:
    """线性插值分位数；空列表返回 None，不去编一个 0。"""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    position = (len(ordered) - 1) * ratio
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return round(ordered[low], 2)
    weight = position - low
    return round(ordered[low] * (1 - weight) + ordered[high] * weight, 2)


def _fmt(value: float | None, unit: str = "") -> str:
    if value is None:
        return "—"
    text = f"{value:g}" if abs(value - round(value)) < 1e-9 else f"{value:.1f}"
    return f"{text}{unit}"


def _dist(values: list[float], ratios: tuple[tuple[str, float], ...]) -> dict:
    """一组数按给定分位点取分布；空样本时每个点都是 None，不补 0。"""
    return {name: percentile(values, ratio) for name, ratio in ratios}


def collect(db, include_in_progress: bool = False) -> list[dict]:
    """逐份问卷算一遍质量画像，返回样本、结果与实测覆盖。"""
    query = db.query(AssessmentSession)
    if not include_in_progress:
        query = query.filter(AssessmentSession.status == "finished")

    rows: list[dict] = []
    for session in query.order_by(AssessmentSession.id).all():
        samples = quality_samples(db, session)
        if not samples:
            continue
        # 按量表装配阈值（A-16）：命中统计要反映「这份问卷实际会按什么标准判」
        result = review(samples, thresholds_from_settings(settings, session.scale_code))
        # 实测覆盖按「有 duration_ms 的题数」算，不是「答了几题」
        measured = sum(1 for item in samples if item.duration_ms is not None)
        rows.append(
            {
                "session": session,
                "scale_code": session.scale_code,
                "samples": samples,
                "result": result,
                "measured": measured,
            }
        )
    return rows


def summarize(rows: list[dict], min_sessions: int, scale_code: str = "") -> dict:
    item_seconds: list[float] = []
    session_average: list[float] = []
    runs: list[float] = []
    proxy_ratios: list[float] = []
    missing_ratios: list[float] = []
    measured_sessions = 0

    for row in rows:
        metrics = row["result"]["metrics"]
        if metrics["average_seconds"] is not None:
            session_average.append(float(metrics["average_seconds"]))
        runs.append(float(metrics["longest_run"]))
        proxy_ratios.append(float(metrics["proxy_ratio"]))
        total = metrics["total"] or 1
        missing_ratios.append(round((metrics["skipped"] + metrics["unanswered"]) / total, 4))
        if row["measured"]:
            measured_sessions += 1
        # 逐题时长要的是「每一题」，不是每份问卷的均值，所以从样本里取。
        for sample in row["samples"]:
            if sample.duration_ms is not None:
                item_seconds.append(sample.duration_ms / 1000.0)

    flags = {"too_fast": 0, "straight_lining": 0, "missing_items": 0, "proxy_heavy": 0}
    for row in rows:
        for flag in row["result"]["flags"]:
            if flag["code"] in flags:
                flags[flag["code"]] += 1

    total_sessions = len(rows)
    summary = {
        "sessions": total_sessions,
        "sessions_with_duration": measured_sessions,
        "items_with_duration": len(item_seconds),
        "percentiles": {
            "item_seconds": _dist(
                item_seconds,
                (("p10", 0.10), ("p25", 0.25), ("p50", 0.50), ("p75", 0.75), ("p90", 0.90)),
            ),
            "session_average_seconds": _dist(
                session_average,
                (("p10", 0.10), ("p25", 0.25), ("p50", 0.50), ("p75", 0.75), ("p90", 0.90)),
            ),
            "longest_run": _dist(runs, (("p50", 0.50), ("p90", 0.90))),
            "proxy_ratio": _dist(proxy_ratios, (("p50", 0.50), ("p90", 0.90))),
            "missing_ratio": _dist(missing_ratios, (("p50", 0.50), ("p90", 0.90))),
        },
        "flag_hits": flags,
        "thresholds": thresholds_from_settings(settings, scale_code).as_dict(),
        "suggestions": {},
        "enough_samples": total_sessions >= min_sessions,
    }

    if summary["enough_samples"]:
        # 经验分位法：让「明显偏快的那一成」被提示，而不是让所有人都不被提示。
        avg_p10 = summary["percentiles"]["session_average_seconds"]["p10"]
        item_p10 = summary["percentiles"]["item_seconds"]["p10"]
        run_p90 = summary["percentiles"]["longest_run"]["p90"]
        proxy_p90 = summary["percentiles"]["proxy_ratio"]["p90"]
        suggestions = {}
        if avg_p10 is not None:
            # 下限 1 秒：再快也不该把「1 秒一题」当成正常
            suggestions["quality_fast_average_seconds"] = max(1.0, round(avg_p10, 1))
        if item_p10 is not None:
            suggestions["quality_fast_item_seconds"] = max(0.5, round(item_p10, 1))
        if run_p90 is not None:
            # 不低于 3：连点 3 题在「是/否」量表里太常见，定得更低会天天误报
            suggestions["quality_straight_run_limit"] = max(3, int(round(run_p90)))
        if proxy_p90 is not None:
            suggestions["quality_proxy_ratio_limit"] = max(0.5, round(proxy_p90, 2))
        summary["suggestions"] = suggestions
    return summary


def summarize_by_scale(rows: list[dict], min_sessions: int) -> dict[str, dict]:
    """按量表分组汇总（A-16）。

    每组单独判断样本量，互不借样本：B.9 有 40 份不代表 B.14 的 3 份也能拿来定阈值。
    """
    groups: dict[str, list[dict]] = {}
    for row in rows:
        code = str(row.get("scale_code") or "")
        groups.setdefault(code, []).append(row)
    return {code: summarize(group, min_sessions, code) for code, group in sorted(groups.items())}


def _print_text(summary: dict) -> None:
    print("采集质量阈值校准参考（只读，不改配置）")
    print(
        f"样本：已完成问卷 {summary['sessions']} 份，其中 {summary['sessions_with_duration']} 份有逐题实测时长"
        f"（{summary['items_with_duration']} 题）"
    )
    if summary["sessions_with_duration"] == 0:
        print("  没有实测时长：下面的时长分布来自时间戳兜底，改答案与断点续填会污染它。")
    pct = summary["percentiles"]
    print()
    print("【逐题停留时长】", "  ".join(f"{key.upper()} {_fmt(value, 's')}" for key, value in pct["item_seconds"].items()))
    print("【每题平均时长】", "  ".join(f"{key.upper()} {_fmt(value, 's')}" for key, value in pct["session_average_seconds"].items()))
    print("【最长连选】    ", "  ".join(f"{key.upper()} {_fmt(value)}" for key, value in pct["longest_run"].items()))
    print("【代答占比】    ", "  ".join(f"{key.upper()} {_fmt(value)}" for key, value in pct["proxy_ratio"].items()))
    print("【缺项占比】    ", "  ".join(f"{key.upper()} {_fmt(value)}" for key, value in pct["missing_ratio"].items()))

    total = summary["sessions"] or 1
    hits = summary["flag_hits"]
    print()
    print(
        "当前阈值命中："
        + " / ".join(
            f"{name} {count} 份（{round(count / total * 100)}%）" for name, count in hits.items()
        )
    )
    # 只打五个数值字段：A-16 起 thresholds 里多了 scale_code / overridden，
    # 这里按字段名取，免得把空的分档字段也印成「scale_code=, overridden=[]」。
    numeric_keys = (
        "fast_item_seconds",
        "fast_average_seconds",
        "straight_run_limit",
        "proxy_ratio_limit",
        "max_gap_seconds",
    )
    print(
        "当前阈值："
        + ", ".join(f"{key}={summary['thresholds'][key]}" for key in numeric_keys)
        + f"（来源 {summary['thresholds']['source']}）"
    )

    print()
    if not summary["enough_samples"]:
        print("样本不足，只出分布、不给建议：这个量级的分位数在描述这批人，不能当阈值依据。")
        return
    print("建议（经验分位法，确认后再写进 config.yaml）：")
    for key, value in summary["suggestions"].items():
        print(f"  {key}: {value}")
    print("不写库、不改配置。写入后重启服务，结果里的 thresholds.source 会变为 config。")


def _print_by_scale(grouped: dict[str, dict]) -> None:
    print("按量表分组（每组单独判断样本量；样本不足的组只出分布、不给建议）")
    for code, summary in grouped.items():
        pct = summary["percentiles"]
        hits = summary["flag_hits"]
        print(
            f"\n[{code or '未标量表'}] 问卷 {summary['sessions']} 份"
            f"（有实测 {summary['sessions_with_duration']} 份）"
        )
        print(
            "  均值中位 "
            + _fmt(pct["session_average_seconds"]["p50"], "s")
            + "  逐题 p10 "
            + _fmt(pct["item_seconds"]["p10"], "s")
            + f"  命中：过快 {hits['too_fast']} / 连点 {hits['straight_lining']}"
            + f" / 缺项 {hits['missing_items']} / 代答 {hits['proxy_heavy']}"
        )
        if not summary["enough_samples"]:
            print("  样本不足，只出分布")
            continue
        if not summary["suggestions"]:
            print("  没有可给的建议（分位点为空）")
            continue
        print(
            "  建议："
            + ", ".join(
                f"{key.replace('quality_', '')}={value}"
                for key, value in summary["suggestions"].items()
            )
        )

    print()
    print("写进 config.yaml 的片段（只列样本足够且有建议的量表）：")
    blocks: list[str] = []
    for code, summary in grouped.items():
        if not code or not summary["enough_samples"] or not summary["suggestions"]:
            continue
        lines = [f"  {code}:"]
        for key, value in summary["suggestions"].items():
            lines.append(f"    {key.replace('quality_', '')}: {value}")
        blocks.append("\n".join(lines))
    if blocks:
        print("quality_scale_overrides:")
        print("\n".join(blocks))
    else:
        print("  （暂无）")
    print("不写库、不改配置。写入后重启服务，命中分档的量表结果里 source 会变为 scale。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="采集质量阈值校准参考（只读）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--include-in-progress", action="store_true", help="把未完成问卷也算进来")
    parser.add_argument("--min-sessions", type=int, default=MIN_SESSIONS, help="给建议所需的最小样本量")
    parser.add_argument("--by-scale", action="store_true", help="按量表分组出分布与建议（A-16）")
    args = parser.parse_args(argv)

    init_db()
    db = SessionLocal()
    try:
        rows = collect(db, args.include_in_progress)
    finally:
        db.close()

    summary = summarize(rows, args.min_sessions)
    if args.by_scale:
        grouped = summarize_by_scale(rows, args.min_sessions)
        if args.json:
            print(json.dumps({"overall": summary, "by_scale": grouped}, ensure_ascii=False, indent=2))
        else:
            _print_text(summary)
            print()
            _print_by_scale(grouped)
    elif args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        _print_text(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
