"""管理员种子账号的幂等初始化。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.security import hash_password, validate_password_bytes
from app.models.user import User


async def seed_admin(
    db: AsyncSession,
    username: str,
    password: str,
    *,
    force: bool = False,
) -> str:
    """创建或更新管理员账号。

    返回值：created / updated / exists。
    未指定 force 时不会覆盖已有账号，避免误改线上密码。
    """

    username = username.strip()
    if not username:
        raise AppError(422, "ADMIN_USERNAME_REQUIRED", "管理员用户名不能为空")
    if len(password) < 8:
        raise AppError(422, "ADMIN_PASSWORD_TOO_SHORT", "管理员密码长度至少为 8 位")
    validate_password_bytes(password)

    existing = await db.scalar(select(User).where(User.username == username))

    if existing is not None:
        if not force:
            return "exists"
        existing.role = "admin"
        existing.password_hash = hash_password(password)
        await db.commit()
        return "updated"

    admin = User(
        username=username,
        password_hash=hash_password(password),
        role="admin",
        student_type="本科生",
    )
    db.add(admin)
    await db.commit()
    return "created"
