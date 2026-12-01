# 浙江财经大学学生政策问答系统

基于检索增强生成（RAG）的学生政策问答系统。项目采用规格驱动开发（SDD），以 [`docs/SPEC.md`](docs/SPEC.md) 为单一事实来源，面向政策知识库与时效通知双通道场景，提供版本感知检索、原文引用溯源与 Agent 多步问答能力。

> 当前进度：**Phase 6 已完成**。在 Phase 1–5 的双通道检索、G0–G3 问答、Agent 与 Vue 3 全量交互基础上，交付 G0–G3 + A1/A2/A3 消融评测管线、54 题真实种子评测集、McNemar/Bootstrap 统计输出、人工复核 kappa 工具与 Docker Compose 全栈一键部署。

## 系统架构

```mermaid
flowchart LR
    U[学生 / 管理员] --> FE[Vue 3 SPA<br/>Chat / 政策 Diff / 流程 / 通知 / 管理台]
    FE -->|REST + SSE| API[FastAPI /api/v1]
    API --> QA[QAService<br/>G0–G3 + A1/A2/A3]
    QA --> VR[版本解析与 Pre-filtering]
    QA --> RET[BM25 + pgvector 混合召回<br/>RRF → Rerank → MMR]
    QA --> AG[G3 Planner–Executor<br/>6 个正交工具 / 4 步上限]
    QA --> GR[后置引用校验<br/>Citation Grounding]
    QA --> LLM[DeepSeek / 智谱 Embedding<br/>bge-reranker-v2-m3]
    RET --> DB[(PostgreSQL 16 + pgvector)]
    API --> DB
    CRAWL[白名单采集脚本] --> DB
    EVAL[eval/run_eval.py<br/>G0–G3 + 消融] --> QA
    EVAL --> REPORT[summary_table.md<br/>stats_tests.json<br/>human_review_sample.csv]
    NGINX[Nginx / Docker Compose] --> FE
    NGINX -->|/api/ 反代，SSE 不缓冲| API
```

### 核心工程亮点

- **双通道知识库**：正式政策条款 + 时效通知/办事指南/校历快照，回答中区分来源类型与抓取时间。
- **版本感知检索**：先解析适用年级、学生类别与版本意图，再做 Pre-filtering、混合召回、RRF、重排与 MMR；废止链进入提示词。
- **可溯源引用**：回答中的 `[n]` 可点击定位原文条款；后置校验拦截越界编号、缺失引用与过期信息。
- **自研 Agent**：Planner 严格 JSON、Pydantic Schema 校验、6 个工具、单次追问、失败自动回退 G2。
- **工程化交付**：SSE 逐字输出、降级容错、断点续跑评测、消融开关、纯标准库统计检验、Docker 全栈编排。

## 技术栈

| 层级 | 选型 |
| :--- | :--- |
| 后端 | Python 3.11+ / FastAPI / Pydantic v2 |
| ORM 与迁移 | SQLAlchemy 2.0 async / asyncpg / Alembic |
| 数据库 | PostgreSQL 16 + pgvector |
| 文档解析 | BeautifulSoup + lxml / pypdf / python-docx |
| 前端 | Vue 3 + TypeScript + Vite + Pinia + Vue Router + Element Plus |
| 容器 | Docker Compose（PostgreSQL/pgvector + Backend + Nginx Frontend） |
| 评测 | Python 标准库 + jieba/rank-bm25（服务内），无 numpy/scipy 依赖 |

## 目录结构

