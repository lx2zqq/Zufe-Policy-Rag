# 浙江财经大学学生政策问答系统

面向高校学生政策场景的版本感知 RAG 问答系统。系统将正式政策、时效通知、办事指南与校历统一入库，通过版本与身份过滤、混合检索、多步 Agent 与条款级引用核验，输出可逐条追溯原文的答案，并在证据不足时明确拒答。仅用于政策查询与辅助理解，不替代学校有关部门的正式解释。

> **免登录体验**：未登录访问根路径进入 `/welcome` 免登录交互演示页（内置典型政策问答演示，不消耗后端模型额度）；登录后可使用完整问答并保存会话与 Agent 轨迹。

## 核心特性

围绕“**政策是否仍然有效、依据出自哪一条、没有依据时怎么办**”三个核心问题设计：

- **版本与身份感知检索**：解析适用年级（支持 `YYYY-` / `YYYY+` 与区间重叠判定）、学生类别层级（如“研究生”自动覆盖硕士/博士研究生，并与继续教育隔离）及版本意图；对现行、废止、待核验文档做 Pre-filtering 隔离，按查询年份精准收窄证据池（单版本查询不混入无关旧版，对比/沿革查询放行完整修订链）。
- **多形态文档解析与条款级切分**：支持 HTML、DOCX、PDF（`pdfplumber` 表格提取 + `pypdf` 文本回流）及图片型通知/校历的视觉转写；自动清洗正文顶部导航与面包屑，按“章–节–条”与编号层级精准切分并处理长条款拆片边界，支持管理端一键全量重切。
- **混合检索、大文档扩展与重排**：条款级切分后由 BM25 与 pgvector 双路召回，经 RRF 融合、BGE Reranker 精排、MMR 去冗与大文档邻接扩展（保留后半段高分种子条款）；通知侧采用多切片索引（`NoticeChunk`），支持证据去重并补齐首段与校历召回；查询向量不可用时自动退回 BM25。
- **4 步规划执行 Agent 与思考分流**：自研 Planner–Executor，Planner 具备政策目录感知能力并输出经 Pydantic 严格校验的 JSON；提供 6 个正交工具、最多 4 步执行，连续非法输出或满步无有效证据时自动回退 G2。推理与生成按需分流：最终问答默认关闭思考模式（`reasoning_effort="none"`，`max_tokens=6144`）并收紧证据上下文，避免思考 Token 挤占正文预算导致截断，全程 SSE 流式输出。
- **AUTO 智能路由**：默认请求模式为 `AUTO`，由零额外 LLM 调用的确定性路由器按意图、跨文件特征、精确条款定位、多轮指代与身份槽位分流：高频单点事实、时效通知/校历与单政策条件问答走 `G2` 快路径；版本对比、流程核对、跨文件/精确条款定位及高歧义身份问题走 `G3` Agent。`G2` 零证据时自动升级 `G3` 重查一次，且升级后禁止回退重跑 `G2`，避免死循环；管理员仍可显式指定 `G0`–`G3` 做对照实验。
- **条款级引用核验与拒答**：全角/半角引用归一化并重排为连续编号，回答中的 `[n]` 可直接定位到具体政策条款或来源原文；后置校验拦截越界编号、缺失引用与过期信息，无有效证据时直接拒答。
- **四渠道真增量同步与完整管理后台**：统一 `open` / `zufe` / `xsgl` / `jwc` 四个来源渠道，支持通知认证水位线回溯、内容更新重抓、单条删除拉黑防复抓与政策/通知双向转换；后台覆盖知识库九项健康指标、文档上传/解析/全量重切、版本关系登记、BM25 热重建、同步变更明细、教务会话过期提醒、反馈核验与用户管理；学生端覆盖问答、版本对比、10 项结构化办事流程与时效通知。
- **确定性政策条件辅助核对与个人办理事项**：支持从问答回答或办事清单进入“按我的情况核对”（首批 P0 覆盖本科普通课程缓考、补考、优秀学生奖学金一/二/三等），采用 Pydantic 严格校验的受限条件树与 `Decimal` 精确学分公式（禁用大模型算条件），自动识别缺失项、政策与指南口径冲突及排除项，支持保存不可变报告快照并在「我的事项」（`/tasks`）中跟踪勾选进度；关联政策修订/废止或通知过期时自动标为 `needs_review` 并阻断新核对，由管理员在后台「核对规则」Tab 复核并发布新版。

