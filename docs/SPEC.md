# 浙江财经大学学生政策问答系统 — 规格驱动开发文档（SPEC.md）

> 本文档是「基于检索增强生成的浙江财经大学学生政策问答系统（ZUFE Policy RAG）」的**单一事实来源（Single Source of Truth）**。所有代码实现、数据库迁移、API 契约、前端交互、Agent 工具定义与 G0–G3 实验评测均以本规格为准；任何架构或接口变更须先更新本文档再修改代码。

## 1. 系统定位、目标与非目标

### 1.1 双重目标

- **毕业设计目标**：完整落地开题报告中的“政策知识库 + 时效通知”双通道架构、版本感知混合检索、自研 Planner–Executor Agent 与 G0–G3 对比及消融实验，支撑 1.5–2 万字论文与可复现实验数据。
- **求职项目经历目标**：以生产级工程标准交付，重点突出 **SSE 流式问答 + Agent 轨迹可视化**、**可点击原文溯源的引用高亮（Citation Grounding）**、**离线快照解耦与降级容错**、以及 **CLI 一键评测管线（Eval Harness）**。

### 1.2 系统边界与非目标（Non-Goals）

- 系统定位为**政策查询与辅助理解工具**，不替代学校有关部门的正式解释，也不对具体申请事项作出审批决定。
- **经学生确认的确定性辅助核对边界**：自由问答仍不得自行推定个人资格，仅展示原文条款与公式；经学生主动确认并填写条件后，独立的确定性规则模块可对公开可计算条件逐项辅助核对并绑定原文依据，结果仅作公开政策辅助核对，不代表学校最终审批，禁止输出绝对审批结论。
- **不绕过登录或反爬限制**：公开栏目仅采集服务端渲染页面；教务处「校内通知」等认证栏目只允许人工完成统一身份认证后复用本地浏览器会话，不保存明文密码、不自动识别验证码；会话过期时跳过该栏目，不影响公开栏目。
- **不做无依据补全**：办事流程清单中缺失的地点、时限或材料字段，统一标注“未在公开材料中找到”，严禁由大模型猜测补全。

## 2. 技术栈与外部模型规格

| 层级 | 选型 | 关键说明 |
| :--- | :--- | :--- |
| 后端框架 | Python 3.11+ / FastAPI / Pydantic v2 | 异步 API、SSE 流式输出、OpenAPI 自动文档 |
| ORM 与迁移 | SQLAlchemy 2.0 (asyncpg) + Alembic | 强类型异步数据访问与可追溯 Schema 迁移 |
| 数据库与向量 | PostgreSQL 16 + `pgvector` (`pgvector/pgvector:pg16`) | 关系数据、JSONB 元数据与稠密向量统一存储 |
| 中文稀疏检索 | FastAPI 内存级 `jieba` + `rank-bm25` | 适配 2000–3000 片段规模，支持校内专词词典与毫秒级重建 |
| 前端框架 | Vue 3 + TypeScript + Vite + Pinia + Vue Router + Element Plus | 学生端与管理端 SPA，严格类型检查 |
| 容器部署 | Docker Compose | 一键编排 PostgreSQL/pgvector、Backend、Frontend |
| 对话模型 | DeepSeek Chat API（默认 `deepseek-flash`，支持 Vision） | 查询理解、Agent 规划、基于证据生成、重排降级与校历/图片通知转写 |
| 向量模型 | 智谱 Embedding API（默认 1024 维，可配置） | 政策条款与时效通知向量化 |
| 重排模型 | `bge-reranker-v2-m3`（中文 Cross-encoder API） | 精排候选片段；不可用时自动降级为 DeepSeek 列表式重排 |

### 2.1 外部模型调用封装规格

所有外部 API（DeepSeek、智谱 Embedding、`bge-reranker-v2-m3`）必须在 `backend/app/services/llm/` 下统一封装，禁止在业务代码中散落裸 `httpx` 调用：

- **超时与重试**：单次请求超时可配置（默认 Embedding/Rerank `15s`，Chat `45s`），针对 429/5xx/超时执行指数退避重试（最多 2 次）。
- **结构化观测**：每次调用记录 `provider`、`model`、`latency_ms`、`prompt_tokens`、`completion_tokens` 与 `fallback_used`。
- **服务降级**：
  - `bge-reranker-v2-m3` 不可用时，自动降级为 DeepSeek 列表式重排，并在 `trace_json` 标注 `rerank_fallback=true`。
  - DeepSeek 生成服务不可用时，系统降级为**“检索 + 版本查询 + 原文浏览 + 预置流程清单”**模式，直接返回命中的条款原文、版本关系与原文链接，不输出无依据的生成文本。