```text
zufe-policy-rag/
├── docs/SPEC.md                  # 规格文档（单一事实来源）
├── backend/
│   ├── app/
│   │   ├── api/v1/               # health、auth、qa、policies、notices、feedback、admin
│   │   ├── core/                 # 配置、数据库、安全、错误与日志
│   │   ├── models/               # 9 张表的 SQLAlchemy 模型
│   │   ├── schemas/              # Pydantic v2 Schema
│   │   ├── services/
│   │   │   ├── ingestion/        # 解析、元数据、切分、版本关系与幂等入库
│   │   │   ├── llm/              # DeepSeek、智谱 Embedding 与 Rerank 统一封装
│   │   │   ├── retrieval/        # BM25、版本过滤、RRF、Rerank、MMR 与通知通道
│   │   │   ├── grounding/        # 后置引用校验
│   │   │   ├── qa/               # G0–G3 问答编排、SSE 事件与降级
│   │   │   ├── agent/            # G3 Planner–Executor、状态机与 6 个工具
│   │   │   ├── admin/            # 政策上传、索引重建与通知刷新服务
│   │   │   ├── embedding/        # 批量幂等向量化
│   │   │   └── admin_seed.py     # 管理员种子账号逻辑
│   │   ├── cli.py                # 管理员初始化、ingest 与 embed 命令
│   │   └── main.py               # FastAPI 入口
│   ├── alembic/                  # 初始迁移与异步迁移环境
│   ├── tests/                    # Phase 1–6 离线回归、API 与评测测试
│   │   └── fixtures/ingestion/   # 本地 HTML/TXT 政策与错误页夹具
│   ├── Dockerfile                # Backend 镜像（迁移 + Uvicorn + 健康检查）
│   └── pyproject.toml
├── frontend/
│   ├── Dockerfile                # Node 20 构建 + Nginx Alpine 托管
│   ├── nginx.conf                # SPA History 回退与 SSE 反代
│   ├── src/
│   │   ├── api/                  # axios 封装、SSE 消费器、严格 TS 类型与全部 28 个端点
│   │   ├── components/           # Trace 面板、引用卡片、富文本回答、会话栏与管理子页
│   │   ├── layouts/              # 主导航框架
│   │   ├── router/               # 路由与登录/管理员守卫
│   │   ├── stores/               # Pinia 认证与问答会话状态
│   │   ├── styles/               # 纸张、墨色与朱砂设计令牌
│   │   ├── utils/                # 状态标签、日期格式与 Trace 归一化
│   │   └── views/                # 登录页与 5 个全量业务页面
│   └── package.json
├── scripts/
│   ├── initdb/                   # 数据库首次初始化脚本
│   ├── crawl_policies.py         # 三来源公开政策白名单采集
│   ├── crawl_notices.py          # 通知、办事指南与校历快照采集
│   ├── ingest_corpus.py          # 核验清单批量入库脚本
│   └── _crawl_common.py          # 请求限速、白名单、断点与清单工具
├── eval/
│   ├── dataset/                  # dev_seed.jsonl / test_seed.jsonl（54 题）
│   ├── metrics.py                # Recall/MRR/引用/时效/Agent + McNemar/Bootstrap/kappa
│   ├── validate_dataset.py       # JSONL Schema、题型分布与数据库一致性质检
│   ├── run_eval.py               # 一键评测、断点续跑、dry-run 与报告产物
│   └── calc_kappa.py             # 人工复核 Cohen's kappa 报告
├── data/                         # 原始文件、核验清单与日志（不提交 Git）
├── docker-compose.yml            # db + backend + frontend 全栈编排
├── ruff.toml                     # 仓库根统一 Ruff 规则
├── .env.example
└── README.md
```

## 本地启动

### 1. 环境要求

- Python 3.11 及以上
- Node.js 20 及以上、npm 10 及以上
- Docker Desktop 或其他支持 Docker Compose 的运行环境

### 2. 准备环境变量

在仓库根目录复制模板并填写：

```bash
cp .env.example .env
```

Windows PowerShell 可使用：

```powershell
Copy-Item .env.example .env
```

至少需要确认以下内容：

| 变量 | 说明 |
| :--- | :--- |
| `DATABASE_URL` | asyncpg 连接串，默认 `postgresql+asyncpg://postgres:postgres@localhost:5432/zufe_policy` |
| `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` | DeepSeek 对话模型凭据（G0–G3 生成、Agent 规划与重排降级） |
| `ZHIPU_API_KEY` / `ZHIPU_BASE_URL` / `ZHIPU_EMBEDDING_MODEL` | 智谱向量模型凭据、接口地址与模型名 |
| `EMBEDDING_DIM` | 向量维度，默认且当前 Schema 固定为 `1024` |
| `RERANK_API_KEY` / `RERANK_BASE_URL` / `RERANK_MODEL` | 重排服务配置，模型默认 `BAAI/bge-reranker-v2-m3` |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | 管理员种子账号，密码至少 8 位 |
| `JWT_SECRET` | JWT 签名密钥，生产环境必须替换为随机长字符串 |
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | Docker Compose 数据库初始化参数，需与 `DATABASE_URL` 保持一致 |

> `.env` 已加入 `.gitignore`，请勿提交真实密钥。模板中的占位密码仅用于本地开发，请务必替换。

### 3. 启动 PostgreSQL 与 pgvector

```bash
docker compose up -d db
docker compose ps
```

数据库首次创建数据卷时会执行 `scripts/initdb/01-enable-vector.sql`，启用 `vector` 扩展；Alembic 初始迁移中也会执行幂等的扩展创建语句。

可手动验证扩展：

```bash
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT extversion FROM pg_extension WHERE extname = 'vector';"
```

### 4. 初始化后端

在**仓库根目录**执行：

```bash
cd backend
python -m venv .venv
```

Windows PowerShell：

```powershell
.\.venv\Scripts\Activate.ps1
```

Windows Git Bash：

```bash
source .venv/Scripts/activate
# 若终端中的中文日志出现乱码，可额外执行：
export PYTHONUTF8=1
```

macOS / Linux：

```bash
source .venv/bin/activate
```

安装依赖并执行迁移：

```bash
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
alembic upgrade head
```

创建管理员种子账号：

```bash
python -m app.cli seed-admin
# 或使用安装后的命令
zufe-seed-admin
```

若账号已存在且确需重置密码：

```bash
python -m app.cli seed-admin --force
```

启动后端：