## 系统架构

```mermaid
flowchart TB
    subgraph ingest["① 离线采集与多形态入库"]
        direction LR
        SRC["四渠道公开来源<br/>政策 / 通知 / 指南 / 校历"] --> CRAWL["真增量同步 · 水位线 · 删除拉黑"]
        CRAWL --> PARSE["清洗 · PDF 表格 / 图片 OCR<br/>章-节-条切分 · 版本关系"]
        PARSE --> EMB["智谱 Embedding · 1024 维"]
        EMB --> DB[("PostgreSQL 16 + pgvector")]
    end

    subgraph retrieve["② 版本感知混合检索"]
        direction LR
        SLOT["提问 + 年级 / 学生类别"] --> VERSION["版本与身份解析<br/>Pre-filtering"]
        VERSION --> HYBRID["BM25 + pgvector<br/>RRF 融合"]
        HYBRID --> RERANK["BGE Reranker + MMR<br/>大文档邻接扩展"]
    end

    subgraph generate["③ Agent 生成与引用核验"]
        direction LR
        AGENT["G3 Planner–Executor<br/>目录感知 · 6 工具 · 4 步上限"] --> LLM["DeepSeek 生成<br/>SSE 逐字输出"]
        LLM --> VERIFY["条款级引用核验<br/>连续编号 / 拒答 / 降级"]
    end

    subgraph client["④ 前端工作台"]
        UI["游客体验 / 智能问答 / 版本对比<br/>办事流程 / 时效通知 / 管理后台"]
    end

    DB -.-> HYBRID
    DB -.-> AGENT
    RERANK --> AGENT
    VERIFY -->|"REST + SSE"| UI
    UI -.->|"提问"| SLOT
```

上图对应四条主链路：

- **离线入库与增量同步**：四渠道采集与人工核验清单幂等入库，通知按认证水位线与内容变更做真增量同步，删除记录写入黑名单避免复抓；政策与通知分表切片存储，向量统一为 1024 维。
- **在线检索**：先按年级区间、学生类别层级与版本意图做 Pre-filtering，再执行 BM25/向量双路召回、RRF 融合、BGE 精排、MMR 去冗与大文档邻接扩展。
- **生成核验**：G3 按需调用 6 个正交工具（`search_policy`、`get_policy_clauses`、`compare_policy_versions`、`search_notices_and_calendar`、`get_process_checklist`、`ask_clarification`）；回答生成后由 Grounding 校验引用编号、条款存在性与效力状态，不满足条件时拒答。
- **前端消费**：REST 负责查询、对比与管理操作，SSE 负责 `trace → citations → token → done` 的逐字输出与 Agent 轨迹展示。

## 技术栈

| 层级 | 选型 |
| :--- | :--- |
| 后端 | Python 3.11 · FastAPI · Pydantic v2 · SQLAlchemy 2.0 async · Alembic |
| 文档与采集 | BeautifulSoup4 · `pdfplumber` · `pypdf` · `python-docx` · Pillow · Playwright（可选，教务登录会话） |
| 检索与模型 | BM25（`rank-bm25` + `jieba`）· pgvector · RRF · MMR · `BAAI/bge-reranker-v2-m3`；DeepSeek 对话与视觉转写、智谱 `embedding-3`（1024 维） |
| 前端 | Vue 3 · TypeScript · Vite · Pinia · Vue Router · Element Plus |
| 数据库 | PostgreSQL 16 + pgvector，`VECTOR(1024)` + HNSW 余弦索引（离线单测使用 `aiosqlite`） |
| 部署 | Docker Compose · Nginx（History 回退与 SSE 反代不缓冲） |
| 质量 | Ruff · pytest（412 条后端自动化用例）· `vue-tsc` 严格类型检查 |

外部模型通过统一封装接入，Embedding、Rerank 与对话生成可独立降级；评测统计仅依赖 Python 标准库，不引入 numpy/scipy 等科学计算依赖。

工程约束：

