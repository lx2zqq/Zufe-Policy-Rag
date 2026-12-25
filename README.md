# 浙江财经大学学生政策问答系统

面向高校学生政策场景的版本感知 RAG 问答系统。系统将正式政策、通知与校历统一入库，通过版本与身份过滤、混合检索、多步 Agent 与条款级引用核验，输出可逐条追溯原文的答案，并在证据不足时明确拒答。仅用于政策查询与辅助理解，不替代学校有关部门的正式解释。

> **免登录体验**：未登录访问根路径进入 `/welcome` 免登录交互演示页（内置典型政策问答演示，不消耗后端模型额度）；登录后可使用完整问答并保存会话与 Agent 轨迹。

## 核心特性

围绕“**政策是否仍然有效、依据出自哪一条、没有依据时怎么办**”三个核心问题设计（细粒度阈值、字段约束与降级规则见 [docs/SPEC.md](docs/SPEC.md)）：

- **版本与身份感知检索**：解析适用年级（支持 `YYYY-` / `YYYY+` 区间重叠）、学生类别层级（如“研究生”覆盖硕/博并与继续教育隔离）与版本意图；对现行、废止、待核验文档执行 Pre-filtering 隔离，单版本查询不混入无关旧版，对比/沿革查询放行完整修订链。
- **混合检索与条款级引用核验**：支持 HTML / DOCX / PDF 表格与图片型校历解析，按“章–节–条”语义切分；通过 BM25 + pgvector 双路召回、RRF 融合、BGE Reranker 精排与 MMR 去冗检索政策条款，通知通道独立多切片索引并支持受控往期归档回退与可选官网兜底（离线评测强制关闭）。回答中的 `[n]` 经后置核验与重排，越界引用会被拦截，无有效证据时明确拒答。
- **规划执行 Agent 与 AUTO 智能路由**：自研 Planner–Executor（上限 **6 步**、**7 个正交工具**，输出经 Pydantic 严格校验），具备目录感知与失败自动回退 `G2` 能力，全程 SSE 流式输出（支持断线续传与主动停止）。默认 `AUTO` 模式由零额外 LLM 成本的确定性路由器分流：高频单点、通知与单政策问答走 `G2` 快路径，版本对比、流程核对与跨文件定位走 `G3` Agent；`G2` 零证据时自动升级 `G3` 一次且禁止回环，管理员可显式指定 `G0`–`G3` 做对照演示。
- **确定性政策条件核对与治理闭环**：面向 **8 个核心场景**（缓考、补考、优秀学生奖学金、转专业、休学、复学、违纪申诉、勤工助学，含本/研分支），采用受限条件树与 `Decimal` 精确学分公式辅助核对并绑定原文依据（不依赖大模型计算条件），支持报告快照与「我的事项」（`/tasks`）进度跟踪；后台统一管理 `open` / `zufe` / `xsgl` / `jwc` 四渠道真增量同步、学年归档与长期保留解耦、政策/通知互转及 **11 项**结构化办事流程（含 Chrome/Edge 登录助手扩展 `browser-extension/zufe-auth-helper`）。

## 系统架构