```bash
uvicorn app.main:app --reload --port 8000
```

- API 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/api/v1/health>

### 5. 启动前端

```bash
cd frontend
npm install
npm run dev
```

访问 <http://localhost:5173>。开发服务器会将 `/api` 代理到 `http://127.0.0.1:8000`。

如需前后端分离部署，可复制 `frontend/.env.example` 为 `frontend/.env`，填写完整的 `VITE_API_BASE_URL`（例如 `https://api.example.edu.cn/api/v1`）。

## Docker Compose 全栈一键启动

前置条件：安装 Docker Desktop，根目录已存在按 `.env.example` 填好的 `.env`。

```bash
# 校验编排语法
docker compose config

# 构建并启动 db + backend + frontend
docker compose up --build -d

# 查看健康状态
docker compose ps
```

访问入口：

| 服务 | 地址 | 说明 |
| :--- | :--- | :--- |
| 前端 | <http://localhost:8080> | Nginx 托管 Vue 静态产物，History 路由回退 `index.html` |
| 后端 API | <http://localhost:8000/docs> | FastAPI OpenAPI 文档 |
| 健康检查 | <http://localhost:8000/api/v1/health> | 数据库、pgvector、BM25 状态 |
| PostgreSQL | `localhost:5432` | `pgvector/pgvector:pg16` |

编排要点：

- `backend` 容器启动时先执行 `alembic upgrade head`，再启动 Uvicorn；`DATABASE_URL` 自动指向容器内 `db:5432`。
- `frontend/nginx.conf` 将 `/api/` 反代至 `http://backend:8000/api/`，并显式设置 `proxy_buffering off; proxy_cache off; proxy_http_version 1.1; proxy_set_header Connection ""; proxy_read_timeout 300s;`，保证 SSE 在容器部署下仍逐字输出。
- `backend` 依赖 `db` 健康，`frontend` 依赖 `backend /api/v1/health` 健康；三个服务均配置健康检查。
- 首次启动空数据卷后，仍需按 Phase 2–3 执行采集、入库、向量化与管理员初始化。

常用运维命令：

```bash
docker compose logs -f backend
docker compose restart backend
docker compose down            # 保留 pgdata 数据卷
docker compose down -v         # 连同数据卷一起删除（谨慎）
```

## Phase 2：采集、解析与入库

以下命令使用 **PowerShell**，默认在仓库根目录执行，并确保 PostgreSQL 容器已启动、`.env` 与 Alembic 迁移已就绪。

### 1. 激活后端环境

```powershell
.\backend\.venv\Scripts\Activate.ps1
```

### 2. 首批政策 smoke 采集

```powershell
python .\scripts\crawl_policies.py --smoke
```

- 只访问 `open.zufe.edu.cn`、`xsgl.zufe.edu.cn`、`jwc.zufe.edu.cn`。
- 单次请求间隔 0.5–1.0 秒；已下载文件存在时自动断点跳过。
- 统一身份认证跳转、401/403 与纯 JavaScript 空壳页只记日志、不强行抓取。
- 生成 `data/manifests/policies_manifest.json`、`data/manifests/policies_manifest.csv` 与 `data/raw/{portal}/` 原始文件。
- 全量模式使用 `--full`，最多扩展至 150 份。

### 3. 通知、指南与 2026–2027 校历

```powershell
python .\scripts\crawl_notices.py --smoke
```

生成 `data/manifests/notices_manifest.json`，每条记录包含 `publish_date` 与精确的 `fetched_at`。图片型正文会保留正文图片链接到 `attachment_links` 并标记待核对。

### 4. 人工复核核验清单

```powershell
Get-Content .\data\manifests\policies_manifest.json -Raw | ConvertFrom-Json
```

重点检查每条记录的：

- `doc_number`、`issue_date`、`effective_date`
- `applicable_grades`、`applicable_student_types`
- `review_required`、`review_reasons`
- `file_path` 是否存在，`source_url` 是否可公开访问

可直接编辑 JSON/CSV 中的人工字段。元数据补全并确认后，将 `review_required` 改为 `false`，重新执行入库即可更新状态。旧版 `.doc` 二进制文件会统一留待人工转换或复核，不会由程序猜测正文。

适用年级约定：`["all"]` 表示不限年级；`["2023", "2024"]` 表示明确年级；`"2023+"` 表示“2023级及以后”的开放区间。适用学生类别默认 `["本科生"]`。

全量采集可执行：

```powershell
python .\scripts\crawl_policies.py --full
python .\scripts\crawl_notices.py --full
```

### 5. 幂等批量入库

```powershell
python -m app.cli ingest `
  --policies .\data\manifests\policies_manifest.json `
  --notices .\data\manifests\notices_manifest.json
```

也可使用脚本入口：

```powershell
python .\scripts\ingest_corpus.py --policies .\data\manifests\policies_manifest.json --notices .\data\manifests\notices_manifest.json
```

入库行为：