## 3. 仓库目录结构规格

```text
zufe-policy-rag/
├── docs/
│   └── SPEC.md                     # 本规格文档（单一事实来源）
├── backend/
│   ├── app/
│   │   ├── main.py                 # FastAPI 入口、CORS、生命周期（加载 BM25 索引）
│   │   ├── api/v1/                 # 路由层（按模块拆分：auth, qa, policies, notices, admin, health）
│   │   ├── core/                   # config.py, database.py, security.py, logging.py
│   │   ├── models/                 # SQLAlchemy ORM 模型
│   │   ├── schemas/                # Pydantic v2 请求/响应与 Agent 状态/工具 Schema
│   │   └── services/
│   │       ├── llm/                # DeepSeek / Zhipu Embedding / bge-reranker-v2-m3 客户端与降级
│   │       ├── ingestion/          # 解析、清洗、条款切分、版本关系、通知入库、教务登录会话与增量同步
│   │       ├── retrieval/          # Pre-filter、pgvector + jieba BM25、RRF、Rerank、MMR、预算裁剪
│   │       ├── agent/              # 自研 Planner–Executor、6 工具注册表、JSON Schema 校验、Trace
│   │       └── grounding/          # 引用编号校验、来源类型标注、冲突提示与拒答判定
│   ├── alembic/                    # 数据库迁移脚本
│   └── tests/                      # pytest 单元测试与集成测试
├── frontend/
│   └── src/
│       ├── api/                    # axios 封装、SSE 流式消费器与 TS 接口类型
│       ├── components/             # 引用高亮卡片、Agent Trace 折叠面板、Diff 对比组件
│       ├── stores/                 # Pinia 状态管理（auth, chat, admin）
│       └── views/                  # ChatView, VersionCompareView, ProcessView, NoticeView, AdminView
├── scripts/
│   ├── crawl_policies.py           # 三来源公开政策文件礼貌采集与清单生成
│   ├── crawl_notices.py            # 学生处/教务处公开通知与 2026-2027 校历快照采集
│   └── ingest_corpus.py            # 核验清单批量解析、条款切分、入库与索引构建
├── eval/
│   ├── dataset/                    # 200–240 题标注集（dev.jsonl / test.jsonl）
│   ├── run_eval.py                 # G0 / G1 / G2 / G3 及 3 组消融一键评测 CLI
│   └── metrics.py                  # Recall@k, MRR@k, 引用率, 版本/时效指标, McNemar, Bootstrap CI
├── data/                           # 原始文档、核验清单与导出结果（大文件列入 .gitignore）
├── docker-compose.yml              # PostgreSQL/pgvector、Backend、Frontend 编排
├── .env.example                    # 环境变量模板
└── README.md                       # 中文项目说明与本地启动指南
```

## 4. 数据源与知识库治理规格

### 4.1 公开来源白名单与定位

| 来源站点 | 域名白名单 | 定位 | 重点栏目与采集规则 |
| :--- | :--- | :--- | :--- |
| 学校信息公开网 | `open.zufe.edu.cn` | 正式政策主库 | “制度文件汇编”（14 类，重点本科生管理类、教学类等）与“校内规定”（36 条）。列表日期多为上传日期，必须以正文文号与落款日期为准；发现附件错链的条目必须标记 `pending_review`。 |
| 学生处 | `xsgl.zufe.edu.cn` | 学生业务分库 + 通知源 | “学校规章”（21 条，如《勤工助学管理办法》2020/2025 版，提取附则废止条款建立版本关系）；“学生资助”“评奖评优”“公示公告”及首页可发现的“资助育人”等公开新闻栏目作为时效通知快照源。 |
| 教务处 | `jwc.zufe.edu.cn` | 教学业务分库 + 校历/指南源 | “教学安排—校历”（2026–2027 学年校历）、“学生专区”（缓考、成绩证明、学分绩点、休复学等办事指南）、“通知公告”；“校内通知”经人工登录保存会话后抓取。 |
| 学校官网 | `www.zufe.edu.cn` | 学校通知补充源 | “通知公告”栏目，来源标签记为 `zufe`（学校官网）；仅抓取公开服务端渲染页面。 |

### 4.2 知识库入库与版本治理硬规则

1. **规模目标**：正式政策 100–120 份，按“章—节—条”语义结构切分形成 2000–3000 个条款片段（`policy_chunks`），每条片段严格保留 `clause_number`、`section_title` 与原文链接。
2. **主索引与历史库隔离**：
   - `status = 'effective'` 且覆盖当前在校年级的版本进入**问答主索引**。
   - `status = 'repealed'`（已废止）或仅覆盖已毕业年级的旧版**不进入问答主索引**，但全文与条款保留在数据库历史库中，专供版本对比与“旧版是否有效”查询。
   - 元数据缺失、效力不明或附件错链的文件标记为 `status = 'pending_review'`，**不参与确定性回答**。
