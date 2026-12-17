"""Offline ingestion: chunk -> contextualize -> embed -> index with fallback (TM-UT-21/22)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Protocol

import structlog

from opspilot.rag.chunking import ChunkingConfig, chunk_document
from opspilot.rag.embedder import Embedder
from opspilot.rag.schemas import Chunk, IngestDoc, IngestResult

logger = structlog.get_logger(__name__)


class Contextualizer(Protocol):
    async def __call__(self, chunk: Chunk, doc: IngestDoc) -> str: ...


class ChunkWriter(Protocol):
    async def upsert(self, chunks: Sequence[Chunk]) -> None: ...


class DefaultContextualizer:
    async def __call__(self, chunk: Chunk, doc: IngestDoc) -> str:
        parts = [f"手册: {doc.title}"]
        if chunk.heading_path:
            parts.append(f"章节: {chunk.heading_path}")
        if doc.service:
            parts.append(f"服务: {doc.service}")
        return "; ".join(parts)


class Ingestor:
    """Upserts playbook docs; enrichment failures fall back to embedding raw chunk text."""

    def __init__(
        self,
        embedder: Embedder,
        store: ChunkWriter,
        contextualizer: Contextualizer | None = None,
        *,
        config: ChunkingConfig | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._embedder = embedder
        self._store = store
        self._contextualizer = (
            contextualizer if contextualizer is not None else DefaultContextualizer()
        )
        self._config = config if config is not None else ChunkingConfig()
        self._clock = clock if clock is not None else _utc_now

    async def upsert(self, doc: IngestDoc) -> IngestResult:
        chunks = chunk_document(doc, self._config)
        embedded: list[Chunk] = []
        parents = 0
        children = 0
        for chunk in chunks:
            if chunk.chunk_role == "parent":
                parents += 1
                embedded.append(chunk)
                continue
            children += 1
            header: str | None = None
            try:
                raw_header = await self._contextualizer(chunk, doc)
                cleaned = raw_header.strip()
                header = cleaned[:512] if cleaned else None
            except Exception as exc:
                logger.warning(
                    "contextualize_failed",
                    code="ERR_CTXCHUNK",
                    playbook_id=doc.playbook_id,
                    chunk_id=chunk.chunk_id,
                    error=str(exc),
                )
                header = None
            text_for_embed = f"{header}\n{chunk.content}" if header else chunk.content
            embedding = await self._embedder.embed(text_for_embed)
            embedded.append(
                chunk.model_copy(
                    update={"context_header": header, "embedding": embedding}
                )
            )
        await self._store.upsert(embedded)
        return IngestResult(
            playbook_id=doc.playbook_id,
            parents=parents,
            children=children,
            indexed_at=self._clock(),
        )


def _utc_now() -> datetime:
    return datetime.now(UTC)
