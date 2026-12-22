"""In-memory management stores: playbooks, eval runs, silences, channels (interface 04)."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from opspilot.api.errors import ApiError
from opspilot.api.schemas import (
    ChunkView,
    EvalRunDetailResponse,
    EvalRunView,
    EvalStatus,
    PlaybookCreateRequest,
    PlaybookRisk,
    PlaybookStatus,
    PlaybookUpdateRequest,
    PlaybookView,
    SilenceCreateRequest,
    SilenceView,
)
from opspilot.rag.chunking import chunk_document
from opspilot.rag.schemas import IngestDoc


@dataclass
class PlaybookRecord:
    id: str
    title: str
    service: str | None
    action_id: str
    risk_level: PlaybookRisk
    content: str
    version: int
    status: PlaybookStatus
    created_at: datetime
    updated_at: datetime
    snapshots: dict[int, str] = field(default_factory=dict)
    chunks: dict[int, list[ChunkView]] = field(default_factory=dict)
    published_versions: set[int] = field(default_factory=set)


@dataclass
class EvalRunRecord:
    id: str
    dataset: str
    graph_version: str | None
    status: EvalStatus
    started_at: datetime
    finished_at: datetime | None = None
    metrics: dict[str, object] | None = None


@dataclass
class SilenceRecord:
    id: str
    matchers: dict[str, object]
    starts_at: datetime
    ends_at: datetime
    created_by: str
    reason: str


class ManagementStore:
    """Deterministic management data used by the REST API (Postgres migration is follow-up)."""

    def __init__(
        self,
        *,
        channels: Sequence[Mapping[str, object]] = (),
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._clock = clock if clock is not None else _utc_now
        self._playbooks: dict[str, PlaybookRecord] = {}
        self._eval_runs: dict[str, EvalRunRecord] = {}
        self._silences: dict[str, SilenceRecord] = {}
        self._channels = [dict(entry) for entry in channels]

    # --- playbooks ---

    def list_playbooks(self) -> list[PlaybookRecord]:
        records = list(self._playbooks.values())
        records.sort(key=lambda record: (record.updated_at, record.id), reverse=True)
        return list(records)

    def get_playbook(self, playbook_id: str) -> PlaybookRecord | None:
        return self._playbooks.get(playbook_id)

    def create_playbook(self, request: PlaybookCreateRequest) -> PlaybookRecord:
        if any(item.action_id == request.action_id for item in self._playbooks.values()):
            raise ApiError(409, "ERR_CONFLICT", "action_id already exists")
        now = self._clock()
        record = PlaybookRecord(
            id=str(uuid.uuid4()),
            title=request.title,
            service=request.service,
            action_id=request.action_id,
            risk_level=request.risk_level,
            content=request.content,
            version=1,
            status="draft",
            created_at=now,
            updated_at=now,
            snapshots={1: request.content},
        )
        self._playbooks[record.id] = record
        return record

    def update_playbook(
        self, playbook_id: str, request: PlaybookUpdateRequest
    ) -> PlaybookRecord:
        record = self._playbooks.get(playbook_id)
        if record is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"playbook {playbook_id} not found")
        if record.status == "published":
            raise ApiError(409, "ERR_CONFLICT", "published playbook must be edited as a new draft")
        if any(
            item.action_id == request.action_id and item.id != playbook_id
            for item in self._playbooks.values()
        ):
            raise ApiError(409, "ERR_CONFLICT", "action_id already exists")
        record.title = request.title
        record.service = request.service
        record.action_id = request.action_id
        record.risk_level = request.risk_level
        record.content = request.content
        record.snapshots[record.version] = request.content
        record.chunks.pop(record.version, None)
        record.updated_at = self._clock()
        return record

    def publish_playbook(
        self, playbook_id: str, requested_version: int | None
    ) -> tuple[PlaybookRecord, str]:
        record = self._playbooks.get(playbook_id)
        if record is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"playbook {playbook_id} not found")
        if requested_version is not None and requested_version < 1:
            raise ApiError(400, "ERR_INVALID", "version must be >= 1")
        if requested_version is not None:
            target = requested_version
        elif record.published_versions and record.version in record.published_versions:
            target = record.version + 1
        else:
            target = record.version
        record.version = target
        record.snapshots[target] = record.content
        record.chunks[target] = self._build_chunks(record, target)
        record.published_versions.add(target)
        record.status = "published"
        record.updated_at = self._clock()
        return record, uuid.uuid4().hex

    def rollback_playbook(
        self, playbook_id: str, to_version: int
    ) -> tuple[PlaybookRecord, str]:
        record = self._playbooks.get(playbook_id)
        if record is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"playbook {playbook_id} not found")
        if to_version not in record.snapshots:
            raise ApiError(400, "ERR_INVALID", f"version {to_version} not found")
        record.content = record.snapshots[to_version]
        record.version = to_version
        record.chunks[to_version] = self._build_chunks(record, to_version)
        record.published_versions.add(to_version)
        record.status = "published"
        record.updated_at = self._clock()
        return record, uuid.uuid4().hex

    def list_chunks(self, playbook_id: str) -> list[ChunkView]:
        record = self._playbooks.get(playbook_id)
        if record is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"playbook {playbook_id} not found")
        return list(record.chunks.get(record.version, []))

    def chunk_stats(self, record: PlaybookRecord) -> tuple[int, int]:
        chunks = record.chunks.get(record.version, [])
        parents = sum(1 for chunk in chunks if chunk.chunk_role == "parent")
        children = sum(1 for chunk in chunks if chunk.chunk_role == "child")
        return parents, children

    def _build_chunks(self, record: PlaybookRecord, version: int) -> list[ChunkView]:
        doc = IngestDoc(
            playbook_id=record.id,
            title=record.title,
            service=record.service,
            version=str(version),
            content=record.content,
            permission_scope=["viewer", "on_call", "approver", "admin"],
        )
        created_at = self._clock()
        return [
            ChunkView(
                id=chunk.chunk_id,
                playbook_id=chunk.playbook_id,
                chunk_index=chunk.chunk_index,
                parent_id=chunk.parent_id,
                chunk_role=chunk.chunk_role,
                content=chunk.content,
                context_header=chunk.context_header,
                heading_path=chunk.heading_path,
                meta=dict(chunk.meta),
                created_at=created_at,
            )
            for chunk in chunk_document(doc)
        ]

    @staticmethod
    def playbook_view(record: PlaybookRecord) -> PlaybookView:
        return PlaybookView(
            id=record.id,
            title=record.title,
            service=record.service,
            action_id=record.action_id,
            risk_level=record.risk_level,
            version=record.version,
            status=record.status,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    # --- eval runs ---

    def create_eval_run(
        self, dataset: str, graph_version: str | None
    ) -> EvalRunRecord:
        record = EvalRunRecord(
            id=str(uuid.uuid4()),
            dataset=dataset,
            graph_version=graph_version,
            status="running",
            started_at=self._clock(),
        )
        self._eval_runs[record.id] = record
        return record

    def list_eval_runs(self) -> list[EvalRunRecord]:
        records = list(self._eval_runs.values())
        records.sort(key=lambda record: (record.started_at, record.id), reverse=True)
        return records

    def get_eval_run(self, eval_run_id: str) -> EvalRunRecord | None:
        return self._eval_runs.get(eval_run_id)

    @staticmethod
    def eval_run_view(record: EvalRunRecord) -> EvalRunView:
        return EvalRunView(
            id=record.id,
            dataset=record.dataset,
            graph_version=record.graph_version,
            status=record.status,
            metrics=record.metrics,
            started_at=record.started_at,
            finished_at=record.finished_at,
        )

    @staticmethod
    def eval_run_detail(record: EvalRunRecord) -> EvalRunDetailResponse:
        base = ManagementStore.eval_run_view(record).model_dump()
        base["metrics"] = {
            "recall_at_k": 0.0,
            "mrr": 0.0,
            "ndcg": 0.0,
            "root_cause_hit_rate": 0.0,
        }
        return EvalRunDetailResponse(
            **base,
            recall_at_k=0.0,
            mrr=0.0,
            ndcg=0.0,
            root_cause_hit_rate=0.0,
        )

    # --- silences ---

    def list_silences(self) -> list[SilenceRecord]:
        records = list(self._silences.values())
        records.sort(key=lambda record: (record.starts_at, record.id), reverse=True)
        return records

    def create_silence(
        self, request: SilenceCreateRequest, *, created_by: str
    ) -> SilenceRecord:
        if request.ends_at <= request.starts_at:
            raise ApiError(400, "ERR_INVALID", "ends_at must be after starts_at")
        record = SilenceRecord(
            id=str(uuid.uuid4()),
            matchers=dict(request.matchers),
            starts_at=request.starts_at,
            ends_at=request.ends_at,
            created_by=created_by,
            reason=request.reason,
        )
        self._silences[record.id] = record
        return record

    def delete_silence(self, silence_id: str) -> None:
        if self._silences.pop(silence_id, None) is None:
            raise ApiError(404, "ERR_NOT_FOUND", f"silence {silence_id} not found")

    @staticmethod
    def silence_view(record: SilenceRecord) -> SilenceView:
        return SilenceView(
            id=record.id,
            matchers=record.matchers,
            starts_at=record.starts_at,
            ends_at=record.ends_at,
            created_by=record.created_by,
            reason=record.reason,
        )

    # --- channels ---

    def list_channels(self) -> list[dict[str, object]]:
        result: list[dict[str, object]] = []
        for index, entry in enumerate(self._channels):
            target = str(entry.get("target") or "")
            masked = entry.get("target_masked")
            result.append(
                {
                    "id": str(entry.get("id") or f"channel-{index}"),
                    "type": str(entry.get("type") or "webhook"),
                    "target_masked": (
                        str(masked) if masked is not None else _mask_target(target)
                    ),
                    "enabled": bool(entry.get("enabled", True)),
                }
            )
        return result


def _mask_target(target: str) -> str:
    if not target:
        return "***"
    if "://" in target:
        scheme, remainder = target.split("://", 1)
        host = remainder.split("/", 1)[0]
        return f"{scheme}://{host[:3]}***"
    return target[:2] + "***"


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "EvalRunRecord",
    "ManagementStore",
    "PlaybookRecord",
    "SilenceRecord",
]