3. **跨来源去重与版本关系**：各来源重复文件按文号 + 标题合并去重；解析正文附则中的“自本办法施行之日起，原《……》（浙财大〔XXXX〕X号）同时废止”语句，写入 `policy_relations` 表（`new_doc_id -> old_doc_id`）。
4. **双通道隔离与冲突裁决**：
   - 学生处、教务处与学校官网公开通知、办事指南单独写入 `notice_snapshots` 表，不混入 `policy_chunks`。
   - 回答中每条证据必须标注来源类型（`正式政策` / `时效通知` / `办事指南` / `校历`），通知类证据必须展示 `fetched_at` 抓取时间。
   - **冲突裁决**：正式制度与时效通知冲突时，以正式制度为准并明确提示差异；通知中的截止日期、办理地点仅作当年办理参考，不上升为长期政策条款。

## 5. 数据库 Schema 规格（PostgreSQL 16 + pgvector）

所有表通过 Alembic 管理迁移，主键统一使用自增 `BIGINT` 或 `UUID`（全库保持一致，推荐 `BIGINT` 自增以便调试与外键简洁），时间字段统一使用 `TIMESTAMPTZ`。

| 表名 | 核心字段 | 索引与约束 |
| :--- | :--- | :--- |
| `users` | `id`, `username`, `password_hash`, `role` (`student`/`admin`), `grade` (可空, 如 `2023`), `student_type` (默认 `本科生`), `created_at` | `UNIQUE(username)` |
| `policy_documents` | `id`, `title`, `doc_number` (文号), `source_portal` (`open`/`xsgl`/`jwc`), `category`, `source_url`, `attachment_url`, `issue_date`, `effective_date`, `status` (`effective`/`repealed`/`pending_review`), `applicable_grades` (`JSONB`, 如 `["all"]` 或 `["2023","2024"]`), `applicable_student_types` (`JSONB`), `raw_text`, `content_hash`, `created_at`, `updated_at` | `INDEX(status)`, `INDEX(doc_number)`, `UNIQUE(content_hash)` |
| `policy_relations` | `id`, `new_doc_id` (FK), `old_doc_id` (FK), `relation_type` (`repeals`/`amends`/`supersedes`), `evidence_clause` (废止条款原文), `created_at` | `UNIQUE(new_doc_id, old_doc_id, relation_type)` |
| `policy_chunks` | `id`, `document_id` (FK), `clause_number`, `section_title`, `content`, `token_count`, `chunk_index`, `embedding` (`VECTOR(1024)`), `metadata_json` (`JSONB`), `created_at` | `INDEX(document_id)`, HNSW 向量索引 (`vector_cosine_ops`) |
| `notice_snapshots` | `id`, `title`, `source_portal` (`xsgl`/`jwc`/`zufe`), `notice_type` (`notice`/`guide`/`calendar`), `source_url`, `publish_date`, `fetched_at`, `content`, `attachment_links` (`JSONB`，兼容旧 `["url"]` 与新 `[{"name","url"}]`), `is_expired` (`BOOLEAN`), `embedding` (`VECTOR(1024)`) | `INDEX(notice_type, is_expired)`, HNSW 向量索引 |
| `process_checklists` | `id`, `process_name` (如 `缓考申请`/`勤工助学申请`), `category`, `steps_json` (`JSONB`: 步骤/材料/地点/时限/依据条款), `source_doc_ids` (`JSONB`), `source_notice_ids` (`JSONB`), `updated_at` | `UNIQUE(process_name)`（支持流程查询工具及降级模式） |
| `qa_sessions` | `id`, `user_id` (FK, 可空), `title`, `created_at`, `updated_at` | `INDEX(user_id, updated_at)` |
| `qa_records` | `id`, `session_id` (FK), `question`, `answer`, `mode` (`G0`/`G1`/`G2`/`G3`), `slots_json` (`JSONB`), `citations_json` (`JSONB`), `trace_json` (`JSONB`), `has_version_conflict` (`BOOLEAN`), `is_abstained` (`BOOLEAN`), `latency_ms`, `prompt_tokens`, `completion_tokens`, `created_at` | `INDEX(session_id, created_at)`, `INDEX(mode)` |
| `feedbacks` | `id`, `qa_record_id` (FK), `user_id` (FK, 可空), `rating` (`helpful`/`unhelpful`), `issue_tag` (`wrong_version`/`missing_citation`/`outdated_notice`/`hallucination`/`other`), `comment`, `admin_status` (`pending`/`reviewed`/`resolved`), `admin_note`, `created_at` | `INDEX(admin_status)`, `INDEX(qa_record_id)` |
| `policy_rules` | `id`, `rule_key`, `revision`, `title`, `scenario` (`defer_exam`/`makeup_exam`/`scholarship`), `subject_scope` (`JSONB`), `input_schema_json` (`JSONB`), `expression_json` (`JSONB`), `sources_json` (`JSONB`), `actions_json` (`JSONB`), `process_id` (FK, 可空), `status` (`draft`/`active`/`archived`/`needs_review`), `review_note`, `created_by` (FK, 可空), `updated_by` (FK, 可空), `created_at`, `updated_at` | `UNIQUE(rule_key, revision)`, `UNIQUE(rule_key) WHERE status = 'active'`, `INDEX(scenario, status)` |
| `policy_evaluations` | `id`, `user_id` (FK), `rule_id` (FK), `qa_record_id` (FK, 可空), `input_json` (`JSONB`), `overall_status` (`satisfied`/`unsatisfied`/`incomplete`/`needs_review`), `result_summary`, `rule_snapshot_json` (`JSONB`), `created_at` | `INDEX(user_id, created_at)`, `INDEX(rule_id)` |
| `policy_evaluation_items` | `id`, `evaluation_id` (FK), `condition_key`, `label`, `status` (`satisfied`/`unsatisfied`/`missing`/`needs_review`/`not_applicable`), `actual_value_json` (`JSONB`), `expected_value_json` (`JSONB`), `source_keys_json` (`JSONB`), `explanation`, `sort_order` | `UNIQUE(evaluation_id, condition_key)`, `INDEX(evaluation_id, sort_order)` |
| `personal_tasks` | `id`, `user_id` (FK), `process_name`, `scenario`, `status` (`planned`/`preparing`/`submitted_by_student`/`waiting_result`/`completed`/`cancelled`), `due_at`, `source_evaluation_id` (FK, 可空), `source_process_id` (FK, 可空), `snapshot_json` (`JSONB`), `created_at`, `updated_at` | `INDEX(user_id, status)`, `UNIQUE(user_id, source_evaluation_id) WHERE source_evaluation_id IS NOT NULL` |
| `personal_task_items` | `id`, `task_id` (FK), `item_key`, `item_type` (`material`/`step`/`verify`), `label`, `required` (`BOOLEAN`), `status` (`pending`/`done`), `source_keys_json` (`JSONB`), `sort_order`, `updated_at` | `UNIQUE(task_id, item_key)`, `INDEX(task_id, sort_order)` |