- `embedding` 明确写入 `NULL`，留给 Phase 3 向量化。
- 按 `content_hash`、`source_url` 与“文号 + 标题”去重；重复执行不会新增重复文档、切片或关系。
- 附件错链、空文件、404 HTML、损坏文件与元数据缺失统一置为 `pending_review`。
- 正文中明确废止旧版的条款会建立 `repeals` 关系，并将旧版状态同步为 `repealed`。
- 通知只写入 `notice_snapshots`，不会混入 `policy_chunks`。
- 预置缓考申请、勤工助学申请、成绩证明开具、休学办理、复学办理、奖助学金申请、转专业申请、综合测评与评优、学生违纪申诉、补考与重修办理共 10 项流程清单，缺失字段固定为“未在公开材料中找到”。
- 使用 `python .\scripts\build_process_checklists.py --dry-run` 可基于指南、通知与现行有效政策原文抽取清单；去掉 `--dry-run` 后写回，`--only 缓考申请` 可只处理单项。

### 6. 核验入库结果

```powershell
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT status, count(*) FROM policy_documents GROUP BY status;"
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT count(*) AS chunks FROM policy_chunks;"
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT n.doc_number AS new_doc, o.doc_number AS old_doc, r.relation_type FROM policy_relations r JOIN policy_documents n ON n.id=r.new_doc_id JOIN policy_documents o ON o.id=r.old_doc_id ORDER BY n.id;"
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT notice_type, count(*) FROM notice_snapshots GROUP BY notice_type;"
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT process_name, steps_json FROM process_checklists ORDER BY id;"
```

当前真实页面中，学生处 2020/2025 两版勤工助学页面未在正文自身提供发文文号和落款日期，因此会按治理规则进入 `pending_review`；但两版之间的 `repeals` 关系仍会从附则中提取，旧版会同步标记为 `repealed`。补全人工核验字段后重新入库即可转为 `effective`。

## Phase 3：向量化、版本感知检索与 G0/G1/G2

### 1. 批量向量化

确认 PostgreSQL 已入库、`.env` 中已配置 `ZHIPU_API_KEY`，然后在仓库根目录执行：

```powershell
.\backend\.venv\Scripts\Activate.ps1
python -m app.cli embed --batch-size 16
```

- 默认只处理 `embedding IS NULL` 的政策切片与通知快照，重复执行会全部跳过。
- `--force` 忽略已有向量并全量重算。
- 真实 smoke 基线实测：政策切片 402 条、通知 14 条，共 416 条写入成功，26 次 Embedding 请求，消耗 50,504 Token，耗时约 6.9 秒。
- 通知正文为空时使用“标题 + 附件链接”兜底；仍无内容则跳过并报告。

### 2. 启动后端与索引

```powershell
uvicorn app.main:app --reload --port 8000
```

启动时自动加载内存 `jieba + rank_bm25` 索引。健康检查应显示：

```powershell
Invoke-RestMethod http://localhost:8000/api/v1/health | ConvertTo-Json -Depth 6
```

其中 `bm25.status` 为 `ready`，并显示 `policy_chunks` 与 `notices` 索引数量。

### 3. 登录并调用三种问答模式

```powershell
$login = Invoke-RestMethod `
  -Method Post `
  -Uri http://localhost:8000/api/v1/auth/login `
  -ContentType "application/json; charset=utf-8" `
  -Body (@{ username = "admin"; password = "你的管理员密码" } | ConvertTo-Json)

$headers = @{ Authorization = "Bearer $($login.access_token)" }

$body = @{
  question = "勤工助学管理办法 2020 版还能用吗？"
  mode = "G2"
  student_type = "本科生"
} | ConvertTo-Json

Invoke-RestMethod `
  -Method Post `
  -Uri http://localhost:8000/api/v1/qa/ask `
  -Headers $headers `
  -ContentType "application/json; charset=utf-8" `
  -Body $body | ConvertTo-Json -Depth 12
```

将 `mode` 依次改为 `G0`、`G1`、`G2` 即可对比：

| 模式 | 行为 |
| :--- | :--- |
| `G0` | 仅 DeepSeek 生成，不检索、不提供引用 |
| `G1` | 全库纯向量检索，不做版本过滤、重排与通知 |
| `G2` | Pre-filtering + BM25/向量 + RRF + Rerank + MMR + 通知通道 + 引用校验 |

curl 示例（Git Bash / WSL）：

```bash
curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"你的管理员密码"}'

curl -s -X POST http://localhost:8000/api/v1/qa/ask \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <上一步返回的 access_token>" \
  -d '{"question":"勤工助学管理办法 2020 版还能用吗？","mode":"G2","student_type":"本科生"}'
