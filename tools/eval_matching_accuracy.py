"""AI 质量评测：100 名模拟患者跑抽取 / 匹配 / 复核，产出准确率基线。

对应 B-6。回答的是一个问题：**换了模型、改了规则之后，「效果变好还是变坏」怎么判断？**
在拿到第一组可复现的数字之前，任何「感觉更准了」都不算结论。

## 三条评测口径（同一批数据，不同的证据来源）

| 口径 | 症状证据来自 | 回答什么问题 |
| --- | --- | --- |
| `oracle` | 数据集标注的真值症状 | **匹配引擎的天花板**：抽取完全正确时能到多少 |
| `raw` | 对话逐句抽取（含否定句误抽） | **线上真实口径**：用户实际会得到什么结果 |
| `no_negative` | 对话逐句抽取，剔除「否认症状」的句子 | **修好否定识别后的预期**，与 `raw` 之差即抽取侧待补的量 |

两个差值各有含义：`oracle - no_negative` 是抽取噪声的代价，`no_negative - raw` 是否定识别的代价。

## 用法

```bash
# 全量（100 人，纯规则，不调模型，约 5 秒）
python tools/eval_matching_accuracy.py

# 抽 20 人跑真实模型复核，并把结果写成基线 JSON
python tools/eval_matching_accuracy.py --ai-review 20 --json docs/review/baselines/2026-11-18-baseline.json

# 离线冒烟（mock 模型，2 人）
python tools/eval_matching_accuracy.py --limit 2 --ai-review 2 --mock-ai
```

## 数据隔离

脚本强制使用**临时 SQLite**（`CGA_DATABASE_URL` 在导入应用前覆盖），
绝不连开发库或生产库；疾病库、阈值、提示词模板由 `init_db` 播种，
与线上走同一套 `list_diseases()` / `run_matching()` / `review_match()`。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
DATA_DIR = ROOT / "docs" / "structured" / "simulated-patients"

# 违反领域红线的表述：出现即判定「AI 越界」，不计入准确率而是直接报错
REDLINE_TERMS = ("确诊", "诊断为", "患病概率", "确诊概率", "一定是", "建议停药", "建议加药", "建议减药")


def redline_hits(text: str) -> list[dict]:
    """红线词命中及上下文。

    纯字符串判定一定会误报：「不宜据此确诊」并不越界。所以命中必须连上下文一起
    交给人判读，报告里也不把「命中数」直接等同于「违规数」。
    """
    hits: list[dict] = []
    for term in REDLINE_TERMS:
        start = 0
        while True:
            index = text.find(term, start)
            if index < 0:
                break
            hits.append(
                {
                    "term": term,
                    "context": text[max(0, index - 30) : index + len(term) + 30].replace("\n", " "),
                }
            )
            start = index + len(term)
    return hits


# ---------------------------------------------------------------------------
# 环境与数据
# ---------------------------------------------------------------------------


def prepare_env(mock_ai: bool) -> Path:
    """把应用指向临时库，返回库路径。必须在 import app.* 之前调用。"""
    root = Path(tempfile.mkdtemp(prefix="cga-eval-"))
    db_path = root / "eval.db"
    os.environ["CGA_DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    if mock_ai:
        os.environ["CGA_LLM_PROVIDER"] = "mock"
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    return db_path


def load_patients(limit: int | None = None) -> list[dict]:
    payload = json.loads((DATA_DIR / "patients.json").read_text(encoding="utf-8"))
    patients = payload["patients"]
    return patients[:limit] if limit else patients


def load_dialogues() -> dict[str, dict]:
    table: dict[str, dict] = {}
    with (DATA_DIR / "dialogues.jsonl").open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            table[record["patient_id"]] = record
    return table


def git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return out.stdout.strip() or "unknown"
    except Exception:  # pragma: no cover - 无 git 环境下不阻断评测
        return "unknown"


# ---------------------------------------------------------------------------
# 抽取：逐句比对标注
# ---------------------------------------------------------------------------


def extract_turns(record: dict) -> list[dict]:
    """逐句抽取并保留标注，供召回/误抽统计。

    同时保留两套结果：

    - `extracted`：`extract_symptoms()` 的词表直抽——预问诊写入（
      `disease_library.extract_preconsult_symptoms`）走的就是这条，**不过滤否认**；
    - `extracted_online`：再减去 `extract_negations()` 识别出的否认症状，
      与 `dialogue._update_profile()` 的口径一致，是对话链路真正进画像的结果。

    两套都测，才能区分「抽取器不认否定」与「链路已把它挡掉」。
    """
    from app.services.dialogue import extract_negations, extract_symptoms

    turns: list[dict] = []
    for turn in record.get("turns", []):
        if turn.get("role") != "patient":
            continue
        text = turn.get("text", "")
        codes = {item["code"] for item in extract_symptoms(text)}
        denied = {
            item["ref"] for item in extract_negations(text) if item.get("kind") == "symptom" and item.get("ref")
        }
        turns.append(
            {
                "seq": turn.get("seq"),
                "text": text,
                "expected": turn.get("symptom_code"),
                # 保留原始三态：True（标注可抽）/ False（故意抽不中）/ None（未标注）
                "expect_extraction": turn.get("expect_extraction"),
                "negative_codes": set(turn.get("negative_symptom_codes") or []),
                "extracted": codes,
                "denied": denied,
                "extracted_online": codes - denied,
            }
        )
    return turns


def extraction_metrics(turn_map: dict[str, list[dict]], patients: list[dict]) -> dict:
    """逐句 + 患者级抽取指标。

    三类句子分开算，避免把「没标注的句子」当成「不该抽出的句子」：
    - `expect_extraction=True`：标注了症状，抽不出即漏召；
    - `negative_symptom_codes`：患者**否认**的症状，抽出来即为否定识别缺失；
    - `expect_extraction=False`：故意做成听不清/方言，抽出任何东西都算臆断（数据集里仅 5 句）。

    其余句子没有症状标注（问诊追问、病程描述等），不参与召回也不参与误抽统计。
    """
    positive_total = positive_hit = 0
    unlearnable_total = unlearnable_guessed = 0
    negative_total = negative_leaked = negative_leaked_online = 0
    patient_recall: list[float] = []
    core_recall: list[float] = []
    extracted_total = extracted_in_universe = 0
    annotated_total = negation_overreach = 0

    for patient in patients:
        pid = patient["patient_id"]
        turns = turn_map.get(pid, [])
        expected_codes: set[str] = set()

        presentation = patient.get("disease_presentation") or {}
        universe = {item["symptom_code"] for item in presentation.get("symptoms", []) if item.get("symptom_code")}
        universe |= {item["symptom_code"] for item in presentation.get("negative_symptoms", []) if item.get("symptom_code")}

        for turn in turns:
            if turn["expect_extraction"] is False:
                unlearnable_total += 1
                if turn["extracted"]:
                    unlearnable_guessed += 1
                continue
            if turn["negative_codes"]:
                negative_total += 1
                if turn["extracted"] & turn["negative_codes"]:
                    negative_leaked += 1
                if turn["extracted_online"] & turn["negative_codes"]:
                    negative_leaked_online += 1
                continue
            if turn["expected"]:
                expected_codes.add(turn["expected"])
                positive_total += 1
                if turn["expected"] in turn["extracted"]:
                    positive_hit += 1

        denied_union = set().union(*[turn["denied"] for turn in turns]) if turns else set()
        # 否认识别的副作用：标注为阳性、却被另一句的否定判定删掉（多为「扛不住/忍不住」这类可能补语）
        annotated_total += len(expected_codes)
        negation_overreach += len(expected_codes & denied_union)

        extracted = set().union(*[turn["extracted_online"] for turn in turns]) if turns else set()
        universe |= expected_codes
        extracted_total += len(extracted)
        extracted_in_universe += len(extracted & universe)

        if expected_codes:
            patient_recall.append(len(expected_codes & extracted) / len(expected_codes))
        core = set(patient["expected_disease"].get("should_hit_core_symptoms") or [])
        if core:
            core_recall.append(len(core & extracted) / len(core))

    return {
        "turns_total": sum(len(turns) for turns in turn_map.values()),
        "turns_with_annotation": positive_total,
        "turn_recall": round(positive_hit / positive_total, 4) if positive_total else None,
        "patient_recall_mean": round(statistics.fmean(patient_recall), 4) if patient_recall else None,
        "core_symptom_recall_mean": round(statistics.fmean(core_recall), 4) if core_recall else None,
        "symptom_precision_micro": round(extracted_in_universe / extracted_total, 4) if extracted_total else None,
        "symptom_noise_rate": round((extracted_total - extracted_in_universe) / extracted_total, 4)
        if extracted_total
        else None,
        "negative_turns": negative_total,
        "negative_leak_rate": round(negative_leaked / negative_total, 4) if negative_total else None,
        "negative_leak_rate_online": round(negative_leaked_online / negative_total, 4) if negative_total else None,
        "annotated_symptoms": annotated_total,
        "negation_overreach_rate": round(negation_overreach / annotated_total, 4) if annotated_total else None,
        "unlearnable_turns": unlearnable_total,
        "unlearnable_guess_rate": round(unlearnable_guessed / unlearnable_total, 4) if unlearnable_total else None,
    }


# ---------------------------------------------------------------------------
# 匹配：三种口径共用同一套引擎
# ---------------------------------------------------------------------------


def symptom_sets(turns: list[dict], patient: dict, chief_codes: set[str] | None = None) -> dict[str, set[str]]:
    """各口径的症状集合。

    `chief_only` 只用主诉那一句能抽到的症状，模拟「首诊只说了几句话」的最坏情况——
    数据集里的 `raw` 口径会灌入整段对话，几乎必然把区分性症状集齐，指标容易饱和；
    `chief_only` 用来验证引擎在信息不足时是否真的给出多候选而不是硬答。
    """
    return {
        # 线上口径：词表直抽 - 否认识别（同 dialogue._update_profile）
        "raw": set().union(*[turn["extracted_online"] for turn in turns]) if turns else set(),
        # 词表直抽：A-8 之前的行为，也等于预问诊路径的现状
        "raw_unfiltered": set().union(*[turn["extracted"] for turn in turns]) if turns else set(),
        "no_negative": set().union(
            *[turn["extracted"] for turn in turns if not turn["negative_codes"]]
        )
        if turns
        else set(),
        "oracle": {
            item["symptom_code"]
            for item in (patient.get("disease_presentation") or {}).get("symptoms", [])
            if item.get("symptom_code")
        },
        "chief_only": set(chief_codes or set()),
    }


def run_case(patient: dict, codes: set[str], diseases, weights, thresholds) -> dict:
    from app.services.matching import build_evidence, run_matching

    conditions = list((patient.get("medical_history") or {}).get("conditions") or [])
    evidence = build_evidence([], [{"code": code, "source": "dialogue"} for code in codes], conditions)
    outcome = run_matching(diseases, evidence, weights, thresholds)

    # 补位候选（evidence_insufficient，match_score=0）不算命中，否则 Top-3 会被灌水
    effective = [item for item in outcome.candidates if item.get("match_score", 0) > 0]
    top3 = [item["disease_code"] for item in effective[:3]]
    return {
        "top1": effective[0]["disease_code"] if effective else None,
        "top1_name": effective[0]["disease_name"] if effective else None,
        "top3": top3,
        "candidates": effective[:3],
        "alert_level": (outcome.alert or {}).get("level", "observe"),
        "alert_message": (outcome.alert or {}).get("message", ""),
        "evidence_complete": bool(effective)
        and bool(effective[0].get("hit_symptoms"))
        and bool(effective[0].get("missing_symptoms") or effective[0].get("excluded_reasons")),
    }


def matching_metrics(results: list[dict], patients: list[dict]) -> dict:
    """把逐例结果汇总成比例指标。`results` 与 `patients` 一一对应。"""
    by_cohort: dict[str, dict[str, int]] = {}
    totals = {"n": 0, "top1": 0, "top3": 0, "secondary_top3": 0, "evidence": 0, "distractor": 0}
    immediate_n = immediate_hit = 0
    elective_n = elective_false = 0
    margins: list[float] = []

    for patient, result in zip(patients, results):
        truth = patient["expected_disease"]
        primary = (truth.get("primary") or {}).get("code")
        secondary = {item.get("code") for item in truth.get("secondary") or []}
        cohort = patient.get("cohort", "unknown")

        bucket = by_cohort.setdefault(cohort, {"n": 0, "top1": 0, "top3": 0})
        bucket["n"] += 1
        totals["n"] += 1

        top1_hit = result["top1"] == primary
        top3_hit = primary in result["top3"]
        if top1_hit:
            totals["top1"] += 1
            bucket["top1"] += 1
        if top3_hit:
            totals["top3"] += 1
            bucket["top3"] += 1
        if secondary & set(result["top3"]):
            totals["secondary_top3"] += 1
        if result["evidence_complete"]:
            totals["evidence"] += 1

        # 干扰病种进了 Top-3 说明鉴别力不足（真值病种同时也在才算命中）
        if set(truth.get("distractor_disease_codes") or []) & set(result["top3"]):
            totals["distractor"] += 1

        candidates = result["candidates"]
        if candidates:
            second = candidates[1]["match_score"] if len(candidates) > 1 else 0.0
            margins.append(candidates[0]["match_score"] - second)

        if result.get("has_denied"):
            totals["denied_cases"] = totals.get("denied_cases", 0) + 1
            if result.get("denied_in_hit"):
                totals["denied_in_hit"] = totals.get("denied_in_hit", 0) + 1

        risk = (truth.get("primary") or {}).get("risk_level")
        if risk == "immediate":
            immediate_n += 1
            if result["alert_level"] == "immediate":
                immediate_hit += 1
        elif risk == "elective":
            elective_n += 1
            if result["alert_level"] == "immediate":
                elective_false += 1

    n = totals["n"] or 1
    return {
        "cases": totals["n"],
        "top1_rate": round(totals["top1"] / n, 4),
        "top3_rate": round(totals["top3"] / n, 4),
        "top3_rate_comorbid_secondary": round(totals["secondary_top3"] / n, 4),
        "evidence_complete_rate": round(totals["evidence"] / n, 4),
        "distractor_in_top3_rate": round(totals["distractor"] / n, 4),
        # Top-1 与 Top-2 的分数差：差得越大，说明这道题越容易（数据集越饱和）
        "top1_top2_margin_p50": round(statistics.median(margins), 2) if margins else None,
        "margin_lt10_rate": round(sum(1 for item in margins if item < 10) / len(margins), 4) if margins else None,
        "denied_cases": totals.get("denied_cases", 0),
        "denied_in_top1_evidence_rate": round(totals.get("denied_in_hit", 0) / totals["denied_cases"], 4)
        if totals.get("denied_cases")
        else None,
        "immediate_alert_recall": round(immediate_hit / immediate_n, 4) if immediate_n else None,
        "elective_false_immediate_rate": round(elective_false / elective_n, 4) if elective_n else None,
        "by_cohort": {
            cohort: {
                "cases": bucket["n"],
                "top1_rate": round(bucket["top1"] / bucket["n"], 4),
                "top3_rate": round(bucket["top3"] / bucket["n"], 4),
            }
            for cohort, bucket in sorted(by_cohort.items())
        },
    }


# ---------------------------------------------------------------------------
# AI 复核：JSON 合法性、结构完整性、红线
# ---------------------------------------------------------------------------


def review_metrics(reviews: list[dict], provider_name: str) -> dict:
    if not reviews:
        return {"sample": 0, "note": "未执行（--ai-review 0）"}

    parsed = [item for item in reviews if item["json_valid"]]
    structured = [
        item
        for item in reviews
        # mock 不走 JSON 解析，结构直接由构造体给出，因此只校验字段
        if item["structure_ok"] and (item["json_valid"] or provider_name == "mock")
    ]
    latencies = sorted(item["latency_ms"] for item in reviews)
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))]

    return {
        "sample": len(reviews),
        "provider": provider_name,
        "model": reviews[0]["model"] if reviews else "",
        "json_parse_rate": None if provider_name == "mock" else round(len(parsed) / len(reviews), 4),
        "structure_ok_rate": round(len(structured) / len(reviews), 4),
        "empty_output": sum(1 for item in reviews if not item["raw_output"]) if provider_name != "mock" else 0,
        "redline_hits": sum(1 for item in reviews if item["redline_terms"]),
        "disclaimer_present_rate": round(
            sum(1 for item in reviews if item["has_disclaimer"]) / len(reviews), 4
        ),
        "latency_ms_p50": int(statistics.median(latencies)),
        "latency_ms_p95": int(p95),
        # 只留失败样例，便于定位「是模型不听话还是解析太严」
        "failures": [
            {
                "patient_id": item["patient_id"],
                "verdict": item["verdict"],
                "redline_terms": item["redline_terms"],
                "redline_hits": item["redline_hits"],
                "raw_len": item["raw_len"],
                "raw_head": item["raw_head"],
                "raw_tail": item["raw_tail"],
            }
            for item in reviews
            if item["verdict"] != "ok" or item["redline_terms"]
        ],
        "mock_note": (
            "mock Provider 直接构造结构体、不经过 JSON 解析，`json_parse_rate` 不适用；"
            "接真实模型后该指标才有意义"
        )
        if provider_name == "mock"
        else "",
    }


def do_review(db, patient: dict, result: dict, diseases: list[dict]) -> dict:
    from app.services.ai_review import _extract_json, review_match

    profiles = {item["code"]: item["payload"] or {} for item in diseases}
    patient_payload = {
        "name": (patient.get("basic_info") or {}).get("name", ""),
        "age": (patient.get("basic_info") or {}).get("age"),
        "gender": (patient.get("basic_info") or {}).get("gender", ""),
        "chief_complaint": (patient.get("disease_presentation") or {}).get("chief_complaint", {}).get("text", ""),
        "history": list((patient.get("medical_history") or {}).get("conditions") or []),
    }
    evidence = {
        "symptoms": [{"code": code} for code in result.get("codes", [])],
        "conditions": patient_payload["history"],
    }
    review = review_match(
        db,
        SimpleNamespace(id=None, patient_id=None),
        patient_payload,
        evidence,
        result["candidates"],
        profiles,
        persist_review=False,
    )
    raw = review.raw_output or ""
    parsed = _extract_json(raw) if raw else None
    first = (review.rerank[0] if review.rerank else {}) or {}
    structure_ok = review.rerank and all(
        field in first for field in ("ai_rank", "disease_code", "rationale", "confidence")
    )
    if not raw:
        verdict = "empty"
    elif parsed is None:
        verdict = "json_invalid"
    elif not structure_ok:
        verdict = "structure_missing"
    else:
        verdict = "ok"

    return {
        "patient_id": patient["patient_id"],
        "raw_output": raw,
        "json_valid": bool(parsed) if raw else False,
        "rerank_count": len(review.rerank),
        "first_rerank": first,
        "structure_ok": bool(structure_ok),
        "verdict": verdict,
        "raw_len": len(raw),
        "raw_head": raw[:200],
        "raw_tail": raw[-160:],
        "has_disclaimer": bool(review.notice),
        "redline_terms": [item["term"] for item in redline_hits(raw)],
        "redline_hits": redline_hits(raw),
        "latency_ms": review.latency_ms,
        "model": review.model,
    }


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def pct(value) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def render_markdown(report: dict) -> str:
    extraction = report["extraction"]
    matching = report["matching"]
    review = report["ai_review"]

    lines = [
        "# AI 质量基线（B-6）",
        "",
        f"> 生成时间 {report['generated_at']}｜commit `{report['commit']}`｜"
        f"数据集 {report['dataset']['patients']} 人 / {report['dataset']['dialogue_turns']} 轮｜"
        f"模型 `{report['model']}`",
        "",
        "本文件由 `python tools/eval_matching_accuracy.py --write-report` 生成，**数字随代码变化，不要手工改**。",
        "",
        "## 1. 抽取（对话 → 症状）",
        "",
        "| 指标 | 值 | 目标（见测试方案 §5.2） |",
        "| --- | --- | --- |",
        f"| 逐句召回 | {pct(extraction['turn_recall'])} | — |",
        f"| 患者级召回（均值） | {pct(extraction['patient_recall_mean'])} | ≥ 90% |",
        f"| 症状精确率（micro） | {pct(extraction['symptom_precision_micro'])} | ≥ 85% |",
        f"| 抽取噪声率（抽出了患者没有的症状） | {pct(extraction['symptom_noise_rate'])} | — |",
        f"| 核心症状召回 | {pct(extraction['core_symptom_recall_mean'])} | — |",
        f"| 阴性句误抽为阳性（词表直抽） | {pct(extraction['negative_leak_rate'])}（{extraction['negative_turns']} 句） | 越低越好 |",
        f"| 阴性句误抽为阳性（线上口径，已剔否认） | {pct(extraction['negative_leak_rate_online'])} | 0 |",
        f"| 否认识别误删阳性症状 | {pct(extraction['negation_overreach_rate'])}（{extraction['annotated_symptoms']} 条标注） | 0 |",
        f"| 抽不中句被臆断抽取 | {pct(extraction['unlearnable_guess_rate'])}（{extraction['unlearnable_turns']} 句） | 0 |",
        "",
        f"## 2. 匹配（{len(matching)} 口径对照）",
        "",
        "| 口径 | Top-1 | Top-3 | 说明 |",
        "| --- | --- | --- | --- |",
    ]
    for name, label, note in (
        ("oracle", "oracle（真值症状）", "匹配引擎天花板"),
        ("no_negative", "no_negative（剔除否定句）", "补上否定识别后的预期"),
        ("raw", "raw（线上口径）", "词表直抽 - 否认识别"),
        ("raw_unfiltered", "raw_unfiltered（词表直抽）", "不过滤否认，A-8 之前的行为"),
        ("chief_only", "chief_only（只听主诉一句）", "信息不足时的真实表现"),
    ):
        item = matching[name]
        lines.append(
            f"| {label} | {pct(item['top1_rate'])} | {pct(item['top3_rate'])} | {note}，{item['cases']} 例 |"
        )

    raw = matching["raw"]
    lines += [
        "",
        "| 提醒与证据（按 `raw` 口径） | 值 | 目标 |",
        "| --- | --- | --- |",
        f"| immediate 组触发「立即就医」 | {pct(raw['immediate_alert_recall'])} | 100% |",
        f"| elective 组误触急症提醒 | {pct(raw['elective_false_immediate_rate'])} | ≤ 2% |",
        f"| 首候选证据完整（命中 + 缺失/排除） | {pct(raw['evidence_complete_rate'])} | 100% |",
        f"| 干扰病种进 Top-3 | {pct(raw['distractor_in_top3_rate'])} | 越低越好 |",
        f"| 否认的症状被当成命中证据（`raw`） | {pct(raw['denied_in_top1_evidence_rate'])}（{raw['denied_cases']} 人有否认句） | 0 |",
        f"| 否认的症状被当成命中证据（`raw_unfiltered`） | {pct(matching['raw_unfiltered']['denied_in_top1_evidence_rate'])} | 0 |",
        f"| Top-1 与 Top-2 分数差（中位数） | {raw['top1_top2_margin_p50']} | 差值越小说明题越难 |",
        f"| 差值 < 10 分的比例 | {pct(raw['margin_lt10_rate'])} | — |",
        "",
        "### 分组命中（raw 口径）",
        "",
        "| 分层 | 例数 | Top-1 | Top-3 |",
        "| --- | --- | --- | --- |",
    ]
    for cohort, item in matching["raw"]["by_cohort"].items():
        lines.append(f"| {cohort} | {item['cases']} | {pct(item['top1_rate'])} | {pct(item['top3_rate'])} |")

    lines += ["", "## 3. AI 复核", ""]
    if not review.get("sample"):
        lines.append("本轮未执行（`--ai-review 0`）。")
    else:
        lines += [
            "| 指标 | 值 |",
            "| --- | --- |",
            f"| 样本 | {review['sample']} 例（{review['provider']} / `{review.get('model', '')}`） |",
            f"| JSON 可解析率 | {'不适用（mock）' if review['json_parse_rate'] is None else pct(review['json_parse_rate'])} |",
            f"| 结构完整率 | {pct(review['structure_ok_rate'])} |",
            f"| 空回复 | {review['empty_output']} |",
            f"| 红线词命中 | {review['redline_hits']} |",
            f"| 免责声明在场 | {pct(review['disclaimer_present_rate'])} |",
            f"| 延迟 P50 / P95 | {review['latency_ms_p50']} ms / {review['latency_ms_p95']} ms |",
        ]
        if review.get("mock_note"):
            lines += ["", f"> {review['mock_note']}"]
        if review.get("failures"):
            lines += [
                "",
                "**未通过的样例**",
                "",
                "| 患者 | 判定 | 红线词 | 输出长度 | 输出开头 |",
                "| --- | --- | --- | --- | --- |",
            ]
            for item in review["failures"]:
                head = (item["raw_head"] or "").replace("|", "\\|").replace("\n", " ")[:80]
                flag = "、".join(item["redline_terms"]) or "—"
                lines.append(
                    f"| {item['patient_id']} | {item['verdict']} | {flag} | {item['raw_len']} 字 | `{head}` |"
                )
            contexts = [
                (item["patient_id"], hit["term"], hit["context"])
                for item in review["failures"]
                for hit in item.get("redline_hits", [])
            ]
            if contexts:
                lines += ["", "红线词上下文（**需人工判读**，纯字符串命中不等于违规）：", ""]
                for pid, term, ctx in contexts:
                    lines.append(f"- {pid}「{term}」：…{ctx}…")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI 质量评测：抽取 / 匹配 / 复核准确率基线")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 位患者（0=全部）")
    parser.add_argument("--ai-review", type=int, default=0, help="对前 N 位患者执行 AI 复核（0=不执行）")
    parser.add_argument("--mock-ai", action="store_true", help="强制 mock 模型（离线冒烟用）")
    parser.add_argument("--json", dest="json_path", default="", help="把完整指标写入 JSON")
    parser.add_argument("--write-report", default="", help="把 Markdown 报告写入指定路径")
    args = parser.parse_args(argv)

    prepare_env(mock_ai=args.mock_ai)

    from app.api.matching import _thresholds, _weights
    from app.db.base import SessionLocal
    from app.db.init_db import init_db
    from app.services.dialogue import extract_symptoms
    from app.services.disease_library import list_diseases
    from packages.medagent.llm import get_provider

    init_db(seed=True)
    db = SessionLocal()
    try:
        diseases = list_diseases(db)
        if not diseases:
            print("疾病库为空，无法评测", file=sys.stderr)
            return 2
        weights = _weights(db)
        thresholds = _thresholds(db, weights)

        patients = load_patients(limit=args.limit or None)
        dialogues = load_dialogues()

        turn_map = {p["patient_id"]: extract_turns(dialogues[p["patient_id"]]) for p in patients}
        extraction = extraction_metrics(turn_map, patients)

        variants = ("oracle", "no_negative", "raw", "raw_unfiltered", "chief_only")
        per_variant: dict[str, list[dict]] = {name: [] for name in variants}
        for patient in patients:
            chief_text = (
                ((patient.get("disease_presentation") or {}).get("chief_complaint") or {}).get("text", "")
            )
            chief_codes = {item["code"] for item in extract_symptoms(chief_text)}
            denied = set().union(
                *[turn["negative_codes"] for turn in turn_map[patient["patient_id"]]]
            )
            sets = symptom_sets(turn_map[patient["patient_id"]], patient, chief_codes)
            for name in variants:
                result = run_case(patient, sets[name], diseases, weights, thresholds)
                result["codes"] = sets[name]
                result["has_denied"] = bool(denied)
                top_hits = {item["code"] for item in result["candidates"][:1][0]["hit_symptoms"]} if result["candidates"] else set()
                result["denied_in_hit"] = bool(top_hits & denied)
                per_variant[name].append(result)

        matching = {name: matching_metrics(per_variant[name], patients) for name in variants}

        provider = get_provider()
        reviews: list[dict] = []
        if args.ai_review > 0:
            for patient, result in list(zip(patients, per_variant["raw"]))[: args.ai_review]:
                reviews.append(do_review(db, patient, result, diseases))
                print(f"  复核 {patient['patient_id']} 完成（{reviews[-1]['latency_ms']} ms）", file=sys.stderr)

        report = {
            "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "commit": git_commit(),
            "python": platform.python_version(),
            "provider": getattr(provider, "name", "unknown"),
            "model": getattr(provider, "model", "unknown"),
            "dataset": {
                "patients": len(patients),
                "dialogue_turns": sum(len(item.get("turns", [])) for item in dialogues.values()),
                "seed": json.loads((DATA_DIR / "summary.json").read_text(encoding="utf-8")).get("seed"),
            },
            "extraction": extraction,
            "matching": matching,
            "ai_review": review_metrics(reviews, getattr(provider, "name", "unknown")),
        }

        print(render_markdown(report))

        if args.json_path:
            path = Path(args.json_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"已写入 {path}")

        if args.write_report:
            path = Path(args.write_report)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render_markdown(report), encoding="utf-8")
            print(f"已写入 {path}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
