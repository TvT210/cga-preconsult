# API 契约 v1.1（双人并行开发基线）

> 依据：`docs/项目构想总需求.md` §5、§7 与根 `AGENT.md` 领域红线。
> 本版目标：让两名开发者**在不改对方代码的前提下并行推进**，因此对「信封、分页、错误、枚举、字段语义」做了明确约定。
> 状态标记：✅ 已实现并可联调 · 🟡 契约已定、实现待补 · 🔴 暂不承诺

---

## 0. 契约使用与变更规则

### 0.1 三条铁律
1. **契约先行**：任何一方新增/修改接口前，先改本文件并提「契约变更申请」（见 0.3），对方确认后才写代码。
2. **契约冻结点**：Sprint 1 第 2 天做一次**契约冻结评审**，评审结论写入 `docs/plan/契约评审记录.md`，之后进入实现期。
3. **不猜字段**：前端不得凭空假设后端字段；后端不得凭空新增返回字段。字段增加属于契约变更。

### 0.2 版本策略
- 路径前缀固定 `/api/v1`，破坏性变更不删旧字段，只**新增**并标注 `deprecated: true`。
- 破坏性变更走 `/api/v2`，并提供 3 个月并行期。
- 契约版本与后端版本解耦：本文件版本号即接口契约版本。

### 0.3 契约变更申请模板
```markdown
### 变更申请 CA-YYYYMMDD-NN
- 提出人 / 接收人：
- 影响的接口：
- 变更类型：新增字段 / 新增接口 / 字段语义变更 / 字段废弃
- 变更前 → 变更后：（贴 JSON 片段）
- 是否破坏前端现有代码：否 / 是（说明迁移点）
- 期望生效时间：
```

### 0.4 前端 Mock 约定（后端未就绪时）
- Mock 数据必须放在 `frontend/src/lib/mock/*.ts`，文件名对应接口模块，**不得**在组件里写死假数据。
- Mock 形状必须与本文件示例**逐字段一致**，字段名用下划线小写。
- Mock 开关：`NEXT_PUBLIC_USE_MOCK=1`；联调时关掉。

---

## 1. 通用约定

### 1.1 响应信封 ✅
所有 `/api/v1` 接口统一返回：

```json
{ "code": 0, "message": "ok", "data": { } }
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `code` | int | `0` = 成功；非 0 = 失败，**当前取值等于 HTTP 状态码**（v1.1 维持现状，避免打断已写好的前端；v1.2 计划拆出独立业务码 `biz_code`） |
| `message` | string | 人类可读提示，可直接用于 toast；失败时是错误原因 |
| `data` | object \| array \| null | 业务数据；失败时为 `null` |

失败响应示例：
```json
{ "code": 403, "message": "无权访问该患者的资料", "data": null }
```

### 1.2 列表返回形态（⚠️ 重点，v1.1 现状不统一）
现状有两种形态并存，**前端必须按接口表逐个对齐**：

| 形态 | 出现接口 | 说明 |
| --- | --- | --- |
| A：`{items, total, page, size}` | `GET /patients`、`GET /assessments` | 标准分页信封 |
| B：`{items, total}`（无 page/size） | `GET /patients/{id}/assessments` | 早期实现 |
| C：裸数组 `[{...}]` | 其余全部列表接口（量表、报告、提醒、随访、定期评估、匹配批次、审计日志、用户、提示词模板、同意记录、时间轴） | 无分页参数 |

> **v1.2 目标**：所有列表统一为形态 A，并支持 `page` / `size` / `sort`。
> **v1.1 期间规则**：新增接口一律用形态 A；既有接口保持原状不动，避免前端此刻大范围返工。
> 迁移时前后端需**同一 PR 内**切换，不得只改一端。

### 1.3 分页参数（形态 A 的接口）✅
| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `page` | int | 1 | 从 1 开始 |
| `size` | int | 20 | 建议上限 100 |

### 1.4 错误码与语义 ✅
| HTTP | code | 何时使用 | 前端应对 |
| --- | --- | --- | --- |
| 400 | 400 | 参数缺失/非法/选项无效 | toast 提示，不重试 |
| 401 | 401 | 未登录、token 失效、账号停用 | 清 token → 跳登录页 |
| 403 | 403 | 角色无权 / 越权访问他人数据 | 展示 `message`，不重试 |
| 404 | 404 | 资源不存在 | 展示空态 |
| 409 | 409 | 状态冲突（如报告已锁定仍要改） | 提示并刷新 |
| 500 | 500 | 服务端异常 | 友好错误态 + 可重试按钮 |

约定：**401 = 身份问题，403 = 权限问题**，二者前端处理路径不同，不可混用。

### 1.5 鉴权 ✅
- 头：`Authorization: Bearer <token>`
- token 为 JWT，HS256，默认有效期 720 分钟（`CGA_ACCESS_TOKEN_EXPIRE_MINUTES`）。
- 响应体中 `token` 字段即访问令牌，**不得**写入 URL、不得输出到日志。

### 1.6 角色与数据范围 ✅
| 角色 | key | 可访问范围 |
| --- | --- | --- |
| 老人/家属 | `elder` | **仅本人**（`users.patient_id` 绑定的那一条患者数据），越权一律 403 |
| 评估人员 | `staff` | 患者、评估、预问诊、报告生成、提醒处理 |
| 医生 | `doctor` | staff 全部 + 评估复核 + 报告审核 + 阈值修改 |
| 管理员 | `admin` | 全部 + 账号管理 + 审计日志 + 质控指标 |

### 1.7 字段与格式
| 项 | 约定 |
| --- | --- |
| 命名 | 下划线小写（`scale_code`、`match_score`） |
| 时间 | ISO 8601 字符串，含时区偏移，如 `2026-11-04T10:22:31` |
| 日期 | `YYYY-MM-DD` |
| 空值 | 字段缺失 = 键不存在；`null` = 明确为空。**不要用空字符串代替 null** |
| 布尔 | 真正的 JSON `true` / `false` |
| 数字 | 分值/比例用 number，比例取值 0~100（已按百分数存，如 `75.0` 表示 75%） |

### 1.8 术语红线（对外文案与字段一律遵守）
- 只用 **「匹配度」**（`match_score`）、**「参考概率」**（`ref_probability`）。
- 禁止「确诊概率」「患病概率」「AI 诊断」等表述。
- 所有匹配结果与就医提醒必须带 `disclaimer`：`"结果仅供参考，不构成诊断，请及时咨询医生。"`

### 1.9 幂等与重试
- 写操作（`POST`）目前**不保证幂等**；客户端重试前请先 `GET` 确认状态。
- 评估作答 `POST /assessments/{id}/answers` 对同一 `question_code` 是覆盖语义（幂等），可安全重试。
- 报告生成 `POST /reports` 每次新建一个版本，**不**幂等；重复点击会生成 v2、v3。

---

## 2. 认证 `/auth`

### POST `/auth/login` ✅
请求：
```json
{ "username": "nurse", "password": "nurse12345" }
```
响应 `data`：
```json
{
  "token": "<jwt>",
  "token_type": "bearer",
  "user": { "id": 3, "username": "nurse", "full_name": "王护士", "role": "staff", "department": "护理部", "patient_id": null }
}
```
错误：账号或密码不正确 → 401。

### GET `/auth/me` ✅
返回 `user` 对象（同上），用于前端恢复登录态。

### GET `/auth/me` 的角色码
`role` 取值仅有 `elder` / `staff` / `doctor` / `admin` 四个，前端按此做路由守卫。

### GET `/auth/preferences` ✅ · PUT `/auth/preferences` ✅ ｜ CA-20261216-02（A-18）
老人端显示偏好的**账号级**存取（跨设备同步）。登录即可读写自己的偏好，不区分角色；`users.preferences` 为 JSON 列，从未保存过时为 `null`。

GET 响应 `data`：
```json
{ "preferences": { "font_scale": "large", "rate": 1.0, "voice_name": "晓晓", "auto_speak": true } }
```
- `preferences: null` 表示该账号从未保存过，前端沿用本机已有的本地偏好，**不当作「全部恢复默认」**。

PUT 请求体（直接传偏好对象）：
```json
{ "font_scale": "xlarge", "rate": 1.2, "voice_name": "晓晓", "auto_speak": false }
```
- 服务端归一后落库并返回归一结果：`font_scale` 只认 `standard` / `large` / `xlarge`（其余回 `standard`）；`rate` 钳到 `0.6~1.2` 并保留 1 位小数；`voice_name` 去首尾空白后截 100 字；`auto_speak` 严格 `true` 才为真。非对象请求体按空对象归一，不报 4xx。
- 每次保存写一条 `action=update`、`target_type=user_preferences` 的审计。
- 幂等：重复 PUT 同一内容结果一致。

---

## 3. 患者与预问诊 `/patients`

### GET `/patients?keyword=&page=&size=` ✅ → 形态 A
`keyword` 模糊匹配姓名 / 编号 / 电话。

### POST `/patients` ✅（staff+）
```json
{ "name": "张桂芳", "gender": "女", "birth_date": "1948-05-12", "phone": "13800000001",
  "id_card": "4401...", "address": "…", "emergency_contact": "…" }
```
响应 `data`：
```json
{ "id": 2, "code": "P0002", "name": "张桂芳", "gender": "女", "birth_date": "1948-05-12",
  "age": 78, "phone": "13800000001", "id_card_masked": "440***********1234",
  "address": "…", "emergency_contact": "…", "created_at": "2026-11-04T10:20:00" }
```
> `id_card` 入参即掩码存储，响应只回掩码值。

### GET `/patients/{patient_id}` ✅ · PUT `/patients/{patient_id}` ✅（staff+）
PUT 支持部分字段更新；`birth_date` 传 `YYYY-MM-DD`。

### GET `/patients/{patient_id}/medications` ✅ · PUT `/patients/{patient_id}/medications` ✅（staff+）｜ CA-20261216-02（A-19）
患者**结构化用药画像**的读写。数据落 `patient_medical_profiles.medications`（JSON 字符串数组），是 A-8 冲突检测的输入。

- 权限：GET 走患者归属校验（老人只能读本人，越权 403）；PUT 仅 staff / doctor / admin，老人端 403。
- 清洗规则（PUT）：`medications` 必填且必须是字符串数组；逐项去首尾空白、丢弃空串、**保序去重**；最多 **30** 条，单条不超过 **40** 字。超出或类型非法**直接 400、不落库**（不静默截断——截断会让用药冲突查不出来）。
- 值无变化时直接返回、不写审计；有变化才写一条 `action=update_medications`、`target_type=patient_medical_profile` 的审计（`detail` 含 `before` / `after`），并把 `source` 置为 `staff`。

响应 `data`：
```json
{ "patient_id": 2, "medications": ["氨氯地平", "二甲双胍"], "source": "staff",
  "updated_at": "2026-12-16T10:00:00" }