```

真实 G2 回归中，系统会识别 2020 版为已废止、较新版本为待核验，并在 `trace.version` 中给出 `valid_doc_ids`、`is_target`、废止关系与局限提示；`citations` 返回实际引用的条款、效力状态、原文链接与摘录。

### 4. 降级行为

- `bge-reranker-v2-m3` 不可用：自动降级为 DeepSeek 列表式重排，`trace.rerank_fallback=true`。
- 查询 Embedding 不可用：G2 自动退回 BM25 召回；G1 因纯向量要求会明确拒答。
- DeepSeek 生成不可用：G1/G2 直接返回原文条款、版本关系、原文链接与预置流程清单，不生成无依据文本；G0 明确说明无法回答。
- 检索不到有效证据：G2 拒答，不调用生成模型。

## Phase 4：G3 Agent、SSE 与完整 REST API

### 1. G3 Planner–Executor

- 自研 Agent 位于 `backend/app/services/agent/`，不依赖 LangChain/LlamaIndex。
- Planner 每步仅输出严格 JSON，经 Pydantic Schema 校验后执行 1 个工具，最多 4 步。
- 6 个工具：政策混合检索、精确条款读取、版本对比、通知/校历检索、流程清单、单次追问。
- 连续 2 次非法 JSON 或工具参数失败、超过步数上限时自动回退 G2，并在 Trace 写入 `fallback_to_g2=true`。
- `POST /api/v1/qa/ask` 支持 `mode: "G3"`、`clarification_asked` 与 `session_id` 多轮续答。

### 2. SSE 流式问答

`POST /api/v1/qa/stream` 支持 G0/G1/G2/G3，事件顺序为：

```text
trace -> citations -> token -> done
```

触发追问时推送 `clarification`；`done` 包含 `qa_record_id`、`session_id`、耗时、Token 与引用/冲突/拒答标记。

### 3. PowerShell 测试 G3 流式与管理健康报告

```powershell
$base = "http://localhost:8000/api/v1"

$login = Invoke-RestMethod `
  -Method Post `
  -Uri "$base/auth/login" `
  -ContentType "application/json; charset=utf-8" `
  -Body (@{ username = "admin"; password = "你的管理员密码" } | ConvertTo-Json)

$headers = @{ Authorization = "Bearer $($login.access_token)" }

$body = @{
  question = "勤工助学管理办法 2020 版还能用吗？"
  mode = "G3"
  grade = "2024"
  student_type = "本科生"
} | ConvertTo-Json -Compress

# Windows 自带 curl.exe，-N 关闭缓冲以观察实时事件
curl.exe -N -X POST "$base/qa/stream" `
  -H "Authorization: Bearer $($login.access_token)" `
  -H "Content-Type: application/json; charset=utf-8" `
  -d $body

# 管理端健康报告
Invoke-RestMethod `
  -Method Get `
  -Uri "$base/admin/health-report" `
  -Headers @{ Authorization = "Bearer $($login.access_token)" } `
  | ConvertTo-Json -Depth 8
```

### 4. 管理端索引与通知维护

```powershell
# 补缺失向量并热重建 BM25
Invoke-RestMethod -Method Post -Uri "$base/admin/index/rebuild" `
  -Headers $headers -ContentType "application/json" `
  -Body '{"batch_size":16}'

# 触发白名单通知/校历刷新
Invoke-RestMethod -Method Post -Uri "$base/admin/notices/refresh" `
  -Headers $headers -ContentType "application/json" `
  -Body '{"mode":"smoke"}'
```

> 管理端全部接口要求 `role == "admin"`，学生访问返回 403。上传接口新增 `python-multipart` 依赖，重新执行 `python -m pip install -e ".[dev]"` 即可安装。

## Phase 5：前端全量交互与联调

### 1. 页面与交互

| 页面 | 已完成能力 |
| :--- | :--- |
| `ChatView.vue` | 年级/类别/模式控制栏；新建、回放、删除会话；G0–G3 SSE 流式回答；Agent 执行轨迹；引用徽标点击定位原文；追问快捷选项；模式、耗时、Token、版本冲突/拒答/降级标签；有用/无用反馈；移动端会话与证据抽屉 |
| `VersionCompareView.vue` | 效力/来源/分类/关键词筛选与分页；政策详情与完整条款；废止关系链；手动双选与关系链一键对比；左右分栏新增/删除/修改高亮 |
| `ProcessView.vue` | 分类筛选、流程卡片与详情；步骤/材料/地点/时限/依据条款；缺失字段统一浅灰标注“未在公开材料中找到” |
| `NoticeView.vue` | 通知/指南/校历与“仅看未过期”筛选；发布日期、抓取时间、正文摘要、原文与附件链接；校历快照侧栏 |
| `AdminView.vue` | 知识库健康度九项指标；索引重建与通知刷新；文档上传/预览/元数据编辑；版本关系登记；通知过期标记与修正；学生反馈核验与备注 |

SSE 消费器位于 `frontend/src/api/sse.ts`，使用原生 `fetch + ReadableStream`，支持 Bearer Token、UTF-8 分片解码、粘包处理、`AbortController` 中断与 `trace / citations / clarification / token / done / error` 事件分发。`vite.config.ts` 已关闭代理超时并禁用缓存/缓冲，确保开发环境实时流式输出。