## 6. 版本感知混合检索与引用校验规格

### 6.1 检索管道执行顺序（统一采用 Pre-filtering）

1. **查询理解（Slot Extraction）**：抽取 `grade`（年级）、`student_type`（学生类别）、`policy_topic`（政策事项）、`time_ref`（查询时间/学年）与 `intent`（`policy_qa` / `version_check` / `version_compare` / `notice_query` / `process_query`）。仅抽取用户明确说出的信息，不臆测。
2. **检索前版本解析与过滤（Pre-filtering）**：
   - 常规问答：先解析出 `status = 'effective'` 且匹配 `grade`（若已说明）与 `student_type` 的有效文档集合 `valid_doc_ids`。若同一事项存在多个同时有效的版本，标记 `version_conflict = true` 并保留多版本供冲突提示。
   - 旧版状态/对比类问题：显式放开历史库，路由至版本历史索引与 `compare_policy_versions` 工具。
3. **双路并行召回（均限定在 `valid_doc_ids` 内）**：
   - **稠密检索**：智谱 Embedding 向量化查询，经 `pgvector` 余弦距离召回 Top-20。
   - **稀疏检索**：FastAPI 启动及索引重建时加载的内存级 `jieba + rank-bm25`（挂载校内政策自定义词典，保护“浙财大”“学分绩点”“勤工助学”等专词），在 `valid_doc_ids` 过滤后召回 Top-20。
4. **RRF 融合**：按片段 ID 去重，使用倒数排名融合公式计算分数（$k = 60$），取 Top-15 进入精排：
   $$\text{RRF}(d) = \sum_{r \in \{\text{bm25}, \text{vector}\}} \frac{1}{60 + \text{rank}_r(d)}$$
