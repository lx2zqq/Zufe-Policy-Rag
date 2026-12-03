# 浙江财经大学学生政策问答系统

面向高校学生政策场景的版本感知 RAG 问答系统。系统将正式政策、时效通知、办事指南与校历统一入库，通过混合检索、版本解析与多步 Agent，输出可逐条追溯原文的答案，并在证据不足时明确拒答。仅用于政策查询与辅助理解，不替代学校有关部门的正式解释。

![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)
![Vue 3](https://img.shields.io/badge/Vue-3-4FC08D?logo=vuedotjs&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-5.7-3178C6?logo=typescript&logoColor=white)
![PostgreSQL + pgvector](https://img.shields.io/badge/PostgreSQL-16_%2B_pgvector-4169E1?logo=postgresql&logoColor=white)
![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

## 核心特性

围绕“政策是否仍然有效、依据出自哪一条、没有依据时怎么办”三个问题设计：

- **版本感知检索**：解析适用年级、学生类别与版本意图，对现行、废止、待核验文档做隔离过滤；修订链进入检索上下文，旧版误用可被识别并解释。
- **混合检索与重排**：条款级切分后由 BM25 与 pgvector 双路召回，经 RRF 融合、BGE Reranker 精排与 MMR 去冗；查询向量不可用时自动退回 BM25。
- **4 步规划执行 Agent**：自研 Planner–Executor，Planner 输出严格 JSON 并由 Pydantic 校验；6 个正交工具、最多 4 步，连续非法输出或满步无有效证据时自动回退 G2，全程 SSE 流式输出。
- **条款级引用核验与拒答**：回答中的 `[n]` 可定位到具体政策条款；后置校验拦截越界编号、缺失引用与过期信息，无有效证据时直接拒答，不生成无依据文本。
- **通知/校历时效隔离与办事清单**：通知、指南与校历使用独立快照通道，按发布日期、抓取时间与过期状态过滤；10 项办事流程结构化抽取，缺失字段统一标注“未在公开材料中找到”。
- **完整管理后台**：知识库九项健康指标、文档上传/解析/入库、版本关系登记、BM25 热重建、通知刷新与增量同步、教务会话过期提醒、反馈核验；学生端覆盖问答、版本对比、办事流程与时效通知。

## 系统架构

```mermaid
flowchart TB
    subgraph ingest["① 离线采集与入库"]
        direction LR
        SRC["公开来源白名单<br/>政策 / 通知 / 指南 / 校历"] --> CRAWL["采集与人工核验清单"]
        CRAWL --> PARSE["解析 · 章-节-条切分 · 版本关系"]
        PARSE --> EMB["智谱 Embedding · 1024 维"]
        EMB --> DB[("PostgreSQL 16 + pgvector")]
    end

    subgraph retrieve["② 混合检索与版本解析"]
        direction LR
        SLOT["提问 + 年级 / 学生类别"] --> VERSION["版本意图解析<br/>Pre-filtering"]
        VERSION --> HYBRID["BM25 + pgvector<br/>RRF 融合"]
        HYBRID --> RERANK["BGE Reranker + MMR"]
    end

    subgraph generate["③ Agent 生成与引用核验"]
        direction LR
        AGENT["G3 Planner–Executor<br/>6 工具 · 4 步上限"] --> LLM["DeepSeek 生成<br/>SSE 逐字输出"]
        LLM --> VERIFY["条款级引用核验<br/>拒答 / 降级"]
    end

    subgraph client["④ 前端工作台"]
        UI["智能问答 / 版本对比 / 办事流程<br/>时效通知 / 管理后台"]
    end

    DB -.-> HYBRID
    DB -.-> AGENT
    RERANK --> AGENT
    VERIFY -->|"REST + SSE"| UI
    UI -.->|"提问"| SLOT
```

上图对应四条主链路：

- **离线入库**：白名单采集生成核验清单，人工确认文号、效力与适用年级后幂等入库；通知与政策分表存储，向量统一为 1024 维。
- **在线检索**：先按年级、学生类别与版本意图做 Pre-filtering，再执行 BM25/向量双路召回、RRF 融合、BGE 精排与 MMR 去冗。
- **生成核验**：G3 按需调用 6 个工具；回答生成后由 Grounding 校验引用编号、条款存在性与效力状态，不满足条件时拒答。
- **前端消费**：REST 负责查询与详情，SSE 负责 `trace → citations → token → done` 的逐字输出与 Agent 轨迹展示。

## 技术栈

| 层级 | 选型 |
| :--- | :--- |
| 后端 | Python 3.11 · FastAPI · Pydantic v2 · SQLAlchemy 2.0 async · Alembic |
| 检索与模型 | BM25 · pgvector · RRF · MMR · bge-reranker-v2-m3；DeepSeek 对话、智谱 Embedding（1024 维） |
| 前端 | Vue 3 · TypeScript · Vite · Pinia · Vue Router · Element Plus |
| 数据库 | PostgreSQL 16 + pgvector，`VECTOR(1024)` + HNSW 余弦索引 |
| 部署 | Docker Compose · Nginx（History 回退与 SSE 反代不缓冲） |
| 质量 | Ruff · pytest · vue-tsc（严格类型检查） |

外部模型通过统一封装接入，Embedding、Rerank 与对话生成可独立降级；评测统计仅依赖 Python 标准库，不引入 numpy/scipy 等科学计算依赖。

工程约束：

- 数据库访问统一走 SQLAlchemy 2.0 async + asyncpg，SSE 生成不阻塞事件循环。
- 登录用户的 Trace、引用、耗时与 Token 全部落库，历史会话可完整回放；游客问答不落库。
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
uvicorn app.main:app --reload --port 8000

# 3. 启动前端（新终端）
cd frontend
npm install
npm run dev
```

访问 <http://localhost:5173>。首次启动后数据库为空，需按 [`docs/OPERATIONS.md`](docs/OPERATIONS.md) 完成采集、人工复核、幂等入库与批量向量化；采集参数、离线评测、人工复核与日常运维命令均在该手册中展开。

Windows Git Bash 使用 `source .venv/Scripts/activate`，macOS / Linux 使用 `source .venv/bin/activate`。

## 项目目录结构

```text
.
├── backend/
│   ├── app/                 # FastAPI 路由、服务层、模型、Schema 与 CLI
│   └── tests/               # 离线回归、API 与评测测试
├── frontend/
│   └── src/                 # 问答、版本对比、流程、通知与管理后台
├── eval/                    # 54 题种子集、指标、评测与 kappa 脚本
├── scripts/                 # 白名单采集、入库与流程清单抽取
├── docs/                    # SPEC.md（规格）与 OPERATIONS.md（运维）
├── docker-compose.yml       # db + backend + frontend 全栈编排
└── .env.example             # 环境变量模板
```

`data/` 保存原始文件、核验清单与日志，默认不提交 Git；`eval/results/` 保存每次评测的指标表、统计结果与逐题预测。

## 评测体系概览

系统使用同一套 54 题真实种子集（6 类题型 × 9 题）对比各环节收益，其中 `dev_seed.jsonl` 24 题用于调试，`test_seed.jsonl` 30 题用于固定测试。

| 编号 | 链路 | 验证目标 |
| :--- | :--- | :--- |
| `G0` | 仅 LLM 生成 | 无检索基线 |
| `G1` | 纯向量检索 | 单路召回基线 |
| `G2` | 版本过滤 + BM25/pgvector + RRF + Rerank + MMR + 通知 + 引用校验 | 完整 RAG 链路 |
| `G3` | G2 + Planner–Executor Agent | 多步工具调用收益 |

题型覆盖事实、条件、流程、版本冲突、时效通知与不可回答六类，版本题与通知题直接绑定真实废止链和快照日期。

每次评测产出四类文件：

- `summary_table.md`：G0–G3 + A1/A2/A3 指标总表与 McNemar 显著性表；
- `stats_tests.json`：完整指标、配对检验与 Recall/MRR Bootstrap 95% 置信区间；
- `human_review_sample.csv`：分层抽样 40% 供人工复核；
- `predictions.jsonl`：逐题预测缓存，支持断点续跑与复现。

三组消融分别关闭单一能力：**A1** 在 G2 上关闭通知通道，**A2** 在 G2 上关闭版本 Pre-filtering，**A3** 在 G3 上关闭后置引用校验。指标覆盖 Recall@k、MRR、引用准确率/覆盖率、旧版误用率、拒答/误答率、时延与 Token；统计输出包含配对 McNemar 精确检验与 Bootstrap 95% 置信区间，人工复核使用 Cohen's kappa。运行方式、参数与复核流程见 [`docs/OPERATIONS.md`](docs/OPERATIONS.md)。

## 文档索引

| 文档 | 内容 |
| :--- | :--- |
| [`docs/SPEC.md`](docs/SPEC.md) | 单一事实来源：系统边界、数据库 Schema、检索与引用规格、Agent 约束、接口契约、评测设计 |
| [`docs/OPERATIONS.md`](docs/OPERATIONS.md) | 本地启动、Docker 部署、语料采集与复核、入库与向量化、接口调试、评测、人工复核与验收命令 |
| [`docker-compose.yml`](docker-compose.yml) | 数据库、后端与前端全栈编排 |
| [`.env.example`](.env.example) | 数据库、模型、认证与前端跨域环境变量模板 |
| [`eval/dataset/`](eval/dataset/) | 54 题开发/测试种子集与评测数据格式示例 |
| [`frontend/.env.example`](frontend/.env.example) | 前后端分离部署时的前端 API 前缀模板 |

> 使用边界：系统不进行个人资格判定，不抓取需登录或纯 JS 动态渲染的内容；流程缺失字段不允许模型猜测补全。