```mermaid
flowchart TB
    subgraph ingest["① 离线采集与多形态入库"]
        direction LR
        SRC["四渠道公开来源<br/>政策 / 通知 / 校历"] --> CRAWL["真增量同步 · 水位线 · 删除拉黑"]
        CRAWL --> PARSE["清洗 · PDF 表格 / 图片 OCR<br/>章-节-条切分 · 版本关系"]
        PARSE --> EMB["智谱 Embedding · 1024 维"]
        EMB --> DB[("PostgreSQL 16 + pgvector")]
    end

    subgraph retrieve["② 版本感知混合检索"]
        direction LR
        SLOT["提问 + 年级 / 学生类别"] --> VERSION["版本与身份解析<br/>Pre-filtering"]
        VERSION --> HYBRID["BM25 + pgvector<br/>RRF 融合"]
        HYBRID --> RERANK["BGE Reranker + MMR<br/>大文档扩展 / 受控归档回退 / 附件透传"]
    end

    subgraph generate["③ Agent 生成与引用核验"]
        direction LR
        AGENT["G3 Planner–Executor<br/>目录感知 · 7 工具 · 6 步上限"] --> LLM["DeepSeek 生成<br/>SSE 逐字输出"]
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
- **生成核验**：G3 按需调用 7 个正交工具（`search_policy`、`get_policy_clauses`、`compare_policy_versions`、`search_notices_and_calendar`、`get_process_checklist`、`ask_clarification`，以及按需开启的 `search_official_web` 官网实时检索兜底）；回答生成后由 Grounding 校验引用编号、条款存在性与效力状态，不满足条件时拒答。
- **前端消费**：REST 负责查询、对比与管理操作，SSE 负责 `trace → citations → token → done` 的逐字输出与 Agent 轨迹展示。

## 技术栈

| 层级 | 选型 |
| :--- | :--- |
| 后端 | Python 3.11 · FastAPI · Pydantic v2 · SQLAlchemy 2.0 async · Alembic |
| 文档与采集 | BeautifulSoup4 · `pdfplumber` · `pypdf` · `python-docx` · Pillow · Playwright（可选，教务登录会话） |
| 检索与模型 | BM25（`rank-bm25` + `jieba`）· pgvector · RRF · MMR · `BAAI/bge-reranker-v2-m3`；DeepSeek 对话与视觉转写、智谱 `embedding-3`（1024 维） |
| 前端 | Vue 3 · TypeScript · Vite · Pinia · Vue Router · Element Plus |
| 数据库 | PostgreSQL 16 + pgvector（17 张表，Alembic `0001`–`0014`），`VECTOR(1024)` + HNSW 余弦索引（离线单测使用 `aiosqlite`） |
| 部署 | Docker Compose · Nginx（History 回退与 SSE 反代不缓冲） |
| 质量 | Ruff · pytest（773 条后端自动化用例 / 50 个测试文件，实测覆盖率 **79.06%**）· `vue-tsc` · GitHub Actions 离线 CI |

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
├── .github/workflows/ci.yml # GitHub Actions 离线 CI（后端 lint/单测/覆盖率 + 前端构建）
├── backend/
│   ├── app/                 # FastAPI 路由、服务层（检索/Agent/核验/入库/管理）、模型与 CLI
│   ├── alembic/             # 数据库迁移脚本（17 张表，0001–0014）
│   └── tests/               # 离线回归、API、切片、安全隔离、条件核对与同步测试（773 条用例 / 50 文件）
├── browser-extension/
│   └── zufe-auth-helper/    # Chrome/Edge 教务处登录助手扩展（Manifest V3，免构建一键同步会话）
├── frontend/
│   └── src/                 # 游客页、问答、版本对比、流程、我的事项、通知与管理后台
├── eval/                    # 114 题双基准集（24 调试 + 30 核心回归 + 60 独立盲测，均绑定业务键）、35 题条件核对边界集、异构裁判/纯规则双轨评测与诊断脚本
├── scripts/                 # 四渠道采集、入库、流程清单抽取与轻量并发压测脚本（load_test.py）
├── docs/                    # SPEC.md（规格）与 OPERATIONS.md（运维）
├── docker-compose.yml       # db + backend + frontend 全栈编排
└── .env.example             # 环境变量模板
```

`data/` 与 `eval/results/` 分别存放本地语料日志与评测产物，不纳入版本控制。

## 测试与质量门禁

```powershell
# 后端代码规范 + 全量离线测试与覆盖率（773 条用例 / 50 文件，总体覆盖率 79.06%）
.\backend\.venv\Scripts\Activate.ps1
ruff check backend scripts eval
Push-Location backend; pytest --cov=app --cov-report=term-missing; Pop-Location

# 前端类型检查与生产构建
Push-Location frontend; npm run type-check; npm run build; Pop-Location
```

- **本地并发压测实测（2026-12-25，Docker Compose 单机）**：`read_mix` 在 5 / 10 / 20 并发（每档 100 请求）下保持 **100.0%** 成功率与 **330.84–398.39 RPS**（P95 `19.64–134.17 ms`）；`qa_sync`（`AUTO` 模式，每档 10 请求）从 2 并发升至 5 并发时成功率均为 **100.0%**，吞吐由 **0.40 RPS** 升至 **0.90 RPS**，P95 仅由 `5430.75 ms` 增至 `5629.68 ms`（延迟主要来自外部 LLM I/O，后端异步调度无明显阻塞）。完整分档表见 [docs/OPERATIONS.md](docs/OPERATIONS.md) 第 13.2 节。

> 模块级覆盖率明细、人工复核明细及源码归档导出命令见 [docs/OPERATIONS.md](docs/OPERATIONS.md)。

## 评测体系与实测结果

问答评测采用“30 题核心回归 + 60 题独立盲测”双基准，共 **114 题**（另附 **35 条**条件核对规则引擎边界用例）：

