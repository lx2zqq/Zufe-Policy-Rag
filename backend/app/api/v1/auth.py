"""学生注册、登录与当前用户信息接口。"""

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import create_access_token, hash_password, verify_password
from app.models.user import User
from app.schemas.auth import AuthResponse, LoginRequest, RegisterRequest, UserPublic

router = APIRouter(prefix="/auth", tags=["认证"])


def _build_auth_response(user: User) -> AuthResponse:
    token, expires_in = create_access_token(subject=str(user.id), role=user.role)
    return AuthResponse(
        access_token=token,
        expires_in=expires_in,
        user=UserPublic.model_validate(user),
    )


@router.post(
    "/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    summary="学生注册",
)
async def register(
    payload: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    existing = await db.scalar(select(User.id).where(User.username == payload.username))
    if existing is not None:
        raise AppError(
            status_code=409,
            code="USERNAME_EXISTS",
            message="该用户名已被注册",
        )

    user = User(
        username=payload.username,
        password_hash=hash_password(payload.password),
        role="student",
        grade=payload.grade,
        student_type=payload.student_type,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(
            status_code=409,
            code="USERNAME_EXISTS",
            message="该用户名已被注册",
        ) from exc
    await db.refresh(user)
    return _build_auth_response(user)


@router.post("/login", response_model=AuthResponse, summary="学生或管理员登录")
async def login(
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    user = await db.scalar(select(User).where(User.username == payload.username))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise AppError(
            status_code=401,
            code="INVALID_CREDENTIALS",
            message="用户名或密码错误",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _build_auth_response(user)


@router.get("/me", response_model=UserPublic, summary="获取当前登录用户")
async def read_current_user(current_user: User = Depends(get_current_user)) -> User:
    return current_user
