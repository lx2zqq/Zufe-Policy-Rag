"""基于原文证据抽取 10 项办事流程清单。

用法：
    python scripts/build_process_checklists.py --dry-run
    python scripts/build_process_checklists.py --only 缓考申请
    python scripts/build_process_checklists.py

脚本只使用数据库中的办事指南、通知与现行有效政策条款，未在原文中出现的信息
一律保持“未在公开材料中找到”，禁止模型补全或猜测。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import select  # noqa: E402

from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models.notice import NoticeSnapshot, ProcessChecklist  # noqa: E402
from app.models.policy import PolicyChunk, PolicyDocument  # noqa: E402
from app.services.ingestion.process_defaults import (  # noqa: E402
    CHECKLIST_KEYS,
    missing_checklist_template,
    normalize_checklist_fields,
)
from app.services.llm.deepseek import DeepSeekClient  # noqa: E402
from app.services.qa.service import PROCESS_KEYWORDS  # noqa: E402

logger = logging.getLogger("build_process_checklists")

MAX_EVIDENCE = 8
MAX_EVIDENCE_CHARS = 2000
GUIDE_HEAD_CHARS = 1400
GUIDE_TAIL_CHARS = 600
MIN_CONTENT_SCORE = 3
MAX_CHUNKS_PER_POLICY = 3

SYSTEM_PROMPT = """你是浙江财经大学办事流程信息抽取器。必须严格遵守以下规则：
1. 只能使用用户提供的“原文证据”，不得使用外部知识、常识或推测补全。
2. 任何未在原文证据中明确出现的信息，必须严格输出“未在公开材料中找到”，不得改写、扩写或编造。
3. steps 必须是字符串数组；若原文没有明确步骤，输出 ["未在公开材料中找到"]。
4. materials、location、deadline、basis_clauses 均为字符串；缺失时输出“未在公开材料中找到”。
5. 只输出一个 JSON 对象，不要输出 Markdown、解释或任何额外文字。
JSON 格式：{"steps": ["..."], "materials": "...", "location": "...", "deadline": "...", "basis_clauses": "..."}"""


@dataclass(slots=True)
class EvidenceItem:
    kind: Literal["policy", "notice"]
    record_id: int
    title: str
    content: str
    score: int
    notice_type: str | None = None
    clause_number: str | None = None
    doc_number: str | None = None
    source_url: str | None = None


def _keywords_for(process_name: str) -> tuple[str, ...]:
    keywords = list(PROCESS_KEYWORDS.get(process_name, ()))
    if process_name not in keywords:
        keywords.insert(0, process_name)
    for suffix in ("申请", "办理"):
        if process_name.endswith(suffix) and len(process_name) > len(suffix) + 1:
            stem = process_name[: -len(suffix)]
            if stem not in keywords:
                keywords.append(stem)
    return tuple(dict.fromkeys(keywords))


def _score_evidence(
    keywords: tuple[str, ...],
    title: str,
    content: str,
) -> tuple[int, int]:
    """返回标题得分与正文得分；正文每个核心词最多累计 3 次。"""

    title_score = sum(5 for keyword in keywords if keyword in title)
    content_score = sum(min(content.count(keyword), 3) for keyword in keywords)
    return title_score, content_score


def _passes_relevance(title_score: int, content_score: int) -> bool:
    """标题命中核心词，或正文达到最低命中次数，才允许作为证据。"""

    return title_score > 0 or content_score >= MIN_CONTENT_SCORE


def _collect_notice_evidence(
    notices: list[NoticeSnapshot],
    keywords: tuple[str, ...],
) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []
    for notice in notices:
        content = (notice.content or "").strip() or notice.title
        title_score, content_score = _score_evidence(keywords, notice.title, content)
        if not _passes_relevance(title_score, content_score):
            continue
        score = title_score + content_score
        if notice.notice_type == "guide":
            score += 4
        elif notice.notice_type == "notice":
            score += 1
        items.append(
            EvidenceItem(
                kind="notice",
                record_id=notice.id,
                title=notice.title,
                content=content,
                score=score,
                notice_type=notice.notice_type,
                source_url=notice.source_url,
            )
        )
    order = {"guide": 0, "notice": 1, "calendar": 2}
    items.sort(
        key=lambda item: (
            -item.score,
            order.get(item.notice_type or "", 3),
            item.record_id,
        )
    )
    return items


def _collect_policy_evidence(
    rows: list[Any],
    keywords: tuple[str, ...],
) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []
    for chunk, document in rows:
        content = "\n".join(
            part
            for part in (chunk.section_title or "", chunk.content or "")
            if part
        )
        title_score, content_score = _score_evidence(keywords, document.title, content)
        if not _passes_relevance(title_score, content_score):
            continue
        score = title_score + content_score
        items.append(
            EvidenceItem(
                kind="policy",
                record_id=document.id,
                title=document.title,
                content=content,
                score=score,
                clause_number=chunk.clause_number,
                doc_number=document.doc_number,
                source_url=document.source_url,
            )
        )
    items.sort(key=lambda item: (-item.score, item.record_id, item.clause_number or ""))
    return items


def _select_evidence(
    notice_items: list[EvidenceItem],
    policy_items: list[EvidenceItem],
    limit: int = MAX_EVIDENCE,
) -> list[EvidenceItem]:
    """指南保留一半配额，其余优先政策依据，避免只抽到通知而缺少条款。"""

    selected: list[EvidenceItem] = []
    selected_keys: set[tuple[str, int, str | None]] = set()
    policy_counts: dict[int, int] = {}

    def take(pool: list[EvidenceItem]) -> None:
        for item in pool:
            if len(selected) >= limit:
                return
            key = (item.kind, item.record_id, item.clause_number)
            if key in selected_keys:
                continue
            if item.kind == "policy" and policy_counts.get(item.record_id, 0) >= (
                MAX_CHUNKS_PER_POLICY
            ):
                continue
            selected.append(item)
            selected_keys.add(key)
            if item.kind == "policy":
                policy_counts[item.record_id] = policy_counts.get(item.record_id, 0) + 1

    take(notice_items[: limit // 2])
    take(policy_items)
    take(notice_items)
    selected.sort(key=lambda item: (-item.score, item.kind, item.record_id))
    return selected


def _is_placeholder_checklist(checklist: ProcessChecklist) -> bool:
    """仅把占位/空清单视为可自动刷新，避免覆写人工维护内容。"""

    return normalize_checklist_fields(checklist.steps_json) == missing_checklist_template()


def _truncate_evidence_content(content: str, notice_type: str | None) -> str:
    """指南超长时保留头尾，确保文末办理地点与截止时间不被截断。"""

    if len(content) <= MAX_EVIDENCE_CHARS:
        return content
    if notice_type == "guide":
        return (
            f"{content[:GUIDE_HEAD_CHARS]}\n"
            "……（中间内容省略，保留开头与文末办理信息）……\n"
            f"{content[-GUIDE_TAIL_CHARS:]}"
        )
    return content[:MAX_EVIDENCE_CHARS]


def _format_evidence(evidence: list[EvidenceItem]) -> str:
    lines: list[str] = []
    for index, item in enumerate(evidence, start=1):
        if item.kind == "notice":
            type_label = f"通知快照（{item.notice_type or 'notice'}）"
            meta = item.source_url or ""
        else:
            type_label = "正式政策"
            meta_parts = [part for part in (item.doc_number, item.clause_number) if part]
            meta = "｜".join(meta_parts) or (item.source_url or "")
        lines.append(
            f"[{index}] 类型：{type_label}｜标题：{item.title}\n"
            f"来源：{meta or '未标注'}\n"
            f"原文：{_truncate_evidence_content(item.content, item.notice_type)}"
        )
    return "\n\n".join(lines)


def _parse_json_object(content: str) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        if start < 0:
            raise ValueError("DeepSeek 未返回合法 JSON 对象") from None
        try:
            # raw_decode 只消费首个完整 JSON 对象，可忽略尾随解释文字。
            payload, _end = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError:
            raise ValueError("DeepSeek 未返回合法 JSON 对象") from None
    if not isinstance(payload, dict):
        raise ValueError("DeepSeek 返回的 JSON 不是对象")
    return payload


async def _extract_fields(
    client: DeepSeekClient,
    process_name: str,
    evidence: list[EvidenceItem],
) -> dict[str, Any]:
    if not evidence:
        logger.info("流程「%s」未匹配到原文证据，保持占位", process_name)
        return normalize_checklist_fields({})

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"办事事项：{process_name}\n\n"
                f"原文证据（共 {len(evidence)} 条）：\n{_format_evidence(evidence)}"
            ),
        },
    ]
    result = await client.chat(
        messages,
        temperature=0,
        max_tokens=1200,
        response_format={"type": "json_object"},
    )
    payload = _parse_json_object(result.content)
    return normalize_checklist_fields(
        {key: payload.get(key) for key in CHECKLIST_KEYS}
    )


def _unique_ids(items: list[EvidenceItem], kind: str) -> list[int]:
    return list(
        dict.fromkeys(item.record_id for item in items if item.kind == kind)
    )


def _print_dry_run(
    checklist: ProcessChecklist,
    fields: dict[str, Any],
    evidence: list[EvidenceItem],
) -> None:
    print(
        json.dumps(
            {
                "process_name": checklist.process_name,
                "category": checklist.category,
                "fields": fields,
                "source_doc_ids": _unique_ids(evidence, "policy"),
                "source_notice_ids": _unique_ids(evidence, "notice"),
                "evidence": [
                    {
                        "kind": item.kind,
                        "id": item.record_id,
                        "title": item.title,
                        "score": item.score,
                    }
                    for item in evidence
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


async def _run(*, only: str | None, dry_run: bool, overwrite: bool = False) -> int:
    async with AsyncSessionLocal() as session:
        processes = list(
            await session.scalars(
                select(ProcessChecklist).order_by(ProcessChecklist.id)
            )
        )
        if only:
            processes = [
                process
                for process in processes
                if process.process_name == only or only in process.process_name
            ]
            if not processes:
                print(f"未找到匹配的办事流程：{only}", file=sys.stderr)
                return 1
        if not processes:
            print("数据库中没有办事流程清单，请先执行 ingest_corpus.py", file=sys.stderr)
            return 1

        notices = list(
            await session.scalars(
                select(NoticeSnapshot)
                .where(NoticeSnapshot.is_expired.is_(False))
                .order_by(NoticeSnapshot.id.desc())
            )
        )
        policy_rows = list(
            (
                await session.execute(
                    select(PolicyChunk, PolicyDocument)
                    .join(
                        PolicyDocument,
                        PolicyChunk.document_id == PolicyDocument.id,
                    )
                    .where(PolicyDocument.status == "effective")
                    .order_by(PolicyDocument.id, PolicyChunk.chunk_index)
                )
            ).all()
        )

        client = DeepSeekClient()
        failures = 0
        try:
            if not client.is_configured:
                print(
                    "DeepSeek 未配置 API Key，无法执行证据抽取。",
                    file=sys.stderr,
                )
                return 1

            skipped = 0
            for checklist in processes:
                if not overwrite and not _is_placeholder_checklist(checklist):
                    skipped += 1
                    logger.info(
                        "流程「%s」已有内容，默认跳过；如需覆写请加 --overwrite",
                        checklist.process_name,
                    )
                    continue
                keywords = _keywords_for(checklist.process_name)
                notice_items = _collect_notice_evidence(notices, keywords)
                policy_items = _collect_policy_evidence(policy_rows, keywords)
                evidence = _select_evidence(notice_items, policy_items)
                try:
                    fields = await _extract_fields(
                        client,
                        checklist.process_name,
                        evidence,
                    )
                except Exception as exc:
                    logger.exception("流程「%s」抽取失败：%s", checklist.process_name, exc)
                    failures += 1
                    continue

                if dry_run:
                    _print_dry_run(checklist, fields, evidence)
                    continue

                checklist.steps_json = fields
                checklist.source_doc_ids = _unique_ids(evidence, "policy")
                checklist.source_notice_ids = _unique_ids(evidence, "notice")
                await session.commit()
                logger.info(
                    "流程「%s」已更新：证据 %s 条，政策 %s 份，通知 %s 条",
                    checklist.process_name,
                    len(evidence),
                    len(checklist.source_doc_ids),
                    len(checklist.source_notice_ids),
                )
        finally:
            await client.aclose()

    mode_label = "dry-run（未写库）" if dry_run else "已写回数据库"
    print(
        f"流程清单抽取完成：处理 {len(processes)} 项，跳过 {skipped} 项，"
        f"失败 {failures} 项，{mode_label}"
    )
    return 1 if failures else 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="基于原文证据抽取办事流程清单（严格占位，禁止编造）"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印抽取结果，不写回数据库",
    )
    parser.add_argument(
        "--only",
        type=str,
        default=None,
        help="仅处理指定流程名称（支持名称子串匹配）",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="强制覆写已含人工维护内容的清单（默认仅更新占位/空清单）",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    raise SystemExit(
        asyncio.run(
            _run(
                only=args.only,
                dry_run=args.dry_run,
                overwrite=args.overwrite,
            )
        )
    )


if __name__ == "__main__":
    main()