5. **精排（Rerank）**：调用 `bge-reranker-v2-m3` 对 Top-15 打分重排；API 异常时自动降级为 DeepSeek 列表式重排。
6. **MMR 去重与 Token 预算裁剪**：对精排结果应用最大边际相关性（MMR，$\lambda = 0.7$）降低同文档高度重复片段，按预设 Token 预算（默认政策证据上限 `3000 tokens`，通知证据上限 `1200 tokens`）截断得到最终证据集。

### 6.2 引用校验与风控（Citation Grounding）

- 生成提示词强制要求：仅依据给定编号证据 `[1]`, `[2]` 作答；每个关键结论后必须附带证据编号与来源类型；证据不足、版本冲突或通知已过期时必须明确说明局限或拒答。
- **后置引用校验器**：解析回答中的所有 `[n]` 引用标记，校验以下规则：
  1. 引用编号不得越界（必须属于本次传入的证据列表）。
  2. 关键事实句若完全缺失有效引用，触发告警标记（或在非流式/二次校验模式下提示“部分结论缺少原文支撑”）。
  3. 仅返回实际被引用或高置信命中的结构化 `citations` 数组，包含 `index`、`source_type`、`doc_title`、`doc_number`、`clause_number`、`status`、`source_url`、`fetched_at` 与 `excerpt`。

## 7. G3 自研 Planner–Executor Agent 规格

自研实现（不依赖 LangChain/LlamaIndex 等黑盒 Agent 框架），核心组件位于 `backend/app/services/agent/`。

### 7.1 6 个正交核心工具规格

| 工具名称 | 核心职责 | 关键入参（JSON Schema 严格校验） | 返回结构要点 |
| :--- | :--- | :--- | :--- |
| `search_policy` | 版本感知正式政策混合检索 | `query: str`, `grade?: str`, `student_type?: str`, `include_repealed?: bool = false`, `top_k?: int = 6` | 命中条款列表（含文号、效力状态、原文链接）+ 是否存在多版本冲突 |
| `get_policy_clauses` | 按文档 ID/文号和条款号精确读取上下文条款 | `doc_id?: int`, `doc_number?: str`, `clause_numbers: list[str]` | 精确条款全文、所属章节、生效/废止状态 |
| `compare_policy_versions` | 解析新旧版本废止关系并输出条款级差异 | `topic_or_doc_number: str`, `old_doc_id?: int`, `new_doc_id?: int` | 废止链（含附则依据条款）、核心差异条目对照表 |
| `search_notices_and_calendar` | 检索本地时效通知、办事指南与 2026–2027 校历快照 | `query: str`, `notice_type?: "notice"\|"guide"\|"calendar"`, `only_active?: bool = true`, `top_k?: int = 5` | 快照摘要、发布时间、抓取时间 `fetched_at`、原文与附件链接 |
| `get_process_checklist` | 返回结构化办事流程清单 | `process_name: str` | `steps`, `materials`, `location`, `deadline`, `basis_clauses`（缺失字段固定填“未在公开材料中找到”） |
| `ask_clarification` | 条件缺失且影响结论时触发单次追问 | `missing_slot: "grade"\|"student_type"\|"topic"`, `question_to_user: str`, `options?: list[str]` | 立即终止本轮循环，返回追问话术与快捷选项；最多触发 1 次 |

### 7.2 Planner–Executor 状态机与执行约束

- **状态对象（`AgentState`）**：维护 `question`、`slots`、`evidence_pool`、`token_budget_remaining`、`step_count`、`clarification_asked`、`trace_steps`、`final_ready`。
- **步数上限**：`max_steps = 4`。每步由 Planner 输出严格 JSON（`thought`, `action`, `tool_name`, `tool_args`），经 JSON Schema 校验后交由 Executor 执行并归一化结果写入 `evidence_pool` 与 `trace_steps`。
- **单次追问规则**：若 `grade` 或 `student_type` 缺失且确实影响适用版本，且 `clarification_asked == False`，调用 `ask_clarification`；若用户追问后仍未明确，则给出分情况条件式回答，不再二次追问。
- **失败回退**：若 Planner 连续 2 次输出非法 JSON、工具参数校验失败或超过步数上限仍未收敛，自动回退到 **G2 固定流水线** 完成回答，并在 `trace_json` 记录 `fallback_to_g2 = true`。

## 8. REST API 与 SSE 接口契约（31 个端点）

计数口径：4 个系统与认证端点 + 11 个学生端业务端点 + 1 个政策元数据端点 + 15 个管理端端点 = 31。

所有接口统一前缀 `/api/v1`，错误响应统一格式：`{"code": "ERROR_CODE", "message": "中文提示", "detail": ...}`。