- 数据库访问统一走 SQLAlchemy 2.0 async + asyncpg，SSE 生成不阻塞事件循环。
- 认证采用 JWT + bcrypt，普通学生接口内置滑动窗口限流（默认 10 次/分钟、60 次/天）；登录用户的 Trace、引用、耗时与 Token 全部落库可回放，未登录仅可浏览 `/welcome` 内置演示。
- Rerank、Embedding 与生成模型分别提供兜底路径，单点故障不导致整条链路不可用。

## 快速开始

### Docker Compose 一键启动

```bash
cp .env.example .env          # 填写 DEEPSEEK_API_KEY、ZHIPU_API_KEY、JWT_SECRET 等
docker compose up --build -d
docker compose ps
```

> Windows PowerShell 将 `cp` 替换为 `Copy-Item`。

服务入口：

| 服务 | 地址 |
| :--- | :--- |
| 前端工作台 | <http://localhost:8080> |
| API 文档 | <http://localhost:8000/docs> |
| 健康检查 | <http://localhost:8000/api/v1/health> |

> `.env` 中的模型密钥与 `JWT_SECRET` 必须替换为真实值；Docker 编排默认以生产模式启动并校验占位配置。

### 本地开发最小启动

```bash
# 1. 启动数据库
docker compose up -d db

# 2. 启动后端（新终端）
cd backend
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
alembic upgrade head
python -m app.cli seed-admin
python -m app.cli seed-policy-rules --activate
uvicorn app.main:app --reload --port 8000

# 3. 启动前端（新终端）
cd frontend
npm install
npm run dev
```

访问 <http://localhost:5173>（未登录自动进入 `/welcome` 免登录交互演示页）。首次启动后数据库为空，需按 [docs/OPERATIONS.md](docs/OPERATIONS.md) 完成采集、人工复核、幂等入库与批量向量化；采集参数、离线评测、人工复核与日常运维命令均在该手册中展开。

Windows Git Bash 使用 `source .venv/Scripts/activate`，macOS / Linux 使用 `source .venv/bin/activate`。

## 项目目录结构

```text
.
├── backend/
│   ├── app/                 # FastAPI 路由、服务层（检索/Agent/核验/入库/管理）、模型与 CLI
│   ├── alembic/             # 数据库迁移脚本
│   └── tests/               # 离线回归、API、切片、版本隔离、条件核对与同步测试（412 条用例）
├── frontend/
│   └── src/                 # 游客页、问答、版本对比、流程、我的事项、通知与管理后台
├── eval/                    # 54 题种子集、15 题条件核对边界集、指标、评测与对照脚本
├── scripts/                 # 四渠道采集、入库与流程清单抽取
├── docs/                    # SPEC.md（规格）与 OPERATIONS.md（运维）
├── docker-compose.yml       # db + backend + frontend 全栈编排
└── .env.example             # 环境变量模板
```

`data/` 保存原始文件、核验清单与日志，默认不提交 Git；`eval/results/` 保存每次评测的指标表、统计结果与逐题预测。

## 评测体系与实测结果

系统使用同一套 54 题真实种子集（6 类题型 × 9 题）对比各环节收益，其中 `dev_seed.jsonl` 24 题用于调试，`test_seed.jsonl` 30 题（可回答 25 / 不可回答 5）用于固定测试。

| 编号 | 链路 | 验证目标 |
| :--- | :--- | :--- |
| `G0` | 仅 LLM 生成 | 无检索基线 |
| `G1` | 纯向量检索 | 单路召回基线 |
| `G2` | 版本过滤 + BM25/pgvector + RRF + Rerank + MMR + 通知 + 引用校验 | 完整 RAG 链路 |
| `G3` | G2 + Planner–Executor Agent | 多步工具调用收益 |
| `AUTO` | 确定性路由（G2/G3） | 高频简单走 G2、复杂定位走 G3 的自动分流 |

三组消融分别关闭单一能力：**A1** 在 G2 上关闭通知通道，**A2** 在 G2 上关闭版本 Pre-filtering，**A3** 在 G3 上关闭后置引用校验。

### 固定测试集实测结果（`test_seed.jsonl`，30 题，2026-12-06）

