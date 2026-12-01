"""契约一致性校验：`docs/api-contract.md` 声明 vs FastAPI 实际路由（B-4）。

为什么需要它：契约已经迭代到 CA-20261118-04，全靠人肉对齐。一旦某天有人
改了 `@router.get` 的路径却忘了改契约（或反之），前端会按契约写代码，联调时才炸。
这个脚本把「对不上」提前到 CI。

判定分四种：
- **契约有、代码没有** → 红灯。前端按契约写必然 404，这是真事故。
- **代码有、契约没有，正文里提过** → 格式问题：端点写在段落里而不是 `###` 标题，
  脚本直接给出该补的标题行（改文档就行，不用动代码）。
- **代码有、契约没有，正文也没提** → 真漏写，得补章节。
- 两者都有但方法不同 → 红灯（同样会 405）。

后两种都判失败（`--strict` 下）：放过格式问题，门禁就成了橡皮图章——标题才是
生成客户端的依据，写在正文里的端点对工具不可见。

用法：
    python tools/contract_diff.py              # 只对「契约有代码无」报警
    python tools/contract_diff.py --strict     # 漏写契约也报警
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
CONTRACT = REPO_ROOT / "docs" / "api-contract.md"
API_PREFIX = "/api/v1"
# 基础设施端点，不属于业务契约（根路径与健康检查）
IGNORED = {("GET", "/"), ("GET", "/health")}

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
# 标题深度放宽到 1~6 级：只看 2~4 级的话，更深的标题会被当成正文。
# 契约目前只用 ## / ###，但漏一级就会把标题误判成「写在正文里」。
HEADING = re.compile(r"^#{1,6}\s+(.+)$")
# 成组端点用表格写：| POST | `/elder/assistance` | 角色 | 说明 |
TABLE_ROW = re.compile(r"^\|\s*(GET|POST|PUT|PATCH|DELETE)\s*\|\s*`([^`]+)`")
PATH_TOKEN = re.compile(r"`(/[^`]*)`")
BARE_PATH = re.compile(r"(?<![\w`])(/[a-z0-9{}/_\-]+)")
METHOD_WORD = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE)\b")


def parse_contract(text: str) -> set[tuple[str, str]]:
    """从标题里抠出 (方法, 路径)。标题是这个文档唯一稳定的结构标记。"""
    found: set[tuple[str, str]] = set()
    for line in text.splitlines():
        row = TABLE_ROW.match(line)
        if row:
            found.add((row.group(1), _shape(_normalize(row.group(2)))))
            continue

        m = HEADING.match(line)
        if not m:
            continue
        heading = m.group(1)
        if not any(method in heading for method in METHODS):
            continue

        # 一个标题里可能写多个端点：「GET / PUT `/x`」「GET `/x` · PUT `/x`」。
        # 逐个路径找，方法取「上一个路径之后、本路径之前」出现的方法词，
        # 这样路径后面的说明（→ 形态 A、裸数组）不会被当成方法。
        cursor = 0
        for token in list(PATH_TOKEN.finditer(heading)) or []:
            path = token.group(1)
            if not path.startswith("/"):
                cursor = token.end()
                continue
            before = heading[cursor : token.start()]
            methods = re.findall(r"\b(GET|POST|PUT|PATCH|DELETE)\b", before)
            for method in methods:
                found.add((method, _shape(_normalize(path))))
            cursor = token.end()
    return found


def parse_openapi() -> dict[tuple[str, str], str]:
    """返回 {(方法, 归一化形状): 代码里的原始路径}。

    保留原始路径是为了在契约正文里找「提过没有」——正文写的是实参形态
    （`/patients/123/review`），拿 `{}` 形状去匹配永远找不到。
    """
    sys.path.insert(0, str(BACKEND_DIR))
    from app.main import app  # noqa: E402  导入期不建库、不连库

    found: dict[tuple[str, str], str] = {}
    for path, operations in app.openapi().get("paths", {}).items():
        for method in operations:
            if method.upper() in METHODS:
                found[(method.upper(), _shape(_normalize(path)))] = path
    return found


def prose_mention(text: str, method: str, raw_path: str) -> int | None:
    """在标题与表格之外，找「方法 + 同一条路径」同时出现的行，返回行号。

    返回行号即「格式问题」：端点确实被写进契约了，只是没做成 `###` 标题，
    所以前端照着契约写、或工具按标题生成客户端时看不见它。
    返回 None 才是真漏写。

    匹配方式是把这一行里的路径**都抽出来、逐个比形状**，而不是拿目标路径去
    正则搜索整行：`/patients` 是 `/patients/{id}/consent` 的前缀，直接搜索会把
    「提的是子路径」误判成「提过父路径」，两类问题的改法完全不同。
    """
    target = _segments(raw_path)
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or HEADING.match(stripped) or TABLE_ROW.match(stripped):
            continue
        if method not in METHOD_WORD.findall(stripped):
            continue
        candidates = PATH_TOKEN.findall(stripped) or BARE_PATH.findall(stripped)
        for candidate in candidates:
            if candidate.startswith("/") and _same_shape(_segments(candidate), target):
                return lineno
    return None


def _segments(path: str) -> list[str]:
    """拆成段并把参数位统一成 `{}`：正文写实参 `/patients/123/review`、
    契约写形参 `{patient_id}`，段数相同、参数位对参数位才算同一条。"""
    return [
        "{}" if seg.startswith("{") and seg.endswith("}") else seg
        for seg in _normalize(path).strip("/").split("/")
    ]


def _same_shape(left: list[str], right: list[str]) -> bool:
    if len(left) != len(right):
        return False
    return all(a == b or b == "{}" or a == "{}" for a, b in zip(left, right))


def _normalize(path: str) -> str:
    path = path.split("?")[0]
    if path.startswith(API_PREFIX):
        path = path[len(API_PREFIX) :]
    return "/" + path.strip("/")


def _shape(path: str) -> str:
    """把路径参数名抹平：/{session_id} 与 /{id} 是同一个路由。

    不抹平的话，第一次跑就会有 10 条假红灯——契约写 `{id}`、代码写 `{session_id}`，
    端点其实都在。参数名不一致另做提示，不和「端点缺失」混为一谈。
    """
    return re.sub(r"\{[^}]*\}", "{}", path)


def main(argv: list[str]) -> int:
    strict = "--strict" in argv
    if not CONTRACT.exists():
        print(f"契约文件不存在：{CONTRACT}")
        return 2

    text = CONTRACT.read_text(encoding="utf-8")
    contract = parse_contract(text)
    actual = parse_openapi()

    missing_in_app = sorted(contract - set(actual))
    undocumented = sorted(set(actual) - contract - IGNORED)

    # 同一形状但参数名不同：不阻断，但记下来（生成客户端时会踩）
    renames = []
    for method, path in sorted(contract & set(actual)):
        for other_method, other in sorted(actual):
            if other_method != method or _shape(other) != _shape(path):
                continue
            if other != path:
                renames.append((method, path, other))

    print(f"契约声明 {len(contract)} 条，代码实现 {len(actual)} 条")

    if missing_in_app:
        print(f"\n[FAIL] 契约有、代码没有（{len(missing_in_app)} 条）——前端会 404/405：")
        for method, path in missing_in_app:
            print(f"  {method:<6} {path}")

    if renames:
        print(f"\n[WARN] 路径参数名不一致（{len(renames)} 条，端点本身存在）：")
        for method, doc_path, code_path in renames:
            print(f"  {method:<6} 契约 {doc_path}  ←→  代码 {code_path}")

    if undocumented:
        # 拆两类：正文提过 → 改标题即可；正文没提 → 真漏写，得补章节。
        # 两类都不放过：标题才是工具能看见的结构，写在段落里等于没写进契约。
        label = "[FAIL]" if strict else "[WARN]"
        as_heading, absent = [], []
        for method, path in undocumented:
            lineno = prose_mention(text, method, actual[(method, path)])
            (as_heading if lineno else absent).append((method, path, lineno))

        if as_heading:
            print(f"\n{label} 契约写在正文里、没做成标题（{len(as_heading)} 条）——改标题即可：")
            for method, path, lineno in as_heading:
                print(f"  {method:<6} {path}   正文第 {lineno} 行提过")
                print(f"         补一行：### {method} `{path}` ✅")
        if absent:
            print(f"\n{label} 契约漏写（{len(absent)} 条）——正文完全没提，需要补章节：")
            for method, path, _ in absent:
                print(f"  {method:<6} {path}")

    if missing_in_app or (strict and undocumented):
        return 1

    if undocumented:
        print(f"\n阻断项为 0。另有 {len(undocumented)} 条未写入契约（--strict 可转为失败）。")
    else:
        print("\n契约与实现一致。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