### 8.1 系统与认证（4 个）

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| `GET` | `/health` | 检查 FastAPI、PostgreSQL、`pgvector` 与内存 BM25 索引状态 |
| `POST` | `/auth/register` | 学生注册（用户名、密码、可选年级与学生类别） |
| `POST` | `/auth/login` | 学生/管理员登录，返回 JWT Token 与角色信息 |
| `GET` | `/auth/me` | 获取当前登录用户信息与默认槽位（年级/类别） |

### 8.2 学生端业务接口（11 个）

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| `POST` | `/qa/ask` | 同步问答接口；`AskRequest.mode` 默认 `AUTO`。非管理员始终按 `AUTO` 智能路由执行并忽略 `ablation`，仅管理员可显式切换 `AUTO/G0/G1/G2/G3` 与 `A1/A2/A3` 消融模式 |
| `POST` | `/qa/stream` | **SSE 流式问答接口**，依次推送 `trace`（步骤进度）、`citations`（证据列表）、`token`（正文增量）、`done`（汇总统计）事件 |
| `GET` | `/qa/sessions` | 获取当前用户的历史会话列表 |
| `GET` | `/qa/sessions/{session_id}` | 获取单个会话的完整问答记录、引用与 Trace |
| `DELETE` | `/qa/sessions/{session_id}` | 删除指定会话 |
| `POST` | `/feedback` | 提交问答反馈（有用/无用、问题标签、文字说明） |
| `GET` | `/policies` | 分页浏览/搜索政策文档（支持按分类、效力状态、来源过滤） |
| `GET` | `/policies/{doc_id}` | 查看单份政策详情、条款列表与版本关系链 |
| `GET` | `/policies/compare` | 对比两份政策版本（`old_doc_id`, `new_doc_id`），返回条款差异 |
| `GET` | `/notices` | 查询时效通知、办事指南与校历快照列表；`exclude_calendar=true` 可排除右侧常驻校历；`semester_only=true`（默认）只保留本学期通知，指南/校历不受日期截断 |
| `GET` | `/processes` | 查询办事流程结构化清单 |
| `GET` | `/assistance/scenarios` | 查询已激活的公开核对场景目录（可匿名访问，不含个人数据） |
| `GET` | `/assistance/scenarios/{rule_key}/schema` | 获取指定核对场景的输入表单 Schema 与公开来源依据（需登录） |
| `POST` | `/assistance/preview` | 实时确定性条件试算（不落库，禁止输出 `eligible`） |
| `POST` | `/assistance/evaluations` | 保存核对报告与当时规则快照（可选关联本人 `qa_record_id`） |
| `GET` | `/assistance/evaluations` | 获取当前用户的历史核对报告列表 |
| `GET` | `/assistance/evaluations/{id}` | 获取单份历史核对报告详情与来源变更状态 |
| `DELETE` | `/assistance/evaluations/{id}` | 删除当前用户的历史核对报告 |
| `POST` | `/me/tasks` | 从核对报告（幂等）或办事流程生成个人办理事项 |
| `GET` | `/me/tasks` | 获取当前用户的个人办理清单列表 |
| `GET` | `/me/tasks/{id}` | 获取单个个人办理事项及任务项明细 |
| `PATCH` | `/me/tasks/{id}` | 更新个人办理事项状态或截止日期 |
| `PATCH` | `/me/tasks/{id}/items/{item_id}` | 勾选/取消勾选个人办理事项子项并持久化 |
| `DELETE` | `/me/tasks/{id}` | 删除当前用户的个人办理事项 |

