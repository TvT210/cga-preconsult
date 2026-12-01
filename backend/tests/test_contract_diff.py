"""契约校验的「漏写」与「格式」两类判定（B-4）。

背景：`docs/api-contract.md` 有两种写法——`### GET \\`/x\\`` 标题、`| POST | \\`/x\\` |` 表格行。
两者都能被脚本解析，但端点若只写在正文段落里，脚本就看不见：它不算漏写，
前端照着契约写却会 404。这组用例固定三件事：

1. 正文提过、没做成标题 → 报「格式问题」并给出该补的标题行；
2. 正文完全没提 → 报「真漏写」，不能拿格式问题糊过去；
3. 现有仓库零差异 → 分类规则没有把已对齐的端点误判成漏写。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools"))

import contract_diff  # noqa: E402

CONTRACT = REPO_ROOT / "docs" / "api-contract.md"


def test_正文提到但没做成标题时给出行号():
    text = "\n".join(
        [
            "## 二、评估",
            "",
            "调用顺序上，先 POST `/assessments/dispatch` 拿到派发结果，再逐张提交。",
        ]
    )
    assert contract_diff.prose_mention(text, "POST", "/api/v1/assessments/dispatch") == 3


def test_正文完全没提时返回空():
    text = "## 二、评估\n\n这一节只讲判读规则，没有端点。\n"
    assert contract_diff.prose_mention(text, "POST", "/api/v1/assessments/dispatch") is None


def test_标题和表格行不算正文提及():
    """标题/表格是脚本已能解析的写法，不能被算成「写在正文里」。"""
    text = "\n".join(
        [
            "### POST `/assessments/dispatch` ✅",
            "| POST | `/assessments/dispatch` | 医生 | 派发 |",
        ]
    )
    assert contract_diff.prose_mention(text, "POST", "/api/v1/assessments/dispatch") is None


def test_正文写实参时也能匹配带参数的路由():
    """正文里通常写 `/patients/123/review`，契约写 `{patient_id}`，字形不同但同一条。"""
    text = "评审走 POST `/patients/123/review`，签字人取表单值。"
    assert contract_diff.prose_mention(text, "POST", "/api/v1/patients/{patient_id}/review") == 1


def test_方法不符时不认定提及():
    """同一路径出现在正文，但方法对不上（正文说 GET、代码是 POST）→ 仍算漏写。"""
    text = "查询用 GET `/assessments/dispatch`。"
    assert contract_diff.prose_mention(text, "POST", "/api/v1/assessments/dispatch") is None


def test_子路径不被当成父路径提过():
    """正文只提了 `/patients/123/consent`，不能算作提过 `/patients`。

    这里是逐段比形状而不是搜子串：`/patients` 是它前一截，直接搜索会命中，
    于是把「真漏写」错报成「格式问题」——两类问题的改法完全不同。
    """
    text = "依次调用 POST `/patients/123/consent` 与 POST `/patients/123/review`。"
    assert contract_diff.prose_mention(text, "POST", "/api/v1/patients") is None


def test_更深的标题不算正文提及():
    """##### 也是标题，不能被当成正文（只认 2~4 级时就会漏这一档）。"""
    text = "##### POST `/assessments/dispatch` ✅"
    assert contract_diff.prose_mention(text, "POST", "/api/v1/assessments/dispatch") is None


def test_现有契约与实现零差异():
    """回归：分类规则不能把已对齐的端点误判成漏写。"""
    text = CONTRACT.read_text(encoding="utf-8")
    contract = contract_diff.parse_contract(text)
    actual = set(contract_diff.parse_openapi())

    assert contract - actual == set(), "契约里有、代码没有"
    assert actual - contract - contract_diff.IGNORED == set(), "代码里有、契约没写"
