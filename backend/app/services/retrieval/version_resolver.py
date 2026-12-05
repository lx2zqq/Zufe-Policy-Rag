"""版本解析与 Pre-filtering（检索前过滤）。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.policy import PolicyDocument, PolicyRelation
from app.services.ingestion.metadata_extractor import normalize_doc_number
from app.services.retrieval.bm25_index import tokenize
from app.services.retrieval.types import (
    QuerySlots,
    VersionContext,
    VersionDocument,
    VersionRelationInfo,
)

STATUS_LABELS = {
    "effective": "现行有效",
    "repealed": "已废止",
    "pending_review": "待核验",
}
HISTORICAL_INTENTS = {"version_check", "version_compare"}
GENERIC_TITLE_TOKENS = {
    "管理办法",
    "办法",
    "规定",
    "细则",
    "实施方案",
    "实施",
    "通知",
    "公告",
    "浙江财经大学",
    "本科生",
    "学生",
}
DOC_NUMBER_YEAR_RE = re.compile(r"[〔\[（(]\s*((?:19|20)\d{2})\s*[〕\]）)]")
TITLE_VERSION_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})\s*(?:年)?\s*(?:修订版|修订|修正|版本|版)"
)
QUOTED_TITLE_RE = re.compile(r"《([^》]{2,100})》")
DOC_NUMBER_IN_QUESTION_RE = re.compile(
    r"[一-龥A-Za-z]{2,16}\s*[〔\[\(（]\s*(?:19|20)\d{2}\s*"
    r"[〕\]\)）]\s*\d{1,5}\s*号"
)
ANCHOR_INTENTS = {"policy_qa", "process_query"}
VERSION_SUFFIX_RE = re.compile(
    r"[（(][^）)]*(?:(?:19|20)\d{2}\s*年?\s*)?"
    r"(?:修订版|修订|修正|试行|暂行|草案|版本|版)[^）)]*[）)]"
)


@dataclass(slots=True)
class _DocInfo:
    document: PolicyDocument
    normalized_title: str
    version_year: str | None


class VersionResolver:
    """根据意图、年级与类别筛选有效文档，并梳理版本关系。"""

    async def resolve(
        self,
        session: AsyncSession,
        slots: QuerySlots,
        *,
        question: str,
    ) -> VersionContext:
        documents = list(
            await session.scalars(select(PolicyDocument).order_by(PolicyDocument.id))
        )
        relations = list(
            await session.scalars(select(PolicyRelation).order_by(PolicyRelation.id))
        )
        infos = {document.id: _build_doc_info(document) for document in documents}

        _infer_version_years(infos, relations)
        historical = slots.intent in HISTORICAL_INTENTS

        if historical:
            matched_ids = _matching_document_ids(question, slots, documents)
            included_ids = _expand_relation_closure(matched_ids, relations)
            if not included_ids:
                included_ids = {document.id for document in documents}
                warnings_note = "未定位到具体政策标题，已放开历史库并结合检索结果判断版本。"
            else:
                warnings_note = None
            # 版本状态/对比问题只判断历史沿革，不以当前年级截断旧版记录。
            valid_doc_ids = sorted(included_ids)
        else:
            warnings_note = None
            valid_doc_ids = [
                document.id
                for document in documents
                if document.status == "effective"
                and _grade_matches(document.applicable_grades, slots.grade)
                and _student_type_matches(
                    document.applicable_student_types,
                    slots.student_type,
                )
            ]

        active_infos = [infos[doc_id] for doc_id in valid_doc_ids if doc_id in infos]
        conflict_titles = _detect_conflicts(active_infos)
        anchor_doc_ids = (
            sorted(_anchor_document_ids(question, documents))
            if slots.intent in ANCHOR_INTENTS
            else []
        )

        target_year = slots.time_ref if slots.time_ref and slots.time_ref.isdigit() else None
        target_ids: set[int] = set()
        warnings: list[str] = []
        if warnings_note:
            warnings.append(warnings_note)
        if historical and target_year:
            target_ids = {
                doc_id
                for doc_id in valid_doc_ids
                if infos[doc_id].version_year == target_year
            }
            if not target_ids:
                warnings.append(
                    f"未找到与 {target_year} 对应的版本记录，请核对版本年份或文号。"
                )
            for doc_id in sorted(target_ids):
                document = infos[doc_id].document
                if document.status != "effective":
                    warnings.append(
                        f"{target_year} 版《{document.title}》当前状态为"
                        f"{STATUS_LABELS.get(document.status, document.status)}，"
                        "不能作为现行有效依据。"
                    )

        included_docs = [infos[doc_id] for doc_id in valid_doc_ids if doc_id in infos]
        if historical and included_docs and not any(
            info.document.status == "effective" for info in included_docs
        ):
            warnings.append(
                "该事项没有现行有效版本，历史版本只能说明沿革，不能直接作为现行依据。"
            )
        if any(info.document.status == "pending_review" for info in included_docs):
            warnings.append("存在待核验版本，系统不会将其作为确定性回答依据。")
        if conflict_titles:
            warnings.append("检测到同一事项存在多个现行有效版本，回答将提示版本冲突。")

        relation_infos = [
            VersionRelationInfo(
                new_doc_id=relation.new_doc_id,
                old_doc_id=relation.old_doc_id,
                relation_type=relation.relation_type,
                evidence_clause=relation.evidence_clause,
            )
            for relation in relations
            if relation.new_doc_id in valid_doc_ids and relation.old_doc_id in valid_doc_ids
        ]

        return VersionContext(
            valid_doc_ids=valid_doc_ids,
            anchor_doc_ids=anchor_doc_ids,
            included_history=historical,
            version_conflict=bool(conflict_titles),
            conflict_titles=conflict_titles,
            matched_documents=[
                VersionDocument(
                    id=info.document.id,
                    title=info.document.title,
                    doc_number=info.document.doc_number,
                    status=info.document.status,
                    issue_date=info.document.issue_date.isoformat()
                    if info.document.issue_date
                    else None,
                    source_url=info.document.source_url,
                    version_year=info.version_year,
                    is_target=info.document.id in target_ids,
                )
                for info in included_docs
            ],
            relations=relation_infos,
            warnings=warnings,
        )


def _build_doc_info(document: PolicyDocument) -> _DocInfo:
    return _DocInfo(
        document=document,
        normalized_title=normalize_policy_title(document.title),
        version_year=_version_year_from_document(document),
    )


def normalize_policy_title(title: str) -> str:
    """去除年份、年级与修订标记，仅用于同一事项聚类。"""

    text = VERSION_SUFFIX_RE.sub("", title)
    text = re.sub(
        r"(?<!\d)(?:19|20)\d{2}\s*年?\s*(?:修订版|修订|修正|版本|版)",
        "",
        text,
    )
    text = re.sub(r"(?<!\d)(?:19|20)\d{2}\s*级?", "", text)
    text = re.sub(r"[（(]\s*[）)]", "", text)
    return re.sub(r"\s+", "", text).strip("《》")


def _version_year_from_document(document: PolicyDocument) -> str | None:
    if document.doc_number:
        match = DOC_NUMBER_YEAR_RE.search(document.doc_number)
        if match:
            return match.group(1)
    title_match = TITLE_VERSION_RE.search(document.title or "")
    if title_match:
        return title_match.group(1)
    if document.issue_date:
        return str(document.issue_date.year)
    return None


def _infer_version_years(
    infos: dict[int, _DocInfo],
    relations: list[PolicyRelation],
) -> None:
    """从废止条款中的旧文号补全缺失年份，例如“浙财大学〔2020〕6号”。"""

    for relation in relations:
        old_info = infos.get(relation.old_doc_id)
        if old_info is None or old_info.version_year:
            continue
        year = _infer_year_from_evidence(relation.evidence_clause or "")
        if year:
            old_info.version_year = year


def _infer_year_from_evidence(evidence: str) -> str | None:
    if not evidence:
        return None
    # 优先匹配“原《……》（浙财大学〔2020〕6号）同时废止”里的文号。
    original_clause = re.search(r"原[^。；]{0,160}", evidence)
    scope = original_clause.group(0) if original_clause else evidence
    years = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", scope)
    return years[-1] if years else None


def _anchor_document_ids(
    question: str,
    documents: list[PolicyDocument],
) -> set[int]:
    """仅对用户明确点名的《标题》或文号做锚定，避免把泛化问句锁死到单文档。"""

    effective = [document for document in documents if document.status == "effective"]
    quoted_titles = QUOTED_TITLE_RE.findall(question)
    if quoted_titles:
        matched = [
            document
            for document in effective
            if _title_matches_any(document.title, quoted_titles)
        ]
        anchored = _single_title_group(matched)
        if anchored:
            return anchored
        # 书名号可能只是泛指或未命中，继续用文号匹配兜底。

    doc_numbers = DOC_NUMBER_IN_QUESTION_RE.findall(question)
    if doc_numbers:
        normalized_numbers = {normalize_doc_number(value) for value in doc_numbers}
        matched = [
            document
            for document in effective
            if document.doc_number
            and normalize_doc_number(document.doc_number) in normalized_numbers
        ]
        return _single_title_group(matched)
    return set()


def _title_matches_any(title: str, hints: list[str]) -> bool:
    normalized_title = normalize_policy_title(title)
    for hint in hints:
        normalized_hint = normalize_policy_title(hint)
        if not normalized_hint:
            continue
        if (
            normalized_hint == normalized_title
            or normalized_hint in normalized_title
            or normalized_title in normalized_hint
        ):
            return True
    return False


def _single_title_group(documents: list[PolicyDocument]) -> set[int]:
    """只有命中同一标题组时才锚定；同时点名多份不同政策则不锚定。"""

    groups: dict[str, list[PolicyDocument]] = {}
    for document in documents:
        groups.setdefault(normalize_policy_title(document.title), []).append(document)
    if len(groups) != 1:
        return set()
    return {document.id for document in next(iter(groups.values()))}


def _matching_document_ids(
    question: str,
    slots: QuerySlots,
    documents: list[PolicyDocument],
) -> set[int]:
    quoted_titles = QUOTED_TITLE_RE.findall(question)
    if quoted_titles:
        matched = {
            document.id
            for document in documents
            if any(title_hint in document.title for title_hint in quoted_titles)
        }
        if matched:
            return matched

    doc_numbers = DOC_NUMBER_IN_QUESTION_RE.findall(question)
    if doc_numbers:
        normalized_numbers = {normalize_doc_number(value) for value in doc_numbers}
        matched = {
            document.id
            for document in documents
            if document.doc_number
            and normalize_doc_number(document.doc_number) in normalized_numbers
        }
        if matched:
            return matched

    if slots.policy_topic:
        topic_matches = {
            document.id
            for document in documents
            if slots.policy_topic in document.title
        }
        if topic_matches:
            return topic_matches

    question_tokens = {
        token
        for token in tokenize(question)
        if len(token) >= 2 and token not in GENERIC_TITLE_TOKENS
    }
    if not question_tokens:
        return set()
    return {
        document.id
        for document in documents
        if any(token in document.title for token in question_tokens)
    }


def _expand_relation_closure(
    seed_ids: set[int],
    relations: list[PolicyRelation],
) -> set[int]:
    included = set(seed_ids)
    changed = True
    while changed:
        changed = False
        for relation in relations:
            if relation.new_doc_id in included or relation.old_doc_id in included:
                before = len(included)
                included.add(relation.new_doc_id)
                included.add(relation.old_doc_id)
                changed = changed or len(included) != before
    return included


def _detect_conflicts(infos: list[_DocInfo]) -> list[str]:
    groups: dict[str, list[PolicyDocument]] = {}
    for info in infos:
        if info.document.status != "effective":
            continue
        groups.setdefault(info.normalized_title, []).append(info.document)

    conflict_titles: list[str] = []
    for documents in groups.values():
        if len(documents) < 2:
            continue
        # 适用年级或学生类别互斥的文档通常是并行规则，而非版本冲突。
        if any(
            _scope_overlaps(left, right)
            for index, left in enumerate(documents)
            for right in documents[index + 1 :]
        ):
            conflict_titles.append(documents[0].title)
    return conflict_titles


def _scope_overlaps(left: PolicyDocument, right: PolicyDocument) -> bool:
    return _grade_scopes_overlap(
        left.applicable_grades,
        right.applicable_grades,
    ) and _student_type_scopes_overlap(
        left.applicable_student_types,
        right.applicable_student_types,
    )


def _grade_scopes_overlap(
    left: list[str] | None,
    right: list[str] | None,
) -> bool:
    if not left or not right or "all" in left or "all" in right:
        return True
    return any(
        _grade_values_overlap(str(left_value), str(right_value))
        for left_value in left
        for right_value in right
    )


def _grade_values_overlap(left: str, right: str) -> bool:
    left_value = left.strip().removesuffix("级")
    right_value = right.strip().removesuffix("级")
    if left_value == right_value:
        return True
    left_threshold = left_value.endswith("+")
    right_threshold = right_value.endswith("+")
    left_number = left_value[:-1] if left_threshold else left_value
    right_number = right_value[:-1] if right_threshold else right_value
    if left_threshold and right_threshold:
        return True
    if left_threshold and left_number.isdigit() and right_number.isdigit():
        return int(right_number) >= int(left_number)
    if right_threshold and left_number.isdigit() and right_number.isdigit():
        return int(left_number) >= int(right_number)
    return False


def _student_type_scopes_overlap(
    left: list[str] | None,
    right: list[str] | None,
) -> bool:
    if not left or not right or "all" in left or "all" in right:
        return True
    return bool(set(left) & set(right))


def _grade_matches(grades: list[str] | None, user_grade: str | None) -> bool:
    if not user_grade:
        return True
    if not grades or "all" in grades:
        return True
    for grade in grades:
        if grade == user_grade:
            return True
        if grade.endswith("+") and grade[:-1].isdigit() and user_grade.isdigit():
            if int(user_grade) >= int(grade[:-1]):
                return True
    return False


def _student_type_matches(student_types: list[str] | None, user_type: str | None) -> bool:
    if not user_type:
        return True
    if not student_types or "all" in student_types:
        return True
    return user_type in student_types
