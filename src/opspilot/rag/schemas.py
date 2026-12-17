"""RAG data contracts (design 10 §6; interface 03 §4)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Sufficiency = Literal["sufficient", "insufficient"]
ChunkRole = Literal["parent", "child"]
ChunkStatus = Literal["draft", "published"]


class Principal(BaseModel):
    """Program-side caller identity; never chosen by the model (design 10 §8.3)."""

    user_id: str
    roles: list[str] = Field(default_factory=list)
    allowed_services: list[str] = Field(default_factory=list)
    tenant: str


class RetrievalFilters(BaseModel):
    service: str | None = None
    version: str | None = None
    tenant: str = "default"
    limit: int = Field(default=8, ge=1, le=50)
    rerank: bool = True
    parent_expand: bool = True


class Chunk(BaseModel):
    """Playbook parent or child chunk stored in playbook_chunks (design 06 §6.10)."""

    chunk_id: str
    playbook_id: str
    chunk_index: int = 0
    parent_id: str | None = None
    chunk_role: ChunkRole = "child"
    content: str
    heading_path: str = ""
    context_header: str | None = Field(default=None, max_length=512)
    tenant: str = "default"
    service: str | None = None
    version: str = "1"
    status: ChunkStatus = "published"
    permission_scope: list[str] = Field(default_factory=list)
    embedding: list[float] | None = None
    meta: dict[str, object] = Field(default_factory=dict)


class ChunkHit(BaseModel):
    """Ranked candidate returned by keyword/vector recall before expansion."""

    chunk_id: str
    playbook_id: str
    parent_id: str | None = None
    chunk_role: ChunkRole = "child"
    content: str
    heading_path: str = ""
    context_header: str | None = None
    score: float = 0.0


class RetrievedDoc(BaseModel):
    """Retrieved playbook document exposed to callers and Plan/Evaluate (interface 03 §4.1)."""

    chunk_id: str
    playbook_id: str
    parent_id: str | None = None
    content: str
    heading_path: str = ""
    score: float
    source_type: Literal["playbook"] = "playbook"


class RetrieveResult(BaseModel):
    docs: list[RetrievedDoc] = Field(default_factory=list)
    sufficiency: Sufficiency = "insufficient"
    top_k: int = 0
    latency_ms: int = 0
    degraded: bool = False


class IngestDoc(BaseModel):
    """Document accepted by Ingestor.upsert (interface 03 §4.2)."""

    playbook_id: str
    title: str
    service: str | None = None
    version: str = "1"
    tenant: str = "default"
    content: str
    permission_scope: list[str] = Field(default_factory=list)
    status: ChunkStatus = "published"


class IngestResult(BaseModel):
    playbook_id: str
    parents: int
    children: int
    indexed_at: datetime
