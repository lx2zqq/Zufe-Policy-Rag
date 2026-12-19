"""路由公共依赖：当前用户、管理员权限与问答服务。"""

from pathlib import Path

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import decode_access_token
from app.models.user import User
from app.services.admin.notice_refresh import NoticeRefreshService
from app.services.auth_rate_limit import AuthRateLimiter
from app.services.ingestion import notice_blocklist
from app.services.ingestion.notice_sync import NoticeSyncService
from app.services.llm import LLMClients
from app.services.qa.rate_limit import QaRateLimiter
from app.services.qa.service import QAService

bearer_scheme = HTTPBearer(auto_error=False)


async def _resolve_user_from_credentials(
    credentials: HTTPAuthorizationCredentials,
    db: AsyncSession,
) -> User:
    payload = decode_access_token(credentials.credentials)
    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise AppError(
            status_code=401,
            code="INVALID_TOKEN",
            message="登录凭证无效，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user = await db.get(User, user_id)
    if user is None:
        raise AppError(
            status_code=401,
            code="USER_NOT_FOUND",
            message="登录用户不存在，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        token_version = int(payload.get("tv", 1))
    except (TypeError, ValueError) as exc:
        raise AppError(
            status_code=401,
            code="INVALID_TOKEN",
            message="登录凭证无效，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    if token_version != int(user.token_version or 1):
        raise AppError(
            status_code=401,
            code="TOKEN_REVOKED",
            message="登录凭证已失效，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        raise AppError(
            status_code=403,
            code="ACCOUNT_DISABLED",
            message="该账号已被停用，请联系管理员",
        )
    return user


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AppError(
            status_code=401,
            code="NOT_AUTHENTICATED",
            message="请先登录后再访问",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await _resolve_user_from_credentials(credentials, db)


async def get_optional_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """未携带凭证时返回 None；携带了非法或过期凭证仍按 401 拒绝。"""

    if not request.headers.get("Authorization"):
        return None
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AppError(
            status_code=401,
            code="INVALID_TOKEN",
            message="登录凭证无效，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await _resolve_user_from_credentials(credentials, db)


async def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != "admin":
        raise AppError(
            status_code=403,
            code="ADMIN_REQUIRED",
            message="该操作仅限管理员执行",
        )
    return current_user


def get_qa_service(request: Request) -> QAService:
    """从应用生命周期取出共享模型客户端与问答服务。"""

    service = getattr(request.app.state, "qa_service", None)
    if service is None:
        raise AppError(
            status_code=503,
            code="QA_SERVICE_UNAVAILABLE",
            message="问答服务尚未初始化，请稍后重试",
        )
    return service


def get_optional_qa_service(request: Request) -> QAService | None:
    """可选获取问答服务，避免仅测会话增删改查时因未初始化服务返回 503。"""

    override = request.app.dependency_overrides.get(get_qa_service)
    if override is not None:
        return override()
    return getattr(request.app.state, "qa_service", None)


def get_qa_rate_limiter(request: Request) -> QaRateLimiter:
    """每个应用实例持有独立的进程内限流器，测试之间互不影响。"""

    limiter = getattr(request.app.state, "qa_rate_limiter", None)
    if limiter is None:
        limiter = QaRateLimiter()
        request.app.state.qa_rate_limiter = limiter
    return limiter


def get_llm_clients(request: Request) -> LLMClients:
    clients = getattr(request.app.state, "llm_clients", None)
    if clients is None:
        raise AppError(
            status_code=503,
            code="LLM_CLIENTS_UNAVAILABLE",
            message="外部模型服务尚未初始化，请稍后重试",
        )
    return clients


def get_auth_rate_limiter(request: Request) -> AuthRateLimiter:
    """每个应用实例持有独立的认证限流器，测试之间互不影响。"""

    limiter = getattr(request.app.state, "auth_rate_limiter", None)
    if limiter is None:
        limiter = AuthRateLimiter()
        request.app.state.auth_rate_limiter = limiter
    return limiter


def get_notice_blocklist_path() -> Path:
    return notice_blocklist.resolve_notice_blocklist_path()


def get_notice_manifest_path() -> Path:
    return notice_blocklist.resolve_notice_manifest_path()


def get_notice_refresh_service() -> NoticeRefreshService:
    """默认使用子进程白名单爬虫；测试可覆盖该依赖。"""

    return NoticeRefreshService()


def get_notice_sync_service(request: Request) -> NoticeSyncService:
    """复用应用生命周期内的同步服务，保证后台与手动同步共享同一把锁。"""

    service = getattr(request.app.state, "notice_sync_service", None)
    if service is None:
        service = NoticeSyncService()
        request.app.state.notice_sync_service = service
    return service
