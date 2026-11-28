"""全局配置：统一从环境变量与根目录 .env 读取。"""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# 仓库根目录：backend/app/core/config.py -> parents[3]
PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    """应用配置项。字段名与 .env 中的大写变量一一对应。"""

    model_config = SettingsConfigDict(
        env_file=(ENV_FILE, PROJECT_ROOT / "backend" / ".env", ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "浙江财经大学学生政策问答系统"
    environment: str = "development"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"

    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/zufe_policy"

    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    zhipu_api_key: str = ""
    zhipu_embedding_model: str = "embedding-3"
    embedding_dim: int = Field(default=1024, ge=1)
    rerank_api_key: str = ""
    rerank_base_url: str = ""
    rerank_model: str = "BAAI/bge-reranker-v2-m3"

    admin_username: str = "admin"
    admin_password: str = ""

    jwt_secret: str = "development-only-change-me"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = Field(default=1440, ge=1)

    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )


@lru_cache
def get_settings() -> Settings:
    """进程内复用同一份配置，避免重复读取 .env。"""

    return Settings()


settings = get_settings()
