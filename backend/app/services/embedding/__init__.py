"""批量向量化服务。"""

from app.services.embedding.service import (
    DEFAULT_BATCH_SIZE,
    EmbeddingStats,
    embed_missing,
)

__all__ = ["DEFAULT_BATCH_SIZE", "EmbeddingStats", "embed_missing"]