```
> `source` 为 `""`、`updated_at` 为 `""` 表示尚未录入过。

### GET / PUT `/patients/{patient_id}/preconsult` ✅
**增量保存**：请求体只带要改的字段，服务器做浅合并；顶层键为分区名。

> **归属**：预问诊的**采集与录入属线 A（患者端 / 家属端）**，写入接口供患者端调用；
> 医护端对预问诊**只读**，只保留「记录知情同意」，不提供二次编辑表单。
> 线 B（结论与运营）只做**只读消费**：把已采集内容转成匹配引擎的证据、汇入报告的
> 「疾病与用药摘要」分区，读取入口统一在 `backend/app/services/disease_library.py`。

```json
{
  "basic": { "gender": "女", "birth_date": "1948-05-12", "marital_status": "丧偶",
             "education": "小学", "living_status": "独居", "medical_insurance": "职工医保",
             "contact_name": "邱某", "contact_phone": "13900000002" },
  "chief_complaint": { "text": "反复头晕 3 天", "onset": "3天前", "site": "头部",
                       "nature": "昏沉", "severity": 3, "course": "间断", "associated": ["乏力"] },
  "history": { "conditions": ["高血压", "2 型糖尿病"],
               "medications": [{ "name": "氨氯地平", "dose": "5mg qd", "since": "2023-05" }],
               "allergies": [{ "name": "青霉素", "reaction": "皮疹" }] },
  "lifestyle": { "smoking": false, "drinking": false, "diet": "普通饮食",
                 "activity": "每日散步 20 分钟", "sleep": "入睡困难",
                 "falls": [{ "time": "2026-10-20", "place": "卫生间", "cause": "地面湿滑", "injury": "轻微擦伤" }] },
  "proxy": { "is_proxy": false, "proxy_name": "", "proxy_relation": "" }
}
```
响应 `data` 为合并后的完整内容（同结构）。

### POST `/patients/{patient_id}/consent` ✅
```json
{ "agreed": true, "scope": "评估、报告生成与就医提醒", "ai_involved": true }
```
`agreed=false` 记为撤回，`withdrawn_at` 自动写入。

### GET `/patients/{patient_id}/consents` ✅ → 裸数组
### GET `/patients/{patient_id}/timeline` ✅ → 裸数组
元素：`{ "time", "type": "assessment|report|alert|followup", "title", "detail" }`

### GET `/patients/{patient_id}/assessments` ✅ → 形态 B
```json
{ "items": [ { "id": 1, "scale_code": "B.1", "status": "reviewed", "mode": "staff", "progress": 10,
               "score": { "total": 45.0, "level": "中度依赖", "interpretation": "…", "abnormal": true,
                          "severity": "medium", "needs_manual_review": true },
               "started_at": "…", "finished_at": "…" } ], "total": 1 }
```

---

## 4. 量表中心 `/scales`

### GET `/scales` ✅ → 裸数组
```json
[ { "code": "B.1", "name": "基本日常生活活动能力评估量表", "dimension": "躯体功能",
    "method": "询问／他评", "review_status": "draft_pending_medical_review",
    "reviewer_name": "", "reviewer_title": "", "review_evidence": "",
    "has_signed_document": false, "reviewed_at": "",
    "version": "0.1.0-draft", "item_count": 10, "notes": "…" } ]
```
评审凭据字段（**CA-20261118-02**）：`reviewer_name` 是**签字人**，`has_signed_document` 表示凭据是否为签字件。`review_status=approved` 且 `has_signed_document=false` 时，判读结论会附「签字件待补」提示（见 §5 判读提示分级）。

### GET `/scales/{code}` ✅
返回完整量表定义（前端采集页的数据源）：

```json
{
  "code": "B.1", "name": "…", "dimension": "躯体功能", "method": "询问／他评",
  "standard_ref": "WS/T 888—2026 附录B B.1",
  "review_status": "draft_pending_medical_review", "version": "0.1.0-draft",
  "summary": "…", "notes": "…",
  "item_count": 10, "ready_for_scoring": true,
  "collection": { "support": ["patient","staff"], "proxy_allowed": true, "measured": false },
  "sections": [ { "code": "B1-S1", "title": "基本日常生活活动",
    "questions": [ { "code": "B1-01", "text": "进食", "plain_text": "吃饭这件事自己能完全独立完成吗？",
                    "input_type": "single", "required": true,
                    "options": [ { "value": "10", "label": "可自行进食", "score": 10 },
                                 { "value": "5",  "label": "需部分帮助",   "score": 5 },
                                 { "value": "0",  "label": "需极大帮助或完全依赖", "score": 0 } ] } ] } ],
  "scoring": { "score": { "rule_type": "sum", "config": { "items": [ { "code": "B1-01", "label": "进食", "max_score": 10 } ] } },
               "levels": { "rule_type": "level_map", "config": { "levels": [ { "min": 0, "max": 40, "level": "重度依赖", "interpretation": "…", "abnormal": true, "severity": "high" } ] } },
               "flags": [ { "rule_type": "condition", "config": { "any": [ { "question": "B1-09", "op": "lt", "value": 15 } ] }, "flag": "行走能力受限", "symptom_codes": ["difficulty_walking"], "severity": "medium" } ] },
  "branches": [ { "code": "B1-B1", "when": { "any": [ { "question": "B1-09", "op": "lt", "value": 15 } ] }, "target_scale": "B.3", "reason": "…" } ]
}
```

`review` 对象（**CA-20261118-02**，评审凭据）：

```json
"review": { "review_status": "approved",
            "reviewer_name": "王建民", "reviewer_title": "老年医学科 主任医师",
            "review_evidence": "verbal_confirmation", "review_evidence_label": "口头/线上确认",
            "reviewed_at": "2026-11-18T00:00:00", "has_signed_document": false }
```

**评审状态以数据库为准**：题库 JSON 里写死的 `review_status` 不会盖掉评审结果（此前的实现有这个缺陷，表现为「评审完判读仍说待评审」）。

**判读提示分级（`scoring.evaluate_scale`）**：

| 评审态 | 凭据 | 判读行为 |
| --- | --- | --- |
| 非 `approved` | — | `needs_manual_review=true`，提示「题库条目待医护/专家评审，结论仅供演示，不作为正式临床结论」 |
| `approved` | `signed_document` | 不附评审相关提示 |
| `approved` | `in_system` / `verbal_confirmation` | `needs_manual_review=true`，提示「本题库评审凭据为「口头/线上确认」，签字件待补；结论可用于随访参考，正式出具前需医护确认」 |

第三行的用意：口头确认足以让题库进入可用状态，但不能让结论在纸面上看起来像已由医护签字背书。

**题目 `input_type` 约定（前端按此渲染）**：

| input_type | 前端渲染 | 提交值 |
| --- | --- | --- |
| `single` | 单选按钮组 | 选项 `value` 字符串 |
| `multi` | 多选 | 数组或逗号串；后端按选项 `score` 求和 |
| `number` | 数字输入（实测项） | 数字，**同时**填 `measured` |
| `single` + `banded_input=true` | 数字输入 + 计时器 + 兜底选项按钮 | **只填 `measured`**，由后端按 `options[].min/max` 定档；选兜底项时填 `value` |

**实测项字段展开（服务端保证，前端可直接依赖）** ｜ CA-20261111-01

题库用 `measure: { unit, hint }` 描述实测项，`GET /scales/{code}` 与 `GET /assessments/{id}` 的题目**均已展开**，无需前端自行映射：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `unit` | string | 单位（`s` / `个` / `月`），来自 `measure.unit` |
| `unit_hint` | string | 施测提示，来自 `measure.hint` |
| `banded_input` | boolean | `true` = 实测分档题：可填数值，档位由后端裁定（`input_type` 仍为 `single`） |
| `fallback_options` | string[] | 无 `min`/`max` 的兜底选项 value（如「不能完成」），与数值输入互斥 |
| `measure` | object | 题库原始字段，保留未删 |
| `record_only` | boolean | 仅记录、不参与计分 |
| `when` | object | 题目级生效条件（`{any|all:[…]}`），条件原子为 `{question, op, value}`，`op` 取 `eq`/`ne`/`in`（比较选项 value）或 `lt`/`lte`/`gt`/`gte`（比较分值）。**前端应据此隐藏不适用的题**：B.15 未插管时隐藏机械通气项、B.18 初筛全阴时隐藏终筛三项。服务端计分与 `current_question` 已按同一条件排除，**被排除的题不答不算缺项** |

`options[]` 增补：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `min` / `max` | number | 实测分档区间（闭区间）。两者都缺省者即兜底选项 |
| `level` / `abnormal` / `severity` | string / boolean / string | 分级型量表的选项级结论（`single_option_level` 使用） |

实测分档题示例（B.3 SPPB 步速）：

```json
{ "code": "B3-04", "text": "4 米步速", "input_type": "single", "required": true,
  "measure": { "unit": "s", "hint": "填写两次测量中的最佳值（秒）" },
  "unit": "s", "unit_hint": "填写两次测量中的最佳值（秒）",
  "banded_input": true, "fallback_options": ["unable"],
  "options": [ { "value": "lt_4_82", "label": "<4.82 s", "score": 4, "min": 0, "max": 4.82 },
               { "value": "4_82_6_20", "label": "4.82~6.20 s", "score": 3, "min": 4.821, "max": 6.2 },
               { "value": "unable", "label": "不能完成", "score": 0 } ] }
```

**提交实测值的两条路径**（后端行为）：

1. `{"question_code":"B3-04","measured":4.5}` → 落 `lt_4_82`、得 4 分；
2. `{"question_code":"B3-04","value":"unable"}` → 落兜底档、得 0 分。

数值不在任何区间内 → `422`「实测值不在任何分档区间内，请核对或交由医护人员判定」；
同时给 `value` 与 `measured` 但两者矛盾 → 采信 `value`，并在判读 `rule_refs` 记 `measured:band_check`，`needs_manual_review=true`。

**判读规则类型（`scoring.*.rule_type`）** ｜ CA-20261111-01 增补两项

| `rule_type` | 语义 |
| --- | --- |
| `sum` | 条目得分求和 |
| `count_positive` | 统计阳性条目数 |
| `max` | 取条目最大值 |
| `level_map` | 按 `config.levels[].min/max` 映射等级 |
| `condition` | 条件触发（`flags`） |
| `criteria` | **布尔组合判读**：`config.groups` 定义布尔量，`config.rules[].expr` 用 `and/or/not` 组合，按顺序取首个命中；无命中则用 `expr="default"` |
| `single_option_level` | **选项直挂结论**：等级取 `config.question` 所指题目的所选选项上的 `level/abnormal/severity`（如洼田 1~5 级） |

量表级 `review_required: true` = 标准要求「由医务人员判断」，服务端强制 `needs_manual_review=true`，前端须显示人工复核提示。

**条件算子语义（前端「规则预览」如需展示，须照此解释）**：
`eq` / `ne` / `in` 比较**选项 value 字符串**；`lt` / `lte` / `gt` / `gte` 比较**选项 score 数值**。

### POST `/scales` 🟡（admin/doctor）
请求体 = 上面的完整量表定义（`code` 必填）。返回 `{ "code", "id", "review_status" }`。

### PUT `/scales/{code}/review` ✅（admin/doctor）｜ **CA-20261118-02（破坏性变更）**
```json
{ "review_status": "approved",
  "reviewer": "王建民",
  "reviewer_title": "老年医学科 主任医师",
  "evidence_type": "verbal_confirmation",
  "comment": "2026-11-18 科室例会口头确认，按 WS/T 888—2026 附录 B 执行；签字件待补",
  "reviewed_at": "2026-11-18" }