### 2. 本地启动

后端（仓库根目录）：

```powershell
.\backend\.venv\Scripts\Activate.ps1
uvicorn app.main:app --reload --port 8000
```

前端（新终端）：

```bash
cd frontend
npm install
npm run dev
```

访问 <http://localhost:5173>，使用管理员或学生账号登录。

### 3. 浏览器验收清单

1. 登录后进入“智能问答”，确认年级默认回填当前用户年级，学生类别默认回填，模式默认为 `G3`。
2. 点击示例“勤工助学管理办法 2020 版还能用吗？”，观察 Agent 轨迹逐步出现、正文流式增长、右侧原文卡片填充。
3. 点击正文中的朱砂色 `[n]` 徽标，确认右侧对应卡片平滑滚动并高亮，外链可打开官方原文。
4. 点击回答底部“无用”，确认反馈弹窗的问题标签与备注框可提交；点击“有用”确认显示“已反馈”。
5. 在左侧历史会话中切换一条记录，确认回答、引用与 Trace 完整回放；新建会话回到空白提示；删除会话需二次确认。
6. 切换 `G0 / G1 / G2 / G3` 模式各提一个问题，对比回答与 Trace 差异。
7. 打开“政策版本”，筛选效力/来源/分类/关键词；打开政策详情查看条款和废止关系链。
8. 在目录中把两份政策设为旧版/新版并开始对比，确认新增、删除、修改条款左右分栏高亮；也可在详情关系链中一键对比。
9. 打开“办事流程”，切换分类与事项，确认缺失字段为浅灰“未在公开材料中找到”。
10. 打开“时效通知”，切换通知/指南/校历，勾选“仅看未过期”，展开正文并打开附件和校历图片链接。
11. 管理员打开“管理后台”，确认九项健康指标、BM25 同步状态与刷新时间；各 Tab 可加载文档、版本关系、通知与反馈列表。
12. 窄屏或手机尺寸下确认问答页出现“会话/证据”抽屉入口，核心页面无横向溢出。

## Phase 6：G0–G3、消融实验与评测交付

### 1. 评测数据集

`eval/dataset/` 提供两套可直接端到端运行的 JSONL 种子集：

| 文件 | 题量 | 用途 |
| :--- | ---: | :--- |
| `dev_seed.jsonl` | 24 | 调试与提示词迭代 |
| `test_seed.jsonl` | 30 | 固定测试与论文主表 |

两集合计 54 题，六类题型各 9 题：事实题、条件题、流程题、版本冲突题、时效通知题、不可回答题。题目均基于当前数据库真实政策、2020/2025 勤工助学废止链、通知/指南/校历快照构建。

每题必填字段：

```json
{
  "id": "test_001",
  "question": "文华奖学金的评选名额和奖励金额分别是多少？",
  "category": "事实题",
  "user_slots": {"grade": null, "student_type": "本科生"},
  "gold_answer": "文华奖学金评选名额10人，奖励金额为1万元/人。",
  "gold_doc_ids": [2],
  "gold_clauses": ["第九条"],
  "expected_source_type": "正式政策",
  "is_answerable": true
}
```

可选扩展字段：`gold_notice_ids`、`gold_keywords`（`|` 分隔同义备选，全部组命中记正确）、`tags`、`forbidden_doc_ids`、`expected_tools`、`expected_tool_args`。

质检命令：

```bash
# 激活后端虚拟环境后执行，自动读取 .env 的 DATABASE_URL
python eval/validate_dataset.py

# 纯离线只查 Schema / 唯一性 / 题型分布
python eval/validate_dataset.py --skip-db
```

校验内容：JSONL 可解析、必填字段类型、ID 唯一、题型均衡、可回答/不可回答逻辑、`gold_doc_ids`/`gold_notice_ids`/`gold_clauses` 与 PostgreSQL 实际数据一致。数据库不可用时自动降级为 Schema 质检并给出警告。

### 2. 消融开关与 API

三组消融严格对应 SPEC 10.2：

| 编号 | 基础流水线 | 关闭能力 | Trace 标记 |
| :--- | :--- | :--- | :--- |
| `A1` | `G2` | 通知检索通道 | `ablation.disable_notices=true` |
| `A2` | `G2` | 版本 Pre-filtering | `ablation.disable_version_filter=true` |
| `A3` | `G3` | 后置引用校验 | `ablation.disable_citation_verify=true` |

`POST /api/v1/qa/ask` 新增可选字段 `ablation`，原有 `mode` 与响应结构保持不变：

```bash
curl -s -X POST http://localhost:8000/api/v1/qa/ask \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <access_token>" \
  -d '{"question":"2025版勤工助学管理办法规定临时岗位提前几天申报？","ablation":"A1"}'
```

数据库落库仍使用基础模式 `G2/G3`，评测 Trace 记录 `requested_mode=A1/A2/A3`。

### 3. 一键评测

真实评测（调用数据库 + DeepSeek/智谱/BGE）：