- `dev_seed.jsonl`（**24 题**）：开发调试集；
- `test_seed.jsonl`（**30 题**，6 类 × 5 题，可回答 25 / 不可回答 5）：**核心回归集**（`regression_20261224`），用于回归测试与消融对照；
- `holdout_v1.jsonl`（**60 题**，6 类 × 10 题，可回答 50 / 不可回答 10，含 7 题近义干扰不可回答题，全量 `user_slots.grade=null`）：**独立盲测集**（`holdout_v1_20261224`），校验冻结后一次性评测，不基于盲测结果反向调参。

| 编号 | 链路 | 验证目标 |
| :--- | :--- | :--- |
| `G0` | 仅 LLM 生成 | 无检索基线 |
| `G1` | 纯向量检索 | 单路召回基线 |
| `G2` | 版本过滤 + BM25/pgvector + RRF + Rerank + MMR + 通知 + 引用校验 | 完整 RAG 链路 |
| `G3` | G2 + Planner–Executor Agent | 多步工具调用收益 |
| `AUTO` | 确定性路由（G2/G3） | 高频简单走 G2、复杂定位走 G3 的自动分流 |

三组消融分别关闭单一能力：**A1** 在 G2 上关闭通知通道，**A2** 在 G2 上关闭版本 Pre-filtering，**A3** 在 G3 上关闭后置引用校验。

> **实验条件**：两套基准均基于提交 `02c882e` 离线隔离运行（`official_web_search_enabled=false`、`notice_sync_enabled=false`），采用异构 72B 裁判 `Qwen/Qwen2.5-72B-Instruct` 与纯规则正确率双口径对照；`chat=deepseek-flash`、`embedding=embedding-3`、`rerank=BAAI/bge-reranker-v2-m3`（`rerank_fallback=0`、`errors=0`、`judge_fail=0`）。语料规模：有效政策 `111 / 122`、政策切片 `2,454`（未向量化 `0`）、通知快照 `92`（有效 `52` / 归档 `40`）、通知切片 `693`（未向量化 `0`），Alembic `0013_notice_keep_forever`；数据集均通过 `validate_dataset.py` 校验（0 错误 0 警告）。

### 核心回归集实测结果（`test_seed.jsonl`，30 题，`regression_20261224`）

| 模式 | 异构Judge正确率 | 纯规则正确率 | Recall@5 | MRR@10 | 引用准确率 | 无效引用率 | 旧版误用率 | 版本冲突正确率 | 通知命中率 | 过期误用率 | 拒答正确率 | 平均时延(ms) | 平均Token |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `G0` | 13.3% | 10.0% | 0.0% | 0.000 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 20.0% | 1575 | 286 |
| `G1` | 66.7% | 70.0% | 64.0% | 0.600 | 35.7% | 0.0% | 60.0% | 40.0% | 0.0% | 0.0% | 100.0% | 2540 | 3038 |
| **`G2`** | **96.7%** | **100.0%** | **100.0%** | 0.888 | 66.5% | **0.0%** | **0.0%** | **100.0%** | **100.0%** | **0.0%** | **100.0%** | **3179** | **3144** |
| **`G3`** | **96.7%** | **100.0%** | **100.0%** | **0.910** | **73.1%** | **0.0%** | **0.0%** | 80.0% | **100.0%** | **0.0%** | **100.0%** | 6194 | 16628 |
| **`AUTO`** | **96.7%** | **100.0%** | **100.0%** | 0.890 | 64.5% | **0.0%** | **0.0%** | **100.0%** | **100.0%** | **0.0%** | **100.0%** | **4060** | **8286** |
| `A1`（关通知） | 70.0% | 70.0% | 64.0% | 0.620 | 42.0% | 0.0% | 0.0% | 100.0% | 0.0% | 0.0% | 100.0% | 2621 | 2277 |
| `A2`（关版本过滤） | 93.3% | 100.0% | 96.0% | 0.852 | 66.7% | 0.0% | **20.0%** | 80.0% | 100.0% | 0.0% | 100.0% | 2773 | 3039 |
| `A3`（关引用校验） | 93.3% | 100.0% | 100.0% | 0.910 | 75.7% | 0.0% | 0.0% | 100.0% | 100.0% | 0.0% | 100.0% | 6096 | 16623 |