```
| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `review_status` | ✅ | `draft_pending_medical_review` \| `approved` \| `deprecated` |
| `reviewer` | ✅ | **签字人**姓名，不是操作人。`evidence_type=in_system` 时可留空，自动取当前账号 |
| `reviewer_title` | `approved` 时必填 | 职称或科室 |
| `evidence_type` | ✅ | `signed_document` \| `in_system` \| `verbal_confirmation` |
| `comment` | 口头确认时必填 | 依据说明：何时、由谁、以何方式确认 |
| `reviewed_at` | `approved` 时必填 | 签字日期，`YYYY-MM-DD` 或 ISO 时间 |

**破坏性变更**：`evidence_type` 为必填，旧调用（只传 `review_status` + `comment`）会返回 400。原先 `reviewer` 字段被后端忽略、实际记录了操作账号，本次修正为记录签字人；操作人另记在 `template_approvals.operator`。

返回：`{ "code", "review_status", "result": "applied"|"unchanged", "review": {…} }`

### POST `/scales/reviews/batch` ✅（admin/doctor）｜ CA-20261118-02
请求体同上，另加 `"codes": ["B.1", "B.2", …]`。**必须显式列出编号**，不支持「默认全部」——一次误操作把 21 张全推到 approved 的代价太大。
```json
{ "total": 21, "applied": 21, "unchanged": 0, "rejected": 0,
  "evidence": "verbal_confirmation", "evidence_label": "口头/线上确认",
  "items": [ { "code": "B.1", "result": "applied", "reason": "", "review": {…} } ] }
```
逐张落库，一张失败不影响其余。信息与上次完全一致时返回 `unchanged`，不重复写审批记录（幂等）。

### GET `/scales/approvals` ✅ → 裸数组
查询参数：`code`（可选，按量表过滤）、`limit`（默认 50，上限 300）。
元素：`{ id, code, action, reviewer, reviewer_title, evidence_type, evidence_label, operator, reviewed_at, comment, created_at }`
`reviewer` = 签字人；`operator` = 录入人。两者不同说明是代录。

### 题目口语化（A-4）｜ CA-20261118-03
| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/scales/{code}/plain-text/draft` | 查看候选池 → `{ code, count, items: PlainTextDraft[] }` |
| POST | `/scales/{code}/plain-text/draft` | 生成候选（admin/doctor），请求 `{ question_codes?: string[] }`，返回 `{ code, model, count, items }` |
| POST | `/scales/{code}/plain-text/apply` | 审批后回写（admin/doctor），请求 `{ items: [{question_code, plain_text}], …凭据字段同上 }` |

`PlainTextDraft`：`{ question_code, source_text, current_plain_text, candidate, risk_notes: string[], model, generated_at }`

**约束（前端可直接依赖）**：
- 生成**不改动** `plain_text`，候选只进 `payload.plain_text_draft`；`apply` 才写入题库并留 `scale_versions` 与 `template_approvals(target_type="scale_plain_text")`。
- 改写只碰 `plain_text`，`code` / `options` / `score` / `when` / `measure` 一律不动，**计分绑定不变**。
- `risk_notes` 含「症状词」字样的条目在 `apply` 时被拒（引入或漏掉原题干的症状词 = 改变题意）。
- 凭据校验与量表评审共用同一套规则（`scale_review.validate_evidence`）。

### GET `/scales/{code}/versions` ✅ → 裸数组
元素：`{ id, scale_code, version, reviewer, comment, created_at }`

---

## 5. 评估会话 `/assessments`

### POST `/assessments` ✅
```json
{ "patient_id": 2, "scale_code": "B.1", "mode": "staff",
  "proxy_name": "", "proxy_relation": "" }
```
- `mode`：`patient` | `staff`
- **断点续填**：同一患者 + 同一量表若已有 `in_progress` 会话，返回该会话而非新建（`id` 相同）。
- 若该量表条目为空（`item_count == 0`）→ 400「题库条目待补录，暂不可采集」。

响应 `data`（会话详情）：
```json
{ "id": 1, "patient_id": 2, "scale_code": "B.1", "scale_name": "…", "dimension": "躯体功能",
  "status": "in_progress", "mode": "staff",
  "proxy": { "is_proxy": false, "proxy_name": "", "proxy_relation": "" },
  "progress": 3, "total_questions": 10, "current_question": "B1-04",
  "scale_version": "0.1.0-draft", "rule_version": "0.1.0-draft",
  "started_at": "…", "finished_at": "",
  "sections": [ … ], "questions": [ … ],
  "answers": [ { "question_code": "B1-01", "value": "10", "score": 10, "skipped": false,
                 "proxy_flag": false, "answered_by": "",
                 "speaking_ms": 0, "hidden_ms": 0, "fast": false } ] }
```

### POST `/assessments/{session_id}/answers` ✅
```json
{ "question_code": "B1-01", "value": "5", "measured": null, "proxy_flag": false, "answered_by": "王护士",
  "duration_ms": 12800, "speaking_ms": 3000, "hidden_ms": 0 }
```
- `single`：`value` = 选项 value；`multi`：`value` = 数组或逗号串；`number`：`value` 或 `measured` 传数字。
- 同一 `question_code` 重复提交 = 覆盖。
- `proxy_flag: true` 表示代答，后端会连同 `answered_by` 落库。
- `duration_ms`（选填，A-11）：老人端测得的**单题停留时长**，毫秒。服务端收成 0~600000 的整数；非数字、负数一律当「没测到」（不报 4xx，计时字段不拦作答）；超过 10 分钟按 600000 截断。重复提交时**不带该字段则保留原值**。它只用于采集质量校验与证据留痕，不影响计分。
- `speaking_ms` / `hidden_ms`（选填，A-17）：`duration_ms` 的分项——因朗读被扣除的毫秒数、因切后台被扣除的毫秒数（重叠时归切后台）。规则同 `duration_ms`（0~600000 整数、非法当没测到、重复提交不带则保留原值）。三项满足 `speaking_ms + hidden_ms <= duration_ms`，由前端计时器保证。
- 会话详情与提交响应里的 `fast`（A-17，只读）：后端据此题的 `duration_ms` 是否小于当前量表档位的 `fast_item_seconds` 阈值判定秒答；`skipped=true` 的题恒为 `false`，没测到时长也为 `false`。A-16 的分档阈值同样作用于该判定。
- 提交响应的 `answer` 结构不变；`speaking_ms` / `hidden_ms` / `fast` 在会话详情（`GET /assessments/{id}`）的 `answers[]` 中返回，供复核页展示暂停明细与秒答标记。

响应：
```json
{ "answer": { "question_code": "B1-01", "value": "5", "score": 5, "proxy_flag": false, "answered_by": "王护士" },
  "next_question": "B1-04", "progress": 4, "total_questions": 10 }
```

### POST `/assessments/{session_id}/skip` ✅
```json
{ "question_code": "B1-07", "reason": "老人听不清", "duration_ms": 3200,
  "speaking_ms": 0, "hidden_ms": 0 }
```
记为缺项 → 判读时 `missing_items` 非空、结论标「待人工确认」。`duration_ms` 选填，规则同 `answers`：秒跳与想了一会儿才放弃，在复核时是两种情形。`speaking_ms` / `hidden_ms` 同样选填（A-17），跳题也保留暂停分项；跳过的题 `fast` 恒为 `false`。

### POST `/assessments/{session_id}/finish` ✅
```json
{ "scores": [ { "scale_code": "B.1", "total": 45.0, "level": "中度依赖",
                "interpretation": "部分日常生活需他人协助。", "abnormal": true, "severity": "medium",
                "flags": [ { "flag": "行走能力受限", "severity": "medium",
                             "symptom_codes": ["difficulty_walking"],
                             "symptom_terms": ["行走困难"], "rule": {…} } ],
                "explanation": "10 项得分之和，满分 100 分。",
                "rule_refs": [ { "rule": "score:sum", "config": {…}, "answered_count": 10,
                                 "total_count": 10,
                                 "items": [ { "question": "B1-01", "label": "进食", "value": "5",
                                              "score": 5, "max_score": 10, "answered_by": "王护士",
                                              "proxy_flag": false } ] },
                              { "rule": "levels:level_map", "matched_level": "中度依赖", "range": [41, 60] } ],
                "missing_items": [], "needs_manual_review": true } ],
  "branches": [ { "branch_code": "B1-B1", "target_scale": "B.3", "reason": "…", "source_scale": "B.1" } ],
  "dispatched": [ { "branch_code": "B1-B1", "source_scale": "B.1", "target_scale": "B.3",
                    "target_name": "简易体能状况量表（SPPB）", "reason": "平地行走不能独立，建议实测体能。",
                    "status": "dispatched", "skip_reason": "", "session_id": 88,
                    "session_status": "in_progress" } ],
  "needs_manual_review": true, "notices": [ "题库条目待医护/专家评审，结论仅供演示，不作为正式临床结论。" ] }
```
> `rule_refs` 是「结论可回溯」的载体，前端应在结果页展示逐题作答与分值。

**分支自动派发 `dispatched`（非破坏性新增）** ｜ CA-20261111-02

`branches` 仍是「建议」列表，语义不变；`dispatched` 是这些建议的实际落库结果。筛查阳性时服务端为患者**创建待办任务**（`in_progress` 空壳），前端直接跳转 `/elder/scale/{target_scale}` 即可续填——量表页会按「患者 + 量表」自动接上这条任务，无需传 `session_id`。

| `status` | 含义 | 前端处理 |
| --- | --- | --- |
| `dispatched` | 本次新建了待办任务 | 显示「开始评估」，跳 `target_scale` |
| `reused` | 复用已有任务（此前派发过或患者自建） | 按 `session_status` 显示「继续填写」/「查看结果」 |
| `skipped` | 未派发，见 `skip_reason` | 只说明原因，不出入口 |

`skip_reason` 取值：`cycle`（目标量表已在本次评估链上，环形防护）/ `duplicate`（同一批重复推荐）/ `no_questions`（条目未补录）/ `scale_missing`（题库无此量表）。

> **约束**：派发只建任务，不代填答案、不产出结论，也不改变任何量表的分级；是否加做由患者与医护决定。题库 21 张量表共 28 条分支边且存在回指（B.1↔B.3、B.4↔B.5、B.6↔B.7、B.14↔B.15、B.8↔B.21、B.19↔B.18），服务端沿 `dispatched_from_id` 回溯评估链做环形防护，同一会话重复 `finish` 也不会重复派生（幂等）。

**派发溯源与医护手动派发** ｜ CA-20261111-03

`GET /assessments/{session_id}` 的响应（以及创建会话的响应）新增两个字段，老人端与医护端共用同一份数据，不必各算一遍：

```json
{
  "dispatched_from": { "session_id": 87, "scale_code": "B.1", "scale_name": "基本日常生活活动能力评估量表",
                       "branch_code": "B1-B1", "reason": "平地行走不能独立，建议实测体能。" },
  "dispatched": [ { "session_id": 88, "target_scale": "B.3", "target_name": "简易体能状况量表（SPPB）",
                    "branch_code": "B1-B1", "reason": "平地行走不能独立，建议实测体能。",
                    "status": "in_progress", "progress": 0,
                    "created_at": "2026-11-11T06:00:00", "finished_at": "" } ]
}
```

| 字段 | 含义 |
| --- | --- |
| `dispatched_from` | 本任务由哪次评估的哪条分支派发而来；患者自建任务为 `null` |
| `dispatched` | 本次评估已派生出的后续任务（含已完成），`status` 用会话状态枚举而非派发枚举 |

`POST /assessments/dispatch` ✅（staff+）—— 医护手动派发一张量表：

```json
{ "patient_id": 12, "scale_code": "B.4", "reason": "家属反映近期视物模糊", "source_session_id": 87 }
```
- `source_session_id` 选填，填了就把这次派发记到该评估名下（复核页的派发入口会带）；
- 复用同一套建任务逻辑，返回与 `dispatched[]` 同形的条目，另含 `message` 用于解释未派发原因；
- 已有该量表进行中任务时返回 `status: "reused"`，不重复建壳；
- **不做环形防护**：环防护只约束机器自派生，医护要求补测/复测是合法决策，系统只记录派发人与理由以便追溯。

