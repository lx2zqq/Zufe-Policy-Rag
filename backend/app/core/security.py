"""密码哈希与 JWT 签发/校验。"""

from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from passlib.context import CryptContext

from app.core.config import settings
from app.core.errors import AppError

password_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

MAX_PASSWORD_BYTES = 72


def validate_password_bytes(password: str) -> None:
    """bcrypt 只安全支持 72 字节，超长密码直接拒绝。"""

    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise AppError(
            status_code=422,
            code="PASSWORD_TOO_LONG",
            message="密码内容过长，UTF-8 编码后不得超过 72 字节",
        )


def hash_password(password: str) -> str:
    validate_password_bytes(password)
    return password_context.hash(password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return password_context.verify(plain_password, password_hash)
    except (ValueError, TypeError):
        return False


def create_access_token(
    subject: str,
    role: str,
    token_version: int = 1,
) -> tuple[str, int]:
    """签发 JWT，返回 (token, 有效秒数)。"""

    expires_delta = timedelta(minutes=settings.jwt_expire_minutes)
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role,
        "type": "access",
        "tv": int(token_version),
        "iat": now,
        "exp": now + expires_delta,
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, int(expires_delta.total_seconds())


def decode_access_token(token: str) -> dict[str, Any]:
    """解析并校验 JWT；失败时统一抛出 401。"""

    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
        )
    except jwt.ExpiredSignatureError as exc:
        raise AppError(
            status_code=401,
            code="TOKEN_EXPIRED",
            message="登录已过期，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise AppError(
            status_code=401,
            code="INVALID_TOKEN",
            message="登录凭证无效，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    if payload.get("type") != "access" or not payload.get("sub"):
        raise AppError(
            status_code=401,
            code="INVALID_TOKEN",
            message="登录凭证无效，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload
