# 浙江财经大学学生政策问答系统

基于检索增强生成（RAG）的学生政策问答系统。项目采用规格驱动开发（SDD），以 [`docs/SPEC.md`](docs/SPEC.md) 为单一事实来源，面向政策知识库与时效通知双通道场景，提供版本感知检索、原文引用溯源与 Agent 多步问答能力。

> 当前进度：**Phase 1 已完成**。本阶段只包含仓库骨架、数据库迁移、健康检查、基础认证与前端占位页面，不包含采集、检索、Agent 或 SSE 业务逻辑。

## 技术栈

| 层级 | 选型 |
| :--- | :--- |
| 后端 | Python 3.11+ / FastAPI / Pydantic v2 |
| ORM 与迁移 | SQLAlchemy 2.0 async / asyncpg / Alembic |
| 数据库 | PostgreSQL 16 + pgvector |
| 前端 | Vue 3 + TypeScript + Vite + Pinia + Vue Router + Element Plus |
| 容器 | Docker Compose（Phase 1 编排 PostgreSQL/pgvector） |

## 目录结构

```text
zufe-policy-rag/
├── docs/SPEC.md                  # 规格文档（单一事实来源）
├── backend/
│   ├── app/
│   │   ├── api/v1/               # health 与 auth 路由
│   │   ├── core/                 # 配置、数据库、安全、错误与日志
│   │   ├── models/               # 9 张表的 SQLAlchemy 模型
│   │   ├── schemas/              # Pydantic v2 Schema
│   │   ├── services/             # 管理员种子账号逻辑
│   │   ├── cli.py                # 管理员初始化命令
│   │   └── main.py               # FastAPI 入口
│   ├── alembic/                  # 初始迁移与异步迁移环境
│   ├── tests/                    # 健康检查、认证与模型约束测试
│   └── pyproject.toml
├── frontend/
│   ├── src/
│   │   ├── api/                  # axios 封装、JWT 拦截器、健康探测
│   │   ├── layouts/              # 主导航框架
│   │   ├── router/               # 路由与登录/管理员守卫
│   │   ├── stores/               # Pinia 认证状态
│   │   ├── styles/               # 全局设计令牌
│   │   └── views/                # 登录页与 5 个业务占位页
│   └── package.json
├── scripts/initdb/               # 数据库首次初始化脚本
├── eval/dataset/                 # 评测集目录（后续阶段）
├── data/                         # 原始文档与导出结果（后续阶段）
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
| `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` | DeepSeek 对话模型凭据（Phase 3 起使用） |
| `ZHIPU_API_KEY` / `ZHIPU_EMBEDDING_MODEL` | 智谱向量模型凭据与模型名 |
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

## API（Phase 1）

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

鉴权请求头：

```http
Authorization: Bearer <access_token>
```

> Phase 1 中 BM25 状态为 `not_initialized`，待 Phase 3 接入内存索引。健康检查在数据库或 pgvector 异常时返回 HTTP 503，并保留结构化状态体。

## 验收命令

在仓库根目录执行。

后端：

```bash
source backend/.venv/Scripts/activate   # macOS / Linux 使用 backend/.venv/bin/activate
ruff check backend
pytest backend/tests
```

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
- **Phase 4**：Planner–Executor Agent、6 个工具、SSE 流式接口、历史会话与反馈。
- **Phase 5**：流式问答、Trace 面板、原文高亮、版本 Diff、流程与通知页面、管理后台联调。
- **Phase 6**：评测集与评测管线、全栈 Docker Compose、README 与实验材料整理。

## 安全与使用边界

- 系统仅用于政策查询与辅助理解，不替代学校有关部门的正式解释。
- 不进行个人资格判定，不根据个人数据输出“符合/不符合”的绝对结论。
- 不抓取需要登录、绕过认证或纯 JS 动态加载的内容。
- 办事流程中缺失字段统一标注“未在公开材料中找到”，不允许模型猜测补全。
- JWT 密钥和管理员密码不得使用模板默认值进入生产环境。
