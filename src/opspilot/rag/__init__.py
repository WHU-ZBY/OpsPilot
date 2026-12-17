"""RAG retrieval and ingestion (T06; design 10)."""

from opspilot.rag.chunking import ChunkingConfig, chunk_document
from opspilot.rag.embedder import Embedder, HashingEmbedder
from opspilot.rag.fusion import LexicalReranker, Reranker, rrf_merge
from opspilot.rag.ingest import (
    ChunkWriter,
    Contextualizer,
    DefaultContextualizer,
    Ingestor,
)
from opspilot.rag.permissions import (
    PermissionFilter,
    RetrievalPermissionError,
    build_keyword_sql,
    build_vector_sql,
    resolve_permission_filter,
)
from opspilot.rag.retriever import RetrievalConfig, Retriever, expand_parents
from opspilot.rag.schemas import (
    Chunk,
    ChunkHit,
    ChunkRole,
    ChunkStatus,
    IngestDoc,
    IngestResult,
    Principal,
    RetrievalFilters,
    RetrievedDoc,
    RetrieveResult,
    Sufficiency,
)
from opspilot.rag.store import (
    InMemoryChunkStore,
    PostgresRagStore,
    RagStore,
    SqlExecutor,
)
from opspilot.rag.sufficiency import assess_sufficiency

__all__ = [
    "Chunk",
    "ChunkHit",
    "ChunkRole",
    "ChunkStatus",
    "ChunkWriter",
    "ChunkingConfig",
    "Contextualizer",
    "DefaultContextualizer",
    "Embedder",
    "HashingEmbedder",
    "InMemoryChunkStore",
    "IngestDoc",
    "IngestResult",
    "Ingestor",
    "LexicalReranker",
    "PermissionFilter",
    "PostgresRagStore",
    "Principal",
    "RagStore",
    "Reranker",
    "RetrievalConfig",
    "RetrievalFilters",
    "RetrievalPermissionError",
    "RetrieveResult",
    "RetrievedDoc",
    "Retriever",
    "SqlExecutor",
    "Sufficiency",
    "assess_sufficiency",
    "build_keyword_sql",
    "build_vector_sql",
    "chunk_document",
    "expand_parents",
    "resolve_permission_filter",
    "rrf_merge",
]
