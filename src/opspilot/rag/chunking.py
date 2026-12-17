"""Structural playbook chunking: parent sections + child blocks, atomic tables/code/commands."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from opspilot.rag.schemas import Chunk, IngestDoc

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


@dataclass(frozen=True)
class ChunkingConfig:
    child_max_chars: int = 240


@dataclass(frozen=True)
class _Block:
    text: str
    kind: Literal["normal", "table", "code", "command"]


@dataclass
class _Section:
    heading_path: str
    blocks: list[_Block]


def chunk_document(doc: IngestDoc, config: ChunkingConfig | None = None) -> list[Chunk]:
    """Split a playbook into parent sections and child chunks without truncating atomic blocks."""
    cfg = config if config is not None else ChunkingConfig()
    sections = _parse_sections(doc)
    chunks: list[Chunk] = []
    chunk_index = 0
    parent_seq = 0
    child_seq = 0
    for section in sections:
        parent_seq += 1
        parent_id = f"{doc.playbook_id}-p{parent_seq}"
        parent_content = "\n\n".join(block.text for block in section.blocks)
        chunks.append(
            Chunk(
                chunk_id=parent_id,
                playbook_id=doc.playbook_id,
                chunk_index=chunk_index,
                parent_id=None,
                chunk_role="parent",
                content=parent_content,
                heading_path=section.heading_path,
                tenant=doc.tenant,
                service=doc.service,
                version=doc.version,
                status=doc.status,
                permission_scope=list(doc.permission_scope),
                meta={
                    "title": doc.title,
                    "tenant": doc.tenant,
                    "permission_scope": list(doc.permission_scope),
                },
            )
        )
        chunk_index += 1
        for group in _group_blocks(section.blocks, cfg.child_max_chars):
            child_seq += 1
            chunks.append(
                Chunk(
                    chunk_id=f"{doc.playbook_id}-c{child_seq}",
                    playbook_id=doc.playbook_id,
                    chunk_index=chunk_index,
                    parent_id=parent_id,
                    chunk_role="child",
                    content=group,
                    heading_path=section.heading_path,
                    tenant=doc.tenant,
                    service=doc.service,
                    version=doc.version,
                    status=doc.status,
                    permission_scope=list(doc.permission_scope),
                    meta={
                        "title": doc.title,
                        "tenant": doc.tenant,
                        "permission_scope": list(doc.permission_scope),
                    },
                )
            )
            chunk_index += 1
    return chunks


def _parse_sections(doc: IngestDoc) -> list[_Section]:
    lines = doc.content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    sections: list[_Section] = []
    heading_stack: list[tuple[int, str]] = []
    current_path = doc.title
    current_blocks: list[_Block] = []

    def flush() -> None:
        nonlocal current_blocks
        if current_blocks:
            sections.append(_Section(heading_path=current_path, blocks=current_blocks))
        current_blocks = []

    index = 0
    total = len(lines)
    while index < total:
        line = lines[index]
        stripped = line.strip()
        fence = _FENCE_RE.match(line)
        if fence:
            marker = fence.group(1)
            code_lines = [line.rstrip()]
            index += 1
            while index < total:
                code_lines.append(lines[index].rstrip())
                if lines[index].strip().startswith(marker):
                    index += 1
                    break
                index += 1
            current_blocks.append(_Block(text="\n".join(code_lines), kind="code"))
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            flush()
            level = len(heading.group(1))
            title = heading.group(2).strip()
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, title))
            current_path = "/".join(part for _, part in heading_stack) or doc.title
            index += 1
            continue
        if not stripped:
            index += 1
            continue
        if stripped.startswith("|"):
            table_lines = [line.rstrip()]
            index += 1
            while index < total and lines[index].strip().startswith("|"):
                table_lines.append(lines[index].rstrip())
                index += 1
            current_blocks.append(_Block(text="\n".join(table_lines), kind="table"))
            continue
        if stripped.startswith("$ "):
            command_lines = [line.rstrip()]
            index += 1
            while index < total and lines[index].strip().startswith("$ "):
                command_lines.append(lines[index].rstrip())
                index += 1
            current_blocks.append(_Block(text="\n".join(command_lines), kind="command"))
            continue
        paragraph_lines = [line.rstrip()]
        index += 1
        while index < total:
            next_line = lines[index]
            next_stripped = next_line.strip()
            if (
                not next_stripped
                or _FENCE_RE.match(next_line)
                or _HEADING_RE.match(next_line)
                or next_stripped.startswith("|")
                or next_stripped.startswith("$ ")
            ):
                break
            paragraph_lines.append(next_line.rstrip())
            index += 1
        current_blocks.append(
            _Block(text="\n".join(paragraph_lines).strip(), kind="normal")
        )
    flush()
    return sections


def _group_blocks(blocks: Sequence[_Block], max_chars: int) -> list[str]:
    groups: list[str] = []
    current = ""
    for block in blocks:
        pieces = (
            _split_text(block.text, max_chars)
            if block.kind == "normal"
            else [block.text]
        )
        for piece in pieces:
            if not piece:
                continue
            candidate = piece if not current else f"{current}\n\n{piece}"
            if not current or len(candidate) <= max_chars:
                current = candidate
            else:
                groups.append(current)
                current = piece
    if current:
        groups.append(current)
    return groups


def _split_text(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    pieces: list[str] = []
    remaining = text
    while len(remaining) > max_chars:
        window = remaining[:max_chars]
        split_at = max(window.rfind("\n"), window.rfind(" "))
        if split_at <= 0:
            split_at = max_chars
        pieces.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].lstrip()
    if remaining.strip():
        pieces.append(remaining.strip())
    return [piece for piece in pieces if piece]