- **显著性**：McNemar 精确检验显示，`G2` 相对 `G0`（`0/25`, `p<0.0001`）、`G1`（`0/9`, `p=0.0039`）与 `A1`（`8/0`, `p=0.0078`）均达到统计学显著。
- **双轨一致性**：`G2 / G3 / AUTO` 的规则与异构裁判一致率均为 **96.7%**，消融组 `A2 / A3`（`93.3%`）均低于主模式；全部主模式保持 `0.0%` 过期信息误用率与 `0.0%` 无效引用率。
- **AUTO 路由**：目标/实际分布均为 `G2` `24 (80.0%)` / `G3` `6 (20.0%)`（触发 4 次零证据/稀疏升级）；在保持 **96.7%** Judge / **100.0%** 纯规则正确率的同时，平均时延较 `G3` 降低 **34.5%**（`4060 vs 6194 ms`），平均 Token 消耗降低 **50.2%**（`8,286 vs 16,628`）。

### 独立盲测集实测结果（`holdout_v1.jsonl`，60 题首次零调参，`holdout_v1_20261224`）

| 模式 | 异构Judge正确率 | 纯规则正确率 | Recall@5 | MRR@10 | 引用准确率 | 无效引用率 | 旧版误用率 | 版本冲突正确率 | 通知命中率 | 过期误用率 | 拒答正确率 | 平均时延(ms) | 平均Token |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `G0` | 16.7% | 8.3% | 0.0% | 0.000 | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 10.0% | 2219 | 357 |
| `G1` | 71.7% | 76.7% | 74.0% | 0.680 | 38.1% | 0.0% | 30.0% | 40.0% | 0.0% | 0.0% | 100.0% | 3071 | 3378 |
| **`G2`** | 83.3% | 85.0% | 87.0% | 0.801 | 56.6% | **0.0%** | **0.0%** | 50.0% | **100.0%** | 1.7% | 90.0% | **2935** | **3353** |
| **`G3`** | **91.7%** | 88.3% | 91.0% | **0.887** | **76.0%** | **0.0%** | 10.0% | **80.0%** | **100.0%** | 1.7% | 70.0% | 6448 | 20655 |
| **`AUTO`** | **88.3%** | **90.0%** | **93.0%** | 0.867 | 65.1% | **0.0%** | **0.0%** | 70.0% | **100.0%** | 1.7% | 90.0% | **4134** | **9913** |
| `A1`（关通知） | 65.0% | 66.7% | 61.0% | 0.590 | 44.2% | 0.0% | 0.0% | 50.0% | 0.0% | 0.0% | 100.0% | 2049 | 2261 |
| `A2`（关版本过滤） | 91.7% | 93.3% | 95.0% | 0.865 | 62.9% | 0.0% | **30.0%** | 70.0% | 100.0% | 0.0% | 90.0% | 2803 | 3545 |
| `A3`（关引用校验） | 91.7% | 90.0% | 93.0% | 0.900 | 77.5% | **1.7%** | 0.0% | 80.0% | 100.0% | 1.7% | 80.0% | 6488 | 20659 |

**六类题型分类正确率（异构 Judge，每类 10 题）**

| 模式 | 事实题 | 条件题 | 流程题 | 版本冲突题 | 时效通知题 | 不可回答题 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `G0` | 10.0% | 0.0% | 0.0% | 0.0% | 0.0% | 90.0% |
| `G1` | 100.0% | 100.0% | 70.0% | 60.0% | 0.0% | 100.0% |
| `G2` | 100.0% | 80.0% | 90.0% | 50.0% | 90.0% | 90.0% |
| `G3` | 90.0% | 90.0% | 90.0% | **90.0%** | **100.0%** | 90.0% |
| `AUTO` | 100.0% | 100.0% | 90.0% | 70.0% | 90.0% | 80.0% |
| `A1` | 100.0% | 80.0% | 70.0% | 50.0% | 0.0% | 90.0% |
| `A2` | 100.0% | 90.0% | 100.0% | 100.0% | 80.0% | 80.0% |
| `A3` | 90.0% | 100.0% | 100.0% | 80.0% | 100.0% | 80.0% |

