"""后端维护命令：管理员初始化、语料入库、向量化与通知同步。

用法：
    python -m app.cli seed-admin
    python -m app.cli ingest --policies data/manifests/policies_manifest.json
    python -m app.cli ingest --policies ... --notices ...
    python -m app.cli embed --batch-size 16 [--force]
    python -m app.cli parse-image-notices [--limit 50] [--force]
    python -m app.cli login-zufe [--state-path data/auth/zufe_state.json]
    python -m app.cli sync-notices [--full-semester | --since-days 2 | --since-date 2026-12-01]
    python -m app.cli rollover-notices [--academic-year 2026-2027] [--archive-start 2026-02-20 | --delete-past] [--apply]
    python -m app.cli reparse-policies --manifest data/manifests/reparse_manifest.json
    python -m app.cli refresh-student-types [--dry-run]
    python -m app.cli seed-policy-rules [--dry-run] [--activate]
    zufe-seed-admin
"""

import argparse
import asyncio
import os
import sys
from datetime import date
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
# 适用学生类别通常出现在标题、适用范围与前几条正文，无需读取全文。
REFRESH_STUDENT_TYPE_CHUNK_LIMIT = 8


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


async def _run_parse_image_notices(limit: int, force: bool) -> int:
    from app.services.embedding.service import embed_notice_snapshots
    from app.services.ingestion.image_notices import parse_image_notices
    from app.services.llm.deepseek import DeepSeekClient
    from app.services.llm.zhipu import ZhipuEmbeddingClient

    if not settings.deepseek_api_key:
        print("图片解析失败：请在 .env 中设置 DEEPSEEK_API_KEY", file=sys.stderr)
        return 1

    deepseek = DeepSeekClient()
    embed_client = ZhipuEmbeddingClient() if settings.zhipu_api_key else None
    try:
        async with AsyncSessionLocal() as db:
            try:
                stats = await parse_image_notices(
                    db,
                    client=deepseek,
                    limit=limit,
                    force=force,
                    base_dir=PROJECT_ROOT,
                    allowed_dir=PROJECT_ROOT,
                )
                await db.commit()
            except Exception as exc:
                await db.rollback()
                print(f"图片解析异常：{exc}", file=sys.stderr)
                return 1

            print(stats.render_report())
            if not stats.updated_ids:
                return 0
            if embed_client is None:
                print(
                    "提示：未设置 ZHIPU_API_KEY，已补全正文但未重算 embedding",
                    file=sys.stderr,
                )
                return 0

            try:
                embed_stats = await embed_notice_snapshots(
                    db,
                    client=embed_client,
                    notice_ids=stats.updated_ids,
                )
            except Exception as exc:
                print(f"通知切片向量重算失败：{exc}", file=sys.stderr)
                return 1
            print(embed_stats.render_report())
            return 0 if embed_stats.failed == 0 else 1
    finally:
        await deepseek.aclose()
        if embed_client is not None:
            await embed_client.aclose()


async def _run_login_zufe(
    state_path: Path | None,
    portal_url: str | None,
    timeout_seconds: int,
) -> int:
    from app.services.ingestion.zufe_auth import (
        ZufeAuthError,
        login_interactive,
    )

    try:
        path = await login_interactive(
            state_path=state_path,
            portal_url=portal_url,
            timeout_seconds=timeout_seconds,
        )
    except ZufeAuthError as exc:
        print(f"登录会话保存失败：{exc}", file=sys.stderr)
        return 1
    print(f"登录会话已保存：{path}")
    return 0