### 8.3 管理端业务接口（13 个，需 `role == 'admin'`）

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| `POST` | `/admin/policies/upload` | 上传或替换政策文档（支持 PDF/DOCX/HTML/TXT），触发解析与条款切分预览 |
| `PATCH` | `/admin/policies/{doc_id}` | 编辑政策元数据（文号、发布日期、效力状态、适用年级/类别） |
| `DELETE` | `/admin/policies/{doc_id}` | 删除政策文档并级联清理条款与版本关系 |
| `POST` | `/admin/processes` | 新增办事流程清单 |
| `PATCH` | `/admin/processes/{process_id}` | 编辑办事流程清单 |
| `DELETE` | `/admin/processes/{process_id}` | 删除办事流程清单 |
| `POST` | `/admin/policy-relations` | 登记或修改政策版本废止/修订关系（拒绝自环与反向冲突） |
| `POST` | `/admin/index/rebuild` | 重建 `pgvector` 向量与内存 `jieba + rank-bm25` 索引 |
| `POST` | `/admin/notices/refresh` | 触发白名单栏目通知/校历快照抓取与更新 |
| `GET` | `/admin/notices/sync-status` | 通知同步状态（上次同步/成功日期/新增更新数/`auth_expired`） |
| `POST` | `/admin/notices/sync` | 立即执行通知增量或本学期全量同步（抓取→图片解析→向量化→BM25） |
| `PATCH` | `/admin/notices/{notice_id}` | 手动标记通知过期或修正元数据 |
| `GET` | `/admin/feedbacks` | 查看学生反馈列表 |
| `PATCH` | `/admin/feedbacks/{id}` | 处理学生反馈，标记核验/解决状态 |
| `GET` | `/admin/health-report` | 知识库健康检查（待核验文档数、废止文档数、过期通知数、缺失向量片段数、BM25 同步状态与待处理反馈数） |
| `GET` | `/admin/assistance/rules` | 查询全部核对规则与版本状态（Phase 2 启用） |
| `POST` | `/admin/assistance/rules` | 新建规则或基于旧版复制草稿（Phase 2 启用） |
| `PATCH` | `/admin/assistance/rules/{id}` | 编辑草稿或 `needs_review` 规则（Phase 2 启用） |
| `POST` | `/admin/assistance/rules/{id}/validate` | 校验规则定义、来源与样例试算（Phase 2 启用） |
| `POST` | `/admin/assistance/rules/{id}/publish` | 同事务归档旧 active 版本并发布新版规则（Phase 2 启用） |
| `POST` | `/admin/assistance/rules/{id}/archive` | 归档指定核对规则（Phase 2 启用） |
| `POST` | `/admin/assistance/recheck-sources` | 全量复查已激活规则的政策与通知来源一致性（Phase 2 启用） |

## 9. 前端交互规格（Vue 3 + TypeScript）

1. **智能问答工作台（`ChatView.vue`）**：
   - 顶部支持切换用户年级/学生类别槽位（自动带入查询）与问答模式（默认 `AUTO` 智能路由；仅管理员可切 `AUTO/G0/G1/G2/G3` 或 `A1/A2/A3` 消融模式方便答辩演示对比，普通学生不展示模式选择器与路由内部指标）。
   - 左侧会话历史栏；中间流式对话区，每条回答顶部展示可折叠的 **Agent 执行轨迹面板**（实时显示“解析版本 → 检索条款 → 校验引用”及耗时）；正文中的 `[1][2]` 为可点击徽标。
   - 右侧**原文溯源侧边栏**：点击 `[1]` 自动滚动并高亮对应条款卡片，显示文档名称、文号、效力标签（绿色“现行有效”/灰色“已废止”/橙色“时效通知 · 抓取于 YYYY-MM-DD”）和官方原文链接。
   - 触发追问时，气泡下方渲染快捷年级/类别选项按钮，点击即自动续答。
2. **政策库与版本对比页（`VersionCompareView.vue`）**：支持按效力状态筛选政策、查看废止关系链，以及左右分栏的条款级 Diff 对比。
3. **办事流程与时效通知页（`ProcessView.vue` / `NoticeView.vue`）**：卡片化展示常见事项（奖助学金、勤工助学、缓考、学籍异动等）的结构化清单（步骤/材料/地点/时限/依据条款）与最新通知快照、2026–2027 校历；通知页默认开启“本学期”筛选，关闭后展示往期归档。
4. **管理后台（`AdminView.vue`）**：单管理员登录后提供文档上传替换、元数据与版本关系编辑、一键索引重建、通知快照刷新与“立即同步通知”、同步状态与教务处会话过期提醒、反馈审核和知识库健康度仪表盘。

## 10. G0–G3 实验与消融评测规格（Eval Harness）

### 10.1 评测数据集规范

- 总规模 **200–240 题**（按政策事项分层划分为调试集 60–70 题、测试集 140–170 题），覆盖五类题型：事实题、条件题、流程题、**版本冲突题（30–40 题）**、**时效通知题（30–40 题）**及不可回答题。
- 每题 JSONL 记录包含：`id`, `question`, `category`, `user_slots`, `gold_answer`, `gold_doc_ids`, `gold_clauses`, `expected_source_type`, `is_answerable`。

### 10.2 基础模式、AUTO 路由与三组消融

