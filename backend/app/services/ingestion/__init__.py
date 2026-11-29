"""Phase 2 数据采集、解析与幂等入库服务。"""

from app.services.ingestion.chunker import chunk_document
from app.services.ingestion.ingestor import ingest_corpus
from app.services.ingestion.metadata_extractor import extract_metadata
from app.services.ingestion.parser import parse_document, parse_file
from app.services.ingestion.relation_extractor import extract_relations

__all__ = [
    "chunk_document",
    "extract_metadata",
    "extract_relations",
    "ingest_corpus",
    "parse_document",
    "parse_file",
]