| 模式 | 完全正确率 | Recall@5 | MRR@10 | 引用准确率 | 无效引用率 | 旧版误用率 | 版本冲突正确率 | 通知命中率 | 平均时延(ms) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `G0` | 6.7% | 0.0% | 0.000 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 1609 |
| `G1` | 66.7% | 64.0% | 0.593 | 33.3% | 0.0% | 20.0% | 80.0% | 0.0% | 2108 |
| **`G2`** | **93.3%** | **100.0%** | **0.960** | **68.0%** | **0.0%** | **0.0%** | **100.0%** | **100.0%** | **2665** |
| `G3` | 83.3% | 96.0% | 0.853 | **72.0%** | **0.0%** | **0.0%** | **100.0%** | 80.0% | 5926 |
| `AUTO` | 86.7% | 100.0% | 0.933 | **73.0%** | **0.0%** | **0.0%** | **100.0%** | **100.0%** | 4130 |
| `A1`（关通知） | 66.7% | 64.0% | 0.620 | 43.3% | 0.0% | 0.0% | 100.0% | 0.0% | 1760 |
| `A2`（关版本过滤） | 93.3% | 96.0% | 0.920 | 55.5% | 0.0% | **60.0%** | **40.0%** | 100.0% | 2764 |
| `A3`（关引用校验） | 83.3% | 92.0% | 0.840 | 68.3% | **3.3%** | 0.0% | 100.0% | 80.0% | 5863 |

- **显著性**：McNemar 精确检验显示，G2 相对 G0（p<0.0001）、G1（p=0.0215）与 A1（p=0.0215）均达到统计学显著。
- **消融结论**：关闭通知通道（A1）导致正确率下降 26.6 个百分点；关闭版本过滤（A2）导致旧版误用率从 `0.0%` 升至 `60.0%`、版本冲突正确率从 `100.0%` 跌至 `40.0%`；关闭后置引用校验（A3）导致无效引用率从 `0.0%` 升至 `3.3%`。
- **AUTO 路由**：线上请求默认 `AUTO`，由确定性路由器零额外 LLM 延迟分流——高频单点事实、时效通知/校历与单政策条件问答走 `G2` 快路径（固定集 93.3% 完全正确率、2.67s 平均时延），版本对比、流程核对、跨文件/精确条款定位、多轮指代与身份高歧义问题走 `G3`（最高引用准确率 72.0%）；`G2` 零证据时自动升级 `G3` 重查一次，`G3` 仍无证据则复用首次 `G2` 结果，避免 `G2 → G3 → G2` 死循环。
- **AUTO 评测**：`--modes AUTO` 可直接评测该策略；`summary_table.md` 会额外输出目标/实际 `G2`、`G3` 占比与升级次数，并与完全正确率、引用准确率、平均时延、平均 Token 同表对比。

每次评测产出 `summary_table.md`、`stats_tests.json`（含 Bootstrap 95% 置信区间）、`human_review_sample.csv`（40% 分层抽样，配合 Cohen's kappa 复核）与 `predictions.jsonl`（支持断点续跑）。运行方式见 [docs/OPERATIONS.md](docs/OPERATIONS.md)。

## 文档索引

| 文档 | 内容 |
| :--- | :--- |
| [docs/SPEC.md](docs/SPEC.md) | 单一事实来源：系统边界、数据库 Schema、检索与引用规格、Agent 约束、接口契约、评测设计 |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | 本地启动、Docker 部署、语料采集与复核、入库与向量化、接口调试、评测、人工复核与验收命令 |
| [`docker-compose.yml`](docker-compose.yml) | 数据库、后端与前端全栈编排 |
| [.env.example](.env.example) | 数据库、模型、认证与前端跨域环境变量模板 |
| [eval/dataset/](eval/dataset/) | 54 题开发/测试种子集与评测数据格式示例 |
| [frontend/.env.example](frontend/.env.example) | 前后端分离部署时的前端 API 前缀模板 |

> 使用边界：自由问答仅用于政策查询与辅助理解，不自行推定个人资格，流程缺失字段不允许模型猜测补全；独立条件核对模块仅在学生主动确认并填写条件后对公开可计算条件逐项辅助核对并绑定原文依据，结果不代表学校最终审批；教务内网通知仅通过管理员本机人工登录授权会话（可选 Playwright 依赖）抓取，不绕过认证或存储明文密码。