- **回归集与盲测集差异**：核心回归集正确率（`G2 / G3 / AUTO` 均为 `96.7%`）高于独立盲测集（`83.3%–91.7%`），体现了种子集迭代调参的拟合差异，真实泛化表现以未调参的 `holdout_v1` 为准。
- **版本过滤作用（`A2` 消融）**：关闭版本过滤（`A2`）虽因放行历史片段拉高了表观答对率（`91.7%` Judge / `93.3%` 纯规则），但**旧版本误用率由 `0.0%` 升至 `30.0%`**，说明版本 Pre-filtering 主要用于拦截已废止条款的误引。
- **`G2` vs `G3` 与 `AUTO` 权衡**：60 题盲测全集上 `G2` 与 `G3` 总体正确率差异未达统计学显著（McNemar `2/7, p=0.1797`），单文档事实/条件题 `G2` 已较充分；`G3` 的主要提升集中在**跨家族版本冲突题（`90.0% vs 50.0%`）**与**引用准确率（`76.0% vs 56.6%`）**。`AUTO` 路由在精度与成本间折中（`88.3%` Judge / `90.0%` 纯规则，`0.0%` 旧版误用与 `0.0%` 无效引用），较 `G3` 节省 **52.0%** 平均 Token（`9,913 vs 20,655`）、降低 **35.9%** 平均时延（`4134 vs 6448 ms`）。
- **其他消融结果**：`A1` 关通知显著退化（`83.3% -> 65.0%`，McNemar `13/2, p=0.0074`）；`A3` 关引用校验出现 `1.7%` 无效引用（开启校验的 `G2 / G3 / AUTO` 均为 `0.0%`）。
- **人工复核一致性（Cohen's kappa）**：对独立盲测集 40% 分层抽样（`N=192`，8 模式 × 24 题，跳过 `0`）人工复核，异构 72B 裁判 `auto_label` 的观察一致率为 **91.7%**（`0.917`）、**Cohen's kappa = `0.797`**（期望一致率 `0.590`，Landis & Koch 高度一致）；纯规则 `rule_label` 的观察一致率为 **88.0%**（`0.880`）、**Cohen's kappa = `0.709`**（期望一致率 `0.589`，高度一致），异构裁判与人工判断更接近。完整明细见 [docs/OPERATIONS.md](docs/OPERATIONS.md) 第 10.4 节。
- **标注勘误与评测局限**：`holdout_055`（“英语四六级报名费”）原标为不可回答，事后核实 `通知#128`（《浙江财经大学教务指南（2026）》第 22–23 切片）实含“CET 报名考试费的收费标准为 30 元/人”，`G2 / G3 / AUTO` 作答 30 元/人有原文依据；按盲测冻结要求原样保留未重跑。此外，单轮离线评测未覆盖 `ask_clarification` 多轮追问，`G3` 在近义干扰不可回答题上的拒答率偏低（`70.0%`，`G2 / AUTO` 为 `90.0%`）。

### 条件核对规则引擎回归验证

政策条件辅助核对模块基于 Pydantic 条件树与 `Decimal` 公式实现，不调用大模型计算条件。`eval/dataset/assistance_cases.jsonl` 收录 **35 条**边界用例（覆盖 8 个场景、学分下限闭区间、口径冲突识别与非法输入 `HTTP 422`），离线通过率为 **35/35（100.0%，平均耗时 0.607 ms）**。

每次评测产出 `summary_table.md`、`stats_tests.json`（含实验元信息与 Bootstrap 95% 置信区间）、`error_analysis.md`（自动汇总非“完全正确”及规则/Judge 分歧样本）、`human_review_sample.csv`（40% 分层抽样，同时导出 `rule_label` 与 `judge_label`，配合 `eval/calc_kappa.py` 计算 Cohen's kappa）与 `predictions.jsonl`（支持断点续跑与业务键动态映射防漂移）。运行方式见 [docs/OPERATIONS.md](docs/OPERATIONS.md)。

## 文档索引

| 文档 | 内容 |
| :--- | :--- |
| [docs/SPEC.md](docs/SPEC.md) | 单一事实来源：系统边界、数据库 Schema、检索与引用规格、Agent 约束、接口契约、评测设计 |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | 本地启动、Docker 部署、语料采集与复核、入库与向量化、接口调试、评测、人工复核与验收命令 |
| [browser-extension/zufe-auth-helper/README.md](browser-extension/zufe-auth-helper/README.md) | Chrome/Edge 教务处登录助手扩展（Manifest V3）安装、使用与安全说明 |
| [`docker-compose.yml`](docker-compose.yml) | 数据库、后端与前端全栈编排 |
| [.env.example](.env.example) | 数据库、模型、认证与前端跨域环境变量模板 |
| [eval/dataset/](eval/dataset/) | 114 题双基准问答评测集（`dev_seed` 24 + `test_seed` 30 + `holdout_v1` 60）与 35 题条件核对边界集 |
| [frontend/.env.example](frontend/.env.example) | 前后端分离部署时的前端 API 前缀模板 |

> 使用边界：自由问答仅用于政策查询与辅助理解，不自行推定个人资格，流程缺失字段不允许模型猜测补全；独立条件核对模块仅在学生主动确认并填写条件后对公开可计算条件逐项辅助核对并绑定原文依据，结果不代表学校最终审批；教务内网通知仅通过管理员本机人工登录授权会话（可选 Playwright 依赖）抓取，不绕过认证或存储明文密码。
