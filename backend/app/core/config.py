"""全局配置：统一从环境变量与根目录 .env 读取。"""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 仓库根目录：backend/app/core/config.py -> parents[3]
PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = PROJECT_ROOT / ".env"

_PLACEHOLDER_JWT_SECRETS = frozenset(
    {
        "",
        "development-only-change-me",
        "请替换为随机长字符串",
        "change-me",
        "changeme",
        "your-secret-key",
        "secret",
    }
)

NOTICE_SYNC_ALLOWED_PORTALS = ("jwc", "xsgl")
DEFAULT_NOTICE_SYNC_ENABLED_PORTALS = "jwc"


def normalize_notice_portals(value: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """规范化通知同步来源：仅允许 jwc/xsgl，固定 jwc 在前、xsgl 在后；允许为空。"""

    if value is None:
        tokens: list[str] = []
    elif isinstance(value, str):
        tokens = [part.strip().lower() for part in value.split(",")]
    else:
        tokens = [str(part).strip().lower() for part in value]
    selected: set[str] = set()
    for token in tokens:
        if not token:
            continue
        if token not in NOTICE_SYNC_ALLOWED_PORTALS:
            raise ValueError(
                f"通知同步来源仅支持 {', '.join(NOTICE_SYNC_ALLOWED_PORTALS)}，收到：{token}"
            )
        selected.add(token)
    return [portal for portal in NOTICE_SYNC_ALLOWED_PORTALS if portal in selected]


def jwt_secret_problem(config: Settings) -> str | None:
    """非开发环境禁止使用默认或占位 JWT 密钥。"""

    if config.app_env.strip().lower() == "development":
        return None
    secret = config.jwt_secret.strip()
    if secret in _PLACEHOLDER_JWT_SECRETS:
        return "APP_ENV 非 development 时必须替换默认或占位的 JWT_SECRET"
    return None


class Settings(BaseSettings):
    """应用配置项。字段名与 .env 中的大写变量一一对应。"""

    model_config = SettingsConfigDict(
        env_file=(ENV_FILE, PROJECT_ROOT / "backend" / ".env", ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = "浙江财经大学学生政策问答系统"
    app_env: str = Field(
        default="development",
        validation_alias=AliasChoices(
            "APP_ENV",
            "ENVIRONMENT",
            "app_env",
            "environment",
        ),
    )
    debug: bool = False
    api_v1_prefix: str = "/api/v1"

    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/zufe_policy"

    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"
    # 问答生成输出预算；条件/流程类长回答需要足够空间，避免中途截断。
    deepseek_chat_max_tokens: int = Field(default=6144, ge=512, le=8192)
    # 问答思考档位：none/low/medium/high；空字符串表示不传该参数。
    # 最终问答基于结构化证据归纳，默认关闭思考，避免思考 Token 挤占正文预算；
    # Planner 等需要推理的调用方仍可显式使用 low/medium/high。
    deepseek_chat_reasoning_effort: str = "none"
    # 校历/图片转写需要更高输出预算；高密度表格图优先低思考模式稳定输出纯文本。
    deepseek_vision_max_tokens: int = Field(default=4096, ge=1024, le=16384)
    deepseek_vision_reasoning_effort: str = "low"
    zhipu_api_key: str = ""
    zhipu_base_url: str = "https://open.bigmodel.cn/api/paas/v4"
    zhipu_embedding_model: str = "embedding-3"
    embedding_dim: int = Field(default=1024, ge=1)
    rerank_api_key: str = ""
    rerank_base_url: str = ""
    rerank_model: str = "BAAI/bge-reranker-v2-m3"

    # 外部模型统一超时与重试策略（Phase 3）。
    embedding_timeout_seconds: float = Field(default=15.0, gt=0)
    rerank_timeout_seconds: float = Field(default=15.0, gt=0)
    chat_timeout_seconds: float = Field(default=45.0, gt=0)
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    llm_backoff_base_seconds: float = Field(default=0.5, ge=0)

    admin_username: str = "admin"
    admin_password: str = ""

    # 官网实时检索兜底：仅在本地政策与通知（含往期）均无依据时按需开启。
    official_web_search_enabled: bool = False
    # 支持 tavily / bocha / serper / deepseek；deepseek 可复用 DEEPSEEK_API_KEY。
    official_web_search_provider: str = "tavily"
    official_web_search_api_key: str = ""
    official_web_search_base_url: str = ""
    official_web_search_timeout_seconds: float = Field(default=10.0, gt=0)
    official_web_search_max_results: int = Field(default=5, ge=1, le=20)

    # 通知同步：兼容旧配置保留学期起始日；归档边界已统一按 9 月 1 日学年自动推导。
    notice_semester_start_date: date = date(2026, 9, 1)
    notice_sync_enabled: bool = True
    notice_sync_hour: int = Field(default=2, ge=0, le=23)
    # 逗号分隔的同步来源；仅允许 jwc/xsgl，可为空表示暂停全部来源。默认仅同步教务处。
    notice_sync_enabled_portals: str = DEFAULT_NOTICE_SYNC_ENABLED_PORTALS
    zufe_auth_state_path: str = "data/auth/zufe_state.json"
    # 可选覆盖黑名单与通知核验清单路径；留空时跟随 APP_DATA_DIR。
    notice_blocklist_path: str = ""
    notice_manifest_path: str = ""

    # 问答限流：普通学生按 user_id 滑动窗口计数，管理员豁免。
    qa_rate_limit_per_minute: int = Field(default=10, ge=1)
    qa_rate_limit_per_day: int = Field(default=60, ge=1)

    # 登录/注册限流：按来源 IP 与账号维度做进程内滑动窗口计数。
    auth_login_rate_limit_per_minute: int = Field(default=10, ge=1)
    auth_login_account_rate_limit_per_minute: int = Field(default=20, ge=1)
    auth_register_rate_limit_per_minute: int = Field(default=5, ge=1)

    jwt_secret: str = "development-only-change-me"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = Field(default=1440, ge=1)

    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )

    @property
    def environment(self) -> str:
        """兼容旧调用方读取 environment 的别名。"""

        return self.app_env

    @field_validator("notice_sync_enabled_portals", mode="before")
    @classmethod
    def normalize_notice_sync_enabled_portals(cls, value: object) -> str:
        if value is None:
            return ",".join(normalize_notice_portals(None))
        if isinstance(value, (str, list, tuple)):
            return ",".join(normalize_notice_portals(value))
        return ",".join(normalize_notice_portals(str(value)))

    @property
    def notice_sync_enabled_portal_list(self) -> list[str]:
        return normalize_notice_portals(self.notice_sync_enabled_portals)

    @model_validator(mode="after")
    def validate_jwt_secret(self) -> Settings:
        problem = jwt_secret_problem(self)
        if problem:
            raise ValueError(problem)
        return self


@lru_cache
def get_settings() -> Settings:
    """进程内复用同一份配置，避免重复读取 .env。"""

    return Settings()


settings = get_settings()
