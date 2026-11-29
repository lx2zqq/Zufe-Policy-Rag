# 浙江财经大学学生政策问答系统

基于检索增强生成（RAG）的学生政策问答系统。项目采用规格驱动开发（SDD），以 [`docs/SPEC.md`](docs/SPEC.md) 为单一事实来源，面向政策知识库与时效通知双通道场景，提供版本感知检索、原文引用溯源与 Agent 多步问答能力。

> 当前进度：**Phase 5 已完成**。Phase 1–4 的后端能力已全部接入 Vue 3 前端：G0–G3 流式问答、Agent 轨迹面板、可点击引用徽标与原文溯源、会话回放、政策条款级 Diff、流程清单、通知快照与管理后台；SSE 消费器、开发代理与浏览器端到端联调已通过。

## 技术栈

| 层级 | 选型 |
| :--- | :--- |
| 后端 | Python 3.11+ / FastAPI / Pydantic v2 |
| ORM 与迁移 | SQLAlchemy 2.0 async / asyncpg / Alembic |
| 数据库 | PostgreSQL 16 + pgvector |
| 文档解析 | BeautifulSoup + lxml / pypdf / python-docx |
| 前端 | Vue 3 + TypeScript + Vite + Pinia + Vue Router + Element Plus |
| 容器 | Docker Compose（当前编排 PostgreSQL/pgvector） |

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
│   ├── tests/                    # Phase 1–4 离线回归与 API 测试
│   │   └── fixtures/ingestion/   # 本地 HTML/TXT 政策与错误页夹具
│   └── pyproject.toml
├── frontend/
│   ├── src/
│   │   ├── api/                  # axios 封装、SSE 消费器、严格 TS 类型与全部 24 个端点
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
├── eval/dataset/                 # 评测集目录（后续阶段）
├── data/                         # 原始文件、核验清单与日志（不提交 Git）
├── docker-compose.yml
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
- 全量模式使用 `--full`，最多扩展至 120 份。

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
- 预置缓考、勤工助学、成绩证明、休学、复学与奖助学金流程清单，缺失字段固定为“未在公开材料中找到”。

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

## API（Phase 1–5）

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
| `POST` | `/qa/ask` | G0–G3 同步问答，返回答案、引用、版本冲突、拒答标记、耗时、Token 与 Trace |
| `POST` | `/qa/stream` | G0–G3 SSE 流式问答 |
| `GET` | `/qa/sessions` | 当前用户历史会话列表 |
| `GET` | `/qa/sessions/{session_id}` | 会话详情与全部问答记录 |
| `DELETE` | `/qa/sessions/{session_id}` | 删除会话及其记录 |
| `POST` | `/feedback` | 提交问答反馈 |
| `GET` | `/policies` | 分页浏览/搜索政策 |
| `GET` | `/policies/{doc_id}` | 政策详情、条款与版本关系链 |
| `GET` | `/policies/compare` | 两份政策的条款级 Diff |
| `GET` | `/notices` | 查询通知、指南与校历快照 |
| `GET` | `/processes` | 查询结构化办事流程清单 |
| `POST` | `/admin/policies/upload` | 上传政策并解析/切分预览 |
| `PATCH` | `/admin/policies/{doc_id}` | 编辑政策元数据 |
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

> 共 24 个路径方法（4 系统与认证 + 11 学生端 + 9 管理端）。Phase 3 启动后 BM25 状态为 `ready` 并附带索引数量；若未启动应用生命周期或索引加载失败则显示 `not_initialized`。健康检查在数据库或 pgvector 异常时返回 HTTP 503，并保留结构化状态体。

## 验收命令

在仓库根目录执行。

后端（PowerShell）：

```powershell
.\backend\.venv\Scripts\Activate.ps1
ruff check backend
pytest backend/tests
```

macOS / Linux 将第一行替换为 `source backend/.venv/bin/activate`。

前端：

```bash
cd frontend
npm run type-check
npm run build
```

## 分阶段边界

- **Phase 1**：骨架、数据库迁移、健康检查、基础认证、前端导航与占位页。
- **Phase 2**：公开政策与通知采集、文档解析、章—节—条切分、废止关系提取与首批入库。
- **Phase 3**：外部模型封装、版本感知混合检索、重排、引用校验与 G0–G2 链路。
- **Phase 4**：Planner–Executor Agent、6 个工具、SSE 流式接口、完整学生端/管理端 REST API。
- **Phase 5**：流式问答、Trace 面板、原文高亮、版本 Diff、流程与通知页面、管理后台联调（已完成）。
- **Phase 6**：评测集与评测管线、全栈 Docker Compose、README 与实验材料整理。

## 安全与使用边界

- 系统仅用于政策查询与辅助理解，不替代学校有关部门的正式解释。
- 不进行个人资格判定，不根据个人数据输出“符合/不符合”的绝对结论。
- 不抓取需要登录、绕过认证或纯 JS 动态加载的内容。
- 办事流程中缺失字段统一标注“未在公开材料中找到”，不允许模型猜测补全。
- JWT 密钥和管理员密码不得使用模板默认值进入生产环境。
