"""定向清洗学生处（xsgl）存量面包屑脏数据，仅对改动 chunk 重算 embedding。"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import delete, or_, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models.policy import PolicyChunk, PolicyDocument  # noqa: E402
from app.services.embedding.service import _store_embedding  # noqa: E402
from app.services.ingestion.chunker import estimate_token_count  # noqa: E402
from app.services.ingestion.parser import (  # noqa: E402
    BREADCRUMB_CONTINUATION_MAX_CHARS,
    BREADCRUMB_CONTINUATION_RE,
    BREADCRUMB_LEAF_MAX_CHARS,
    BREADCRUMB_NOT_CRUMB_RE,
    BREADCRUMB_STANDALONE_SEP_RE,
    BREADCRUMB_START_RE,
    WEB_BOILERPLATE_SCAN_LINES,
    normalize_text,
    sha256_text,
)
from app.services.llm.zhipu import ZhipuEmbeddingClient  # noqa: E402

BREADCRUMB_MARKERS = (
    "首页>>",
    "首页 >>",
    "学校规章详细",
    "您现在的位置",
    "当前位置",
    "您的位置",
    ">>学校规章",
)


@dataclass(slots=True)
class ChunkPlan:
    chunk_id: int
    chunk_index: int
    clause_number: str | None
    section_title: str | None
    action: str  # "UPDATE" | "DELETE"
    old_content: str
    new_content: str


@dataclass(slots=True)
class DocumentPlan:
    doc_id: int
    status: str
    title: str
    old_raw_text: str
    new_raw_text: str
    raw_changed: bool
    chunk_plans: list[ChunkPlan] = field(default_factory=list)


def has_breadcrumb_noise(text: str | None) -> bool:
    if not text:
        return False
    return any(marker in text for marker in BREADCRUMB_MARKERS)


def _strip_breadcrumb_lines(text: str) -> str:
    """剥离顶部面包屑；与 parser 不同，若全文均为面包屑噪声则返回空串供删除判断。"""

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    non_empty = [index for index, line in enumerate(lines) if line.strip()]
    scan = non_empty[:WEB_BOILERPLATE_SCAN_LINES]
    if not scan:
        return ""

    breadcrumb_pos = next(
        (
            pos
            for pos, index in enumerate(scan)
            if BREADCRUMB_START_RE.match(lines[index].strip())
        ),
        None,
    )
    if breadcrumb_pos is None:
        return normalize_text(normalized)

    last_pos = breadcrumb_pos
    expect_leaf = bool(
        BREADCRUMB_STANDALONE_SEP_RE.match(lines[scan[breadcrumb_pos]].strip())
    )
    for pos in range(breadcrumb_pos + 1, len(scan)):
        candidate = lines[scan[pos]].strip()
        if (
            BREADCRUMB_CONTINUATION_RE.match(candidate)
            and len(candidate) <= BREADCRUMB_CONTINUATION_MAX_CHARS
        ):
            last_pos = pos
            expect_leaf = bool(BREADCRUMB_STANDALONE_SEP_RE.match(candidate))
            continue
        if (
            expect_leaf
            and len(candidate) <= BREADCRUMB_LEAF_MAX_CHARS
            and not BREADCRUMB_NOT_CRUMB_RE.search(candidate)
        ):
            last_pos = pos
            expect_leaf = False
            continue
        break

    remainder = "\n".join(lines[scan[last_pos] + 1 :])
    return normalize_text(remainder)


def clean_raw_text(text: str) -> str:
    return _strip_breadcrumb_lines(text)


def _split_leading_clause_prefix(
    content: str,
    clause_number: str | None,
) -> tuple[str | None, str]:
    compact_clause = re.sub(r"\s+", "", clause_number or "")
    if not compact_clause:
        return None, content
    clause_pattern = r"\s*".join(re.escape(ch) for ch in compact_clause)
    if compact_clause.endswith(("）", ")")):
        # 右括号已构成条款号边界，允许其后直接接正文或分隔标点。
        match = re.match(
            rf"^\s*({clause_pattern})(?:\s*([：:、.．])\s*|\s*)",
            content,
        )
    else:
        # 兼容“一、首页>>”“第一条：首页>>”等标点紧贴条款号的无空格写法。
        match = re.match(
            rf"^\s*({clause_pattern})(?:\s*([：:、.．)）])\s*|\s+|$)",
            content,
        )
    if match is None:
        return None, content
    prefix = match.group(1)
    separator_punctuation = match.group(2)
    if separator_punctuation:
        prefix = f"{prefix}{separator_punctuation}"
    return prefix, content[match.end() :]


def clean_chunk_content(content: str, clause_number: str | None) -> str:
    """清理 chunk 正文开头的面包屑；若剥离后无实质内容则返回空串表示应删除。"""

    prefix, body = _split_leading_clause_prefix(content, clause_number)
    if prefix is not None:
        cleaned_body = _strip_breadcrumb_lines(body)
        if not cleaned_body:
            return ""
        if cleaned_body.startswith("|"):
            separator = "\n"
        elif prefix.endswith(("：", ":", "、", ".", "．", "）", ")")):
            # 保留原条款号自带的顿号/冒号等格式，避免额外拼接空格。
            separator = ""
        else:
            separator = " "
        return f"{prefix}{separator}{cleaned_body}".strip()
    return _strip_breadcrumb_lines(content)


def _preview(text: str, limit: int = 180) -> str:
    compact = text.replace("\n", "\\n")
    if len(compact) <= limit:
        return compact
    return f"{compact[:limit]}..."


async def collect_plans(session: AsyncSession) -> list[DocumentPlan]:
    marker_filters = [PolicyDocument.raw_text.contains(marker) for marker in BREADCRUMB_MARKERS]
    chunk_subq = (
        select(PolicyChunk.document_id)
        .where(or_(*[PolicyChunk.content.contains(marker) for marker in BREADCRUMB_MARKERS]))
        .distinct()
    )
    docs = list(
        await session.scalars(
            select(PolicyDocument)
            .where(
                PolicyDocument.source_portal == "xsgl",
                or_(*marker_filters, PolicyDocument.id.in_(chunk_subq)),
            )
            .order_by(PolicyDocument.id)
        )
    )
    plans: list[DocumentPlan] = []
    for doc in docs:
        old_raw = doc.raw_text or ""
        new_raw = clean_raw_text(old_raw) if has_breadcrumb_noise(old_raw) else old_raw
        raw_changed = bool(new_raw) and new_raw != old_raw
        chunks = list(
            await session.scalars(
                select(PolicyChunk)
                .where(PolicyChunk.document_id == doc.id)
                .order_by(PolicyChunk.chunk_index, PolicyChunk.id)
            )
        )
        chunk_plans: list[ChunkPlan] = []
        for chunk in chunks:
            if not has_breadcrumb_noise(chunk.content):
                continue
            new_content = clean_chunk_content(chunk.content, chunk.clause_number)
            if not new_content:
                chunk_plans.append(
                    ChunkPlan(
                        chunk_id=chunk.id,
                        chunk_index=chunk.chunk_index,
                        clause_number=chunk.clause_number,
                        section_title=chunk.section_title,
                        action="DELETE",
                        old_content=chunk.content,
                        new_content="",
                    )
                )
            elif new_content != chunk.content:
                chunk_plans.append(
                    ChunkPlan(
                        chunk_id=chunk.id,
                        chunk_index=chunk.chunk_index,
                        clause_number=chunk.clause_number,
                        section_title=chunk.section_title,
                        action="UPDATE",
                        old_content=chunk.content,
                        new_content=new_content,
                    )
                )
        if raw_changed or chunk_plans:
            plans.append(
                DocumentPlan(
                    doc_id=doc.id,
                    status=doc.status,
                    title=doc.title,
                    old_raw_text=old_raw,
                    new_raw_text=new_raw,
                    raw_changed=raw_changed,
                    chunk_plans=chunk_plans,
                )
            )
    return plans


def print_plans(plans: list[DocumentPlan], *, apply_mode: bool) -> tuple[int, int, int]:
    mode_label = "APPLY" if apply_mode else "DRY-RUN"
    print(f"[{mode_label}] 命中 xsgl 脏文档数：{len(plans)}")
    updated_chunks = 0
    deleted_chunks = 0
    raw_updated = 0
    for plan in plans:
        print(
            f"\n- DOC id={plan.doc_id} status={plan.status} title={plan.title!r}"
        )
        if plan.raw_changed:
            raw_updated += 1
            print(f"  raw_text BEFORE: {_preview(plan.old_raw_text, 140)}")
            print(f"  raw_text AFTER : {_preview(plan.new_raw_text, 140)}")
        for cp in plan.chunk_plans:
            if cp.action == "DELETE":
                deleted_chunks += 1
            else:
                updated_chunks += 1
            print(
                f"  [{cp.action}] chunk_id={cp.chunk_id} idx={cp.chunk_index} "
                f"clause={cp.clause_number!r} section={cp.section_title!r}"
            )
            print(f"    BEFORE: {_preview(cp.old_content)}")
            if cp.action == "DELETE":
                print("    AFTER : <DELETE>")
            else:
                print(f"    AFTER : {_preview(cp.new_content)}")

    print(
        f"\n汇总：文档 {len(plans)} 份 | raw_text 更新 {raw_updated} 份 | "
        f"chunk 更新 {updated_chunks} 条 | chunk 删除 {deleted_chunks} 条 | "
        f"需重算 embedding {updated_chunks} 条"
    )
    return raw_updated, updated_chunks, deleted_chunks


async def apply_plans(
    session: AsyncSession,
    plans: list[DocumentPlan],
    *,
    embedding_client: ZhipuEmbeddingClient | None = None,
) -> int:
    modified_chunks: list[PolicyChunk] = []
    docs_with_deletions: set[int] = set()

    for plan in plans:
        doc = await session.get(PolicyDocument, plan.doc_id)
        if doc is None:
            continue
        if plan.raw_changed:
            doc.raw_text = plan.new_raw_text
            new_hash = sha256_text(plan.new_raw_text)
            conflict_id = await session.scalar(
                select(PolicyDocument.id).where(
                    PolicyDocument.content_hash == new_hash,
                    PolicyDocument.id != doc.id,
                )
            )
            if conflict_id is None:
                doc.content_hash = new_hash
            else:
                print(
                    f"警告：DOC id={doc.id} 新 content_hash 与 DOC id={conflict_id} 冲突，保留原 hash",
                    file=sys.stderr,
                )

        for cp in plan.chunk_plans:
            if cp.action == "DELETE":
                await session.execute(
                    delete(PolicyChunk).where(PolicyChunk.id == cp.chunk_id)
                )
                docs_with_deletions.add(doc.id)
                continue
            chunk = await session.get(PolicyChunk, cp.chunk_id)
            if chunk is None:
                continue
            chunk.content = cp.new_content
            chunk.token_count = estimate_token_count(cp.new_content)
            modified_chunks.append(chunk)

    if docs_with_deletions:
        await session.flush()
        for doc_id in sorted(docs_with_deletions):
            remaining = list(
                await session.scalars(
                    select(PolicyChunk)
                    .where(PolicyChunk.document_id == doc_id)
                    .order_by(PolicyChunk.chunk_index, PolicyChunk.id)
                )
            )
            for new_idx, chunk in enumerate(remaining):
                chunk.chunk_index = new_idx

    if modified_chunks:
        owns_client = embedding_client is None
        client = embedding_client or ZhipuEmbeddingClient()
        try:
            if not client.is_configured:
                raise RuntimeError("智谱 Embedding 未配置 API Key，已回滚")
            outcome = await client.embed_texts(
                [chunk.content for chunk in modified_chunks],
                batch_size=16,
            )
            if len(outcome.vectors) != len(modified_chunks):
                raise RuntimeError("Embedding 返回向量数与待更新 chunk 数不一致，已回滚")
            for chunk, vector in zip(modified_chunks, outcome.vectors, strict=True):
                _store_embedding(session, chunk, vector)
            print(
                f"Embedding 重算完成：{len(modified_chunks)} 条，"
                f"请求 {outcome.request_count} 次，Token {outcome.metadata.prompt_tokens}"
            )
        finally:
            if owns_client:
                await client.aclose()

    return len(modified_chunks)


async def _run(apply_mode: bool) -> int:
    async with AsyncSessionLocal() as session:
        plans = await collect_plans(session)
        print_plans(plans, apply_mode=apply_mode)
        if not apply_mode or not plans:
            return 0
        try:
            await apply_plans(session, plans)
            await session.commit()
        except Exception as exc:
            await session.rollback()
            print(f"清洗失败，已回滚：{exc}", file=sys.stderr)
            return 1
        print("数据库更新已提交。")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="定向清洗学生处（xsgl）存量面包屑脏数据"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预览清洗 diff，不修改数据库（默认）",
    )
    group.add_argument(
        "--apply",
        action="store_true",
        help="执行定向清洗并仅重算改动 chunk 的 embedding",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run(apply_mode=bool(args.apply))))


if __name__ == "__main__":
    main()