`POST /assessments/{session_id}/review` 的响应同时新增 `dispatched`。原因是改分可能让分支结论翻转（原判阴性改判阳性），复核后服务端会按新作答重跑一次派发，把新变阳性的分支补上；`dispatch_branches` 本身幂等，重复复核不会重复建任务。


### POST `/assessments/{session_id}/review` ✅（staff+）
```json
{ "action": "approve", "comment": "复核一致",
  "corrections": [ { "question_code": "B1-09", "value": "10" } ] }
```
- `corrections` 提交后**自动重新计分**，返回新的 `score`。
- `action`：`approve` | `correct`

### GET `/assessments?patient_id=&scale_code=&status=&page=&size=` ✅ → 形态 A
`status`：`in_progress` | `finished` | `reviewed` | `abandoned`

### GET `/assessments/{session_id}` ✅ → 会话详情（同创建响应，另含 `score` 字段）

### GET `/assessments/{session_id}/evidence` ✅ → 评估证据包
把一次评估的作答与判读明细落成可直接留档的结构化数据。返回 `schema / exported_at / exported_by / patient / session / score / items / integrity` 六（八）块：

- `items`：**按问卷顺序**逐题一行，含 `question_code / text / plain_text / section_title / raw_value / value_label / measured / score / max_score / status / skip_reason / answer_source / answered_by / answered_at / duration_ms / duration_seconds`。未作答与已跳过的题**同样占行**（`status` 分别为 `unanswered` / `skipped`）——只导出已答题会让残缺评估看起来完整。`duration_*` 在未测到时为 `null`（A-11），不能用 0 代替。
- `integrity`：自洽校验。`rule_consistent` 按规则类型核算（`sum` 比逐题得分合计、`count_positive` 比阳性条数）；`warnings` 列出缺项、跳过、代答、作答过快、未完成等风险；`passed` 表示「算术对得上且无缺口」，跳过与未作答都会使其为 `false`。`pace.thresholds` 归档本次判定用的阈值（结构同 `GET /assessments/{session_id}/quality` 的 `thresholds`，含 `scale_code` / `overridden`，**CA-20261216-01**），`warnings` 里的「不足 X 秒」与它是同一套数。
- `patient.id_card_masked` 只给脱敏值：证据包会被下载转发，不携带全量身份信息。
- 权限同会话详情（老人仅限本人）。导出动作写审计日志（`action=export_evidence`）。

### GET `/assessments/{session_id}/evidence.csv` ✅ → 同上，逐题明细表格
返回 `text/csv; charset=utf-8`，**带 UTF-8 BOM**（否则 Excel 打开中文乱码）。表头：序号、题目编码、所属维度、题目、口语化问法、实测值、作答文本、得分、满分、作答状态、跳过原因、作答来源、作答人、作答时间、作答时长（秒）。

- `Content-Disposition` 同时给 ASCII 兜底 `filename="evidence_{id}.csv"` 与 RFC 5987 的 `filename*=UTF-8''评估证据_...csv`。
- 响应头 `X-Evidence-Items` 为明细行数，便于导入方先校验再落库。

### GET `/assessments/{session_id}/quality` ✅ → 采集质量画像
回答「这份问卷答得靠不靠得住」，与 `GET /admin/quality-metrics`（组织级质控看板，管理员）不是一件事：本端点只针对**单份问卷**，权限同会话详情（老人仅限本人）。

```json
{
  "level": "attention",
  "level_label": "建议留意",
  "summary": "有 2 处建议留意，医生看结果时会一并看到。",
  "flags": [
    { "code": "straight_lining", "severity": "medium", "title": "连续几题选了同一个答案",
      "detail": "有连续 6 题都选了「否」。", "advice": "一路点同一个选项时，真正有问题的题容易被带过去。……" }
  ],
  "metrics": {
    "total": 10, "answered": 10, "skipped": 0, "unanswered": 0,
    "proxy_answered": 0, "proxy_ratio": 0.0,
    "average_seconds": 21.3, "span_seconds": 213.0, "fast_items": 0,
    "longest_run": 6, "longest_run_label": "否",
    "average_source": "duration", "measured_items": 10, "excluded_gaps": 0, "pending": 0
  },
  "thresholds": { "fast_item_seconds": 1.0, "fast_average_seconds": 3.0, "straight_run_limit": 5,
                  "proxy_ratio_limit": 0.8, "max_gap_seconds": 900.0, "source": "default",
                  "scale_code": "", "overridden": [] },
  "session": { "id": 12, "patient_id": 3, "scale_code": "B.1", "scale_name": "…", "status": "finished", "responder": "self" },
  "score": { "total": 72, "level": "…", "needs_manual_review": false }
}
```

- `level`：`ok` 未见异常 / `attention` 建议留意 / `suspect` 建议先核实。**只提示不判废**：不改总分、不改判读等级、不阻止提交。
- `flags[].code`：`too_fast`（整卷平均每题 < 3 秒，或秒答题占比 ≥ 30%）、`straight_lining`（连续 ≥ 5 题同一选项）、`missing_items`（缺项/跳过，占比 ≥ 20% 升为 `suspect`）、`proxy_heavy`（代答占比 ≥ 80%，只到 `low`——代答是合法情形）。
- `metrics.total` 只统计**本次路径上适用**的题：分支不适用的题不算缺项（与证据包里「所有缺口都列出」的口径不同）。
- `metrics.average_source`：`duration` 逐题实测时长 / `timestamp` 时间戳兜底 / `none` 无从计算。两种口径可信度不同，报告引用时须注明。`measured_items` 为测到时长的题数；`excluded_gaps` 为时间戳兜底时剔除的长间隔数（> `max_gap_seconds`，视为中途离开）。
- `metrics.pending`：会话仍在 `in_progress` 时，**未轮到的题**不计入缺项，只在此计数；已结束的会话恒为 0，未答的题照常算缺项（A-12）。
- `thresholds` 随结果返回，供前端与报告说明判定标准。`source` 为 `default`（代码默认值）、`config`（`CGA_QUALITY_*` 或 `config.yaml` 覆盖过）或 `scale`（按量表分档生效，**CA-20261216-01**）。校准方法见 `docs/review/2026-12-02-A12质量阈值校准.md`。
- 按量表分档（**CA-20261216-01**，A-16）：`config.yaml` 的 `quality_scale_overrides` 以量表 code 为键，只写要改的字段；装配顺序为「代码默认值 → 全局配置 → 量表条目」。`scale_code` 为分档生效的量表 code（大写，未走分档时为空串），`overridden` 为条目里指定且生效的字段名列表（固定顺序，未走分档时为空数组）。条目里的未知字段或非法值会被逐个丢弃并退回全局值，不影响同一段里其余字段；量表条目全部无效时 `source` 退回 `default` / `config`，`scale_code` 为空串。
- 本端点只读：不写库、不改会话状态与进度。

---

## 6. 报告 `/reports`

### POST `/reports` ✅（staff+）
```json
{ "patient_id": 2, "title": "", "template_code": "professional" }
```
- `template_code` 可选，取值见 `GET /report-templates`；缺省为 `professional`。
- 每次调用**新建一个版本**（v1、v2…），不幂等。响应 `data` 为报告对象。

### GET `/report-templates` ✅
```json
[ { "code": "professional", "name": "专业版（临床医护）", "version": "0.2.0-draft",
    "scene": "professional", "review_status": "draft_pending_medical_review", "active": true,
    "created_at": "…" },
  { "code": "plain", "name": "通俗版（老人与家属）", "version": "0.2.0-draft",
    "scene": "plain", "review_status": "draft_pending_medical_review", "active": true,
    "created_at": "…" } ]
```
报告结构由模板定义（封面/目录/分区/签署/页眉页脚/免责声明），模板基线见 `docs/structured/report-templates/`。

### GET `/reports?patient_id=` ✅ → 裸数组
元素：`{ id, patient_id, version, title, locked, created_at }`

### GET `/reports/{id}` ✅
```json
{ "id": 1, "patient_id": 2, "version": 1, "title": "张桂芳 老年综合评估报告",
  "locked": false, "disclaimer": "本报告由…生成，结果仅供参考，不构成诊断…",
  "created_at": "…",
  "sections": {
    "basic": { "patient_id": 2, "name": "张桂芳", "gender": "女", "age": 78,
               "birth_date": "1948-05-12", "phone": "…", "assessment_time": "2026-11-04 10:58",
               "assessor": "李医生", "organization": "示例社区卫生服务中心",
               "scale_count": 1, "scale_versions": ["0.1.0-draft"], "rule_versions": ["0.1.0-draft"],
               "recent_sessions": [ { "id": 1, "scale_code": "B.1", "status": "reviewed",
                                      "started_at": "…", "reviewer": "李医生" } ] },
    "scale_results": [ { "scale_code": "B.1", "scale_name": "…", "total": 45.0, "level": "中度依赖",
                         "interpretation": "…", "abnormal": true, "severity": "medium",
                         "flags": [ … ], "explanation": "…", "rule_refs": [ … ],
                         "scale_version": "0.1.0-draft", "rule_version": "0.1.0-draft",
                         "needs_manual_review": true } ],
    "dimension_summary": [ { "dimension": "躯体功能", "scale_count": 1, "abnormal_count": 1,
                             "conclusion": "共 1 项量表参与小结，1 项提示异常。",
                             "abnormal_scales": [ { "scale_code": "B.1", "level": "中度依赖", "interpretation": "…" } ] } ],
    "positive_list": [ { "scale_code": "B.1", "scale_name": "…", "level": "中度依赖", "severity": "medium",
                         "interpretation": "…", "flags": ["行走能力受限"], "need_special_assessment": true } ],
    "ai_supplement": { "dimension_conclusions": [ { "dimension": "躯体功能", "conclusion": "…" } ],
                       "trend": [], "model": "mock-deterministic-v1", "prompt_version": "0.1.0-draft",
                       "generated_at": "…", "notice": "AI 补充评估，不替代正式量表施测；与量表结果冲突时以人工复核为准。" },
    "disease_match": { "candidates": [ { "rank": 1, "disease_code": "I21", "disease_name": "急性心肌梗死",
                                         "match_score": 75.0, "ref_probability": 27.09,
                                         "hit_symptoms": [ { "code": "chest_pain", "term": "胸痛胸闷", "weight": "core" } ],
                                         "missing_symptoms": [ { "code": "…", "term": "…", "weight": "core" } ],
                                         "excluded_reasons": [ { "vs_code": "I10", "reason": "…", "points": -8 } ],
                                         "risk_level": "immediate", "advice": { … } } ],
                      "alert": { "level": "observe", "message": "…", "department": "…" },
                      "disclaimer": "结果仅供参考，不构成诊断，请及时咨询医生。", "created_at": "…" },
    "interventions": [ { "category": "运动", "items": ["B.1：行走能力受限，建议在康复治疗师指导下进行平衡与力量训练。"] } ],
    "mdt_opinions": [],
    "followup_plan": { "items": [ { "id": 1, "interval_days": 30, "due_at": "…",
                                    "focus_items": [], "status": "planned" } ], "trend": [] } } }
```

### GET `/reports/{id}/diff/{other_id}` ✅ ｜ CA-20261211-01
按章节比对同一患者的两份报告，输出「哪一章变了、变前变后是什么」。`{id}` 是基准（变前），`{other_id}` 是对照（变后）。