def _parse_date_argument(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("日期格式必须为 YYYY-MM-DD") from exc


async def _run_rollover_notices(
    current_start: date | None,
    archive_start: date | None,
    academic_year: str | None,
    archive_only: bool,
    delete_past: bool,
    apply: bool,
) -> int:
    from app.services.admin.notice_lifecycle import (
        NoticeLifecycleError,
        execute_semester_rollover,
        preview_semester_rollover,
    )

    async with AsyncSessionLocal() as db:
        try:
            if apply:
                stats = await execute_semester_rollover(
                    db,
                    current_semester_start=current_start,
                    archive_before=archive_start,
                    academic_year=academic_year,
                    archive_only=archive_only,
                    delete_past=delete_past,
                )
            else:
                stats = await preview_semester_rollover(
                    db,
                    current_semester_start=current_start,
                    archive_before=archive_start,
                    academic_year=academic_year,
                    archive_only=archive_only,
                    delete_past=delete_past,
                )
        except NoticeLifecycleError as exc:
            await db.rollback()
            print(f"学年归档与清理失败：{exc}", file=sys.stderr)
            return 1
        except Exception as exc:
            await db.rollback()
            print(f"学年归档与清理异常：{exc}", file=sys.stderr)
            return 1

    print(stats.render_report())
    return 0


def _run_sync_notices(
    full_semester: bool,
    since_days: int | None,
    since_date: date | None,
) -> int:
    from app.services.ingestion.notice_sync import (
        NoticeSyncError,
        NoticeSyncInProgressError,
        NoticeSyncService,
    )

    async def scenario() -> int:
        service = NoticeSyncService()
        async with AsyncSessionLocal() as db:
            try:
                result = await service.run(
                    db,
                    mode="full_semester" if full_semester else "incremental",
                    since_days=None if full_semester else (since_days or 2),
                    since_date=None if full_semester else since_date,
                )
            except NoticeSyncInProgressError as exc:
                print(f"通知同步跳过：{exc}", file=sys.stderr)
                return 1
            except NoticeSyncError as exc:
                print(f"通知同步失败：{exc}", file=sys.stderr)
                return 1
        print(result.render_report())
        return 0

    return asyncio.run(scenario())


def _resolve_reparse_file(
    item: dict[str, object],
    manifest_path: Path,
    project_root: Path,
) -> Path | None:
    raw_path = str(item.get("file_path") or "").strip()
    if not raw_path:
        return None
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate
    project_candidate = project_root / candidate
    if project_candidate.exists():
        return project_candidate
    return manifest_path.parent / candidate


async def _run_reparse_policies(manifest_path: Path, batch_size: int) -> int:
    from sqlalchemy import select

    from app.models.policy import PolicyDocument
    from app.services.admin.content_conversion import reparse_policy_from_file
    from app.services.embedding.service import embed_document_chunks
    from app.services.ingestion.manifest_io import ManifestError, read_manifest
    from app.services.llm.zhipu import ZhipuEmbeddingClient

    try:
        items = read_manifest(manifest_path)
    except ManifestError as exc:
        print(f"重解析失败：{exc}", file=sys.stderr)
        return 1

    resolved_manifest = manifest_path.resolve()
    succeeded = 0
    chunk_total = 0
    failures: list[str] = []
    affected: list[int] = []

    async with AsyncSessionLocal() as db:
        for item in items:
            label = str(item.get("title") or item.get("source_url") or item.get("policy_id") or "未命名")
            try:
                async with db.begin_nested():
                    raw_id = item.get("policy_id")
                    document: PolicyDocument | None = None
                    if raw_id not in (None, ""):
                        try:
                            policy_id = int(str(raw_id))
                        except ValueError as exc:
                            raise AppError(
                                422,
                                "INVALID_POLICY_ID",
                                f"policy_id 不合法：{raw_id}",
                            ) from exc
                        document = await db.get(PolicyDocument, policy_id)
                    else:
                        source_url = str(item.get("source_url") or "").strip()
                        if not source_url:
                            raise AppError(
                                422,
                                "POLICY_TARGET_REQUIRED",
                                "条目缺少 policy_id 或 source_url",
                            )
                        document = await db.scalar(
                            select(PolicyDocument)
                            .where(PolicyDocument.source_url == source_url)
                            .limit(1)
                        )
                    if document is None:
                        raise AppError(404, "POLICY_NOT_FOUND", "未匹配到库内政策")

                    file_path = _resolve_reparse_file(
                        item,
                        resolved_manifest,
                        PROJECT_ROOT,
                    )
                    if file_path is None:
                        raise AppError(
                            422,
                            "POLICY_FILE_REQUIRED",
                            "条目缺少 file_path",
                        )
                    chunk_count = await reparse_policy_from_file(
                        db,
                        document,
                        file_path,
                        content_type=str(item.get("content_type") or "") or None,
                    )
                    affected.append(document.id)
                    succeeded += 1
                    chunk_total += chunk_count
            except AppError as exc:
                failures.append(f"{label}：{exc.message}")
            except Exception as exc:
                failures.append(f"{label}：{exc}")

        try:
            await db.commit()
        except Exception as exc:
            await db.rollback()
            print(f"重解析提交失败：{exc}", file=sys.stderr)
            return 1

    embedded_chunks = 0
    embed_failed = 0
    if affected and settings.zhipu_api_key:
        client = ZhipuEmbeddingClient()
        try:
            async with AsyncSessionLocal() as db:
                for policy_id in affected:
                    stats = await embed_document_chunks(
                        db,
                        client=client,
                        document_id=policy_id,
                        batch_size=batch_size,
                    )
                    embedded_chunks += stats.policy_embedded
                    embed_failed += stats.failed
        except Exception as exc:
            print(f"重解析后向量化失败：{exc}", file=sys.stderr)
            return 1
        finally:
            await client.aclose()
    elif affected:
        print(
            "提示：未设置 ZHIPU_API_KEY，已跳过向量重算",
            file=sys.stderr,
        )

    lines = [
        "存量政策重解析完成",
        f"- 清单条目：{len(items)}",
        f"- 成功：{succeeded}",
        f"- 失败：{len(failures)}",
        f"- 切片总数：{chunk_total}",
        f"- 向量化切片：{embedded_chunks}（失败 {embed_failed}）",
    ]
    if failures:
        lines.append("失败明细：")
        lines.extend(f"  - {failure}" for failure in failures)
    print("\n".join(lines))
    return 1 if failures or embed_failed else 0


async def _run_refresh_student_types(dry_run: bool) -> int:
    from sqlalchemy import select

    from app.models.policy import PolicyChunk, PolicyDocument
    from app.services.ingestion.metadata_extractor import extract_student_types

    changes: list[str] = []
    errors: list[str] = []
    scanned = 0
    skipped_no_text = 0

    async with AsyncSessionLocal() as db:
        documents = list(
            await db.scalars(select(PolicyDocument).order_by(PolicyDocument.id))
        )
        for document in documents:
            scanned += 1
            try:
                contents = list(
                    await db.scalars(
                        select(PolicyChunk.content)
                        .where(PolicyChunk.document_id == document.id)
                        .order_by(PolicyChunk.chunk_index, PolicyChunk.id)
                        .limit(REFRESH_STUDENT_TYPE_CHUNK_LIMIT)
                    )
                )
                text = "\n".join(content for content in contents if content)
                if not text.strip():
                    skipped_no_text += 1
                    continue
                new_types = extract_student_types(text, document.title)
            except Exception as exc:
                errors.append(f"id={document.id}《{document.title}》：{exc}")
                continue

            old_types = list(document.applicable_student_types or [])
            if new_types == old_types:
                continue
            changes.append(
                f"- id={document.id}《{document.title}》{old_types} -> {new_types}"
            )
            if not dry_run:
                document.applicable_student_types = list(new_types)

        if not dry_run and changes:
            try:
                await db.commit()
            except Exception as exc:
                await db.rollback()
                print(f"学生类别刷新提交失败：{exc}", file=sys.stderr)
                return 1

    mode = "预览" if dry_run else "写库"
    lines = [
        f"存量政策学生类别刷新（{mode}）",
        f"- 扫描：{scanned}",
        f"- 变更：{len(changes)}",
        f"- 跳过无正文：{skipped_no_text}",
        f"- 异常：{len(errors)}",
    ]
    if changes:
        lines.append("变更清单：")
        lines.extend(changes)
    if errors:
        lines.append("异常明细：")
        lines.extend(f"  - {error}" for error in errors)
    print("\n".join(lines))
    return 1 if errors else 0


async def _run_seed_policy_rules(dry_run: bool, activate: bool) -> int:
    from app.services.policy_assistance.seed_loader import seed_policy_rules

    async with AsyncSessionLocal() as db:
        try:
            result = await seed_policy_rules(
                db,
                dry_run=dry_run,
                activate=activate,
            )
        except Exception as exc:
            await db.rollback()
            print(f"核对规则种子导入失败：{exc}", file=sys.stderr)
            return 1

    print(result.render_report())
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

    ingest_parser = subparsers.add_parser("ingest", help="从核验清单幂等入库政策与通知")
    ingest_parser.add_argument("--policies", type=Path, help="政策核验清单 JSON/CSV")
    ingest_parser.add_argument("--notices", type=Path, help="通知核验清单 JSON")

    embed_parser = subparsers.add_parser("embed", help="批量补齐政策与通知切片向量")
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

    image_parser = subparsers.add_parser(
        "parse-image-notices",
        help="多模态补解析纯图片通知/校历并重算向量",
    )
    image_parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="单次最多处理的图片通知数量，默认 50",
    )
    image_parser.add_argument(
        "--force",
        action="store_true",
        help="忽略已有正文，重新转写所有含图片的通知",
    )

    login_parser = subparsers.add_parser(
        "login-zufe",
        help="打开有头浏览器人工登录教务处并保存会话",
    )
    login_parser.add_argument(
        "--state-path",
        type=Path,
        help=f"会话保存路径，默认读取 ZUFE_AUTH_STATE_PATH（当前 {settings.zufe_auth_state_path}）",
    )
    login_parser.add_argument(
        "--portal-url",
        "--url",
        dest="portal_url",
        default=None,
        help="登录成功目标页面，默认教务处「校内通知」列表",
    )
    login_parser.add_argument(
        "--timeout",
        type=int,
        default=600,
        help="等待人工完成登录的秒数，默认 600",
    )

    sync_parser = subparsers.add_parser(
        "sync-notices",
        help="抓取本学期或最近 N 天通知并入库、向量化、刷新 BM25",
    )
    sync_group = sync_parser.add_mutually_exclusive_group()
    sync_group.add_argument(
        "--full-semester",
        action="store_true",
        help="按本学期全量同步通知与校历",
    )
    sync_group.add_argument(
        "--since-days",
        type=int,
        metavar="N",
        help="增量同步最近 N 天通知，默认 2 天",
    )
    sync_group.add_argument(
        "--since-date",
        type=_parse_date_argument,
        metavar="YYYY-MM-DD",
        help="增量同步指定起始日期（含当天）",
    )

    rollover_parser = subparsers.add_parser(
        "rollover-notices",
        help="预览或执行学年通知归档与旧通知清理",
    )
    rollover_parser.add_argument(
        "--academic-year",
        default=None,
        help="目标当前学年（如 2026-2027）；省略时按 --current-start 或今日自动推导",
    )
    rollover_parser.add_argument(
        "--current-start",
        type=_parse_date_argument,
        default=None,
        help="目标学年起始日（兼容参数）；省略时按当前学年 9 月 1 日推导",
    )
    rollover_parser.add_argument(
        "--archive-start",
        type=_parse_date_argument,
        default=None,
        help="历史删除截止日；显式指定后早于该日期的往学年普通通知将删除，其余往学年通知归档",
    )
    rollover_delete_group = rollover_parser.add_mutually_exclusive_group()
    rollover_delete_group.add_argument(
        "--archive-only",
        action="store_true",
        help="显式仅将往学年通知与旧校历归档，不删除任何通知记录（默认行为）",
    )
    rollover_delete_group.add_argument(
        "--delete-past",
        action="store_true",
        help="未设置 --archive-start 时显式删除全部往学年普通通知；默认仅归档不删除",
    )
    rollover_parser.add_argument(
        "--apply",
        action="store_true",
        help="真正执行归档与删除；默认仅预览",
    )

    reparse_parser = subparsers.add_parser(
        "reparse-policies",
        help="按清单用本地原始文件重新解析、重切并重算存量政策向量",
    )
    reparse_parser.add_argument(
        "--manifest",
        type=Path,
        required=True,
        help="重解析清单 JSON/CSV，条目需含 policy_id 或 source_url 与 file_path",
    )
    reparse_parser.add_argument(
        "--batch-size",
        type=int,
        default=16,
        help="单次 Embedding 批大小，默认 16",
    )

    refresh_types_parser = subparsers.add_parser(
        "refresh-student-types",
        help="按标题与前几条正文原地刷新存量政策适用学生类别",
    )
    refresh_types_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预览变更清单，不写库",
    )

    seed_rules_parser = subparsers.add_parser(
        "seed-policy-rules",
        help="按文号/条款号/URL 幂等绑定并导入政策核对种子规则",
    )
    seed_rules_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预览绑定与待绑定清单，不写库",
    )
    seed_rules_parser.add_argument(
        "--activate",
        action="store_true",
        help="全部来源有效绑定时直接激活规则",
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

    if args.command == "parse-image-notices":
        if args.limit < 1:
            print("图片解析失败：--limit 必须大于 0", file=sys.stderr)
            raise SystemExit(1)
        raise SystemExit(
            asyncio.run(_run_parse_image_notices(args.limit, args.force))
        )

    if args.command == "login-zufe":
        if args.timeout < 1:
            print("登录等待时间必须大于 0 秒", file=sys.stderr)
            raise SystemExit(1)
        raise SystemExit(
            asyncio.run(
                _run_login_zufe(args.state_path, args.portal_url, args.timeout)
            )
        )

    if args.command == "sync-notices":
        if args.since_days is not None and args.since_days < 1:
            print("通知同步失败：--since-days 必须大于 0", file=sys.stderr)
            raise SystemExit(1)
        raise SystemExit(
            _run_sync_notices(args.full_semester, args.since_days, args.since_date)
        )

    if args.command == "rollover-notices":
        raise SystemExit(
            asyncio.run(
                _run_rollover_notices(
                    args.current_start,
                    args.archive_start,
                    args.academic_year,
                    args.archive_only,
                    args.delete_past,
                    args.apply,
                )
            )
        )

    if args.command == "reparse-policies":
        if args.batch_size < 1:
            print("重解析失败：--batch-size 必须大于 0", file=sys.stderr)
            raise SystemExit(1)
        raise SystemExit(
            asyncio.run(_run_reparse_policies(args.manifest, args.batch_size))
        )

    if args.command == "refresh-student-types":
        raise SystemExit(asyncio.run(_run_refresh_student_types(args.dry_run)))

    if args.command == "seed-policy-rules":
        raise SystemExit(
            asyncio.run(_run_seed_policy_rules(args.dry_run, args.activate))
        )


if __name__ == "__main__":
    main()
