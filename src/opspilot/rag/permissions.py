"""Fail-closed permission predicates and shared keyword/vector SQL builders (design 10 §8.3)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from opspilot.rag.schemas import Chunk, Principal, RetrievalFilters


class RetrievalPermissionError(Exception):
    """Permission resolution failed; retrieval must be rejected (SEC_DEPUTY)."""

    code = "SEC_DEPUTY"


@dataclass(frozen=True)
class PermissionFilter:
    tenant: str
    allowed_services: tuple[str, ...]
    roles: tuple[str, ...]
    service: str | None = None
    version: str | None = None

    def sql(self) -> tuple[str, dict[str, object]]:
        """Return shared WHERE fragment/params over playbook_chunks c JOIN playbooks p."""
        clauses = [
            "p.status = 'published'",
            "p.service = ANY(:allowed_services)",
            "c.meta->>'tenant' = :tenant",
            "c.meta->'permission_scope' ?| CAST(:roles AS text[])",
        ]
        params: dict[str, object] = {
            "tenant": self.tenant,
            "allowed_services": list(self.allowed_services),
            "roles": list(self.roles),
        }
        if self.service is not None:
            clauses.append("p.service = :service")
            params["service"] = self.service
        if self.version is not None:
            clauses.append("p.version = CAST(:version AS integer)")
            params["version"] = self.version
        return " AND ".join(clauses), params

    def matches(self, chunk: Chunk) -> bool:
        if not self.allowed_services:
            return False
        return (
            chunk.tenant == self.tenant
            and chunk.service is not None
            and chunk.service in self.allowed_services
            and chunk.status == "published"
            and bool(set(chunk.permission_scope) & set(self.roles))
            and (self.service is None or chunk.service == self.service)
            and (self.version is None or chunk.version == self.version)
        )


def resolve_permission_filter(
    principal: Principal,
    filters: RetrievalFilters,
) -> PermissionFilter:
    """Resolve principal + filters to a predicate; reject on any invalid scope."""
    if not principal.user_id.strip():
        raise RetrievalPermissionError("principal.user_id is required")
    if not principal.tenant.strip():
        raise RetrievalPermissionError("principal.tenant is required")
    if not principal.roles:
        raise RetrievalPermissionError("principal.roles is required")
    if not filters.tenant.strip():
        raise RetrievalPermissionError("filters.tenant is required")
    if principal.tenant != filters.tenant:
        raise RetrievalPermissionError("tenant mismatch")
    if filters.service is not None and filters.service not in principal.allowed_services:
        raise RetrievalPermissionError(f"service {filters.service!r} not allowed")
    return PermissionFilter(
        tenant=principal.tenant,
        allowed_services=tuple(principal.allowed_services),
        roles=tuple(principal.roles),
        service=filters.service,
        version=filters.version,
    )


def build_keyword_sql(
    query: str,
    predicate: PermissionFilter,
    *,
    limit: int,
) -> tuple[str, dict[str, object]]:
    predicate_sql, params = predicate.sql()
    score_expr = "ts_rank(c.tsv, plainto_tsquery('simple', :query))"
    sql = _search_sql(
        score_expr=score_expr,
        extra_where=(
            "AND c.chunk_role = 'child' "
            "AND c.tsv @@ plainto_tsquery('simple', :query)"
        ),
        predicate_sql=predicate_sql,
        order_by="score DESC, c.id ASC",
    )
    params.update({"query": query, "limit": limit})
    return sql, params


def build_vector_sql(
    embedding: Sequence[float],
    predicate: PermissionFilter,
    *,
    limit: int,
) -> tuple[str, dict[str, object]]:
    predicate_sql, params = predicate.sql()
    distance_expr = "c.embedding <=> CAST(CAST(:embedding AS text) AS vector)"
    sql = _search_sql(
        score_expr=f"1 - ({distance_expr})",
        extra_where="AND c.chunk_role = 'child' AND c.embedding IS NOT NULL",
        predicate_sql=predicate_sql,
        order_by=f"{distance_expr} ASC, c.id ASC",
    )
    vector_literal = "[" + ",".join(str(value) for value in embedding) + "]"
    params.update({"embedding": vector_literal, "limit": limit})
    return sql, params


def _search_sql(
    *,
    score_expr: str,
    extra_where: str,
    predicate_sql: str,
    order_by: str,
) -> str:
    return (
        "SELECT c.id AS chunk_id, c.playbook_id, c.parent_id, c.chunk_role, "
        "c.content, c.heading_path, c.context_header, "
        f"{score_expr} AS score "
        "FROM playbook_chunks c JOIN playbooks p ON p.id = c.playbook_id "
        f"WHERE {predicate_sql} {extra_where} "
        f"ORDER BY {order_by} LIMIT :limit"
    )
