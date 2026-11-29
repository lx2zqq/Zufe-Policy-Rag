"""引用校验与证据落地。"""

from app.services.grounding.citation_verifier import (
    CitationCheckResult,
    append_answer_limitations,
    build_all_citations,
    verify_citations,
)

__all__ = [
    "CitationCheckResult",
    "append_answer_limitations",
    "build_all_citations",
    "verify_citations",
]
