"""健康检查响应模型。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class ComponentHealth(BaseModel):
    status: Literal["ok", "error", "not_initialized"]
    detail: str


class Bm25Health(BaseModel):
    status: Literal["ok", "error", "not_initialized", "ready"]
    detail: str
    policy_chunks: int | None = None
    notices: int | None = None
    rebuilt_at: str | None = None


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    service: str
    version: str
    timestamp: datetime
    database: ComponentHealth
    pgvector: ComponentHealth
    bm25: Bm25Health


class PublicStatsResponse(BaseModel):
    effective_policies: int
    total_policy_chunks: int
    total_notices: int
    total_processes: int