```bash
# 先激活后端虚拟环境，确保 .env 中模型密钥可用
python eval/run_eval.py \
  --dataset eval/dataset/test_seed.jsonl \
  --modes G0,G1,G2,G3,A1,A2,A3 \
  --out eval/results/main \
  --resume
```

建议先用小样本控制成本：

```bash
python eval/run_eval.py \
  --dataset eval/dataset/test_seed.jsonl \
  --modes G0,G1,G2,G3,A1,A2,A3 \
  --limit 6 \
  --out eval/results/smoke \
  --resume
```

离线管线冒烟（不联网、不查库，产物明确标注 DRY-RUN 模拟数据）：

```bash
python eval/run_eval.py \
  --dataset eval/dataset/test_seed.jsonl \
  --modes G0,G1,G2,G3,A1,A2,A3 \
  --limit 6 \
  --dry-run \
  --out eval/results/smoke_dry_run
```

常用参数：

| 参数 | 说明 |
| :--- | :--- |
| `--limit N` | 每个模式只跑前 N 题（题型已交错排列，6 题覆盖 6 类） |
| `--resume` | 按 `(id, mode)` 跳过已完成题目，自动修复断网产生的半行 JSONL |
| `--judge rule/llm/none` | 规则评分、LLM-as-a-Judge 或仅规则报告 |
| `--bootstrap-samples` | Bootstrap 重采样次数，默认 1000 |
| `--review-ratio` | 人工复核抽样比例，默认 40% |
| `--sleep` | 真实调用每题间隔秒数，避免限流 |

每次运行产出：

1. `summary_table.md`：G0–G3 + A1/A2/A3 指标总表、分类正确率与 McNemar 显著性表；
2. `stats_tests.json`：完整指标、McNemar 检验与 Recall/MRR Bootstrap 95% 置信区间；
3. `human_review_sample.csv`：按模式与题型分层抽取 40% 样本，供人工回填 `human_label`；
4. `predictions.jsonl`：逐题预测缓存，用于断点续跑与复现。

指标覆盖 SPEC 10.3：

- 检索：`Recall@3/5/10`、`MRR@3/5/10`、证据覆盖率、多证据覆盖率；
- 回答与引用：完全/部分/错误（规则 + 可选 LLM Judge）、引用准确率、引用覆盖率；
- 版本与时效：旧版误用率、版本冲突处理正确率、旧版状态正确率、当年通知命中率、来源类型准确率、过期信息误用率、拒答/误答/误拒答率；
- Agent 与效率：工具选择/参数准确率（数据集提供 gold 时）、冗余调用率、平均/P95 时延、平均 Token；
- 显著性：配对 McNemar 精确检验、Bootstrap 95% CI。

### 4. 人工复核与 Cohen's kappa

1. 打开 `human_review_sample.csv`，在 `human_label` 列填写 `correct` / `partial` / `wrong`（也兼容 `1/0`、`正确/错误`）；
2. 需要时在 `reviewer_notes` 写复核说明；
3. 计算一致性：

```bash
python eval/calc_kappa.py eval/results/main/human_review_sample.csv
```

输出观察一致率、期望一致率、Cohen's kappa、混淆矩阵与 Landis–Koch 解释，并生成 `kappa_report.json`。

### 5. 评测集扩充 SOP

1. 从数据库检索并阅读目标政策/通知原文，确认条款真实存在；
2. 在 `dev_seed.jsonl` / `test_seed.jsonl` 追加一行 JSON，必填字段与上例一致；
3. 版本冲突题填写 `forbidden_doc_ids`，通知题填写 `gold_notice_ids`，条件题尽量提供 `gold_keywords`；
4. 运行 `python eval/validate_dataset.py`，确保 0 错误；
5. 先 `--limit` 小样本回归，再全量运行；
6. 扩充至 200–240 题时保持六类题型与版本/通知题各 30–40 题的比例。

## 数据库 Schema

Phase 1 已按 SPEC 第 5 节建立 9 张表：

1. `users`
2. `policy_documents`
3. `policy_relations`
4. `policy_chunks`
5. `notice_snapshots`
6. `process_checklists`
7. `qa_sessions`
8. `qa_records`
9. `feedbacks`

`policy_chunks.embedding` 与 `notice_snapshots.embedding` 使用 `VECTOR(1024)`，并建立 HNSW 余弦距离索引；其他业务索引、唯一约束与外键均由 Alembic 初始迁移创建。

## API（Phase 1–6）

所有接口统一前缀 `/api/v1`，错误响应格式为：

