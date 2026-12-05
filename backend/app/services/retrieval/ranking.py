"""RRF 融合、MMR 去重与 Token 预算裁剪。"""

from __future__ import annotations

import math
from dataclasses import replace

from app.services.ingestion.chunker import estimate_token_count
from app.services.retrieval.types import RetrievalCandidate

RRF_K = 60
MMR_LAMBDA = 0.7
POLICY_TOKEN_BUDGET = 6000
NOTICE_TOKEN_BUDGET = 1200


def reciprocal_rank_fusion(
    ranked_lists: list[list[str]],
    *,
    k: int = RRF_K,
) -> dict[str, float]:
    """倒数排名融合；排名从 1 开始，同一候选分数累加。"""

    scores: dict[str, float] = {}
    for ranked in ranked_lists:
        for rank, key in enumerate(ranked, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return scores


def normalize_scores(values: list[float]) -> list[float]:
    """将重排分数线性归一到 0–1，便于 MMR 计算。"""

    if not values:
        return []
    minimum = min(values)
    maximum = max(values)
    if math.isclose(minimum, maximum):
        return [1.0 for _ in values]
    span = maximum - minimum
    return [(value - minimum) / span for value in values]


def select_mmr(
    candidates: list[RetrievalCandidate],
    relevance_scores: list[float],
    *,
    lambda_: float = MMR_LAMBDA,
) -> list[RetrievalCandidate]:
    """最大边际相关性重排，降低同文档重复片段的堆叠。"""

    if len(candidates) != len(relevance_scores):
        raise ValueError("MMR 候选与相关性分数数量不一致")
    if not candidates:
        return []
    if not 0 <= lambda_ <= 1:
        raise ValueError("MMR lambda 必须在 0 到 1 之间")

    normalized = normalize_scores(relevance_scores)
    remaining = list(range(len(candidates)))
    selected: list[int] = []
    selected_texts: list[set[str]] = []

    while remaining:
        best_index: int | None = None
        best_score = float("-inf")
        for index in remaining:
            candidate = candidates[index]
            if candidate.embedding is not None:
                similarity = max(
                    (
                        _cosine(candidate.embedding, candidates[chosen].embedding)
                        for chosen in selected
                        if candidates[chosen].embedding is not None
                    ),
                    default=0.0,
                )
            else:
                token_set = _text_units(candidate.content)
                similarity = max(
                    (_jaccard(token_set, chosen_set) for chosen_set in selected_texts),
                    default=0.0,
                )
            score = lambda_ * normalized[index] - (1.0 - lambda_) * similarity
            if score > best_score:
                best_score = score
                best_index = index

        if best_index is None:
            break
        selected.append(best_index)
        selected_texts.append(_text_units(candidates[best_index].content))
        remaining.remove(best_index)

    return [candidates[index] for index in selected]


def trim_by_token_budget(
    candidates: list[RetrievalCandidate],
    *,
    budget: int,
) -> list[RetrievalCandidate]:
    """按证据内容 Token 估算值裁剪；保持当前排序。"""

    if budget < 1:
        return []
    selected: list[RetrievalCandidate] = []
    used = 0
    for index, candidate in enumerate(candidates):
        cost = estimate_token_count(candidate.content)
        if used + cost > budget:
            # Top-1 证据即使超预算也截断保留，避免整条证据链为空。
            if not selected and index == 0:
                truncated = _truncate_candidate(candidate, budget - used)
                if truncated is not None:
                    selected.append(truncated)
                    used += estimate_token_count(truncated.content)
            continue
        selected.append(candidate)
        used += cost
    return selected


def _truncate_candidate(
    candidate: RetrievalCandidate,
    budget: int,
) -> RetrievalCandidate | None:
    content = candidate.content
    if budget < 1 or not content:
        return None

    low, high = 1, len(content)
    while low < high:
        middle = (low + high + 1) // 2
        if estimate_token_count(content[:middle]) <= budget:
            low = middle
        else:
            high = middle - 1
    return replace(candidate, content=content[:low].rstrip())


def _cosine(left: list[float], right: list[float] | None) -> float:
    if right is None or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot / (left_norm * right_norm)


def _text_units(text: str) -> set[str]:
    compact = "".join(text.split())
    return {compact[index : index + 2] for index in range(max(0, len(compact) - 1))}


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)