- 查询参数 `include_volatile`（默认 `false`）：为真时把生成时刻、报告编号这类每份必然不同的字段也算进差异。默认排除，否则每次对比都会被它们刷屏。
- 两份报告必须属于同一患者，跨患者 → 400；任一份不存在 → 404。
- 越权校验对**两份都做**，只校验基准会被对照报告绕过。
- 只读：不改报告、不改锁状态，写一条 `action=diff` 的审计。

```json
{ "changed": true,
  "changed_sections": ["scale_results"],
  "unchanged_sections": ["basic", "history", "dimension_summary", "positive_list",
                          "ai_supplement", "disease_match", "interventions",
                          "mdt_opinions", "followup_plan", "archive"],
  "sections": [
    { "key": "basic", "label": "基本信息", "status": "unchanged", "changes": [] },
    { "key": "scale_results", "label": "量表评估结果", "status": "changed",
      "changes": [
        { "path": "scale_results[B.1].total", "kind": "changed", "before": 45.0, "after": 60.0 },
        { "path": "scale_results[B.1].level", "kind": "changed", "before": "中度依赖", "after": "轻度依赖" },
        { "path": "scale_results[B.2]", "kind": "added", "before": null,
          "after": { "scale_code": "B.2", "total": 10.0, "level": "正常" } }
      ] } ],
  "summary": { "added": 1, "removed": 0, "changed": 2 },
  "base":  { "id": 3, "version": 1, "locked": true,  "created_at": "…" },
  "other": { "id": 5, "version": 2, "locked": false, "created_at": "…" } }
```

字段说明：

| 字段 | 说明 |
| --- | --- |
| `changed` | 排除生成时刻字段后是否真有差异 |
| `changed_sections` / `unchanged_sections` | 有差异 / 无差异的章节 key，按报告章节顺序排列 |
| `sections[].status` | `changed`（两侧都有且有差异）/ `added`（只有对照侧有）/ `removed`（只有基准侧有）/ `unchanged` |
| `sections[].changes[].kind` | `added` / `removed` / `changed` |
| `sections[].changes[].path` | 差异位置。字典用 `.`、列表项用 `[身份键]` 或 `[下标]`，例如 `scale_results[B.1].total`、`disease_match.candidates[I21].match_score` |

比对规则：

1. **标量**不等即 `changed`，给出变前变后。
2. **列表**项是字典且带 `scale_code` / `disease_code` / `id` / `code` / `key` 之一时，按该键**对齐**（顺序变化不算差异）；否则按位置对齐。
3. **字典**逐键递归，只在一侧出现的键记为 `added` / `removed`。
4. 章节顺序与中文名取自 `docs/structured/report-templates/professional_v1.json` 的 `toc`；模板新增章节时不会被丢，按出现顺序补在末尾。
5. 默认排除的路径：`basic.assessment_time`、`basic.report_code`、`basic.report_version`、`archive.generated_at`、`archive.report_code`、`archive.report_version`。

本端点只做差异，不做判断：不评价哪个版本更准、不推断变化原因、不合并两份报告。

### POST `/reports/{id}/lock` ✅（staff+）
归档锁定；已锁定再调用 → 409。修改需新建版本。

### GET `/reports/{id}/export?format=docx|pdf` ✅
- `docx` → `application/vnd.openxmlformats-officedocument.wordprocessingml.document`
- `pdf` → `application/pdf`
- 文件名：`cga_report_{patient_id}_v{version}.{format}`（`Content-Disposition` 用 RFC 5987 编码）

---

## 7. 疾病库与匹配 `/diseases` `/matching`

### GET `/diseases` ✅
```json
{ "diseases": [ { "code": "I21", "name": "急性心肌梗死", "aliases": ["心梗","AMI"],
                   "system": "心血管系统", "risk_level": "immediate",
                   "review_status": "draft_pending_medical_review", "symptom_count": 7 } ],
  "thresholds": [ { "id": 1, "scope": "global", "disease_code": "", "threshold": 60.0,
                    "level": "urgent", "review_status": "draft_pending_medical_review" } ],
  "disclaimer": "结果仅供参考，不构成诊断，请及时咨询医生。" }
```

### GET `/diseases/{code}` ✅
返回该病种完整定义：`code,name,aliases,system,risk_level,review_status,symptoms[],atypical_presentations[],differentials[],scale_links[],advice{department,urgency,text},source,review_note`。
`symptoms[]` 元素：`{ code, weight: "core"|"secondary" }`；`differentials[]`：`{ vs_code, features[], points, reason }`。

### POST `/matching/run` ✅ ｜ CA-20261221-01（B-13）
```json
{ "patient_id": 2 }
```
响应 `data`：
```json
{ "id": 1, "patient_id": 2, "created_at": "…", "rule_version": "0.2.0",
  "thresholds": { "global": 60.0, "I21": 55.0 },
  "weights": { "core": 3.0, "secondary": 1.0, "…": "…" },
  "weights_fingerprint": "1f88ced78b0d",
  "decision_rules": ["J-08", "J-10", "W-12"],
  "candidates": [ { "rank": 1, "disease_code": "I21", "disease_name": "急性心肌梗死",
                    "match_score": 75.0, "ref_probability": 27.09,
                    "hit_symptoms": [ { "code": "history:I21", "term": "既往病史：2 型糖尿病", "weight": "history",
                                        "rule_ids": ["J-03", "W-03"], "rule_note": "既往病史命中，按 W-03 加 15.0 分" },
                                      { "code": "chest_pain", "term": "胸痛胸闷", "weight": "core",
                                        "points": 4.8, "distinctive": 1.6, "shared_with": [],
                                        "rule_ids": ["J-01", "J-02", "W-01", "W-09", "W-10"],
                                        "rule_note": "W-01 基准 3.0 × 区分度系数 1.6 = 4.8" } ],
                    "pattern_hits": [ { "code": "pattern:I21:3", "term": "胸痛 + 气促 + 心悸同时出现…",
                                        "weight": "pattern", "points": 3.0,
                                        "symptoms": ["chest_pain", "dyspnea", "palpitations"],
                                        "rule_ids": ["J-07", "W-11"] } ],
                    "distinctive_symptoms": [ { "code": "chest_pain", "term": "胸痛胸闷", "weight": "core",
                                                "distinctive": 1.6, "note": "仅本候选命中，是支持本病的关键线索" } ],
                    "shared_symptoms": [ { "code": "fatigue", "term": "乏力疲劳",
                                           "shared_with": ["A41", "J18"],
                                           "note": "该症状在 3 个候选中同时出现，区分度低" } ],
                    "missing_symptoms": [ { "code": "polyuria", "term": "多尿", "weight": "core" } ],
                    "excluded_reasons": [ { "vs_code": "I10", "reason": "…", "points": -8,
                                            "rule_ids": ["J-04"], "rule_note": "疾病库条目自带扣分值，不走权重表" } ],
                    "red_flags": [ { "code": "chest_pain", "term": "持续胸痛或胸部压榨感", "note": "超过 20 分钟不缓解需呼叫 120" } ],
                    "protective_signs": [ { "code": "fever", "term": "发热", "note": "单纯发热不支持急性心肌梗死" } ],
                    "risk_factor_hits": [ { "factor": "吸烟", "detail": "动脉粥样硬化基础" } ],
                    "risk_factors": [ { "factor": "2 型糖尿病", "detail": "神经病变使胸痛感受迟钝" } ],
                    "score_breakdown": { "symptom_points": 4.8, "history_points": 15.0,
                                         "penalty_points": -6.0, "pattern_points": 0.0,
                                         "raw_score": 13.8, "max_possible": 18.4, "match_score": 75.0,
                                         "clamped": false,
                                         "formula": "匹配度 = (症状得分 + 病史加分 + 组合加分 + 扣分) ÷ 症状满分 × 100，上限 100",
                                         "note": "分母只含症状项，不含既往病史与症状组合加分；…" },
                    "risk_level": "immediate",
                    "advice": { "department": "心血管内科 / 急诊", "urgency": "立即就医", "text": "…" },
                    "evidence_insufficient": false } ],
  "alert": { "id": 1, "level": "observe", "message": "…", "department": "…", "status": "pending",
             "red_flags": [ { "code": "chest_pain", "term": "…" } ] },
  "disclaimer": "结果仅供参考，不构成诊断，请及时咨询医生。" }
```
字段语义（前端展示必须按此）：
- `match_score` = **匹配度**（0~100，规则可解释）
- `ref_probability` = **参考概率**（0~100，候选间相对可能性，**非患病概率**）
- `evidence_insufficient` = true 表示该候选是补位展示（证据不足），前端应弱化展示
- `hit_symptoms[].weight` 可能为 `core` / `secondary` / `history`（病史命中）
- `red_flags` = 命中的**急症红旗征**；非空时该候选的提醒等级**不得降级**，并至少托底为「尽快就医」（病种本身为急症则「立即就医」）
- `protective_signs` = 命中的**保护性征象**；命中说明存在与本病不符的表现，已在 `match_score` 中扣分
- `risk_factor_hits` = 该老人已具备的高危因素（仅当疾病库条目写了 `code` 时才会出现）
- `risk_factors` = 该病的完整高危因素清单（医护阅读用，不参与打分）
- `excluded_reasons[].points` 为负值（扣分）；扣分总额以命中得分的 50% 封顶
- `hit_symptoms[].distinctive` = 该症状的**区分度系数**（0.5~2.0）：出现在越多病种的症状系数越低（共享症状说明力弱），只在一两个病种出现的系数接近 2.0（独有线索说明力强）
- `distinctive_symptoms` = **只命中本候选**的症状（支持本病的关键线索）
- `shared_symptoms` = **多个候选同时命中**的症状，附 `shared_with`（还有哪些候选命中）与区分度提示
- `pattern_hits` = 命中的**症状组合**（医生初诊看的是组合）；组合内症状全部命中时额外加分

**可解释字段**（CA-20261221-01）：
- `rule_ids` = 该项实际用到的规则编号，判定规则 `J-xx` 在前、取值来源 `W-xx` 在后；
  按 `GET /matching/thresholds` 的 `rules` 目录翻译成文案。**只列真正生效的规则**——
  区分度加权关闭时不出现 `J-02`，组合加分走疾病库自带值时不出现 `W-11`，
  疾病库自带的鉴别扣分不出现任何 `W-xx`（它不走权重表）。
- `rule_note` = 该项的算式或依据说明，可直接展示。
- `score_breakdown` = 匹配度的加总项。`clamped=true` 表示分子超过分母、匹配度被 100 截断；
  **分母只含症状项**，不含既往病史与症状组合加分，所以这两项命中时分子可超分母，
  此时各分项之和大于 100 属正常，不是算错。
- `decision_rules` = 本次提醒等级实际走到的判定规则（`J-08` 阈值 / `J-09` 红旗托底 / `J-10` 证据不足降级）。
  「判定为未达阈值」也会记 `J-08`；红旗托底压过降级时 `J-09` 与 `J-10` **同时出现**——
  后者说明「本来要降级、被红旗拦住了」。
- `weights` / `weights_fingerprint` 是**当次批次的快照**，读历史批次时不会随当前权重表变化。
  `rule_version` 只跟打分逻辑走，权重改了它不变，要判断两批次是否同一套权重看指纹。

### GET `/matching/runs?patient_id=` ✅ → 裸数组（最多 50 条）
### GET `/matching/runs/{run_id}` ✅ → 同 POST 响应结构

