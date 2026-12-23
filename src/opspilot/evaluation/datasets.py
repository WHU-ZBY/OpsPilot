"""Dataset loading for capability, regression and RAG golden evaluation sets."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


def _find_repo_root() -> Path:
    source_root = Path(__file__).resolve().parents[3]
    for base in (Path.cwd(), *source_root.parents, source_root):
        if (base / "evals" / "datasets").exists():
            return base
    return Path.cwd()


REPO_ROOT = _find_repo_root()
DATASETS_DIR = REPO_ROOT / "evals" / "datasets"
CORPUS_PATH = DATASETS_DIR / "rag_corpus_v1.jsonl"
GOLDEN_PATH = DATASETS_DIR / "rag_golden_v1.jsonl"
BAD_CASES_PATH = DATASETS_DIR / "bad_cases_v1.jsonl"
RCA_FAULTS_PATH = DATASETS_DIR / "rca_faults_v1.jsonl"


@dataclass(frozen=True)
class CorpusChunk:
    chunk_id: str
    playbook_id: str
    service: str
    version: str
    heading_path: str
    content: str
    permission_scope: tuple[str, ...]


@dataclass(frozen=True)
class GoldenQuery:
    id: str
    query: str
    relevant_chunk_ids: tuple[str, ...]
    golden_answer: str
    service: str | None
    version: str | None
    difficulty: str
    tags: tuple[str, ...]


def load_jsonl(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        raise FileNotFoundError(f"dataset not found: {path}")
    rows: list[dict[str, object]] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        cleaned = line.strip()
        if not cleaned:
            continue
        raw = json.loads(cleaned)
        if not isinstance(raw, Mapping):
            raise ValueError(f"line {line_no} in {path} must be an object")
        rows.append(dict(raw))
    return rows


def load_corpus(path: Path | None = None) -> list[CorpusChunk]:
    rows = load_jsonl(path if path is not None else CORPUS_PATH)
    chunks: list[CorpusChunk] = []
    for raw in rows:
        scope = raw.get("permission_scope") or []
        chunks.append(
            CorpusChunk(
                chunk_id=str(raw["chunk_id"]),
                playbook_id=str(raw["playbook_id"]),
                service=str(raw["service"]),
                version=str(raw.get("version", "1")),
                heading_path=str(raw.get("heading_path", "")),
                content=str(raw["content"]),
                permission_scope=tuple(str(item) for item in scope)
                if isinstance(scope, list)
                else (),
            )
        )
    return chunks


def load_golden(path: Path | None = None) -> list[GoldenQuery]:
    rows = load_jsonl(path if path is not None else GOLDEN_PATH)
    queries: list[GoldenQuery] = []
    for raw in rows:
        relevant = raw.get("relevant_chunk_ids") or []
        tags = raw.get("tags") or []
        service = raw.get("service")
        version = raw.get("version")
        queries.append(
            GoldenQuery(
                id=str(raw["id"]),
                query=str(raw["query"]),
                relevant_chunk_ids=tuple(str(item) for item in relevant)
                if isinstance(relevant, list)
                else (),
                golden_answer=str(raw.get("golden_answer", "")),
                service=str(service) if service is not None else None,
                version=str(version) if version is not None else None,
                difficulty=str(raw.get("difficulty", "easy")),
                tags=tuple(str(item) for item in tags) if isinstance(tags, list) else (),
            )
        )
    return queries


def load_bad_cases(path: Path | None = None) -> list[dict[str, object]]:
    return load_jsonl(path if path is not None else BAD_CASES_PATH)


__all__ = [
    "BAD_CASES_PATH",
    "CORPUS_PATH",
    "DATASETS_DIR",
    "GOLDEN_PATH",
    "RCA_FAULTS_PATH",
    "REPO_ROOT",
    "CorpusChunk",
    "GoldenQuery",
    "load_bad_cases",
    "load_corpus",
    "load_golden",
    "load_jsonl",
]
