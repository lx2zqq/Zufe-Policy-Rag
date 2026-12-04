# ZUFE Policy RAG 后端镜像：FastAPI + Alembic + 白名单采集脚本
FROM python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

ENV TZ=Asia/Shanghai \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DEFAULT_TIMEOUT=60 \
    APP_DATA_DIR=/app/data

WORKDIR /app

# 1. 系统时区层（独立缓存，不随业务代码变动重建）
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# 2. Python 依赖层（仅在 pyproject.toml 变化时重装）
COPY backend/pyproject.toml ./
RUN python -c "import tomllib, subprocess, sys; deps = tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']; subprocess.check_call([sys.executable, '-m', 'pip', 'install', 'setuptools>=69', *deps])"

# 3. 业务代码层（日常改代码只重跑这一层，1-2 秒完成）
COPY backend/alembic.ini ./
COPY backend/app ./app
COPY backend/alembic ./alembic
COPY scripts ./scripts

RUN python -m pip install --no-deps --no-build-isolation . \
    && mkdir -p /app/data

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=5s --start-period=40s --retries=6 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=5)"

# 启动前执行幂等迁移；exec 保证 uvicorn 接收容器停止信号并优雅停机。
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]