```json
{
  "code": "ERROR_CODE",
  "message": "中文提示",
  "detail": null
}
```

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| `GET` | `/health` | 检查 PostgreSQL、pgvector 与 BM25 索引状态 |
| `POST` | `/auth/register` | 学生注册并返回 JWT |
| `POST` | `/auth/login` | 学生或管理员登录并返回 JWT |
| `GET` | `/auth/me` | 读取当前登录用户信息 |
| `POST` | `/qa/ask` | G0–G3 同步问答（可选 `ablation: A1/A2/A3`），返回答案、引用、版本冲突、拒答标记、耗时、Token 与 Trace |
| `POST` | `/qa/stream` | G0–G3 SSE 流式问答（同样支持可选 `ablation`） |
| `GET` | `/qa/sessions` | 当前用户历史会话列表 |
| `GET` | `/qa/sessions/{session_id}` | 会话详情与全部问答记录 |
| `DELETE` | `/qa/sessions/{session_id}` | 删除会话及其记录 |
| `POST` | `/feedback` | 提交问答反馈 |
| `GET` | `/policies` | 分页浏览/搜索政策 |
| `GET` | `/policies/{doc_id}` | 政策详情、条款与版本关系链 |
| `GET` | `/policies/compare` | 两份政策的条款级 Diff |
| `GET` | `/notices` | 查询通知、指南与校历快照 |
| `GET` | `/processes` | 查询结构化办事流程清单 |
| `POST` | `/admin/policies/upload` | 上传政策并解析/切分预览；Embedding 可用时自动向量化并返回 `embedded_chunks` |
| `PATCH` | `/admin/policies/{doc_id}` | 编辑政策元数据 |
| `DELETE` | `/admin/policies/{doc_id}` | 删除政策并级联清理条款、版本关系与 BM25 索引 |
| `POST` | `/admin/processes` | 新增办事流程清单 |
| `PATCH` | `/admin/processes/{process_id}` | 编辑办事流程清单 |
| `DELETE` | `/admin/processes/{process_id}` | 删除办事流程清单 |
| `POST` | `/admin/policy-relations` | 登记或修改版本关系 |
| `POST` | `/admin/index/rebuild` | 补全向量并热重建 BM25 |
| `POST` | `/admin/notices/refresh` | 触发通知/校历白名单刷新 |
| `PATCH` | `/admin/notices/{notice_id}` | 标记通知过期或修正元数据 |
| `GET` | `/admin/feedbacks` | 查看学生反馈 |
| `PATCH` | `/admin/feedbacks/{id}` | 处理学生反馈 |
| `GET` | `/admin/health-report` | 知识库健康报告 |

鉴权请求头：

```http
Authorization: Bearer <access_token>
```

> 共 28 个路径方法（4 系统与认证 + 11 学生端 + 13 管理端）。`GET /policies`、`GET /policies/{doc_id}`、`GET /policies/compare`、`GET /notices`、`GET /processes` 免登录开放；携带非法 Token 时仍返回 401。游客问答可用，但强制使用 G3 且不落库；非管理员登录用户同样强制 G3 并忽略 `ablation`。Phase 3 启动后 BM25 状态为 `ready` 并附带索引数量；若未启动应用生命周期或索引加载失败则显示 `not_initialized`。健康检查在数据库或 pgvector 异常时返回 HTTP 503，并保留结构化状态体。

## 验收命令

在仓库根目录执行。

后端与评测（PowerShell）：

```powershell
.\backend\.venv\Scripts\Activate.ps1
ruff check backend scripts eval
pytest backend/tests
python eval/validate_dataset.py
python eval/run_eval.py `
  --dataset eval/dataset/test_seed.jsonl `
  --modes G0,G1,G2,G3,A1,A2,A3 `
  --limit 6 --dry-run --out eval/results/smoke_dry_run
```

macOS / Linux 将激活命令替换为 `source backend/.venv/bin/activate`，续行符改为 `\`。

前端：

```bash
cd frontend
npm run type-check
npm run build
```

容器编排：

```bash
docker compose config
docker compose build
docker compose up --build -d
docker compose ps
```

## 分阶段边界

- **Phase 1**：骨架、数据库迁移、健康检查、基础认证、前端导航与占位页。
- **Phase 2**：公开政策与通知采集、文档解析、章—节—条切分、废止关系提取与首批入库。
- **Phase 3**：外部模型封装、版本感知混合检索、重排、引用校验与 G0–G2 链路。
- **Phase 4**：Planner–Executor Agent、6 个工具、SSE 流式接口、完整学生端/管理端 REST API。
- **Phase 5**：流式问答、Trace 面板、原文高亮、版本 Diff、流程与通知页面、管理后台联调（已完成）。
- **Phase 6**：54 题种子评测集、G0–G3 + A1/A2/A3 评测管线、McNemar/Bootstrap/kappa、全栈 Docker Compose 与交付文档（已完成）。

## 安全与使用边界

- 系统仅用于政策查询与辅助理解，不替代学校有关部门的正式解释。
- 不进行个人资格判定，不根据个人数据输出“符合/不符合”的绝对结论。
- 不抓取需要登录、绕过认证或纯 JS 动态加载的内容。
- 办事流程中缺失字段统一标注“未在公开材料中找到”，不允许模型猜测补全。
- JWT 密钥和管理员密码不得使用模板默认值进入生产环境。