### GET `/matching/thresholds` ✅ ｜ CA-20261221-01（B-13）
```json
{ "thresholds": [ { "id": 1, "scope": "global|disease", "disease_code": "I21", "threshold": 55.0,
                    "level": "immediate", "review_status": "…", "updated_by": "系统初始化",
                    "updated_at": "…", "comment": "…" } ],
  "weights": { "core": 3.0, "secondary": 1.0, "history_bonus": 15.0, "protective_penalty": 2.0,
               "temperature": 10.0, "global_threshold": 60.0, "top_n": 5,
               "distinctive_weighting": true, "idf_floor": 0.5, "idf_cap": 2.0, "pattern_bonus": 3.0,
               "min_core_hits": 2 },
  "weights_fingerprint": "1f88ced78b0d",
  "weight_warnings": [],
  "rules": { "weights": [ { "rule_id": "W-01", "key": "core_symptom_weight", "label": "核心症状权重",
                           "kind": "float", "minimum": 0.0, "maximum": 20.0 } ],
             "judgements": [ { "rule_id": "J-01", "label": "症状命中加权" } ] } }
```
- `weights` 现在覆盖**全部 12 项**（此前只有 5 项接了 `matching_rules` 表，其余 7 项改表无效）。
  新增 `top_n`（原 `to_dict()` 漏了它）与 `min_core_hits`（原为模块常量 `MIN_CORE_HITS_FOR_ALERT`）。
- `weights_fingerprint`：生效权重的指纹，两次批次指纹相同即用同一套权重。
  **`rule_version` 不随权重变化**——它只跟打分逻辑走，权重变了要看指纹。
- `weight_warnings`：交叉校验告警，**只告警不拦写入**。单条合法但组合失效的配置会出现在这里：
  `idf_cap` 与 `idf_floor` 都不大于 0（系数恒为 0，匹配永远返回 0 分）、
  `idf_floor > idf_cap`（系数恒等于下限，加权等于整体关闭）、`core < secondary`、`top_n < 3`。
- `rules` 是规则目录：候选里的 `rule_ids` 靠它翻译成人话。

### PUT `/matching/weights/{rule_id}` ✅（doctor/admin）｜ CA-20261221-01（B-13）
```json
{ "value": 4.0, "comment": "核心症状权重上调" }
```
响应 `data`：
```json
{ "rule_id": "W-01", "key": "core_symptom_weight", "value": 4.0, "clamped": false,
  "weights_fingerprint": "3c1a…", "weight_warnings": [] }
```
- 权重此前只能直接改表，**改动不留痕**。红线 5 要求阈值「可配置、可审计、变更留痕」，
  权重与阈值都直接决定提醒等级，本接口把它补齐：每次变更写 `action=update_weight` 审计。
- 越界值**按规格钳制**而非报错（`clamped: true` 标记），与读表时的钳制同一口径。
- **非数值 → 400，不写库**。读表路径遇到脏值会回落默认值（不能让整次匹配 500），
  但写入口不能这样：传 `"abc"` 却收到 200 和一个默认值，调用方会以为改成了那个值，
  而他的输入其实被丢掉了。两者口径不同是有意的。
- 布尔项（W-08）**先钳制再判真**：写 `-1` 得到 `false`，不是 `true`。
  区间内任意非零值（`0.5`）仍为真——只有开和关两态。
- `rule_id` 不存在 → 404；缺 `value` → 400；`elder` / `staff` → 403；未登录 → 401。

### POST `/matching/runs/{run_id}/ai-review` ✅（staff+）
**AI 语义复核**：在规则引擎给出的候选之上做**语义消歧**，只给**建议**，不修改任何结论。

```json
{
  "rerank": [ { "disease_code": "I21", "disease_name": "急性心肌梗死", "ai_rank": 1,
                "rationale": "命中 2 项急症红旗征", "confidence": "high" } ],
  "follow_ups": [ { "question": "老人有没有出现「心悸」这样的表现？",
                    "reason": "「心悸」是本病的关键线索，缺失会影响判断的把握", "priority": "high" } ],
  "explanations": { "I21": "（老年人可无典型胸痛…）请立即去医院急诊或拨打 120…" },
  "disagreements": [ { "disease_code": "I21", "rule_view": "规则排序第一为 高血压急症",
                       "ai_view": "语义上更倾向 急性心肌梗死",
                       "note": "规则与语义判断不一致，请医师复核后决定是否采纳" } ],
  "model": "mock-deterministic-v1", "prompt_version": "0.1.0-draft", "latency_ms": 12,
  "notice": "AI 复核意见仅供参考，不构成诊断，请以医师判断为准。"
}
```

**红线**：AI 不得输出诊断结论、不得修改 `match_score` / `ref_probability` / 阈值 / 提醒等级。
`rerank` 是**建议顺序**，与规则排序并列展示，由医护裁决；`disagreements` 显式暴露两者分歧。
`llm_provider = mock` 时走确定性模拟（离线可用），输出结构完全一致。

### GET `/matching/runs/{run_id}/ai-review` ✅
返回该批次**最近一次** AI 复核结果；未做过则 404。字段同上，额外含 `id/run_id/patient_id/created_at`。

### POST `/matching/run` 的可选参数
```json
{ "patient_id": 2, "with_ai_review": true }
```
为 `true` 时在返回体中附带 `ai_review` 字段（结构同上）。

### PUT `/matching/thresholds/{id}` ✅（doctor/admin）
```json
{ "threshold": 55.0, "level": "immediate", "review_status": "approved", "comment": "急症阈值下调" }
```
写审计日志。🟡 **v1.1 计划**：改为「提案→审批→生效」双表，接口形态将变，届时走契约变更流程。

---

## 8. 对话与定期评估 `/dialogue` `/periodic`

### POST `/dialogue/sessions` ✅ → `{ id, patient_id, title, model, prompt_version, created_at, turns: [], profile: {…} }`

### GET `/dialogue/sessions/{id}` ✅ → 同上（含 `turns[]` 与 `profile`）

### POST `/dialogue/sessions/{id}/messages` ✅
```json
{ "content": "我这几天头晕，走路发飘", "proxy": null }
```
响应：
```json
{ "reply": "您说的头晕大概持续多久了？…",
  "extracted": { "symptoms": [ { "code": "dizziness", "term": "头晕", "confidence": 0.85, "source": "dialogue" } ],
                 "proxy": null },
  "safety_note": "胸口不适可能是急症信号，请立即前往急诊或拨打 120，不要自行服药。",
  "conflict_flags": [ { "kind": "symptoms", "field": "symptoms", "severity": "warn",
                        "title": "症状与量表结果不一致",
                        "dialogue_value": ["difficulty_walking"],
                        "scale_value": "B.1 未提示异常", "profile_value": "",
                        "evidence": "", "note": "对话提到…请医护复核。" } ],
  "disclaimer": "本系统不提供诊断与用药建议，结果仅供参考，不构成诊断，请及时咨询医生。",
  "model": "mock-deterministic-v1", "prompt_version": "0.1.0-draft",
  "interrupted": false }
```
- `safety_note` 非空 = 命中急症安全规则，**前端必须醒目标红展示**。
- `conflict_flags` 非空 = 对话与既有记录不一致，**只提示不修改**。
- `interrupted` = 回复没走完；非流式接口正常返回时恒为 `false`，与流式收尾帧保持同构。

#### `conflict_flags[]` 结构（**CA-20261118-01**，A-8 扩展）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `kind` | `symptoms` \| `complaint` \| `medication` \| `history` | 冲突类别，新增 |
| `field` | string | **仅兼容旧前端**，取值与 `kind` 相同；新代码请用 `kind` |
| `severity` | `info` \| `warn` | `warn` 需医护优先核对；`info` 多为叙述差异 |
| `title` | string | 中文短名，供直接展示（老人端也用这个，不要暴露英文键） |
| `dialogue_value` | any | 对话里说了什么（数组或字符串） |
| `scale_value` | string | 与量表结果冲突时的量表侧描述；非量表类为空串 |
| `profile_value` | string | 与画像（主诉／用药／既往史）冲突时的记录侧描述；非画像类为空串 |
| `evidence` | string | 命中的原句片段，供医护核对「读到的是哪句话」 |
| `note` | string | 面向医护的完整说明 |

四类判定口径：

1. `symptoms`：对话提到的症状落在某张量表关注面上，而该量表结果为正常（A-8 之前已有，行为不变）；
2. `complaint`：主诉里说过的症状，在后续对话中被明确否认；
3. `medication`：画像记录在用的药，对话里说明已停用；
4. `history`：画像里的既往史，对话里被明确否认。

> **只标记不修改**：四类命中都不改动量表结果、画像与计分，仅产出待复核项。
> 否定识别是规则近似，**宁可多报交医护看一眼，也不静默漏报**；因此误报由人工复核消解，
> 系统不得据此自动改结论。

### GET `/dialogue/sessions/{id}/profile` ✅
```json
{ "symptoms": [ { "code": "dizziness", "term": "头晕", "source": "dialogue" } ],
  "conditions": [], "medications": [], "lifestyle": {}, "chief_complaint": {}, "updated_at": "…" }
```
> `chief_complaint` 由第一轮抽到症状的发言写入一次（`{text, symptom_codes, onset, site, source}`），
> 后续轮次**不改写**；被老人明确否认的症状**不写入** `symptoms`。

### POST `/dialogue/sessions/{id}/messages/stream` ✅（A-7 / **CA-20261111-04**）

请求体与非流式相同：`{ "content": "我这几天头晕，走路发飘", "proxy": null }`。
响应 `Content-Type: text/event-stream`，每帧一行 `data: {json}` 加一个空行。事件序列：

```
data: {"safety_note":"胸口不适可能是急症信号…","done":false}   ← 仅命中急症规则时，且必定早于正文
data: {"reply":"您说的头晕大","done":false}                      ← 增量片段，若干帧
data: {"reply":"概持续多久了","done":false}
…
data: {"reply":"完整全文","extracted":{…},"safety_note":"","conflict_flags":[…],
       "disclaimer":"…","model":"…","prompt_version":"…","interrupted":false,"done":true}
```

- **收尾帧的字段与非流式 `POST /messages` 完全一致**，只多一个 `done: true`。两条路径共用同一套落库与组装逻辑，所以同一条输入走哪个接口，除了「分几次到」之外结果相同。
- `safety_note` 前置发送是有意为之：急症警告不该等模型把话说完才出现。
- 增量帧里的 `reply` 是**片段**，不是全文；拼接起来应等于收尾帧的 `reply`。前端应以收尾帧的全文为准，避免漏帧累积误差。
- `interrupted: true` = 回复没走完（模型中途失败，或老人点了停止）。此时 `reply` 只是已经生成的那部分，**不补全、不润色**；会话里对应 assistant turn 的 `extracted.interrupted` 同样为 `true`，前端要明确标注「没说完」，不能让它看起来像完整回答。
- 客户端断开时，服务端把已经说出的部分落库并标记中断，**同时保留这条用户消息**——老人说过什么不能因为断线就丢。
- **没收尾帧 = 不是完整结果**，前端必须按失败处理。
- 参数错误（会话不存在 404、无权访问 403、内容为空 400）在推流前就返回 4xx，不会以 200 开流。
- 响应头固定带 `Cache-Control: no-cache, no-transform` 与 `X-Accel-Buffering: no`，防止反向代理缓冲把逐字效果变成「等半天再整段蹦出」。

