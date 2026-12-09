"""质量阈值校准脚本的纯函数用例（A-12）。

脚本本身只读库、只打报告，真正要验的是两件事：
1. 分位数算得对（样本不足时给 None，不编 0）；
2. 样本不够就**不给建议**——这是脚本的诚实边界，不能为了「有输出」硬凑阈值。
"""

from __future__ import annotations

from app.services.collection_quality import ANSWERED, Sample
from app.tools.quality_threshold_scan import MIN_SESSIONS, percentile, summarize


def _row(average: float | None, run: int = 2, proxy: float = 0.0, missing: int = 0) -> dict:
    metrics = {
        "total": 10,
        "answered": 10 - missing,
        "skipped": 0,
        "unanswered": missing,
        "average_seconds": average,
        "longest_run": run,
        "proxy_ratio": proxy,
    }
    samples = [
        Sample(code="Q1", label="是", status=ANSWERED, duration_ms=12000, selectable=True),
        Sample(code="Q2", label="否", status=ANSWERED, duration_ms=6000, selectable=True),
    ]
    return {
        "session": None,
        "samples": samples,
        "result": {"metrics": metrics, "flags": []},
        "measured": 2,
    }


def test_percentile_interpolates():
    assert percentile([1, 2, 3, 4], 0.5) == 2.5
    assert percentile([10], 0.9) == 10
    assert percentile([], 0.5) is None


def test_summarize_counts_sessions_and_flags():
    rows = [_row(20.0), _row(30.0, run=6), _row(None)]
    summary = summarize(rows, min_sessions=2)

    assert summary["sessions"] == 3
    assert summary["sessions_with_duration"] == 3
    # 平均时长只有两份有效值：缺的那份不能按 0 参与
    assert summary["percentiles"]["session_average_seconds"]["p50"] == 25.0
    assert summary["percentiles"]["longest_run"]["p90"] is not None


def test_summarize_refuses_to_suggest_on_small_sample():
    summary = summarize([_row(12.0)] * 3, min_sessions=MIN_SESSIONS)
    assert summary["enough_samples"] is False
    assert summary["suggestions"] == {}


def test_summarize_suggests_floor_values():
    """建议值有下限：再快也不该把「1 秒一题」当成正常。"""
    rows = [_row(0.2) for _ in range(25)]
    summary = summarize(rows, min_sessions=20)
    assert summary["enough_samples"] is True
    assert summary["suggestions"]["quality_fast_average_seconds"] >= 1.0
    assert summary["suggestions"]["quality_fast_item_seconds"] >= 0.5
    assert summary["suggestions"]["quality_straight_run_limit"] >= 3
    assert summary["suggestions"]["quality_proxy_ratio_limit"] >= 0.5
