"""数据采集与入库流水线的内部数据类型。"""

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

DocumentStatus = Literal["effective", "repealed", "pending_review"]
RelationType = Literal["repeals", "amends", "supersedes"]


@dataclass(slots=True)
class ParsedDocument:
    """解析结果。解析失败时仍保留错误信息，供入库时置为待核验。"""

    text: str = ""
    title: str | None = None
    file_type: str = "unknown"
    content_hash: str = ""
    parse_error: str | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.parse_error is None and bool(self.text)


@dataclass(slots=True)
class ExtractedMetadata:
    """从正文抽取并校验后的政策元数据。"""

    title: str | None
    doc_number: str | None
    issue_date: date | None
    effective_date: date | None
    applicable_grades: list[str]
    applicable_student_types: list[str]
    status: DocumentStatus
    review_reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class PolicyChunkData:
    """待写入 policy_chunks 的单个语义切片。"""

    clause_number: str | None
    section_title: str | None
    content: str
    token_count: int
    chunk_index: int
    metadata_json: dict[str, Any]


@dataclass(slots=True)
class RelationCandidate:
    """正文中识别出的版本关系候选，入库后再解析为文档 ID。"""

    old_title: str | None
    old_doc_number: str | None
    relation_type: RelationType
    evidence_clause: str


@dataclass(slots=True)
class IngestionStats:
    """一次批量入库的统计结果。"""

    policies_new: int = 0
    policies_updated: int = 0
    policies_skipped: int = 0
    policies_failed: int = 0
    policies_marked_repealed: int = 0
    chunks_written: int = 0
    relations_created: int = 0
    relations_existing: int = 0
    relations_unresolved: int = 0
    relations_suppressed: int = 0
    notices_new: int = 0
    notices_updated: int = 0
    notices_skipped: int = 0
    notices_failed: int = 0
    # 新增或标题/正文变化、需要重算 embedding 的通知 ID。
    notice_changed_ids: list[int] = field(default_factory=list)
    # 分别记录本轮新增与更新的通知 ID，供同步历史生成变更明细。
    notice_added_ids: list[int] = field(default_factory=list)
    notice_updated_ids: list[int] = field(default_factory=list)
    checklists_created: int = 0
    checklists_skipped: int = 0
    checklists_suppressed: int = 0
    status_counts: dict[str, int] = field(default_factory=dict)
    total_chunks: int = 0
    total_relations: int = 0
    total_notices: int = 0
    failures: list[str] = field(default_factory=list)

    def render_report(self) -> str:
        """生成适合 CLI 与 PowerShell 阅读的中文统计报告。"""

        status = " | ".join(
            f"{name}={self.status_counts.get(name, 0)}"
            for name in ("effective", "repealed", "pending_review")
        )
        lines = [
            "入库完成",
            (
                "政策文档："
                f"新增 {self.policies_new} | 更新 {self.policies_updated} | "
                f"跳过 {self.policies_skipped} | 失败 {self.policies_failed}"
            ),
            f"状态分布：{status}",
            (
                "版本关系："
                f"新增 {self.relations_created} | 已存在 {self.relations_existing} | "
                f"未匹配 {self.relations_unresolved} | "
                f"已抑制 {self.relations_suppressed}"
            ),
            f"旧版置为已废止：{self.policies_marked_repealed}",
            f"条款切片：本次写入 {self.chunks_written} | 当前总数 {self.total_chunks}",
            (
                "通知快照："
                f"新增 {self.notices_new} | 更新 {self.notices_updated} | "
                f"跳过 {self.notices_skipped} | 失败 {self.notices_failed} | "
                f"当前总数 {self.total_notices}"
            ),
            f"流程清单：新增 {self.checklists_created} | 已存在 {self.checklists_skipped}",
        ]
        if self.failures:
            lines.append("失败明细：")
            lines.extend(f"  - {failure}" for failure in self.failures)
        return "\n".join(lines)
