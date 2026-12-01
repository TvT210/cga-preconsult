"""评测脚本（tools/eval_matching_accuracy.py）的冒烟守卫。

评测脚本本身也是代码，改坏了会静默产出错数字——比功能坏掉更危险。
这里只做冒烟：能跑通、指标结构齐全、口径之间关系自洽（Top-3 ≥ Top-1）。

不在这里断言具体准确率：数字会随疾病库与规则变化，把 100% 写进测试会逼着
后面的人改断言而不是改代码；准确率基线看 `docs/review/baselines/`。
"""

from __future__ import annotations

import importlib.util
import json
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "eval_matching_accuracy.py"

_spec = importlib.util.spec_from_file_location("eval_matching_accuracy", TOOL)
eval_tool = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(eval_tool)


@pytest.fixture(scope="module")
def report(tmp_path_factory) -> dict:
    out = tmp_path_factory.mktemp("eval") / "report.json"
    code = eval_tool.main(["--limit", "8", "--mock-ai", "--json", str(out)])
    assert code == 0
    return json.loads(out.read_text(encoding="utf-8"))


def test_report_shape(report: dict):
    assert report["dataset"]["patients"] == 8
    for key in ("extraction", "matching", "ai_review", "commit", "provider"):
        assert key in report


def test_extraction_metrics_present(report: dict):
    extraction = report["extraction"]
    for key in (
        "turn_recall",
        "patient_recall_mean",
        "symptom_precision_micro",
        "negative_leak_rate",
        "unlearnable_guess_rate",
    ):
        assert key in extraction
    assert 0.0 <= extraction["turn_recall"] <= 1.0
    # 数据集保证「标注可抽」的句子都能被抽到，否则是抽取侧的回归
    assert extraction["turn_recall"] == 1.0


def test_matching_variants_consistent(report: dict):
    matching = report["matching"]
    assert set(matching) == {"oracle", "no_negative", "raw", "raw_unfiltered", "chief_only"}
    for name, item in matching.items():
        assert item["cases"] == 8
        assert 0.0 <= item["top1_rate"] <= item["top3_rate"] <= 1.0, name
        assert item["evidence_complete_rate"] <= 1.0


def test_ai_review_skipped_by_default(report: dict):
    assert report["ai_review"]["sample"] == 0