| 编号 | 方案名称 | 配置说明（固定 DeepSeek 对话模型、统一提示词风格与 Token 预算） |
| :--- | :--- | :--- |
| `G0` | 纯大模型基线 | 仅调用 DeepSeek，不提供外部检索证据 |
| `G1` | 通用 RAG | 原始文本固定分块 + 纯向量检索，不使用版本元数据、重排与通知通道 |
| `G2` | 版本感知 RAG | 固定流水线：Pre-filtering 版本过滤 + BM25/向量混合 + RRF + `bge-reranker-v2-m3` + MMR + 通知检索 + 引用校验 |
| `G3` | 版本感知 Agent | 与 `G2` 相同底层能力，增加自研 Planner–Executor 多步编排与 6 工具调用（上限 4 步） |
| `AUTO` | 自动路由 | 零额外 LLM 调用的确定性前置路由：高频/单点事实、通知/校历、单政策条件问答走 `G2`；版本对比、流程核对、跨文件/精确条款定位、多轮指代与身份高歧义走 `G3`；`G2` 零证据升级 `G3` 一次且禁止回环 |
| `A1` | 消融 1 | `G2` 去掉通知检索通道 |
| `A2` | 消融 2 | `G2` 去掉版本 Pre-filtering |
| `A3` | 消融 3 | `G3` 去掉后置引用校验 |

> 消融执行约定：`A1/A2` 复用 `G2` 流水线，`A3` 复用 `G3` Agent；`POST /qa/ask` 仅管理员可选传入 `ablation`，数据库 `qa_records.mode` 仍落基础模式 `G2/G3`，Trace 中记录 `requested_mode=A1/A2/A3` 与 `ablation` 开关。`AUTO` 请求落库实际执行模式 `G2/G3`，Trace 记录 `requested_mode=AUTO`、`execution_mode=G2/G3` 与 `routing` 路由详情。`eval/run_eval.py` 通过服务内部 `QAService.evaluate()` 单轮评测入口调用，不写入会话历史。

### 10.3 评测指标与统计检验

- **检索维度**：`Recall@k`、`MRR@k`、多证据覆盖率。
- **回答与引用维度**：完全正确/部分正确/错误率（人工抽样 30–50% 复核并计算 **Cohen's kappa**）；引用准确率与引用覆盖率。
- **版本与时效维度**：旧版误用率、版本冲突处理正确率、旧版状态问答正确率；当年通知命中率、来源类型标注准确率、过期信息误用率；不可回答题拒答正确率、误答率、误拒答率。
- **Agent 与效率维度**：工具选择准确率、参数准确率、冗余调用率；平均时延、P95 时延、单次 Token 成本。
- **显著性检验**：配对正确率采用 **McNemar 检验**，Recall/MRR 采用 **Bootstrap 95% 置信区间**。

## 11. 规格驱动分阶段研发路线图（SDD Phase Plan）

每个阶段均须在 Claude Code 中严格对照 `docs/SPEC.md` 实现，并通过本阶段验收门禁后才可进入下一阶段：

| 阶段 | 范围与核心交付物 | 验收门禁 |
| :--- | :--- | :--- |
| **Phase 1** | 仓库骨架、Docker Compose (`pgvector:pg16`)、FastAPI + Vue 3 初始化、9 张表 ORM 与 Alembic 初始迁移、`/health` 接口、基础认证 | `ruff check backend` + `pytest backend/tests` + `npm run type-check && npm run build` |
| **Phase 2** | 公开白名单采集脚本（`crawl_policies.py` / `crawl_notices.py`）、PDF/DOCX/HTML 文本清洗、章-节-条切分器、废止关系提取、批量入库与核验清单导出 | 采集与解析单测通过；成功入库首批核心样本（含 2020/2025 勤工助学版本链与 2026–2027 校历） |
| **Phase 3** | 外部 API 统一封装（DeepSeek / Zhipu / `bge-reranker-v2-m3` + 降级）、Pre-filtering、pgvector + 内存 `jieba/rank-bm25`、RRF + Rerank + MMR、引用校验器、G0/G1/G2 完整链路 | 检索与降级单测通过；G0/G1/G2 在样本题上可端到端返回带引用的结构化响应 |
| **Phase 4** | G3 自研 Planner–Executor 循环（上限 4 步）、6 个正交工具与 JSON Schema 校验、单次追问、失败回退 G2、SSE 流式接口 `/qa/stream`、历史与反馈接口 | Agent 工具路由、参数校验、追问与回退单测全部通过；SSE 流式事件完整可消费 |
| **Phase 5** | 前端全量交互（流式问答 + Trace 面板 + 右侧原文高亮卡片、版本 Diff 对比、流程清单、通知快照、管理后台与健康检查）与前后端联调 | `npm run type-check && npm run build` 零报错；学生端与管理端核心流程端到端跑通 |
| **Phase 6** | 200–240 题评测集构建与 `eval/run_eval.py` 评测管线（G0–G3 + 3 组消融 + McNemar/Bootstrap 统计输出）、Docker Compose 全栈一键部署与 README/简历数据整理 | 评测脚本一键输出完整指标表与图表数据；`docker compose up --build` 全栈健康运行 |
