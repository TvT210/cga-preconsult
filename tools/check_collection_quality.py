"""采集质量校验的验收脚本（真实 HTTP 调用，不做单元测试那套替身）。

用来手工验收 A-10 / A-11 / A-12 三件事：提示是否真的触发、平均时长取的是实测值还是
时间戳推算、阈值改配置能不能改变判定。三种情形各跑一次即可：

    # 正常速度（每题 7~9 秒），预期不出现「答得比较快」
    python tools/check_collection_quality.py --base http://127.0.0.1:8020 --expect none

    # 每题 400 毫秒，预期出现 too_fast
    python tools/check_collection_quality.py --base http://127.0.0.1:8020 --fast --expect too_fast

脚本会自己建患者和会话，**建议对着临时库跑**（`CGA_DATABASE_URL=sqlite:///./data/qc_tmp.db`
起一个实例），跑完删掉临时库文件，正式库不会被写脏。对正式库跑时会留下名字里带
「质量自检」的患者，手工删掉即可。
"""

from __future__ import annotations

import argparse
import csv
import io
import sys

import httpx

SCALE_CODE = "B.1"
PATIENT_NAME = "质量自检-可删"


def call(client: httpx.Client, method: str, path: str, **kwargs):
    response = client.request(method, path, **kwargs)
    body = response.json()
    if body.get("code") != 0:
        raise SystemExit(f"接口失败 {method} {path}: {body}")
    return body["data"]


def login(client: httpx.Client, username: str, password: str) -> dict:
    data = call(client, "POST", "/auth/login", json={"username": username, "password": password})
    return {"Authorization": f"Bearer {data['token']}"}


def build_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="采集质量校验验收")
    parser.add_argument("--base", default="http://127.0.0.1:8000/api/v1", help="后端接口根地址")
    parser.add_argument("--items", type=int, default=8, help="提交多少题（默认 8）")
    parser.add_argument("--fast", action="store_true", help="每题报 400 毫秒，制造秒答")
    parser.add_argument(
        "--expect",
        choices=("none", "too_fast", "straight_run", "missing"),
        default="none",
        help="预期出现的提示项；none 表示预期不出现明显异常",
    )
    return parser.parse_args()


def answer_value(question: dict, index: int):
    """轮着选选项，避免连续同选项把 straight_run 也一起触发，搅浑结论。"""
    options = question.get("options") or []
    if options:
        return options[index % len(options)].get("value")
    return None


def main() -> int:
    args = build_args()
    with httpx.Client(base_url=args.base, timeout=30) as client:
        health = httpx.get(args.base.replace("/api/v1", "") + "/health", timeout=10).json()
        print(f"[0] 健康检查: {health['status']}")

        headers = login(client, "nurse", "nurse12345")
        patient = call(
            client,
            "POST",
            "/patients",
            headers=headers,
            json={
                "name": PATIENT_NAME,
                "gender": "女",
                "birth_date": "1941-06-12",
                "phone": "13700000000",
            },
        )
        session = call(
            client,
            "POST",
            "/assessments",
            headers=headers,
            json={"patient_id": patient["id"], "scale_code": SCALE_CODE, "mode": "staff"},
        )
        session_id = session["id"]
        questions = call(client, "GET", f"/assessments/{session_id}", headers=headers)["questions"]
        print(f"[1] 患者 {patient['id']} / 会话 {session_id} / 题目 {len(questions)} 道")

        duration = 400 if args.fast else 7000
        submitted = 0
        for index, question in enumerate(questions[: args.items]):
            value = answer_value(question, index)
            if value is None:
                continue
            call(
                client,
                "POST",
                f"/assessments/{session_id}/answers",
                headers=headers,
                json={
                    "question_code": question["code"],
                    "value": value,
                    # 每题递增一点，模拟真实节奏；--fast 时统一 400 毫秒
                    "duration_ms": duration if args.fast else duration + index * 300,
                },
            )
            submitted += 1
        print(f"[2] 提交 {submitted} 题，每题时长 {duration}ms" + ("（递增）" if not args.fast else ""))

        quality = call(client, "GET", f"/assessments/{session_id}/quality", headers=headers)
        metrics = quality["metrics"]
        codes = [flag["code"] for flag in quality["flags"]]
        print("\n[3] 质量画像")
        print(f"    level         = {quality['level']} / {quality['level_label']}")
        print(f"    平均每题      = {metrics['average_seconds']} 秒（来源 {metrics.get('average_source')}）")
        print(f"    过快题数      = {metrics['fast_items']}")
        print(f"    最长连选      = {metrics['longest_run']}（{metrics['longest_run_label']}）")
        print(f"    阈值来源      = {quality['thresholds'].get('source')}，"
              f"fast_item={quality['thresholds'].get('fast_item_seconds')}s "
              f"fast_avg={quality['thresholds'].get('fast_average_seconds')}s")
        print(f"    提示项        = {codes or '无'}")
        for flag in quality["flags"]:
            print(f"      - [{flag['severity']}] {flag['title']}：{flag['detail']}")

        csv_response = client.get(f"/assessments/{session_id}/evidence.csv", headers=headers)
        rows = list(csv.reader(io.StringIO(csv_response.content.decode("utf-8-sig"))))
        header = rows[0]
        has_duration = "作答时长（秒）" in header
        print("\n[4] 证据包")
        print(f"    含「作答时长（秒）」列 = {has_duration}，总列数 {len(header)}")
        if has_duration:
            column = header.index("作答时长（秒）")
            for row in rows[1:4]:
                print(f"    {row[1]:<8} 状态={row[header.index('作答状态')]:<4} 时长={row[column] or '（空）'}")

        # ---- 判定 ----
        checks: list[tuple[str, bool, str]] = []
        checks.append(("质量接口返回实测口径", metrics.get("average_source") == "duration",
                       str(metrics.get("average_source"))))
        checks.append(("证据包含作答时长列", has_duration, "缺失" if not has_duration else "正常"))
        if args.expect == "none":
            checks.append(("未出现「答得比较快」", "too_fast" not in codes, ",".join(codes) or "无提示"))
        else:
            checks.append((f"出现 {args.expect} 提示", args.expect in codes, ",".join(codes) or "无提示"))
        if args.fast:
            checks.append(("平均时长 < 1 秒", (metrics["average_seconds"] or 99) < 1.0,
                           f"{metrics['average_seconds']} 秒"))

        print("\n[结论]")
        failed = 0
        for name, ok, detail in checks:
            print(f"    {'PASS' if ok else 'FAIL'}  {name}（{detail}）")
            failed += 0 if ok else 1
        print(f"\n    会话 {session_id} 请人工核对后删除；共 {len(checks)} 项，失败 {failed} 项")
        return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