### POST `/periodic/run` ✅（staff+）
```json
{ "patient_id": 2 }
```
响应：`{ id, patient_id, dimension_conclusions[], trend[], model, prompt_version, generated_at, notice }`
`notice` 固定含「AI 补充评估，不替代正式量表施测；与量表结果冲突时以人工复核为准。」

### GET `/periodic?patient_id=` ✅ → 裸数组

---

## 9. 随访与提醒 `/followups` `/alerts`

### GET `/followups?patient_id=` ✅ → 裸数组
元素：`{ id, patient_id, interval_days, focus_items[], due_at, status, note, result, created_at }`
`status`：`planned` | `completed`

### POST `/followups` ✅（staff+）
```json
{ "patient_id": 2, "interval_days": 30, "focus_items": ["B.1 平地行走"], "note": "一个月后复评" }
```
`due_at` 由服务器按 `interval_days` 自动计算。

### POST `/followups/{id}/complete` ✅（staff+）
```json
{ "result": "ADL 评分由 45 升至 60" }
```

### GET `/alerts?patient_id=&status=` ✅ → 裸数组
元素：
```json
{ "id": 1, "patient_id": 2, "level": "urgent", "message": "…", "department": "…",
  "disclaimer": "结果仅供参考，不构成诊断，请及时咨询医生。", "status": "pending",
  "handled_by": "", "handled_at": "", "handle_comment": "", "created_at": "…" }
```
`status`：`pending` | `ack` | `escalate` | `closed`
`level`：`immediate` | `urgent` | `elective` | `observe`

### POST `/alerts/{id}/handle` ✅（staff+）
```json
{ "action": "ack", "comment": "已电话联系家属" }
```
`action`：`ack` | `escalate` | `close`

### 老人端求助通道 `/elder`（**CA-20261118-04**，A-9）

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| GET | `/elder/support` | 登录用户 | 求助方式 `{phone, hours, note}` |
| POST | `/elder/assistance` | 登录用户（老人限本人） | 建协助请求 |
| GET | `/elder/assistance?status=&limit=` | 登录用户（老人限本人） | 自己的请求，倒序 |
| GET | `/assistance?status=pending&patient_id=` | staff+ | 待处理列表，带 `patient_name` |
| POST | `/assistance/{id}/handle` | staff+ | 标记已处理 |

`AssistanceRequest`：

```json
{ "id": 3, "patient_id": 1, "patient_name": "张桂芳", "session_id": 7,
  "question_code": "B1-03", "note": "这道题听不懂", "status": "pending",
  "handled_by": "", "handled_at": "", "handle_comment": "", "created_at": "2026-11-18T06:20:00" }
```

**约束（前端可直接依赖）**：

- 这是**操作层面**的求助，**不进 `alerts`**：就医提醒是医学结论的产物，混入会污染提醒量与误报率口径；
- 老人只能为本人发起与查看：请求体里的 `patient_id` 对 elder 角色**被忽略**，`session_id` 必须属于本人（否则 400）；
- `note` 上限 200 字，`question_code` 上限 64 字；
- **不做自动派单**：系统无排班与在岗数据，派给谁都是编的；
- 重复 `handle` 不报错，但**保留首次处理人与时间**（否则「多久有人到」的时长会被第二次点击洗成 0）；
- `/elder/support` 的 `phone` 未配置时返回**空串**，前端应提示现场求助，不得自编号码。

---

### 未单独成节的接口（2026-11-25 补录）

由 `tools/contract_diff.py` 扫出的契约漏项，一次性补上。**此后新增端点必须同步写进本文件，
CI 会以 `--strict` 校验，漏写即红灯。**

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| PATCH | `/assessments/{session_id}/responder` | 本人 / 家属 / staff+ | 切换会话主答人：`{responder: "self"\|"proxy", proxy_name?, proxy_relation?}` → 会话 payload。会话已结束返回 400；`proxy` 且无姓名返回 400；切回 `self` **不清空** `proxy_name`（历史答案可能是代答，清空会丢溯源） |
| POST | `/assessments/dispatch` | staff+ | 手动派发量表：`{patient_id, scale_code, reason?, source_session_id?, branch_code?}` → 派发结果。只建空壳任务、不代填不下结论；**不做环形防护**（机器派生才有环防护，医护补测是合法决策）；派发人、理由、来源评估均落库 |
| PUT | `/admin/prompt-templates/{template_id}` | admin | 发布提示词新版本：`{content}`。**不覆盖历史行**：旧版置停用、新版另起一行，保证 `model_runs.prompt_version` 始终能对应真实内容 |

---

## 10. 医护知识库可视化 `/knowledge`（staff+）

### GET `/knowledge/graph?node_type=&keyword=` ✅
返回疾病库 + 症状词表 + 量表的关系图谱（`node_type` 取 `disease` / `symptom` / `scale`，留空为全部；`keyword` 按名称/ID 过滤）。

```json
{
  "nodes": [
    { "id": "disease:I21", "type": "disease", "label": "急性心肌梗死", "group": "心血管系统", "risk": "immediate",
      "meta": { "aliases": ["心梗"], "atypical": ["老年人可无典型胸痛…"], "advice": "…" } },
    { "id": "symptom:chest_pain", "type": "symptom", "label": "胸痛胸闷", "group": "躯体功能",
      "meta": { "synonyms": ["胸口疼", "心口疼"], "probe": "这个胸口的不舒服，是像被重东西压住一样的闷痛，还是像针扎一样的疼？" } },
    { "id": "scale:B.1", "type": "scale", "label": "基本日常生活活动能力评估量表", "group": "躯体功能",
      "meta": { "method": "询问／他评", "item_count": 10 } }
  ],
  "edges": [
    { "source": "disease:I21", "target": "symptom:chest_pain", "kind": "core", "label": "核心症状" },
    { "source": "disease:I21", "target": "scale:B.1", "kind": "focus", "label": "关注活动耐量", "item": "B1-09", "item_text": "平地行走" },
    { "source": "symptom:chest_pain", "target": "symptom:chest_discomfort", "kind": "synonym", "label": "同义：胸口压得慌" }
  ],
  "stats": { "nodes": 162, "edges": 302,
             "by_type": { "disease": 28, "symptom": 113, "scale": 21 },
             "edge_kinds": { "core": 96, "secondary": 116, "focus": 86, "synonym": 4 } },
  "notice": "图谱内容来自待医学评审的疾病库与词表草稿，仅供医护参考，不构成诊断。"
}
```

边类型：`core`（核心症状）/ `secondary`（次要症状）/ `focus`（关注量表项，带题号）/ `synonym`（症状同义）。

### GET `/knowledge/symptoms/{code}` ✅
```json
{ "code": "chest_pain", "term": "胸痛胸闷", "category": "躯体功能",
  "synonyms": ["胸口疼", "心口疼"],
  "probe": "这个胸口的不舒服，是像被重东西压住一样的闷痛，还是像针扎一样的疼？",
  "related_diseases": [ { "code": "I21", "name": "急性心肌梗死", "weight": "core", "risk_level": "immediate",
                          "system": "心血管系统", "advice": "…", "atypical": ["…"] } ],
  "related_scales": [ { "scale": "B.1", "note": "关注活动耐量", "item": "B1-09" } ],
  "disease_count": 2,
  "notice": "词条与关联病种来自待医学评审的草稿，仅供医护参考。" }
```

### GET `/knowledge/overview` ✅
`{ "diseases": 28, "symptoms": 113, "scales": 21, "scales_with_items": 21, "core_symptom_links": 96, "symptoms_with_probe": 94, "review_status": "draft_pending_medical_review" }`

---

## 11. 管理与质控 `/admin`（admin）

### GET `/admin/users` ✅ → 裸数组
### POST `/admin/users` ✅
```json
{ "username": "nurse2", "password": "…", "full_name": "赵护士", "role": "staff", "department": "护理部" }
```
### GET `/admin/audit-logs?actor=&target=&action=&limit=100` ✅ → 裸数组
元素：`{ id, actor_name, action, target_type, target_id, detail, created_at }`
`action` 取值：`create|update|view|export|lock|run|review|handle|ack|escalate|close|finish|dialogue|consent|update_threshold|update_medications`
### GET `/admin/quality-metrics` ✅
质控看板数据源。分三类：**可直接计算**（现在就有数）、**由工作流喂养**（随业务推进自动积累）、**需人工标注集**（暂无数据则 `null`，不编造）。

```json
{
  "assessment_completion_rate": 0.83,
  "review_rate": 0.6,
  "abnormal_detection_rate": 0.4,
  "pending_confirmation_rate": 0.2,
  "scoring_consistency": 0.96,
  "scoring_consistency_samples": 12,
  "alert_response_rate": 0.75,
  "alert_escalation_rate": 0.1,
  "high_level_alert_ratio": 0.4,
  "false_alert_rate": 0.08,
  "false_alert_samples": 1,
  "assistance_requests": 4,
  "assistance_pending_count": 1,
  "assistance_response_rate": 0.75,
  "assistance_response_avg_seconds": 180.5,
  "match_accuracy": null,
  "match_recall": null,
  "top1_match_score_avg": 41.2,
  "top1_top2_gap_avg": 12.6,
  "ai_review_coverage": 0.35,
  "disease_library_coverage": 0.79,
  "disease_library_size": 28,
  "disease_hit_count": 22,
  "scale_stats": { "B.1": { "total": 12, "abnormal": 5, "pending": 2 } },
  "stats": { "patients": 4, "users": 4, "assessments": 12, "abnormal_assessments": 5,
             "reports": 3, "match_runs": 8, "alerts": 10, "pending_review": 2, "ai_reviews": 3,
             "assistance_requests": 4 },
  "note": "计分一致率、误报率随「复核改分」与「标记误报」自动积累；匹配准确率与召回率需要人工标注集…",
  "generated_at": "2026-11-04T15:00:00"
}
```

指标口径：
- `scoring_consistency` = 1 −（复核中发生改分的样本 ÷ 复核样本）；数据来自 `POST /assessments/{id}/review` 时记录的前后分值。
- `false_alert_rate` = 被标记为误报的提醒数 ÷ 高等级提醒（immediate/urgent）数；数据来自 `POST /alerts/{id}/handle` 的 `action=mark_false`。
- `top1_top2_gap_avg` = Top1 与 Top2 匹配度的平均差值，**越小说明越难区分**（是难例的客观信号）。
- `match_accuracy` / `match_recall` 需要人工标注集，暂无数据故为 `null`（前端须按「暂无数据」渲染，不得当作 0）。
- `assistance_requests` / `assistance_pending_count` / `assistance_response_rate` / `assistance_response_avg_seconds`（**CA-20261216-02**，A-20）：求助响应进质控。数据来自 `assistance_requests` 表（`POST /elder/assistance` 创建、`POST /assistance/{id}/handle` 处理）。`assistance_pending_count` 是尚未处理的求助条数；`assistance_response_rate` = 已处理条数 ÷ 总条数；`assistance_response_avg_seconds` = 已处理求助的 `created_at → handled_at` 秒差平均值（负数按 0，重复处理取首次 `handled_at`）。**没有求助请求时四项为 `null`**（不当作 0）。降级聚合模式下这四项与 `assistance_requests` 一并记为不可用。

### POST `/alerts/{id}/handle` 的 action 取值
`ack`（已知悉）/ `escalate`（升级处理）/ `close`（关闭）/ `mark_false`（**标记为误报**，用于累计误报率）/ `revoke_false`（撤销误报标记）。

### GET `/admin/stats/overview` ✅ → 同 `stats` 对象 + `generated_at`
### GET `/admin/prompt-templates` ✅ → 裸数组
元素：`{ id, code, name, version, content, active, created_at }`

