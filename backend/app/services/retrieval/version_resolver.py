"""版本解析与 Pre-filtering（检索前过滤）。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.policy import STUDENT_QA_EXCLUDED_CATEGORY, PolicyDocument, PolicyRelation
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
    # 校名/通用公文词与版本意图词不作为标题匹配依据，避免 OR 命中大量无关文档。
    "浙江",
    "财经",
    "大学",
    "管理",
    "本科",
    "专业",
    "研究",
    "有效",
    "现行",
    "失效",
    "作废",
    "废止",
    "替代",
    "取代",
    "新旧",
    "版本",
    "年版",
    "修订",
    "修订版",
    "对比",
    "比较",
    "区别",
    "差异",
    "不同",
    "变化",
    "哪个",
    "哪一版",
    "什么",
    "怎么",
    "如何",
    "哪些",
    "是否",
    "可以",
    "能否",
    "请问",
    "一下",
    "具体",
    "标准",
    "要求",
    "条件",
    "流程",
    "材料",
    "时间",
    "地点",
    "内容",
    "情况",
    "问题",
    "第二",
    "第三",
}
_ARTICLE_TOKEN_RE = re.compile(r"^第?[零〇一二两三四五六七八九十百千0-9]+(?:条|章|节|款|项)?$")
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
# 对比/沿革类问句需要保留完整修订链；仅问某一年份的具体条款时应收窄证据池。
FULL_CHAIN_QUERY_RE = re.compile(
    r"对比|比较|区别|差异|变化|相比|差别|新旧|沿革|历史版本|历任|"
    r"修订历史|修订情况|版本变化|哪个版本|哪一版|版本状态"
)
FULL_CHAIN_EVIDENCE_RE = re.compile(r"依据|出处|来源|沿革|历史|为什么|为何")
FULL_CHAIN_VERSION_RE = re.compile(
    r"废止|失效|作废|替代|修订|版本|旧版|新版|现行"
)
VERSION_SUFFIX_RE = re.compile(
    r"[（(][^）)]*(?:(?:19|20)\d{2}\s*年?\s*)?"
    r"(?:修订版|修订|修正|试行|暂行|草案|版本|版)[^）)]*[）)]"
)
# 兼容历史脏数据中的“2025级”“25级+”“2025-”等写法。
GRADE_VALUE_RE = re.compile(r"^(?P<year>(?:19|20)\d{2}|\d{2})\s*级?\s*(?P<bound>[+-])?$")
SPECIFIC_GRADUATE_TYPES = {"硕士研究生", "博士研究生"}
CONTINUING_EDUCATION_TYPE = "继续教育本科生"
# “继续教育/自考/成教”等历史标签统一归入继续教育本科生，与全日制普通本科生隔离。
CONTINUING_EDUCATION_MARKERS = ("继续教育", "自考", "成教")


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
            await session.scalars(
                select(PolicyDocument)
                .where(PolicyDocument.category.is_distinct_from(STUDENT_QA_EXCLUDED_CATEGORY))
                .order_by(PolicyDocument.id)
            )
        )
        document_ids = {document.id for document in documents}
        relations = list(
            await session.scalars(
                select(PolicyRelation)
                .where(
                    PolicyRelation.new_doc_id.in_(document_ids),
                    PolicyRelation.old_doc_id.in_(document_ids),
                )
                .order_by(PolicyRelation.id)
            )
        )
        infos = {document.id: _build_doc_info(document) for document in documents}

        _infer_version_years(infos, relations)
        historical = slots.intent in HISTORICAL_INTENTS
        target_year = slots.time_ref if slots.time_ref and slots.time_ref.isdigit() else None
        wants_full_chain = _wants_full_version_chain(question, slots.intent)
        # 指定年份且非对比/沿革/废止依据查询：年份未命中时也不得放开整条废止链。
        year_scoped = bool(target_year and not wants_full_chain)
        # 匹配到的完整版本组，用于 version_notes 提示；valid_doc_ids 只决定检索范围。
        context_doc_ids: set[int] = set()

        if historical:
            # 历史分支仍需按学生类别隔离，仅在同一身份兼容的文档/关系内做版本闭包。
            student_ok_ids = {
                document.id
                for document in documents
                if _student_type_matches(
                    document.applicable_student_types,
                    slots.student_type,
                )
            }
            scoped_documents = [
                document for document in documents if document.id in student_ok_ids
            ]
            scoped_relations = [
                relation
                for relation in relations
                if relation.new_doc_id in student_ok_ids
                and relation.old_doc_id in student_ok_ids
            ]
            matched_ids = _matching_document_ids(question, slots, scoped_documents)
            closure_ids = _expand_relation_closure(matched_ids, scoped_relations)
            specific_reference = _has_specific_policy_reference(question, slots)
            scoped_targets = (
                {
                    doc_id
                    for doc_id in closure_ids
                    if infos[doc_id].version_year == target_year
                }
                if target_year and matched_ids and not wants_full_chain
                else set()
            )
            if scoped_targets:
                # 明确指定年份并命中版本：只放行目标版本及其替代版本。
                included_ids = _scoped_version_ids(
                    scoped_targets,
                    infos,
                    scoped_relations,
                )
                warnings_note = None
            elif year_scoped:
                if matched_ids:
                    # 指定年份在版本链中没有精确匹配：仅保留候选版本组内的现行有效文档。
                    included_ids = _effective_doc_ids(infos, closure_ids)
                    warnings_note = (
                        None
                        if included_ids
                        else "候选政策版本中没有现行有效版本，无法直接作为现行依据。"
                    )
                elif specific_reference:
                    # 明确指向某类/某部政策但未命中时，不放开全库避免无关文档进入证据池。
                    included_ids = set()
                    warnings_note = "未定位到具体政策标题，未放开全库检索。"
                else:
                    # 泛化年份问题无主题线索：仅保留当前身份下现行有效文档。
                    included_ids = _effective_doc_ids(infos, student_ok_ids)
                    warnings_note = "未定位到具体政策标题，仅保留现行有效版本。"
            else:
                if matched_ids:
                    included_ids = closure_ids
                    warnings_note = None
                elif specific_reference:
                    included_ids = set()
                    warnings_note = "未定位到具体政策标题，未放开无依据的历史检索。"
                else:
                    included_ids = set(student_ok_ids)
                    warnings_note = "未定位到具体政策标题，已放开历史库并结合检索结果判断版本。"
            # 版本状态/对比问题只判断历史沿革，不以当前年级截断旧版记录。
            valid_doc_ids = sorted(included_ids)
            context_doc_ids = set(closure_ids) or set(valid_doc_ids)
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
            context_doc_ids = set(valid_doc_ids)

        active_infos = [infos[doc_id] for doc_id in valid_doc_ids if doc_id in infos]
        conflict_titles = _detect_conflicts(active_infos)
        anchor_doc_ids = (
            sorted(_anchor_document_ids(question, [info.document for info in active_infos]))
            if slots.intent in ANCHOR_INTENTS
            else []
        )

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

        if historical:
            # 收窄证据池后仍保留完整版本组的关系，供 version_notes 说明沿革。
            visible_relations = [
                relation
                for relation in relations
                if relation.new_doc_id in context_doc_ids
                and relation.old_doc_id in context_doc_ids
            ]
        else:
            visible_relations = [
                relation
                for relation in relations
                if relation.new_doc_id in valid_doc_ids
                and relation.old_doc_id in valid_doc_ids
            ]
        relation_infos = [
            VersionRelationInfo(
                new_doc_id=relation.new_doc_id,
                old_doc_id=relation.old_doc_id,
                relation_type=relation.relation_type,
                evidence_clause=relation.evidence_clause,
            )
            for relation in visible_relations
        ]
        context_infos = (
            [infos[doc_id] for doc_id in sorted(context_doc_ids) if doc_id in infos]
            if historical
            else included_docs
        )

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
                for info in context_infos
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
            if _title_matches_any(document.title, quoted_titles)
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

    question_tokens = _title_match_tokens(question)
    if not question_tokens:
        return set()
    scored: list[tuple[int, int]] = []
    for document in documents:
        title_tokens = {token for token in tokenize(document.title) if len(token) >= 2}
        overlap = question_tokens & title_tokens
        if not overlap:
            continue
        # 至少覆盖问题一半以上主题词，避免“本科生可以…”单靠“学生”命中无关文件。
        if len(overlap) * 2 <= len(question_tokens):
            continue
        score = sum(len(token) for token in overlap)
        if score < 2:
            continue
        scored.append((score, document.id))
    if not scored:
        return set()
    best_score = max(score for score, _ in scored)
    threshold = max(2, best_score * 0.75)
    return {doc_id for score, doc_id in scored if score >= threshold}


def _title_match_tokens(question: str) -> set[str]:
    tokens: set[str] = set()
    for token in tokenize(question):
        if len(token) < 2 or token.isdigit():
            continue
        if token in GENERIC_TITLE_TOKENS:
            continue
        if _ARTICLE_TOKEN_RE.fullmatch(token):
            continue
        tokens.add(token)
    return tokens


def _has_specific_policy_reference(question: str, slots: QuerySlots) -> bool:
    if slots.policy_topic:
        return True
    if QUOTED_TITLE_RE.search(question) or DOC_NUMBER_IN_QUESTION_RE.search(question):
        return True
    return bool(_title_match_tokens(question))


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


def _wants_full_version_chain(question: str, intent: str) -> bool:
    """判断问题是否真的需要展示完整修订链（对比/沿革/废止依据）。"""

    if intent == "version_compare":
        return True
    if FULL_CHAIN_QUERY_RE.search(question):
        return True
    return bool(
        FULL_CHAIN_EVIDENCE_RE.search(question)
        and FULL_CHAIN_VERSION_RE.search(question)
    )


def _scoped_version_ids(
    target_ids: set[int],
    infos: dict[int, _DocInfo],
    relations: list[PolicyRelation],
) -> set[int]:
    """指定年份时仅放行目标版本及其替代版本。

    - 目标为现行版：只放行目标本身；
    - 目标为历史版：沿“旧版 -> 新版”的废止关系向上找到最近的有效/待核验
      替代版本，不把中间或更早的无关旧版拉进证据池。
    """

    included = set(target_ids)
    successors: dict[int, set[int]] = {}
    for relation in relations:
        successors.setdefault(relation.old_doc_id, set()).add(relation.new_doc_id)

    for target_id in target_ids:
        info = infos.get(target_id)
        if info is None or info.document.status == "effective":
            continue
        frontier = list(successors.get(target_id, ()))
        visited: set[int] = set()
        while frontier:
            candidate_id = frontier.pop(0)
            if candidate_id in visited or candidate_id in target_ids:
                continue
            visited.add(candidate_id)
            candidate = infos.get(candidate_id)
            if candidate is None:
                continue
            if candidate.document.status in {"effective", "pending_review"}:
                included.add(candidate_id)
                break
            frontier.extend(successors.get(candidate_id, ()))
    return included


def _effective_doc_ids(
    infos: dict[int, _DocInfo],
    pool_ids: set[int] | None = None,
) -> set[int]:
    """仅在候选池内保留现行有效文档；候选池为空或全为废止时返回空集合。"""

    scope = set(infos) if pool_ids is None else set(pool_ids)
    return {
        doc_id
        for doc_id in scope
        if infos[doc_id].document.status == "effective"
    }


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


def _normalize_grade_value(value: str) -> str:
    """兼容历史“2025级/+/-”脏数据，统一为四位年份加边界后缀。"""

    text = re.sub(r"\s+", "", str(value))
    match = GRADE_VALUE_RE.fullmatch(text)
    if match is None:
        return text
    year = match.group("year")
    if len(year) == 2:
        year = f"20{year}"
    return f"{year}{match.group('bound') or ''}"


def _grade_bounds(value: str) -> tuple[float, float] | None:
    text = _normalize_grade_value(value)
    if text == "all":
        return (float("-inf"), float("inf"))
    if text.endswith("+") and text[:-1].isdigit():
        return (float(text[:-1]), float("inf"))
    if text.endswith("-") and text[:-1].isdigit():
        return (float("-inf"), float(text[:-1]))
    if text.isdigit():
        year = float(text)
        return (year, year)
    return None


def _grade_values_overlap(left: str, right: str) -> bool:
    left_bounds = _grade_bounds(left)
    right_bounds = _grade_bounds(right)
    if left_bounds is None or right_bounds is None:
        return _normalize_grade_value(left) == _normalize_grade_value(right)
    # 两个闭/半开区间有交集即视为重叠，例如 2025- 与 2024+ 重叠。
    return max(left_bounds[0], right_bounds[0]) <= min(left_bounds[1], right_bounds[1])


def _canonical_student_type(value: str) -> str:
    """把继续教育类历史/口语标签统一为“继续教育本科生”。"""

    text = value.strip()
    if any(marker in text for marker in CONTINUING_EDUCATION_MARKERS):
        return CONTINUING_EDUCATION_TYPE
    return text


def _student_type_value_matches(policy_type: str, user_type: str) -> bool:
    """“研究生”是硕士/博士的上位概念；继续教育与普通本科互不匹配。"""

    policy_value = _canonical_student_type(policy_type)
    user_value = _canonical_student_type(user_type)
    if policy_value == "all" or user_value == "all":
        return True
    if policy_value == user_value:
        return True
    if policy_value == "研究生":
        return user_value in SPECIFIC_GRADUATE_TYPES
    if policy_value in SPECIFIC_GRADUATE_TYPES and user_value == "研究生":
        return True
    return False


def _student_type_scopes_overlap(
    left: list[str] | None,
    right: list[str] | None,
) -> bool:
    if not left or not right or "all" in left or "all" in right:
        return True
    return any(
        _student_type_value_matches(str(left_value).strip(), str(right_value).strip())
        or _student_type_value_matches(str(right_value).strip(), str(left_value).strip())
        for left_value in left
        for right_value in right
    )


def _grade_matches(grades: list[str] | None, user_grade: str | None) -> bool:
    if not user_grade:
        return True
    if not grades:
        return True
    normalized_grades = [_normalize_grade_value(grade) for grade in grades]
    if "all" in normalized_grades:
        return True
    user_value = _normalize_grade_value(user_grade)
    if not user_value.isdigit():
        return False
    user_year = int(user_value)
    for grade in normalized_grades:
        if grade == user_value:
            return True
        if grade.endswith("+") and grade[:-1].isdigit():
            if user_year >= int(grade[:-1]):
                return True
        if grade.endswith("-") and grade[:-1].isdigit():
            if user_year <= int(grade[:-1]):
                return True
    return False


def _student_type_matches(student_types: list[str] | None, user_type: str | None) -> bool:
    if not user_type:
        return True
    if not student_types or "all" in student_types:
        return True
    return any(
        _student_type_value_matches(str(policy_type).strip(), user_type)
        for policy_type in student_types
    )
