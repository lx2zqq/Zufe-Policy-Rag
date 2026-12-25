# 运维与评测手册（OPERATIONS.md）

本手册承接项目的部署、采集、入库、索引、接口调试、评测与人工复核细节。系统定位、数据模型、检索顺序、Agent 约束与接口契约以 [`SPEC.md`](SPEC.md) 为单一事实来源；本文件只回答“怎么运行、怎么验证、怎么排障”。

## 目录

1. [环境要求与环境变量](#1-环境要求与环境变量)
2. [本地开发启动](#2-本地开发启动)
3. [Docker Compose 全栈部署](#3-docker-compose-全栈部署)
4. [语料采集与人工复核](#4-语料采集与人工复核)
5. [幂等入库与办事流程清单](#5-幂等入库与办事流程清单)
6. [向量化与 BM25 索引](#6-向量化与-bm25-索引)
7. [问答接口调试（G0–G3）](#7-问答接口调试g0g3)
8. [Agent、SSE 与管理端运维](#8-agentsse-与管理端运维)
9. [前端联调与浏览器验收](#9-前端联调与浏览器验收)
10. [评测与人工复核](#10-评测与人工复核)
11. [数据库 Schema](#11-数据库-schema)
12. [REST API 全量清单](#12-rest-api-全量清单)
13. [验收命令](#13-验收命令)
14. [安全与使用边界](#14-安全与使用边界)

---

## 1. 环境要求与环境变量

### 1.1 环境要求

- Python 3.11 及以上
- Node.js 20 及以上、npm 10 及以上
- Docker Desktop 或其他支持 Docker Compose 的运行环境

### 1.2 准备 `.env`

在仓库根目录复制模板并填写：

```bash
cp .env.example .env
```

Windows PowerShell 可使用：

```powershell
Copy-Item .env.example .env
```

至少需要确认以下变量：

| 变量 | 说明 |
| :--- | :--- |
| `DATABASE_URL` | asyncpg 连接串，默认 `postgresql+asyncpg://postgres:postgres@localhost:5432/zufe_policy` |
| `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL` | DeepSeek 对话模型凭据与模型名（默认 `deepseek-flash`，用于 G0–G3 生成、Agent 规划与重排降级） |
| `DEEPSEEK_CHAT_MAX_TOKENS` / `DEEPSEEK_CHAT_REASONING_EFFORT` | 最终问答输出上限（默认 `6144`）与思考档位（默认 `none`，避免思考 Token 挤占正文） |
| `ZHIPU_API_KEY` / `ZHIPU_BASE_URL` / `ZHIPU_EMBEDDING_MODEL` | 智谱向量模型凭据、接口地址与模型名 |
| `DEEPSEEK_VISION_MAX_TOKENS` / `DEEPSEEK_VISION_REASONING_EFFORT` | 图片转写输出上限（默认 4096）与低思考档位（默认 `low`） |
| `OFFICIAL_WEB_SEARCH_ENABLED` / `OFFICIAL_WEB_SEARCH_PROVIDER` | 官网公开页面实时检索兜底开关（默认 `false`）与提供商（`tavily` / `bocha` / `serper` / `deepseek`）；离线评测会强制关闭 |
| `OFFICIAL_WEB_SEARCH_API_KEY` / `OFFICIAL_WEB_SEARCH_TIMEOUT_SECONDS` / `OFFICIAL_WEB_SEARCH_MAX_RESULTS` | 官网实时检索凭据（`deepseek` 可复用 `DEEPSEEK_API_KEY`）、超时（默认 `10s`）与最大结果数（默认 `5`） |
| `EMBEDDING_DIM` | 向量维度，默认且当前 Schema 固定为 `1024` |
| `RERANK_API_KEY` / `RERANK_BASE_URL` / `RERANK_MODEL` | 重排服务配置，模型默认 `BAAI/bge-reranker-v2-m3` |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | 管理员种子账号，密码至少 8 位 |
| `JWT_SECRET` | JWT 签名密钥，生产环境必须替换为随机长字符串 |
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | Docker Compose 数据库初始化参数，需与 `DATABASE_URL` 保持一致 |
| `NOTICE_SEMESTER_START_DATE` | 通知学期起始日期，默认 `2026-09-01`；`notice` 类型早于该日期的条目会被跳过，指南/校历不受影响 |
| `NOTICE_SYNC_ENABLED` | 是否启用后端启动补抓与每日定时同步，默认 `true`；pytest 环境自动关闭 |
| `NOTICE_SYNC_HOUR` | 每日定时同步的本地小时（0–23），默认 `2` |
| `NOTICE_SYNC_ENABLED_PORTALS` | 通知同步来源，逗号分隔，仅支持 `jwc` / `xsgl` 独立开关，默认 `jwc`；**允许置空以暂停全部启动补抓与定时同步**，亦可在管理后台随时切换 |
| `EVAL_JUDGE_PROVIDER` / `EVAL_JUDGE_MODEL` / `EVAL_JUDGE_BASE_URL` / `EVAL_JUDGE_API_KEY` | 评测裁判覆盖配置（可选）；`--judge llm` 默认自动优先异构模型 `Qwen/Qwen2.5-72B-Instruct`（SiliconFlow）或 `glm-4-flash`（Zhipu），避免同源模型自评偏差 |
| `ZUFE_AUTH_STATE_PATH` | 教务处「校内通知」人工登录会话路径，默认 `data/auth/zufe_state.json` |

> 模板中的占位密码仅用于本地开发，生产或 Docker Compose（默认 `APP_ENV=production`）启动前需替换为真实密钥与随机 `JWT_SECRET`，否则后端启动检查会失败。

前后端分离部署时，可复制 `frontend/.env.example` 为 `frontend/.env`，填写完整的 `VITE_API_BASE_URL`（例如 `https://api.example.edu.cn/api/v1`）。默认开发环境使用 `/api/v1`，由 Vite 代理到后端。

---

## 2. 本地开发启动

### 2.1 启动 PostgreSQL 与 pgvector

```bash
docker compose up -d db
docker compose ps
```

数据库首次创建数据卷时会执行 `scripts/initdb/01-enable-vector.sql`，启用 `vector` 扩展；Alembic 初始迁移中也会执行幂等的扩展创建语句。

可手动验证扩展：

```bash
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT extversion FROM pg_extension WHERE extname = 'vector';"
```

### 2.2 初始化后端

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

### 2.3 启动前端

```bash
cd frontend
npm install
npm run dev
```

访问 <http://localhost:5173>。开发服务器会将 `/api` 代理到 `http://127.0.0.1:8000`。

### 2.4 本地端口一览

| 服务 | 地址 |
| :--- | :--- |
| 前端开发服务器 | <http://localhost:5173> |
| 后端 API 文档 | <http://localhost:8000/docs> |
| 健康检查 | <http://localhost:8000/api/v1/health> |
| PostgreSQL | `localhost:5432` |

---

## 3. Docker Compose 全栈部署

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
- 首次启动空数据卷后，仍需执行第 4–6 节的采集、入库、向量化与管理员初始化。

常用运维命令：

```bash
docker compose logs -f backend
docker compose restart backend
docker compose down            # 保留 pgdata 数据卷
docker compose down -v         # 连同数据卷一起删除（谨慎）
```

### 3.1 导出源码归档包

在仓库根目录使用 `git archive` 导出仅包含已跟踪文件的压缩包（自动排除 `.env`、`data/`、`eval/results/`、`node_modules/`、`.venv/` 等本地未跟踪文件）：

```powershell
git archive --format=zip --output="Zufe-Policy-Rag-release.zip" HEAD
```

---

## 4. 语料采集与人工复核

以下命令使用 **PowerShell**，默认在仓库根目录执行，并确保 PostgreSQL 容器已启动、`.env` 与 Alembic 迁移已就绪。

### 4.1 激活后端环境

```powershell
.\backend\.venv\Scripts\Activate.ps1
```

### 4.2 首批政策 smoke 采集

```powershell
python .\scripts\crawl_policies.py --smoke
```

- 只访问 `open.zufe.edu.cn`、`xsgl.zufe.edu.cn`、`jwc.zufe.edu.cn`、`www.zufe.edu.cn`。
- 单次请求间隔 0.5–1.0 秒；已下载文件存在时自动断点跳过。
- 统一身份认证跳转、401/403 与纯 JavaScript 空壳页只记日志、不强行抓取。
- 生成 `data/manifests/policies_manifest.json`、`data/manifests/policies_manifest.csv` 与 `data/raw/{portal}/` 原始文件。
- 全量模式使用 `--full`，最多扩展至 150 份。

### 4.3 通知、指南与 2026–2027 校历

```powershell
python .\scripts\crawl_notices.py --smoke
```

生成 `data/manifests/notices_manifest.json`，每条记录包含 `publish_date` 与精确的 `fetched_at`。图片型正文会保留图片链接到 `attachment_links` 并标记待核对；配置 `DEEPSEEK_API_KEY` 后，采集与入库阶段都会尝试多模态转写为正文，失败则降级保留标题。

本学期全量采集可执行：

```powershell
python .\scripts\crawl_policies.py --full
python .\scripts\crawl_notices.py --full
```

- `notice` 类型只保留 `NOTICE_SEMESTER_START_DATE` 之后的条目；列表页全部早于该日期时停止继续翻页，正文发布日期更早也会二次跳过。
- 默认仅抓取教务处通知公告、办事指南、校历与校内通知；`jwc` / `xsgl` 可通过管理后台「同步源设置」或 `--portals` 独立开关（允许全部置空以暂停同步）。
- 采集脚本内置 `NON_STUDENT_NOTICE_KEYWORDS`，自动过滤纯面向教职工/学院行政立项与考核的通知（如教学工作量核算、教师教学创新大赛、青教赛、课题/教材建设申报等），避免污染学生检索库。
- 同一域名连续连接超时或不可达达到阈值时，本次抓取会对该域名触发熔断并直接跳过后续请求，避免重复等待超时。
- 教务处「校内通知」需要先人工登录并保存会话（见 6.4）；会话缺失或过期时只跳过该认证栏目，公开栏目继续同步。
- 增量采集最近 2 天：

```powershell
python .\scripts\crawl_notices.py --since-days 2
```

增量模式只抓 `notice` 类型，跳过清单中已存在的 `source_url`，适合容器启动补抓和每日定时任务。

### 4.4 人工复核核验清单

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

> 当前真实页面中，学生处 2020/2025 两版勤工助学页面未在正文自身提供发文文号和落款日期，因此会按治理规则进入 `pending_review`；但两版之间的 `repeals` 关系仍会从附则中提取，旧版会同步标记为 `repealed`。补全人工核验字段后重新入库即可转为 `effective`。

---

## 5. 幂等入库与办事流程清单

### 5.1 批量入库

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

- `embedding` 明确写入 `NULL`，留给后续向量化步骤。
- 按 `content_hash`、`source_url` 与“文号 + 标题”去重；重复执行不会新增重复文档、切片或关系。
- 附件错链、空文件、404 HTML、损坏文件与元数据缺失统一置为 `pending_review`。
- 正文中明确废止旧版的条款会建立 `repeals` 关系，并将旧版状态同步为 `repealed`。
- 通知只写入 `notice_snapshots`，不会混入 `policy_chunks`。
- 预置缓考申请、勤工助学申请、成绩证明开具、休学办理、复学办理、奖助学金申请、转专业申请、综合测评与评优、学生违纪申诉、补考与重修办理、毕业与学位资格审核共 **11 项**流程清单，缺失字段固定为“未在公开材料中找到”。

### 5.2 流程清单抽取

使用 `--dry-run` 可基于指南、通知与现行有效政策原文抽取清单，不写库：

```powershell
python .\scripts\build_process_checklists.py --dry-run
```

去掉 `--dry-run` 后写回；`--only 缓考申请` 可只处理单项；`--overwrite` 可强制覆写已含人工维护内容的清单（默认仅更新占位/空清单）。

### 5.3 核验入库结果

```powershell
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT status, count(*) FROM policy_documents GROUP BY status;"
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT count(*) AS chunks FROM policy_chunks;"
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT n.doc_number AS new_doc, o.doc_number AS old_doc, r.relation_type FROM policy_relations r JOIN policy_documents n ON n.id=r.new_doc_id JOIN policy_documents o ON o.id=r.old_doc_id ORDER BY n.id;"
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT notice_type, count(*) FROM notice_snapshots GROUP BY notice_type;"
docker compose exec db psql -U postgres -d zufe_policy -c "SELECT process_name, steps_json FROM process_checklists ORDER BY id;"
```

### 5.4 政策条件核对种子规则导入与演示准备

语料入库并完成流程清单抽取后，可执行以下命令按文号、条款号与原文 URL 幂等绑定 **8 个核心核对场景**（`defer_exam`、`makeup_exam`、`scholarship_excellent_student`、`major_transfer`、`study_suspension`、`resume_study`、`discipline_appeal`、`work_study`，含本科与研究生分支）：

```powershell
# 先预览绑定状态与待绑定清单，不写库
.\backend\.venv\Scripts\python.exe -m app.cli seed-policy-rules --dry-run

# 写入并在所有来源有效绑定时直接激活规则
.\backend\.venv\Scripts\python.exe -m app.cli seed-policy-rules --activate
```

若库内尚未包含浙财大〔2026〕311 号、浙财大〔2025〕302 号或教务处《缓考申请注意事项》（`1051/7136.htm`），命令会保留规则为 `draft` 状态并打印精确的待绑定来源清单，不硬编码自增 ID。

---

## 6. 向量化与 BM25 索引

### 6.1 批量向量化

确认 PostgreSQL 已入库、`.env` 中已配置 `ZHIPU_API_KEY`，然后在仓库根目录执行：

```powershell
.\backend\.venv\Scripts\Activate.ps1
python -m app.cli embed --batch-size 16
```

- 默认只处理 `embedding IS NULL` 的政策切片与通知快照，重复执行会全部跳过。
- `--force` 忽略已有向量并全量重算。
- 真实 smoke 基线实测：政策切片 402 条、通知 14 条，共 416 条写入成功，26 次 Embedding 请求，消耗 50,504 Token，耗时约 6.9 秒。
- 通知正文为空时使用“标题 + 附件链接”兜底；仍无内容则跳过并报告。

### 6.2 图片通知/校历多模态补解析

`.env` 同时配置 `DEEPSEEK_API_KEY` 与 `ZHIPU_API_KEY` 后执行：

```powershell
python -m app.cli parse-image-notices --limit 50
```

- 默认只处理正文为空、仅剩标题或校历短正文的图片通知；`--force` 可重新转写全部含图片通知。
- 图片先由本地 HTTP 客户端下载；长边超过 2048px 或超过 2MB 的大图会用 Pillow 等比缩放并 JPEG 压缩，再转为 base64 data URI 交给 DeepSeek Vision，避免校园网图片或超大图导致模型返回空内容。
- 图片转写默认 `max_tokens=4096` 且使用 `reasoning_effort=low`（可在 `.env` 调整 `DEEPSEEK_VISION_MAX_TOKENS` / `DEEPSEEK_VISION_REASONING_EFFORT`）；模型不支持低思考档位时会自动降级重试。
- 转写成功后立即重算该批通知的 Embedding；单条失败只记录日志，不阻塞其余记录；空回答报错会带上 `finish_reason`、模型名与是否存在 `reasoning_content`。

### 6.3 启动后端与索引

```powershell
uvicorn app.main:app --reload --port 8000
```

启动时自动加载内存 `jieba + rank_bm25` 索引。健康检查应显示：

```powershell
Invoke-RestMethod http://localhost:8000/api/v1/health | ConvertTo-Json -Depth 6
```

其中 `bm25.status` 为 `ready`，并显示 `policy_chunks` 与 `notices` 索引数量。若未启动应用生命周期或索引加载失败，则显示 `not_initialized`。

### 6.4 教务处「校内通知」登录与通知增量同步

教务处「校内通知」位于统一身份认证之后，登录过程必须由人工输入账号、密码与图片验证码。系统只保存浏览器会话，不保存明文密码，也不自动识别或破解验证码。

安装可选的 Playwright 依赖与 Chromium 内核（PowerShell，仓库根目录）：

```powershell
.\backend\.venv\Scripts\Activate.ps1
python -m pip install -e "./backend[dev,crawler]"
python -m playwright install chromium
```

打开有头浏览器并完成人工登录：

```powershell
python -m app.cli login-zufe
```

- 默认打开教务处「校内通知」列表并跳转统一身份认证。
- 登录成功、页面回到学校域名后，自动保存到 `ZUFE_AUTH_STATE_PATH`（默认 `data/auth/zufe_state.json`）。
- 也可在管理后台登录弹窗中安装 [`browser-extension/zufe-auth-helper`](../browser-extension/zufe-auth-helper/README.md) 扩展（Chrome / Edge 免构建加载）后一键获取并保存浏览器中的教务处 Cookie，或粘贴浏览器「复制为 cURL」内容手动导入；后台「同步源设置」支持独立开关 `jwc` / `xsgl`（可全部关闭暂停同步）。
- 可通过 `--state-path`、`--portal-url`、`--timeout 600` 覆盖默认值。
- 会话文件保存在本地 `data/auth/` 目录，不纳入版本控制。

执行一次通知同步（默认最近 2 天增量）：

```powershell
python -m app.cli sync-notices --since-days 2
```

按本学期全量同步（通知、指南与校历）：

```powershell
python -m app.cli sync-notices --full-semester
```

同步流水线依次完成：增量抓取 → 通知入库 → 纯图片通知多模态解析 → 仅对新增/正文变更通知重算 Embedding → 重建 BM25 → 写入 `data/logs/notice_sync_state.json`。状态文件包含 `last_sync_at`、`last_success_date`、`added_count`、`updated_count`、`auth_expired` 与 `last_error`。

后端容器启动时会自动补抓一次（从未成功或上次成功不是今天），并在每天 `NOTICE_SYNC_HOUR`（默认 02:00）执行增量同步。设置 `NOTICE_SYNC_ENABLED=false` 可关闭自动任务；管理后台仍可手动触发。

若教务处登录会话过期，抓取日志会出现 warning，同步状态标记 `auth_expired=true`，认证栏目被跳过，公开栏目不受影响。此时重新执行 `login-zufe` 即可。

---

## 7. 问答接口调试（G0–G3）

### 7.1 登录并调用问答接口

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
| `G3` | 在 G2 基础上启用 Planner–Executor Agent 多步工具调用 |

### 7.2 curl 示例（Git Bash / WSL）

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

### 7.3 降级行为

- `bge-reranker-v2-m3` 不可用：自动降级为 DeepSeek 列表式重排，`trace.rerank_fallback=true`。
- 查询 Embedding 不可用：G2 自动退回 BM25 召回；G1 因纯向量要求会明确拒答。
- DeepSeek 生成不可用：G1/G2 直接返回原文条款、版本关系、原文链接与预置流程清单，不生成无依据文本；G0 明确说明无法回答。
- 检索不到有效证据：G2 拒答，不调用生成模型。

---

## 8. Agent、SSE 与管理端运维

### 8.1 G3 Planner–Executor

- 自研 Agent 位于 `backend/app/services/agent/`，不依赖 LangChain/LlamaIndex。
- Planner 每步仅输出严格 JSON，经 Pydantic Schema 校验后执行 1 个工具，最多 **6 步**（`DEFAULT_TOKEN_BUDGET=4500`，`MAX_EVIDENCE_ITEMS=16`）。
- **7 个工具**：政策混合检索、精确条款读取、版本对比、通知/校历检索（支持 `attachment_links` 透传与受控归档回退）、流程清单、单次追问，以及按需开启的 `search_official_web`（仅 `OFFICIAL_WEB_SEARCH_ENABLED=true` 且非离线评测时暴露，每轮最多 1 次）。
- Planner 视角下通知摘要保留最高 800 字防截断；证据池尚无通知时允许高置信度通知（最多 3 条，分值 `>= 0.60`）跨通道置换低分政策条文。
- 连续 2 次非法 JSON 或工具参数失败、超过步数上限时自动回退 G2，并在 Trace 写入 `fallback_to_g2=true`（`AUTO` 升级路径下禁止回环）。
- `POST /api/v1/qa/ask` 支持 `mode: "AUTO"` / `"G0"`–`"G3"`、`clarification_asked` 与 `session_id` 多轮续答。

### 8.2 SSE 流式问答

`POST /api/v1/qa/stream` 支持 AUTO 与 G0/G1/G2/G3，事件顺序为：

```text
trace -> citations -> token -> done
```

触发追问时推送 `clarification`；`done` 包含 `qa_record_id`、`session_id`、耗时、Token 与引用/冲突/拒答标记。生成期间支持通过 `GET /api/v1/qa/records/{record_id}/stream` 断线续传，以及通过 `POST /api/v1/qa/records/{record_id}/cancel` 显式停止。

### 8.3 PowerShell 测试 G3 流式与管理健康报告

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

### 8.4 管理端索引与通知维护

```powershell
# 补缺失向量并热重建 BM25
Invoke-RestMethod -Method Post -Uri "$base/admin/index/rebuild" `
  -Headers $headers -ContentType "application/json" `
  -Body '{"batch_size":16}'

# 触发白名单通知/校历刷新
Invoke-RestMethod -Method Post -Uri "$base/admin/notices/refresh" `
  -Headers $headers -ContentType "application/json" `
  -Body '{"mode":"smoke"}'

# 查看通知同步状态（含 auth_expired 会话过期提醒）
Invoke-RestMethod -Method Get -Uri "$base/admin/notices/sync-status" `
  -Headers $headers | ConvertTo-Json -Depth 6

# 立即增量同步通知（抓取 → 图片解析 → 向量化 → BM25）
Invoke-RestMethod -Method Post -Uri "$base/admin/notices/sync" `
  -Headers $headers -ContentType "application/json" `
  -Body '{"mode":"incremental","since_days":2}'

# 按本学期全量同步
Invoke-RestMethod -Method Post -Uri "$base/admin/notices/sync" `
  -Headers $headers -ContentType "application/json" `
  -Body '{"mode":"full_semester"}'
```

> 管理端全部接口要求 `role == "admin"`，学生访问返回 403。上传接口依赖 `python-multipart`，重新执行 `python -m pip install -e ".[dev]"` 即可安装。管理后台首页会展示上次同步时间、成功日期、新增/更新数量；`auth_expired=true` 时提示运行 `python -m app.cli login-zufe`。

---

## 9. 前端联调与浏览器验收

### 9.1 页面与交互

| 页面 | 能力 |
| :--- | :--- |
| `ChatView.vue` | 年级/类别/模式控制栏；新建、回放、删除会话；G0–G3 SSE 流式回答；Agent 执行轨迹；引用徽标点击定位原文；追问快捷选项；模式、耗时、Token、版本冲突/拒答/降级标签；有用/无用反馈；移动端会话与证据抽屉 |
| `VersionCompareView.vue` | 效力/来源/分类/关键词筛选与分页；政策详情与完整条款；废止关系链；手动双选与关系链一键对比；左右分栏新增/删除/修改高亮；管理员内联上传（含文件/网址自动导入）、编辑、转为通知与删除 |
| `ProcessView.vue` | 分类筛选、11 项流程卡片与详情（含毕业与学位资格审核）；步骤/材料/地点/时限/依据条款；缺失字段统一浅灰标注“未在公开材料中找到”；管理员内联新增、编辑与删除 |
| `NoticeView.vue` | 关键词搜索、时效范围（`当前活跃`默认 / `全部` / `往期归档`，按学年边界与 `keep_forever` 解耦口径筛选）、学年筛选与来源筛选（`全部来源` / `教务处` / `学生处`）（指南类条目统一归入通知展示）；发布日期、正文、官方原文与图片/文件附件预览；校历通过顶部独立弹窗查看；管理员内联上传（含文件/网址自动导入）、编辑、转为政策与删除 |
| `AdminView.vue` | 顶部知识库健康度九项指标、一键索引重建、通知同步状态（`jwc` / `xsgl` 独立开关、“立即同步通知”与教务会话过期提醒）；四个管理 Tab：`反馈审核`、`版本关系`、`核对规则`、`用户管理` |

SSE 消费器位于 `frontend/src/api/sse.ts`，使用原生 `fetch + ReadableStream`，支持 Bearer Token、UTF-8 分片解码、粘包处理、`AbortController` 中断与 `trace / citations / clarification / token / done / error` 事件分发。`vite.config.ts` 已关闭代理超时并禁用缓存/缓冲，确保开发环境实时流式输出。

### 9.2 本地启动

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

### 9.3 浏览器验收清单

1. 登录后进入“智能问答”，确认年级默认回填当前用户年级，学生类别默认回填，普通学生默认走 `AUTO` 智能路由（仅管理员可见模式选择器）。
2. 点击示例“勤工助学管理办法 2020 版还能用吗？”，观察 Agent 轨迹逐步出现、正文流式增长、右侧原文卡片填充。
3. 点击正文中的朱砂色 `[n]` 徽标，确认右侧对应卡片平滑滚动并高亮，外链可打开官方原文。
4. 点击回答底部“无用”，确认反馈弹窗的问题标签与备注框可提交；点击“有用”确认显示“已反馈”。
5. 在左侧历史会话中切换一条记录，确认回答、引用与 Trace 完整回放；新建会话回到空白提示；删除会话需二次确认。
6. 管理员切换 `AUTO / G0 / G1 / G2 / G3` 及消融模式各提一个问题，对比回答与 Trace 差异（普通学生账号不展示模式选择器）。
7. 打开“政策版本”，筛选效力/来源/分类/关键词；打开政策详情查看条款和废止关系链。
8. 在目录中把两份政策设为旧版/新版并开始对比，确认新增、删除、修改条款左右分栏高亮；也可在详情关系链中一键对比。
9. 打开“办事流程”，切换分类与事项，确认缺失字段为浅灰“未在公开材料中找到”。
10. 打开“时效通知”，确认默认仅展示当前活跃通知（未归档或长期保留），切换“当前活跃 / 全部 / 往期归档”、学年与来源筛选（全部来源 / 教务处 / 学生处），展开正文并打开官方原文与附件链接；在导航栏打开校历弹窗，确认校历图片可放大预览。
11. 管理员打开“管理后台”，确认九项健康指标、BM25 同步状态、通知同步状态、`jwc` / `xsgl` 独立开关与上次同步时间；切换四个 Tab（`反馈审核`、`版本关系`、`核对规则`、`用户管理`）均可正常加载，并可在政策/流程/通知业务页验证内联编辑与网址自动导入入口。
12. 窄屏或手机尺寸下确认问答页出现“会话/证据”抽屉入口，核心页面无横向溢出。

### 9.4 政策条件辅助核对三段演示流程

1. **缓考申请（口径冲突对比 + 个人办理事项闭环）**：
   - 在「问答」咨询缓考或打开「办事清单 — 缓考申请」，点击「按我的情况核对」打开核对抽屉。
   - 依次选择全日制普通本科生、普通课程期末考核、考试尚未开始、因病住院/急诊留院观察、二级甲等医院证明材料。
   - 观察结论进入 `需人工核实`，并列展示正式办法（浙财大〔2026〕311 号第二十八条：校医院或二甲及以上）与教务处办事指南（2025-03-05：三甲病假条）双栏对比；点击「定位原文」直接跳转并高亮对应条款。
   - 点击「保存核对报告」并「生成个人办理事项」，进入「我的事项」（`/tasks`）勾选“联系学院教学办或教务处确认”子项，刷新页面验证进度与「学生自主管理」标识持久化。
2. **优秀学生奖学金（`Decimal` 学分公式边界 + 回问答追问）**：
   - 在「办事清单 — 奖助学金申请」或问答页面进入优秀学生奖学金核对，填写入学非毕业学年、无处分/欠费/警告/挂科及 `L=4, K=2, T=160, P=50, C=36.66`，验证系统精确判定未达 `N ≈ 36.67` 学分下限；改为 `C=36.67` 且一等排名 `10%`、最低分 `75` 分时，量化条件转为满足，同时显式提示第五条定性评议、第二十七条与单项奖学金不可同时申请及学院/学校公示要求。
   - 点击「带公开条款回问答追问」，系统仅带入公开文号与条款草稿跳转 `/chat`，不泄露个人隐私表单字段。
3. **来源变更治理与管理端复核发布**：
   - 管理员将关联政策修订/废止或调整《缓考申请注意事项》通知归档状态后，在管理后台「核对规则」Tab 点击「一键复查来源」。
   - 关联规则自动置为 `待复核（needs_review）`，学生端发起新核对被 409 阻断；学生在「我的事项 — 历史核对记录」中仍可查看旧报告快照，并看到醒目的「依据已变更，请重新核对」告警。
   - 管理员在「核对规则」Tab 对待复核规则点击「复制草稿」→「编辑」更新来源绑定→「校验试算」→「发布」，同事务归档旧版并激活新版后，学生端恢复核对。

---

## 10. 评测与人工复核

### 10.1 评测数据集

`eval/dataset/` 提供三套可直接端到端运行的 JSONL 评测集（合计 **114 题**，均绑定稳定业务键）：

| 文件 | 题量 | 用途 |
| :--- | ---: | :--- |
| `dev_seed.jsonl` | 24 | 调试与提示词迭代 |
| `test_seed.jsonl` | 30 | 核心回归集（可回答 25 / 不可回答 5） |
| `holdout_v1.jsonl` | 60 | 首次零调参独立盲测集（6 类 × 10 题，可回答 50 / 不可回答 10，含 7 题近义干扰题，全量 `user_slots.grade=null`） |

`dev_seed.jsonl` + `test_seed.jsonl` 共 54 题（六类题型各 9 题）；`holdout_v1.jsonl` 共 60 题（六类题型各 10 题）。题目均基于当前数据库真实政策、废止关系链与通知/校历快照构建。`holdout_v1.jsonl` 校验通过后即冻结，不基于盲测错题反向调整关键词、Prompt 或阈值；若事后发现题面标注瑕疵（如 `holdout_055` 经核实 `通知#128` 含 CET 报名费 30 元/人），原样保留并在报告中注明。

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

可选扩展字段：
- 业务键防漂移绑定：`gold_doc_numbers`、`gold_source_urls`、`gold_notice_urls`、`forbidden_doc_numbers`、`forbidden_source_urls`（真实评测时自动权威替换数字 ID，与原有 `gold_doc_ids` / `gold_notice_ids` / `forbidden_doc_ids` 完全向后兼容）；
- 其他字段：`gold_notice_ids`、`gold_keywords`（`|` 分隔同义备选，全部组命中记正确）、`tags`、`forbidden_doc_ids`、`expected_tools`、`expected_tool_args`。

质检命令：

```bash
# 激活后端虚拟环境后执行，自动读取 .env 的 DATABASE_URL
python eval/validate_dataset.py
python eval/validate_dataset.py eval/dataset/holdout_v1.jsonl

# 纯离线只查 Schema / 唯一性 / 题型分布
python eval/validate_dataset.py --skip-db
```

校验内容：JSONL 可解析、必填字段类型、ID 唯一、题型均衡、可回答/不可回答逻辑、`gold_doc_ids` / `gold_notice_ids` / `forbidden_doc_ids` / `gold_clauses` 与 PostgreSQL 实际数据一致，以及 **数字 ID 与业务键解析结果是否一致（发生漂移直接报 ERROR）**。数据库不可用时自动降级为 Schema 质检并给出警告。

### 10.2 消融开关与 API

三组消融严格对应 SPEC 10.2：

| 编号 | 基础流水线 | 关闭能力 | Trace 标记 |
| :--- | :--- | :--- | :--- |
| `A1` | `G2` | 通知检索通道 | `ablation.disable_notices=true` |
| `A2` | `G2` | 版本 Pre-filtering | `ablation.disable_version_filter=true` |
| `A3` | `G3` | 后置引用校验 | `ablation.disable_citation_verify=true` |

`POST /api/v1/qa/ask` 支持可选字段 `ablation`，原有 `mode` 与响应结构保持不变：

```bash
curl -s -X POST http://localhost:8000/api/v1/qa/ask \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <access_token>" \
  -d '{"question":"2025版勤工助学管理办法规定临时岗位提前几天申报？","ablation":"A1"}'
```

数据库落库仍使用基础模式 `G2/G3`，评测 Trace 记录 `requested_mode=A1/A2/A3`。

### 10.3 一键评测

双基准评测（PowerShell，离线隔离运行；`--judge llm` 默认优先使用异构裁判 `Qwen/Qwen2.5-72B-Instruct`，与纯规则双口径同表输出）：

```powershell
# 先激活后端虚拟环境，确保 .env 中模型密钥可用
.\backend\.venv\Scripts\Activate.ps1
$env:PYTHONUTF8 = "1"
$env:OFFICIAL_WEB_SEARCH_ENABLED = "false"

# 1. 核心回归集（30 题）
python eval/run_eval.py `
  --dataset eval/dataset/test_seed.jsonl `
  --modes G0,G1,G2,G3,A1,A2,A3,AUTO `
  --judge llm `
  --out eval/results/regression_20261224 `
  --resume

# 2. 独立盲测集（60 题，首次零调参）
python eval/run_eval.py `
  --dataset eval/dataset/holdout_v1.jsonl `
  --modes G0,G1,G2,G3,A1,A2,A3,AUTO `
  --judge llm `
  --out eval/results/holdout_v1_20261224 `
  --resume
```

> 即使 `.env` 中开启了 `OFFICIAL_WEB_SEARCH_ENABLED=true` 或 `NOTICE_SYNC_ENABLED=true`，`run_eval.py` 也会在运行时同步覆写环境变量与 `settings` 缓存对象，并向 `QAService` 传入 `disable_web_search=True`，确保离线评测零外网污染。

`AUTO` 路由策略专项评测（30 题全量，报告会输出目标/实际 `G2`、`G3` 占比与升级次数）：

```bash
python eval/run_eval.py \
  --dataset eval/dataset/test_seed.jsonl \
  --modes AUTO \
  --out eval/results/auto \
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
  --out eval/results/_smoke_tmp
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
| `--seed` | Bootstrap 与抽样随机种子，默认 42 |

每次运行产出 **5 项**产物：

1. `summary_table.md`：头部记录实验元信息（Git Commit SHA、评测时间、模型名、`official_web_search_enabled=false`、`notice_sync_enabled=false`、`judge` 模式、库内有效政策/切片/通知/Alembic 版本），主体含 G0–G3 + A1/A2/A3 + AUTO 指标总表、分类正确率、AUTO 路由分布、Rule vs LLM Judge 对照与 McNemar 显著性表；
2. `stats_tests.json`：含 `metadata`、完整指标、McNemar 检验与 Recall/MRR Bootstrap 95% 置信区间；
3. `error_analysis.md`：自动按模式汇总全部非“完全正确”及规则/Judge 分歧样本（问题、标准答案、关键词命中/缺失、回答摘要、Gold 证据对齐、路由/工具与 Judge 理由）；
4. `human_review_sample.csv`：按模式与题型分层抽取 40% 样本，同时导出 `rule_label` 与 `judge_label`，供人工回填 `human_label`；
5. `predictions.jsonl`：逐题预测缓存（含断点续跑与业务键动态替换；`--resume --judge llm` 自动补评缺失 Judge 结论）。

指标覆盖 SPEC 10.3：

- 检索：`Recall@3/5/10`、`MRR@3/5/10`、证据覆盖率、多证据覆盖率；
- 回答与引用：完全/部分/错误（规则 + 可选 LLM Judge）、引用准确率、引用覆盖率；
- 版本与时效：旧版误用率、版本冲突处理正确率、旧版状态正确率、当年通知命中率、来源类型准确率、过期信息误用率、拒答/误答/误拒答率；
- Agent 与效率：工具选择/参数准确率（数据集提供 gold 时）、冗余调用率、平均/P95 时延、平均 Token；
- 显著性：配对 McNemar 精确检验、Bootstrap 95% CI。

### 10.4 人工复核与 Cohen's kappa

以独立盲测集 `eval/results/holdout_v1_20261224/human_review_sample.csv`（40% 分层抽样，共 192 行，含 8 种模式 × 24 行，字段已包含 `auto_label`、`rule_label`、`judge_label`、`human_label`、`reviewer_notes`）为例，完整复核步骤如下（Windows PowerShell）：

1. **确认/导出复核表**：运行 `eval/run_eval.py` 时已自动生成该 CSV（如需在缓存完好的目录重新导出汇总，可加 `--resume` 复跑，不会重复调用 LLM）。
2. **人工盲标回填**：使用 Excel 或 UTF-8 编辑器打开 `eval/results/holdout_v1_20261224/human_review_sample.csv`，对照 `question`、`gold_answer`、`model_answer` 与 `citations`，在 `human_label` 列填入 `correct` / `partial` / `wrong`（兼容 `完全正确` / `部分正确` / `错误` 及 `1` / `0`）；可选在 `reviewer_notes` 填写复核依据。
3. **一键计算 Cohen's kappa**（支持按对比列与模式筛选；`human_label` 全空时脚本安全退出码 1 且不会写入空的 `kappa_report.json`）：

```powershell
.\backend\.venv\Scripts\Activate.ps1
$env:PYTHONUTF8 = "1"

# 1. 与 Judge 优先的 auto_label 对比（默认输出 kappa_report.json + 指定 Markdown 报告）
python eval/calc_kappa.py eval/results/holdout_v1_20261224/human_review_sample.csv `
  --out eval/results/holdout_v1_20261224/kappa_report.md

# 2. 与纯规则 rule_label 对比（输出 kappa_report_rule_label.json）
python eval/calc_kappa.py eval/results/holdout_v1_20261224/human_review_sample.csv `
  --column rule_label

# 3. 仅评估主生产模式 G2 / G3 / AUTO（显式指定 --json-out 避免覆盖全量 kappa_report.json）
python eval/calc_kappa.py eval/results/holdout_v1_20261224/human_review_sample.csv `
  --modes G2,G3,AUTO `
  --json-out eval/results/holdout_v1_20261224/kappa_report_prod.json
```

脚本输出观察一致率、期望一致率、Cohen's kappa、标签分布、混淆矩阵与 Landis–Koch 等级。

**`holdout_v1_20261224` 人工复核一致性汇总**（40% 分层抽样 `human_review_sample.csv`，对应输出：`kappa_report.json`、`kappa_report_rule_label.json`、`kappa_report.md`）：

| 对比自动列 | 统计范围 | 样本量（有效 / 跳过） | 观察一致率 | 期望一致率 | Cohen's kappa | Landis & Koch 等级 |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| `auto_label`（异构 72B 裁判） | 全量 8 模式（每模式 24 题） | 192（192 / 0） | 0.917 | 0.590 | **0.797** | 高度一致 |
| `rule_label`（纯规则判定） | 全量 8 模式（每模式 24 题） | 192（192 / 0） | 0.880 | 0.589 | **0.709** | 高度一致 |
| `auto_label`（异构 72B 裁判） | 主生产模式 `G2,G3,AUTO` | 72（72 / 0） | 0.944 | 0.797 | **0.726** | 高度一致 |
| `rule_label`（纯规则判定） | 主生产模式 `G2,G3,AUTO` | 72（72 / 0） | 0.931 | 0.775 | **0.692** | 高度一致 |

> 全量 192 条样本（人工标签分布 `correct: 145, partial: 13, wrong: 34`）下，异构 72B 裁判 `auto_label` 与人工判断的一致性高于纯规则 `rule_label`（观察一致率 `0.917 vs 0.880`，kappa `0.797 vs 0.709`）；在 `G2,G3,AUTO` 切片上同样更高（`0.726 vs 0.692`）。

### 10.5 评测集扩充 SOP

1. 从数据库检索并阅读目标政策/通知原文，确认条款真实存在；
2. 在 `dev_seed.jsonl` / `test_seed.jsonl` 或新建独立盲测集文件追加一行 JSON，必填字段与上例一致；
3. 版本冲突题填写 `forbidden_doc_ids`（及业务键 `forbidden_doc_numbers` / `forbidden_source_urls`），通知题填写 `gold_notice_ids`（及 `gold_notice_urls`），条件题尽量提供 `gold_keywords`；
4. 运行 `python eval/validate_dataset.py`，确保 0 错误 0 警告；
5. 先 `--limit` 小样本回归，再全量运行；
6. 若新增盲测集（如 `holdout_v2`），保持六类题型均衡，校验通过并冻结后再执行一次性评测。

### 10.6 纯 RAG vs 确定性规则引擎对照实验

`eval/dataset/assistance_cases.jsonl` 收录 **35 条**覆盖缓考、补考、优秀学生奖学金、转专业、休学、复学、违纪申诉、勤工助学 8 个场景边界条件与学分计算的复合样例（`ASSIST-01`–`ASSIST-35`，当前离线验证 **35/35，100.0%，平均耗时 0.607 ms**），可通过 `eval/compare_rag_vs_rules.py` 进行验证与对照：

```powershell
# 离线验证确定性规则引擎（不连接数据库或大模型，输出 summary.md 与 results.json）
.\backend\.venv\Scripts\python.exe -m eval.compare_rag_vs_rules --offline

# 在线对照模式（需已入库 PostgreSQL 与 DEEPSEEK_API_KEY 等模型凭据）
.\backend\.venv\Scripts\python.exe -m eval.compare_rag_vs_rules --with-rag --modes G2,AUTO
```

---

## 11. 数据库 Schema

系统建立 **17 张表**（经 Alembic `0001_initial_schema`–`0014_notice_academic_year` 迁移管理）：

1. `users`（含 `is_active`、`token_version`）
2. `policy_documents`
3. `policy_relations`
4. `policy_relation_tombstones`（手动删除版本关系墓碑，防重跑入库复活）
5. `policy_chunks`
6. `notice_snapshots`（含 `academic_year`、`is_expired_override`、`is_pinned`、`keep_forever`、`content_hash`）
7. `notice_chunks`
8. `process_checklists`
9. `process_checklist_tombstones`（手动删除流程清单墓碑，防重跑回填）
10. `qa_sessions`
11. `qa_records`（含 `status`，支持断线续传与主动取消）
12. `feedbacks`
13. `policy_rules`
14. `policy_evaluations`（`rule_id` 可空，支持物理删除规则后保留历史核对快照）
15. `policy_evaluation_items`
16. `personal_tasks`
17. `personal_task_items`

`policy_chunks.embedding`、`notice_snapshots.embedding` 与 `notice_chunks.embedding` 使用 `VECTOR(1024)`，并建立 HNSW 余弦距离索引；`policy_rules`（按 `rule_key` 唯一 `active`）与 `personal_tasks`（按 `(user_id, source_evaluation_id)` 非空唯一）均声明 PostgreSQL/SQLite 双兼容部分唯一索引。

---

## 12. REST API 全量清单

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
| `GET` | `/health/public-stats` | 公开内容统计（无需登录） |
| `POST` | `/auth/register` | 学生注册并返回 JWT |
| `POST` | `/auth/login` | 学生或管理员登录并返回 JWT |
| `GET` | `/auth/me` | 读取当前登录用户信息 |
| `PATCH` | `/auth/me` | 更新当前用户资料 |
| `POST` | `/auth/change-password` | 修改当前用户密码 |
| `POST` | `/qa/ask` | 同步政策问答（默认 `AUTO`；管理员可选 `G0`–`G3` 与 `ablation: A1/A2/A3`） |
| `POST` | `/qa/stream` | SSE 流式政策问答 |
| `GET` | `/qa/records/{record_id}/stream` | 续接单条问答记录的 SSE 事件流 |
| `POST` | `/qa/records/{record_id}/cancel` | 显式停止正在生成的问答记录 |
| `GET` | `/qa/sessions` | 当前用户历史会话列表 |
| `GET` | `/qa/sessions/{session_id}` | 会话详情与全部问答记录 |
| `DELETE` | `/qa/sessions/{session_id}` | 删除会话及其记录 |
| `POST` | `/feedback` | 提交问答反馈 |
| `GET` | `/policies` | 分页浏览/搜索政策 |
| `GET` | `/policies/meta` | 政策库分类全集与版本对比清单 |
| `GET` | `/policies/{doc_id}` | 政策详情、条款与版本关系链 |
| `GET` | `/policies/compare` | 两份政策的条款级 Diff |
| `GET` | `/notices` | 查询通知与校历快照；`only_active=true` 默认按学年边界 + `keep_forever` 返回活跃通知，支持 `academic_year` / `expired_only` / `exclude_calendar` 筛选（`semester_only` 仅作兼容保留） |
| `GET` | `/processes` | 查询结构化办事流程清单 |
| `GET` | `/assistance/scenarios` | 查询已激活的公开核对场景目录（可匿名访问） |
| `GET` | `/assistance/scenarios/{rule_key}/schema` | 获取核对表单填写项配置与来源依据 |
| `POST` | `/assistance/preview` | 实时确定性条件试算（不落库，禁止返回 `eligible`） |
| `POST` | `/assistance/evaluations` | 保存核对报告与快照（校验本人 `qa_record_id`） |
| `GET` | `/assistance/evaluations` | 当前用户历史核对报告列表 |
| `GET` | `/assistance/evaluations/{evaluation_id}` | 单份历史核对报告详情与来源变更提示 |
| `DELETE` | `/assistance/evaluations/{evaluation_id}` | 删除当前用户历史核对报告 |
| `POST` | `/me/tasks` | 从核对报告（幂等）或流程清单生成个人办理事项 |
| `GET` | `/me/tasks` | 当前用户个人办理清单列表 |
| `GET` | `/me/tasks/{task_id}` | 个人办理事项详情与子项进度 |
| `PATCH` | `/me/tasks/{task_id}` | 更新个人办理事项状态或截止日期 |
| `PATCH` | `/me/tasks/{task_id}/items/{item_id}` | 勾选/取消勾选子项并持久化 |
| `DELETE` | `/me/tasks/{task_id}` | 删除当前用户的个人办理事项 |
| `POST` | `/admin/import/preview-file` | 解析上传文件并返回政策/通知预填信息（不落库） |
| `POST` | `/admin/import/preview-url` | 抓取官方网页并自动提取政策/通知预填信息 |
| `POST` | `/admin/policies/upload` | 上传政策并解析/切分预览；Embedding 可用时自动向量化 |
| `POST` | `/admin/policies/rechunk` | 对存量政策重新清洗正文并重建条款切片 |
| `PATCH` | `/admin/policies/{doc_id}` | 编辑政策元数据 |
| `DELETE` | `/admin/policies/{doc_id}` | 删除政策并级联清理条款、版本关系与 BM25 索引 |
| `POST` | `/admin/policies/{policy_id}/convert-to-notice` | 将政策文档一键转为通知快照 |
| `GET` | `/admin/policy-relations` | 分页搜索政策版本关系 |
| `POST` | `/admin/policy-relations` | 登记或修改版本关系 |
| `DELETE` | `/admin/policy-relations/{relation_id}` | 删除政策版本关系并写入墓碑、重建索引 |
| `POST` | `/admin/processes` | 新增办事流程清单 |
| `PATCH` | `/admin/processes/{process_id}` | 编辑办事流程清单 |
| `DELETE` | `/admin/processes/{process_id}` | 删除办事流程清单并写入墓碑 |
| `POST` | `/admin/index/rebuild` | 补全向量并热重建 BM25 |
| `POST` | `/admin/notices` | 新建通知快照并自动更新搜索索引 |
| `PATCH` | `/admin/notices/{notice_id}` | 修改通知归档状态或修正元数据 |
| `DELETE` | `/admin/notices/{notice_id}` | 删除通知快照并将来源 URL 永久拉黑 |
| `POST` | `/admin/notices/{notice_id}/convert-to-policy` | 将通知快照一键转为政策文档 |
| `POST` | `/admin/notices/{notice_id}/parse-image` | 强制转写指定通知的图片正文并刷新索引 |
| `POST` | `/admin/notices/refresh` | 触发通知/校历白名单刷新 |
| `GET` | `/admin/notices/sync-status` | 通知同步状态、上次成功日期与登录会话提醒 |
| `POST` | `/admin/notices/sync` | 立即执行通知增量/本学期全量同步 |
| `PATCH` | `/admin/notices/sync-sources` | 独立开关通知同步来源（`jwc` / `xsgl`，可全关暂停同步） |
| `POST` | `/admin/notices/auth-session` | 上传并校验教务处登录会话 |
| `POST` | `/admin/notices/semester-rollover` | 预览或执行学年通知归档与旧通知清理（默认仅归档不删除） |
| `GET` | `/admin/feedbacks` | 分页查看学生反馈 |
| `PATCH` | `/admin/feedbacks/{id}` | 处理学生反馈 |
| `GET` | `/admin/health-report` | 知识库健康报告 |
| `GET` | `/admin/users` | 分页查看用户 |
| `PATCH` | `/admin/users/{user_id}` | 编辑用户资料与启用状态 |
| `POST` | `/admin/users/{user_id}/reset-password` | 管理员重置用户密码 |
| `GET` | `/admin/assistance/rules` | 管理端查询全部核对规则与版本状态 |
| `POST` | `/admin/assistance/rules` | 新建规则或基于旧版复制草稿 |
| `PATCH` | `/admin/assistance/rules/{rule_id}` | 编辑草稿或 `needs_review` 规则 |
| `DELETE` | `/admin/assistance/rules/{rule_id}` | 物理删除核对规则并保留历史核对报告 |
| `POST` | `/admin/assistance/rules/{rule_id}/validate` | 校验规则定义、来源与样例试算 |
| `POST` | `/admin/assistance/rules/{rule_id}/publish` | 同事务归档旧生效版并发布新版 |
| `POST` | `/admin/assistance/rules/{rule_id}/archive` | 停用指定版本核对规则 |
| `POST` | `/admin/assistance/rules/{rule_id}/enable` | 重新启用已停用版本的核对规则 |
| `POST` | `/admin/assistance/recheck-sources` | 全量复查生效规则关联来源一致性 |

鉴权请求头：

```http
Authorization: Bearer <access_token>
```

> 全库共 **74 个** OpenAPI 路径方法（系统与认证 7 个 + 学生端业务 27 个 + 管理端业务 40 个）。`GET /health/public-stats`、`GET /policies`、`GET /policies/meta`、`GET /policies/{doc_id}`、`GET /policies/compare`、`GET /notices`、`GET /processes` 与 `GET /assistance/scenarios` 免登录开放（仅返回公开目录）；携带非法 Token 时仍返回 401。个人报告与事项接口强制登录且跨用户隔离返回 404；管理端接口强制管理员权限。健康检查在数据库或 pgvector 异常时返回 HTTP 503，并保留结构化状态体。

---

## 13. 验收命令

### 13.1 后端规范、测试、覆盖率与评测校验

在仓库根目录执行（Windows PowerShell）：

```powershell
.\backend\.venv\Scripts\Activate.ps1
$env:PYTHONUTF8 = "1"
ruff check backend scripts eval
Push-Location backend
pytest --cov=app --cov-report=term-missing   # 当前 50 个测试文件，773 条用例全部通过，总覆盖率 79.06%（79%）
Pop-Location
python -m eval.compare_rag_vs_rules --offline   # 当前 35/35（100.0%，平均 0.607 ms）
python eval/validate_dataset.py --skip-db       # 当前 0 错误 0 警告（连库校验去掉 --skip-db）
python eval/validate_dataset.py --skip-db eval/dataset/holdout_v1.jsonl  # 当前 0 错误 0 警告
python eval/run_eval.py `
  --dataset eval/dataset/test_seed.jsonl `
  --modes G0,G1,G2,G3,A1,A2,A3,AUTO `
  --limit 6 --dry-run --out eval/results/_smoke_tmp
```

> **实测后端测试覆盖率（2026-12-25，纯离线 `pytest --cov=app`）**：总体 **79.06%**（展示为 `79%`，`13,217 / 16,718` 语句，50 个测试文件，773 条用例全部通过）。核心包分布：

| 模块 / 包 | 语句数 | 已覆盖 | 覆盖率 | 说明 |
| :--- | ---: | ---: | ---: | :--- |
| `app/models` | 254 | 254 | 100.0% | ORM 模型与约束 |
| `app/schemas` | 1,186 | 1,143 | 96.4% | Pydantic 请求/响应校验 |
| `app/services/agent` | 1,093 | 1,014 | 92.8% | Planner–Executor、工具注册与状态机 |
| `app/core` | 206 | 190 | 92.2% | 配置、数据库、JWT 安全与错误处理 |
| `app/services/grounding` | 253 | 232 | 91.7% | 引用归一化、核验与拒答判定 |
| `app/services/retrieval` | 2,183 | 1,951 | 89.4% | 版本解析、BM25/向量融合、重排与官网兜底 |
| `app/services/qa` | 1,998 | 1,695 | 84.8% | 路由、流水线、限流与 SSE 桥接 |
| `app/services/ingestion` | 3,553 | 2,905 | 81.8% | 多形态解析、切分、关系提取与通知同步 |
| `app/services/admin` | 1,055 | 794 | 75.3% | 管理端生命周期与刷新维护 |
| `app/services/policy_assistance` | 1,655 | 1,167 | 70.5% | 确定性规则引擎、核对报告与个人事项 |
| `app/services/llm` | 508 | 299 | 58.9% | 外部模型 HTTP 客户端（离线测试不直连外网） |
| `app/api` | 1,477 | 821 | 55.6% | REST/SSE 路由（含部分管理端分支） |
| `app/cli.py` | 374 | 0 | 0.0% | 命令行运维入口（离线单测未直接覆盖） |

macOS / Linux 将激活命令替换为 `source backend/.venv/bin/activate`，续行符改为 `\`。仓库已配置 GitHub Actions 离线 CI（`.github/workflows/ci.yml`），每次 `push` / `pull_request` 自动运行后端 `ruff` + `pytest --cov=app` + 离线脚本自检以及前端 `npm ci` / `type-check` / `build`。

### 13.2 轻量并发压测（`scripts/load_test.py`）

压测脚本基于 `httpx` + `asyncio` 实现，无重型额外依赖。前置条件：已通过 `docker compose up -d`（或本地数据库 + `uvicorn app.main:app --port 8000`）启动后端服务。

```powershell
.\backend\.venv\Scripts\Activate.ps1

# 1. 查看参数与离线自检（不访问网络）
python scripts/load_test.py --help
python scripts/load_test.py --dry-run --concurrency 2 --requests 6

# 2. 公开读接口混合并发压测（/api/v1/health、/api/v1/policies、/api/v1/notices）
python scripts/load_test.py `
  --base-url http://127.0.0.1:8000 `
  --scenario read_mix `
  --concurrency 5,10,20 `
  --requests 100 `
  --warmup 5 `
  --output-json eval/results/load_test_read_mix.json

# 3. 认证问答场景并发压测（会消耗模型额度；建议用管理员账号以免触发学生限流）
python scripts/load_test.py `
  --base-url http://127.0.0.1:8000 `
  --scenario qa_sync `
  --concurrency 2,5 `
  --requests 10 `
  --username admin `
  --password "<你的管理员密码>" `
  --output-json eval/results/load_test_qa_sync.json
```

> 也可将 `--scenario` 改为 `qa_stream` 压测 SSE 流式接口（完整消费至 `event: done`）。下表为 **2026-12-25** 本地 Docker Compose 单机实测结果（`http://127.0.0.1:8000`、`dry_run=false`、`timeout_s=30.0`；`read_mix` 预热 `warmup=5`，`qa_sync` 为 `AUTO` 模式且 `warmup=0`）：

| 场景 | 并发数 | 总请求 | 成功率 | 错误率 | 总耗时(s) | RPS | P50(ms) | P95(ms) | P99(ms) | Max(ms) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `read_mix` | 5 | 100 | 100.0% | 0.0% | 0.2510 | 398.39 | 11.68 | 19.64 | 26.40 | 31.17 |
| `read_mix` | 10 | 100 | 100.0% | 0.0% | 0.2832 | 353.15 | 19.56 | 85.61 | 98.39 | 104.95 |
| `read_mix` | 20 | 100 | 100.0% | 0.0% | 0.3023 | 330.84 | 41.16 | 134.17 | 149.00 | 160.85 |
| `qa_sync` (`AUTO`) | 2 | 10 | 100.0% | 0.0% | 24.8512 | 0.40 | 5134.54 | 5430.75 | 5499.56 | 5516.77 |
| `qa_sync` (`AUTO`) | 5 | 10 | 100.0% | 0.0% | 11.0569 | 0.90 | 5248.91 | 5629.68 | 5690.77 | 5706.04 |

- **结果小结**：`read_mix` 在 5–20 并发（每档 100 请求）下保持 **100.0%** 成功率与 **330.84–398.39 RPS**（P50 `11.68–41.16 ms`，P95 `19.64–134.17 ms`）；`qa_sync`（`AUTO` 模式，每档 10 请求）从 2 并发升至 5 并发时成功率均为 **100.0%**，吞吐由 **0.40 RPS** 升至 **0.90 RPS**（总耗时由 `24.8512 s` 降至 `11.0569 s`），P95 仅由 `5430.75 ms` 增至 `5629.68 ms`，延迟主要来自外部 LLM I/O，后端异步调度无明显阻塞。

### 13.3 前端与容器编排验收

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

---

## 14. 安全与使用边界

- 系统自由问答仅用于政策查询与辅助理解，不自行推定个人资格、不替代学校有关部门的正式解释。
- 独立确定性规则模块仅在学生主动确认并填写条件后对公开可计算条件逐项辅助核对并绑定原文依据，不依赖大模型计算条件，也不输出审批结论。
- 不绕过统一身份认证、不自动破解验证码；教务处「校内通知」仅通过人工登录后复用本地浏览器会话，会话过期时跳过认证栏目。
- 办事流程中缺失字段统一标注“未在公开材料中找到”，不允许模型猜测补全。
- JWT 密钥和管理员密码不得使用模板默认值进入生产环境。
