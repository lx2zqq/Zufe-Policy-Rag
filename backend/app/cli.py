"""后端维护命令：管理员初始化、语料入库与批量向量化。

用法：
    python -m app.cli seed-admin
    python -m app.cli ingest --policies data/manifests/policies_manifest.json
    python -m app.cli ingest --policies ... --notices ...
    python -m app.cli embed --batch-size 16 [--force]
    zufe-seed-admin
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.errors import AppError
from app.services.admin_seed import seed_admin

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(
    os.environ.get("APP_DATA_DIR") or PROJECT_ROOT / "data"
).expanduser()
DEFAULT_POLICY_MANIFEST = DATA_DIR / "manifests" / "policies_manifest.json"
DEFAULT_NOTICE_MANIFEST = DATA_DIR / "manifests" / "notices_manifest.json"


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


async def _run_ingest(policies: Path | None, notices: Path | None) -> int:
    from app.services.ingestion.ingestor import ingest_corpus
    from app.services.ingestion.manifest_io import ManifestError

    async with AsyncSessionLocal() as db:
        try:
            stats = await ingest_corpus(
                db,
                policies_manifest=policies,
                notices_manifest=notices,
            )
            await db.commit()
        except ManifestError as exc:
            await db.rollback()
            print(f"入库失败：{exc}", file=sys.stderr)
            return 1
        except Exception as exc:
            await db.rollback()
            print(f"入库异常：{exc}", file=sys.stderr)
            return 1

    print(stats.render_report())
    return 0


async def _run_embed(batch_size: int, force: bool) -> int:
    from app.services.embedding.service import embed_missing
    from app.services.llm.zhipu import ZhipuEmbeddingClient

    if not settings.zhipu_api_key:
        print("向量化失败：请在 .env 中设置 ZHIPU_API_KEY", file=sys.stderr)
        return 1

    client = ZhipuEmbeddingClient()
    try:
        async with AsyncSessionLocal() as db:
            try:
                stats = await embed_missing(
                    db,
                    client=client,
                    batch_size=batch_size,
                    force=force,
                )
            except Exception as exc:
                await db.rollback()
                print(f"向量化异常：{exc}", file=sys.stderr)
                return 1
        print(stats.render_report())
        return 1 if stats.failed else 0
    finally:
        await client.aclose()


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

    ingest_parser = subparsers.add_parser("ingest", help="从核验清单幂等入库政策与通知")
    ingest_parser.add_argument("--policies", type=Path, help="政策核验清单 JSON/CSV")
    ingest_parser.add_argument("--notices", type=Path, help="通知核验清单 JSON")

    embed_parser = subparsers.add_parser("embed", help="批量补齐政策与通知向量")
    embed_parser.add_argument(
        "--batch-size",
        type=int,
        default=16,
        help="单次 Embedding 批大小，默认 16",
    )
    embed_parser.add_argument(
        "--force",
        action="store_true",
        help="忽略已有向量，全量重新计算",
    )

    args = parser.parse_args()
    if args.command == "seed-admin":
        if not args.password:
            print("初始化失败：请在 .env 中设置 ADMIN_PASSWORD", file=sys.stderr)
            raise SystemExit(1)
        raise SystemExit(asyncio.run(_run_seed_admin(args.username, args.password, args.force)))

    if args.command == "ingest":
        policies = args.policies
        notices = args.notices
        if policies is None and notices is None:
            policies = DEFAULT_POLICY_MANIFEST if DEFAULT_POLICY_MANIFEST.exists() else None
            notices = DEFAULT_NOTICE_MANIFEST if DEFAULT_NOTICE_MANIFEST.exists() else None
        if policies is None and notices is None:
            print(
                "未找到核验清单，请先运行 crawl_policies.py / crawl_notices.py，"
                "或显式传入 --policies/--notices",
                file=sys.stderr,
            )
            raise SystemExit(1)
        raise SystemExit(asyncio.run(_run_ingest(policies, notices)))

    if args.command == "embed":
        if args.batch_size < 1:
            print("向量化失败：--batch-size 必须大于 0", file=sys.stderr)
            raise SystemExit(1)
        raise SystemExit(asyncio.run(_run_embed(args.batch_size, args.force)))


if __name__ == "__main__":
    main()
