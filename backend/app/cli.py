"""后端维护命令：初始化管理员种子账号。

用法：
    python -m app.cli seed-admin
    python -m app.cli seed-admin --force
    zufe-seed-admin
"""

import argparse
import asyncio
import sys

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.errors import AppError
from app.services.admin_seed import seed_admin


async def _run_seed_admin(username: str, password: str, force: bool) -> int:
    async with AsyncSessionLocal() as db:
        try:
            result = await seed_admin(db, username, password, force=force)
        except AppError as exc:
            print(f"初始化失败：{exc.message}", file=sys.stderr)
            return 1

    messages = {
        "created": f"管理员账号 {username} 已创建",
        "updated": f"管理员账号 {username} 的密码与角色已重置",
        "exists": f"管理员账号 {username} 已存在，未做修改；如需重置请加 --force",
    }
    print(messages[result])
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="ZUFE Policy RAG 后端维护命令")
    subparsers = parser.add_subparsers(dest="command", required=True)

    seed_parser = subparsers.add_parser("seed-admin", help="初始化管理员种子账号")
    seed_parser.add_argument(
        "--username",
        default=settings.admin_username,
        help="管理员用户名，默认读取 ADMIN_USERNAME",
    )
    seed_parser.add_argument(
        "--password",
        default=settings.admin_password,
        help="管理员密码，默认读取 ADMIN_PASSWORD；建议通过 .env 传入",
    )
    seed_parser.add_argument(
        "--force",
        action="store_true",
        help="账号已存在时重置密码并确保管理员角色",
    )

    args = parser.parse_args()
    if args.command == "seed-admin":
        if not args.password:
            print("初始化失败：请在 .env 中设置 ADMIN_PASSWORD", file=sys.stderr)
            raise SystemExit(1)
        raise SystemExit(asyncio.run(_run_seed_admin(args.username, args.password, args.force)))


if __name__ == "__main__":
    main()