### GET `/admin/model-runs?limit=500` ✅ ｜ CA-20261214-01
模型调用健康度（B-7）。`model_runs` 表由 `services/ai_review.py` 与 `services/dialogue.py` 写入，本端点是其**唯一读取方**——数据一直在涨，没有接口读它就没人看得见「模型空回复了」「降级了」。

- 查询参数 `limit`（默认 `500`）：每个任务参与统计的最近调用条数上限。`0` 与负数钳到 1，超过 `500` 钳到 `500`——`model_runs` 只增不减，不设上限会让分位计算随数据量线性变慢。
- 权限：admin。**不含调用快照**：`input_snapshot` / `output_snapshot` 里是老人原话、症状证据与模型意见，属患者数据，本端点只给聚合数字。要看某一次调用具体发生了什么，去查对应业务表（`match_ai_reviews` / `dialogue_turns`）。
- 只读：不写 `model_runs`，写一条 `action=view`、`target_type=model_runs` 的审计。

```json
{
  "tasks": [
    { "task": "dialogue", "label": "预问诊对话",
      "total": 120, "latency_sample_size": 118,
      "error_count": 3,
      "blank_reply_count": 0, "blank_reply_measurable": 120, "blank_reply_rate": 0.0,
      "degraded_count": 8, "degraded_rate": 0.0667,
      "p50_ms": 2100, "p95_ms": 4800, "max_ms": 9200,
      "by_model": { "mock-deterministic-v1": 120 },
      "by_prompt_version": { "0.1.0-draft": 100, "0.2.0-draft": 20 },
      "latest_at": "2026-12-14T10:20:00" },
    { "task": "match_ai_review", "label": "匹配 AI 复核",
      "total": 30, "latency_sample_size": 30,
      "error_count": 0,
      "blank_reply_count": 0, "blank_reply_measurable": 0, "blank_reply_rate": null,
      "degraded_count": 1, "degraded_rate": 0.0333,
      "p50_ms": 6100, "p95_ms": 18000, "max_ms": 26000,
      "by_model": { "mock-deterministic-v1": 30 },
      "by_prompt_version": { "0.1.0-draft": 30 },
      "latest_at": "2026-12-14T09:10:00" }
  ],
  "weighted": { "total": 150, "error_count": 3,
                "blank_reply_count": 0, "blank_reply_measurable": 120, "blank_reply_rate": 0.0,
                "degraded_count": 9, "degraded_rate": 0.06,
                "note": "跨任务按调用量加权，会被大流量任务支配。判断哪个任务出问题要看 tasks[]，不要只看这里。" },
  "sample_limit": 500,
  "note": "只给聚合数字，不含调用快照…",
  "generated_at": "2026-12-14T13:49:14"
}
```

字段说明：

| 字段 | 说明 |
| --- | --- |
| `tasks[].label` | 任务中文名。`dialogue`=预问诊对话、`match_ai_review`=匹配 AI 复核、`periodic_assessment`=周期补充评估；未登记的任务回落为 task 原文 |
| `tasks[].total` | 该任务参与统计的调用次数（≤ `sample_limit`） |
| `tasks[].latency_sample_size` | 参与耗时分位计算的样本数。**与 `total` 不一定相等**：降级调用没真正调模型，耗时记 0，不参与分位 |
| `tasks[].error_count` | 模型异常次数。**只认 `output_snapshot.model_error`** |
| `tasks[].blank_reply_count` | 裸空回复次数。判据是 `reply` 或 `raw_output` 为空串/纯空白。**见下方「为什么这个数恒为 0」** |
| `tasks[].blank_reply_measurable` | 该任务里能判断出空回复的样本数。快照不含模型输出字段的任务为 0 |
| `tasks[].blank_reply_rate` | `blank_reply_count / blank_reply_measurable`。分母**不是** `total`；不可测时为 `null`，前端须按「暂无数据」渲染，不得当作 0 |
| `tasks[].degraded_count` / `degraded_rate` | 降级次数与比率。降级 = 这次调用没拿到模型自己的结论，走了兜底逻辑 |
| `tasks[].p50_ms` / `p95_ms` / `max_ms` | 耗时分位，最近秩法取真实样本值 |
| `tasks[].by_model` / `by_prompt_version` | 按模型与提示词版本的调用次数分布。空值记为 `"未记录"` |
| `weighted` | 跨任务**按调用量加权**的合计，不是「整体健康度」。判断哪个任务出问题要看 `tasks[]` |

口径说明：

1. **降级与空回复分开计，不合并成「失败率」**。两者处置不同：空回复要调提示词或换模型（模型质量问题），降级是设计内的兜底（网络抖动、鉴权失败都走这条，基础设施问题）。合成一个数会把两类问题搅在一起。
2. **`interrupted` 算降级但不算 `error_count`**。老人嫌慢自己关掉页面，走了兜底但模型本身没故障；算进故障率会让运维去查一个不存在的模型问题。
3. **空回复只看承载模型输出的字段**（`reply` / `raw_output`）。复核快照里 `rerank: []`、`follow_ups: []` 是模型正常输出的一部分，按「整个快照没内容」判断会把所有正常复核误报成空回复。
4. **降级标记不按 task 名分支**，认 `model_error` / `interrupted` 键与 `notice` 里的「AI 复核未完成」字样。task 名是写入方自填的字符串，改一个字就会让判定静默失效，症状是降级率永远为 0——这种失效没人会发现。

### 为什么 `blank_reply_count` 恒为 0

**这个字段测的不是「模型空回复的比例」。** 查证过程：

- `dialogue` 里模型返回空串会抛 `LLMEmptyResponse`，被兜底成 `FALLBACK_REPEAT`；写进快照的 `reply` 是**兜底话术**，不是空的。所以最典型的空回复只会出现在 `degraded_count` 里。
- `match_ai_review` 的快照走 `review.to_dict()`，只含 `rerank` / `follow_ups` / `explanations` / `disagreements` / `model` / `prompt_version` / `latency_ms` / `notice`——既没有 `reply` 也没有 `raw_output`（后者在 `db.refresh` 之后才赋值，不进快照）。所以它**测不出**空回复，`blank_reply_measurable` 为 0、`blank_reply_rate` 为 `null`。

字段名从 `empty_reply_*` 改成 `blank_reply_*`、分母从 `total` 改成 `blank_reply_measurable`，就是为了不让人把「恒为 0」读成「一切正常」。**想看真实的空回复规模，看 `degraded_count` 里带 `model_error` 的那一部分**（`error_count`）。

### `weighted` 不是整体健康度

各任务样本数可以差两个数量级。`dialogue` 打满 500 条而 `match_ai_review` 只有 3 条时，`weighted` 的比率几乎完全由 `dialogue` 决定，读起来像「整体一半在空回复」，实际是另一个任务根本没有样本。所以它自带 `note` 说明口径，且不叫 `overall`。

前端按 `null` 渲染「暂无数据」，不得当作 0（`total` 为 0 时各比率返回 `null`）。

---

## 11.9 终端接入与实时通道

### GET `/system/lan-addresses` ✅
返回 `{ hostname, addresses, has_lan }`，供老人端生成「手机扫码填写」的二维码。

- `addresses` 按可用性排序：默认路由出口网卡排第一（虚拟机网卡的 `192.168.x.1` 会排在后面），否则手机扫到虚拟网卡地址必然连不上。
- 永不包含回环（`127.*`）与链路本地（`169.254.*`）地址；`has_lan=false` 表示本机没有可被手机访问的地址，前端应提示改用本机填写而非给出无效二维码。

### WS `/ws/notifications` ✅
医护端实时通知。握手后**首帧**发送 `{"token": "<JWT>"}` 完成鉴权（浏览器 WebSocket 不支持自定义头，且 token 放 URL 会被网关日志记录），5 秒内未认证以 `4401` 关闭。

- 服务端回 `{"type":"ready","data":{"role":"..."}}`；客户端可发 `{"type":"ping"}` 收 `{"type":"pong"}` 保活。
- 事件：`assistance.requested`（老人一键呼叫）、`assessment.submitted`（评估出分，带患者名、量表名、得分、等级、是否异常、是否需人工复核）。
- 只推给 `doctor` / `nurse` / `admin`，老人端连接不接收临床事件。

---

## 12. 枚举字典总表

| 枚举 | 取值 | 出现位置 |
| --- | --- | --- |
| `role` | `elder` / `staff` / `doctor` / `admin` | user |
| `assessment.status` | `in_progress` / `finished` / `reviewed` / `abandoned` | session |
| `review_status` | `draft_pending_medical_review` / `approved` / `deprecated` | scale / disease / threshold |
| `severity` | `none` / `low` / `medium` / `high` | score / flag |
| `alert.level` | `immediate` / `urgent` / `elective` / `observe` | alert / candidate |
| `alert.status` | `pending` / `ack` / `escalate` / `closed` | alert |
| `followup.status` | `planned` / `completed` | followup |
| `threshold.scope` | `global` / `disease` | threshold |
| `input_type` | `single` / `multi` / `number` | question |
| `dimension` | `躯体功能` / `精神心理` / `社会与环境` / `老年综合征` | scale |
| `rule_type` | `sum` / `count_positive` / `max` / `level_map` / `condition` | scoring |
| `condition.op` | `eq` / `ne` / `in` / `lt` / `lte` / `gt` / `gte` | condition |
| `symptom.weight` | `core` / `secondary`（命中证据另有 `history`） | disease / candidate |
| `match.action` | `ack` / `escalate` / `close` | alert handle |
| `review.action` | `approve` / `correct` | assessment review |

**severity 中文映射**（前端展示用）：`none`→无、`low`→轻度、`medium`→中度、`high`→重度
**alert.level 中文映射**：`immediate`→立即就医、`urgent`→尽快就医、`elective`→择期就诊、`observe`→居家观察

---

## 13. 待实现清单（🟡/🔴，前端先用 mock）

| 接口 | 状态 | 说明 |
| --- | --- | --- |
| `GET /matching/thresholds` 的审批流形态 | 🟡 | 将改为提案/审批/生效三态 |
| `GET /patients/{id}/assessments` 分页 | 🟡 | v1.2 统一为形态 A |
| 其余列表接口分页 | 🟡 | v1.2 统一为形态 A |
| 业务错误码 `biz_code` | 🔴 | v1.2 引入，`code` 保留 HTTP 语义 |
| `POST /scales` 批量导入 | 🔴 | 暂只支持单表创建 |
| 题目口语化改写接口 | 🔴 | 待数据侧定稿 |
| 实测项计时上报接口 | 🔴 | 与 B.3 条目补录同步 |

---

## 14. 联调约定

1. **端口**：后端 `127.0.0.1:8000`，前端 `127.0.0.1:3000`。CORS 白名单只放行 3000 端口，**前端换端口会被浏览器拦**，这是已知坑。
2. **启动顺序**：后端起好（`/health` 返回 ok）→ 前端起。
3. **演示账号**：`admin/admin12345`、`doctor/doctor12345`、`nurse/nurse12345`、`elder/elder12345`（elder 绑定演示患者）。
4. **数据隔离**：开发期共用一个 SQLite（`backend/data/cga.db`）。两人同时造数据会互相干扰 → **各自用独立库**：后端启动前设 `CGA_DATABASE_URL=sqlite:///./data/cga_<你的名字>.db`。
5. **契约校验**：CI 中跑「契约声明 vs OpenAPI」比对，缺接口即失败，防止文档与实现漂移。
