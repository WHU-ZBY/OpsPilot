"""Web console routes: cookie login, SSR pages, live fragments and static assets (T12)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any
from urllib.parse import quote, urlencode

import httpx
from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from opspilot.api.auth import (
    APPROVER_ROLES,
    AUTH_COOKIE,
    OPS_ROLES,
    AuthError,
    AuthUser,
)
from opspilot.api.context import ApiContext
from opspilot.api.errors import ApiError
from opspilot.web.charts import (
    execution_rows,
    service_rows,
    severity_rows,
    trend_chart,
)
from opspilot.web.paths import STATIC_DIR
from opspilot.web.templating import create_templates

RANGE_SPECS: dict[str, tuple[timedelta, str]] = {
    "1h": (timedelta(hours=1), "1m"),
    "24h": (timedelta(hours=24), "1h"),
    "7d": (timedelta(days=7), "1d"),
}
TERMINAL_INCIDENT_STATUSES: frozenset[str] = frozenset({"done", "escalated", "failed"})
INCIDENT_TABS: tuple[tuple[str, str], ...] = (
    ("overview", "概览"),
    ("evidence", "证据链"),
    ("hypotheses", "根因"),
    ("plan", "方案"),
    ("executions", "执行"),
    ("audit", "审计"),
)
INCIDENT_STEPS: tuple[tuple[str, str], ...] = (
    ("triage", "分流"),
    ("investigating", "调查"),
    ("diagnosed", "诊断"),
    ("awaiting_approval", "待审批"),
    ("executing", "执行"),
    ("verifying", "验证"),
    ("done", "完成"),
)
EVIDENCE_SOURCE_TYPES: tuple[str, ...] = ("log", "metric", "topology", "git", "playbook")


def as_list_str(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def build_progress(status: str, visited: list[str]) -> dict[str, Any]:
    keys = [key for key, _ in INCIDENT_STEPS]
    branch = status if status in {"escalated", "failed"} else None
    if status == "done":
        current_index = len(keys) - 1
    elif branch is not None:
        indexes = [keys.index(item) for item in visited if item in keys]
        current_index = max(indexes, default=0)
    elif status in keys:
        current_index = keys.index(status)
    else:
        current_index = 0
    steps: list[dict[str, str]] = []
    for index, (key, label) in enumerate(INCIDENT_STEPS):
        if branch is not None:
            state = "done" if index <= current_index else "pending"
        elif index < current_index:
            state = "done"
        elif index == current_index:
            state = "done" if status == "done" else "current"
        else:
            state = "pending"
        steps.append(
            {
                "key": key,
                "label": label,
                "state": state,
                "marker": {"done": "✓", "current": "●", "pending": "○"}[state],
            }
        )
    return {"steps": steps, "branch": branch}

CSP_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
API_BASE = "http://console.internal"


@dataclass(frozen=True)
class WebSession:
    user: AuthUser
    token: str


def _safe_next(raw: str | None, default: str = "/") -> str:
    if not raw or not raw.startswith("/") or raw.startswith("//"):
        return default
    if raw.startswith("/login") or "\\" in raw:
        return default
    if any(ch.isspace() or ord(ch) < 0x20 for ch in raw):
        return default
    return raw


def _login_redirect(request: Request) -> HTTPException:
    target = request.url.path
    if request.url.query:
        target = f"{target}?{request.url.query}"
    return HTTPException(
        status_code=303,
        headers={"Location": f"/login?next={quote(target, safe='/?=&')}"},
    )


def _possible_session(request: Request, ctx: ApiContext) -> WebSession | None:
    token = request.cookies.get(AUTH_COOKIE)
    if not token:
        return None
    try:
        user = ctx.auth.authenticate(token)
    except ApiError:
        return None
    return WebSession(user=user, token=token)


def _required_session(request: Request, ctx: ApiContext) -> WebSession:
    session = _possible_session(request, ctx)
    if session is None:
        raise _login_redirect(request)
    return session


@asynccontextmanager
async def _api_client(app: FastAPI, token: str) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url=API_BASE,
        headers={"Authorization": f"Bearer {token}"},
        timeout=15.0,
    ) as client:
        yield client


async def _api_json(
    app: FastAPI,
    token: str,
    path: str,
    params: Mapping[str, Any] | None = None,
) -> tuple[int, object]:
    async with _api_client(app, token) as client:
        response = await client.get(path, params=params)
    try:
        payload: object = response.json()
    except ValueError:
        payload = None
    return response.status_code, payload


def _install_security_headers(app: FastAPI) -> None:
    @app.middleware("http")
    async def security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        content_type = response.headers.get("content-type", "")
        if content_type.startswith("text/html"):
            response.headers.setdefault("Content-Security-Policy", CSP_POLICY)
        return response


def register_web_routes(app: FastAPI, ctx: ApiContext) -> None:
    templates: Jinja2Templates = create_templates()
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    _install_security_headers(app)

    async def api_get(
        session: WebSession,
        path: str,
        params: Mapping[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        status, payload = await _api_json(app, session.token, path, params)
        return status, payload if isinstance(payload, dict) else {}

    def as_list(value: object) -> list[dict[str, Any]]:
        if not isinstance(value, list):
            return []
        return [item for item in value if isinstance(item, dict)]

    def as_dict(value: object) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    def window_params(
        range_key: str,
        service: str,
        *,
        interval_override: str | None = None,
    ) -> tuple[str, str, dict[str, Any]]:
        safe_range = range_key if range_key in RANGE_SPECS else "24h"
        delta, interval = RANGE_SPECS[safe_range]
        now = ctx.clock()
        params: dict[str, Any] = {
            "from": (now - delta).isoformat(),
            "to": now.isoformat(),
            "interval": interval_override or interval,
        }
        if service.strip():
            params["service"] = service.strip()
        return safe_range, interval, params

    async def render(
        request: Request,
        template: str,
        *,
        session: WebSession | None = None,
        active: str = "",
        status_code: int = 200,
        **context: object,
    ) -> HTMLResponse:
        nav_pending = 0
        if session is not None:
            status, payload = await _api_json(
                app, session.token, "/api/v1/approvals", {"status": "pending", "limit": 100}
            )
            if status == 200 and isinstance(payload, dict):
                total = payload.get("total")
                if isinstance(total, int):
                    nav_pending = total
                else:
                    items = payload.get("items")
                    nav_pending = len(items) if isinstance(items, list) else 0
        merged: dict[str, object] = {
            "request": request,
            "user": session.user if session is not None else None,
            "active": active,
            "nav_pending": nav_pending,
            **context,
        }
        return templates.TemplateResponse(
            request=request,
            name=template,
            context=merged,
            status_code=status_code,
        )

    async def render_partial(
        request: Request,
        template: str,
        context: dict[str, Any],
    ) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name=template,
            context={"request": request, **context},
        )

    async def render_error(
        request: Request,
        session: WebSession,
        *,
        active: str,
        status_code: int,
        title: str,
        message: str,
    ) -> HTMLResponse:
        retry_href = request.url.path
        if request.url.query:
            retry_href = f"{retry_href}?{request.url.query}"
        return await render(
            request,
            "error.html",
            session=session,
            active=active,
            status_code=status_code,
            error_title=title,
            error_message=message,
            retry_href=retry_href,
        )

    def href_with(base: str, params: dict[str, object]) -> str:
        cleaned = [(key, str(value)) for key, value in params.items() if value not in (None, "")]
        return base + ("?" + urlencode(cleaned) if cleaned else "")

    async def alerts_context(
        session: WebSession,
        *,
        view: str,
        service: str,
        severity: str,
        status: str,
        label: str,
        q: str,
        range_key: str,
        cursor: str,
    ) -> dict[str, Any]:
        safe_view = view if view in {"dedup", "raw"} else "dedup"
        safe_range = range_key if range_key in RANGE_SPECS else ""
        filters = {
            "service": service.strip(),
            "severity": severity.strip(),
            "status": status.strip(),
            "label": label.strip(),
            "q": q.strip(),
        }
        api_params: dict[str, object] = {
            "view": safe_view,
            "limit": 20,
            "order": "desc",
        }
        for key, value in filters.items():
            if value:
                api_params[key] = value
        if safe_range:
            delta, _ = RANGE_SPECS[safe_range]
            api_params["from"] = (ctx.clock() - delta).isoformat()
        if cursor:
            api_params["cursor"] = cursor
        status_code, payload = await api_get(session, "/api/v1/alerts", api_params)
        base_query: dict[str, object] = {key: value for key, value in filters.items() if value}
        if safe_range:
            base_query["range"] = safe_range
        live_query: dict[str, object] = {"view": safe_view, **base_query}
        if cursor:
            live_query["cursor"] = cursor
        next_cursor = payload.get("next_cursor")
        next_href = ""
        if isinstance(next_cursor, str) and next_cursor:
            next_href = href_with(
                "/alerts", {**base_query, "view": safe_view, "cursor": next_cursor}
            )
        return {
            "view": safe_view,
            "range_key": safe_range,
            "filters": filters,
            "alerts": as_list(payload.get("items")),
            "total": payload.get("total"),
            "next_cursor": next_cursor,
            "next_href": next_href,
            "dedup_href": href_with("/alerts", {**base_query, "view": "dedup"}),
            "raw_href": href_with("/alerts", {**base_query, "view": "raw"}),
            "clear_href": f"/alerts?view={safe_view}",
            "live_src": href_with("/partials/alerts", live_query),
            "api_error": status_code != 200,
        }

    @app.get("/alerts", response_class=HTMLResponse)
    async def alerts_page(
        request: Request,
        view: str = "dedup",
        service: str = "",
        severity: str = "",
        status: str = "",
        label: str = "",
        q: str = "",
        range_key: Annotated[str, Query(alias="range")] = "",
        cursor: str = "",
    ) -> Response:
        session = _required_session(request, ctx)
        context = await alerts_context(
            session,
            view=view,
            service=service,
            severity=severity,
            status=status,
            label=label,
            q=q,
            range_key=range_key,
            cursor=cursor,
        )
        return await render(
            request,
            "alerts.html",
            session=session,
            active="alerts",
            **context,
        )

    @app.get("/partials/alerts", response_class=HTMLResponse)
    async def alerts_partial(
        request: Request,
        view: str = "dedup",
        service: str = "",
        severity: str = "",
        status: str = "",
        label: str = "",
        q: str = "",
        range_key: Annotated[str, Query(alias="range")] = "",
        cursor: str = "",
    ) -> HTMLResponse:
        session = _required_session(request, ctx)
        context = await alerts_context(
            session,
            view=view,
            service=service,
            severity=severity,
            status=status,
            label=label,
            q=q,
            range_key=range_key,
            cursor=cursor,
        )
        return await render_partial(request, "partials/alerts_body.html", context)

    async def alert_detail_context(
        session: WebSession,
        alert_id: int,
    ) -> tuple[int, dict[str, Any] | None]:
        status_code, payload = await api_get(session, f"/api/v1/alerts/{alert_id}")
        if status_code != 200:
            return status_code, None
        alert = as_dict(payload.get("alert"))
        return status_code, {
            "alert": alert,
            "alert_id": alert_id,
            "dedup": as_dict(payload.get("dedup")),
            "suppression": as_dict(payload.get("suppression")) or None,
            "related_incident": as_dict(payload.get("related_incident")) or None,
            "raw_ref": payload.get("raw_ref"),
            "can_operate": bool(set(session.user.roles) & OPS_ROLES),
            "live_src": f"/partials/alert/{alert_id}",
        }

    @app.get("/alerts/{alert_id}", response_class=HTMLResponse)
    async def alert_detail_page(request: Request, alert_id: int) -> Response:
        session = _required_session(request, ctx)
        status_code, context = await alert_detail_context(session, alert_id)
        if context is None:
            if status_code == 404:
                return await render_error(
                    request,
                    session,
                    active="alerts",
                    status_code=404,
                    title="告警不存在",
                    message=f"未找到告警 #{alert_id}; 它可能尚未入库或已被清理。",
                )
            return await render_error(
                request,
                session,
                active="alerts",
                status_code=502,
                title="告警加载失败",
                message="上游服务暂时不可用。请稍后重试。",
            )
        return await render(
            request,
            "alert_detail.html",
            session=session,
            active="alerts",
            **context,
        )

    @app.get("/partials/alert/{alert_id}", response_class=HTMLResponse)
    async def alert_detail_partial(request: Request, alert_id: int) -> HTMLResponse:
        session = _required_session(request, ctx)
        status_code, context = await alert_detail_context(session, alert_id)
        if context is None:
            if status_code == 404:
                return HTMLResponse(
                    '<div class="empty-state"><p class="empty-title">告警已不可用</p></div>'
                )
            return HTMLResponse(
                '<div class="notice notice-warn">告警加载失败。请稍后重试。</div>',
                status_code=502,
            )
        return await render_partial(request, "partials/alert_detail_body.html", context)

    async def incidents_context(
        session: WebSession,
        *,
        status: str,
        risk_level: str,
        severity: str,
        service: str,
        q: str,
        range_key: str,
        cursor: str,
    ) -> dict[str, Any]:
        safe_range = range_key if range_key in RANGE_SPECS else ""
        filters = {
            "status": status.strip(),
            "risk_level": risk_level.strip(),
            "severity": severity.strip(),
            "service": service.strip(),
            "q": q.strip(),
        }
        api_params: dict[str, object] = {"limit": 20, "order": "desc"}
        for key, value in filters.items():
            if value:
                api_params[key] = value
        if safe_range:
            delta, _ = RANGE_SPECS[safe_range]
            api_params["from"] = (ctx.clock() - delta).isoformat()
        if cursor:
            api_params["cursor"] = cursor
        status_code, payload = await api_get(session, "/api/v1/incidents", api_params)
        base_query: dict[str, object] = {key: value for key, value in filters.items() if value}
        if safe_range:
            base_query["range"] = safe_range
        live_query: dict[str, object] = {**base_query}
        if cursor:
            live_query["cursor"] = cursor
        next_cursor = payload.get("next_cursor")
        return {
            "range_key": safe_range,
            "filters": filters,
            "incidents": as_list(payload.get("items")),
            "total": payload.get("total"),
            "next_href": href_with("/incidents", {**base_query, "cursor": next_cursor})
            if isinstance(next_cursor, str) and next_cursor
            else "",
            "clear_href": "/incidents",
            "live_src": href_with("/partials/incidents", live_query),
            "api_error": status_code != 200,
        }

    @app.get("/incidents", response_class=HTMLResponse)
    async def incidents_page(
        request: Request,
        status: str = "",
        risk_level: str = "",
        severity: str = "",
        service: str = "",
        q: str = "",
        range_key: Annotated[str, Query(alias="range")] = "",
        cursor: str = "",
    ) -> Response:
        session = _required_session(request, ctx)
        context = await incidents_context(
            session,
            status=status,
            risk_level=risk_level,
            severity=severity,
            service=service,
            q=q,
            range_key=range_key,
            cursor=cursor,
        )
        return await render(
            request,
            "incidents.html",
            session=session,
            active="incidents",
            **context,
        )

    @app.get("/partials/incidents", response_class=HTMLResponse)
    async def incidents_partial(
        request: Request,
        status: str = "",
        risk_level: str = "",
        severity: str = "",
        service: str = "",
        q: str = "",
        range_key: Annotated[str, Query(alias="range")] = "",
        cursor: str = "",
    ) -> HTMLResponse:
        session = _required_session(request, ctx)
        context = await incidents_context(
            session,
            status=status,
            risk_level=risk_level,
            severity=severity,
            service=service,
            q=q,
            range_key=range_key,
            cursor=cursor,
        )
        return await render_partial(request, "partials/incidents_body.html", context)

    async def incident_detail_context(
        session: WebSession,
        incident_id: str,
        *,
        tab: str,
        source_type: str,
    ) -> tuple[int, dict[str, Any] | None]:
        status_code, payload = await api_get(session, f"/api/v1/incidents/{incident_id}")
        if status_code != 200:
            return status_code, None
        incident = as_dict(payload.get("incident"))
        state = as_dict(payload.get("state"))
        root_cause = as_dict(payload.get("root_cause")) or None
        plan = as_dict(payload.get("plan")) or None
        approval = as_dict(payload.get("approval")) or None
        tab_keys = {key for key, _ in INCIDENT_TABS}
        active_tab = tab if tab in tab_keys else "overview"
        progress = build_progress(
            str(state.get("status", incident.get("status", ""))),
            [str(item) for item in as_list_str(state.get("progress"))],
        )
        live_params: dict[str, object] = {"tab": active_tab}
        extra: dict[str, Any] = {
            "active_tab": active_tab,
            "source_type": source_type,
            "evidence": [],
            "hypotheses": [],
            "selected_id": None,
            "plan_items": [],
            "current_plan_id": None,
            "executions": [],
            "timeline": [],
            "source_types": list(EVIDENCE_SOURCE_TYPES),
        }
        if active_tab == "evidence":
            ev_params: dict[str, object] = {"limit": 100, "order": "asc"}
            if source_type:
                ev_params["source_type"] = source_type
                live_params["source_type"] = source_type
            _, ev_payload = await api_get(
                session, f"/api/v1/incidents/{incident_id}/evidence", ev_params
            )
            evidence = as_list(ev_payload.get("items"))
            extra["evidence"] = evidence
            observed = {str(item.get("source_type")) for item in evidence}
            extra["source_types"] = sorted(set(EVIDENCE_SOURCE_TYPES) | observed)
        elif active_tab == "hypotheses":
            _, hyp_payload = await api_get(
                session, f"/api/v1/incidents/{incident_id}/hypotheses"
            )
            extra["hypotheses"] = as_list(hyp_payload.get("items"))
            extra["selected_id"] = hyp_payload.get("selected_id")
        elif active_tab == "plan":
            _, plan_payload = await api_get(
                session, f"/api/v1/incidents/{incident_id}/plans"
            )
            extra["plan_items"] = as_list(plan_payload.get("items"))
            extra["current_plan_id"] = plan_payload.get("current")
        elif active_tab == "executions":
            _, exec_payload = await api_get(
                session, f"/api/v1/incidents/{incident_id}/executions",
                {"limit": 100, "order": "asc"},
            )
            extra["executions"] = as_list(exec_payload.get("items"))
        elif active_tab == "audit":
            _, timeline_payload = await api_get(
                session, f"/api/v1/incidents/{incident_id}/timeline",
                {"limit": 100},
            )
            extra["timeline"] = as_list(timeline_payload.get("items"))
        status = str(incident.get("status", ""))
        can_operate = bool(set(session.user.roles) & OPS_ROLES) and (
            status not in TERMINAL_INCIDENT_STATUSES
        )
        return status_code, {
            "incident_id": incident_id,
            "incident": incident,
            "summary": as_dict(payload.get("summary")),
            "state": state,
            "root_cause": root_cause,
            "plan": plan,
            "approval": approval,
            "progress": progress,
            "tabs": INCIDENT_TABS,
            "can_operate": can_operate,
            "live_src": href_with(f"/partials/incident/{incident_id}", live_params),
            "live_query": urlencode(
                [(key, str(value)) for key, value in live_params.items()]
            ),
            **extra,
        }

    @app.get("/incidents/{incident_id}", response_class=HTMLResponse)
    async def incident_detail_page(
        request: Request,
        incident_id: str,
        tab: str = "overview",
        source_type: str = "",
    ) -> Response:
        session = _required_session(request, ctx)
        status_code, context = await incident_detail_context(
            session, incident_id, tab=tab, source_type=source_type
        )
        if context is None:
            if status_code == 404:
                return await render_error(
                    request,
                    session,
                    active="incidents",
                    status_code=404,
                    title="事故不存在",
                    message=f"未找到事故 {incident_id}。",
                )
            return await render_error(
                request,
                session,
                active="incidents",
                status_code=502,
                title="事故加载失败",
                message="上游服务暂时不可用。请稍后重试。",
            )
        return await render(
            request,
            "incident_detail.html",
            session=session,
            active="incidents",
            **context,
        )

    @app.get("/partials/incident/{incident_id}", response_class=HTMLResponse)
    async def incident_detail_partial(
        request: Request,
        incident_id: str,
        tab: str = "overview",
        source_type: str = "",
    ) -> HTMLResponse:
        session = _required_session(request, ctx)
        status_code, context = await incident_detail_context(
            session, incident_id, tab=tab, source_type=source_type
        )
        if context is None:
            if status_code == 404:
                return HTMLResponse(
                    '<div class="empty-state"><p class="empty-title">事故已不可用</p></div>'
                )
            return HTMLResponse(
                '<div class="notice notice-warn">事故加载失败。请稍后重试。</div>',
                status_code=502,
            )
        return await render_partial(request, "partials/incident_body.html", context)

    async def approvals_context(
        session: WebSession,
        *,
        status: str,
        risk_level: str,
        cursor: str,
    ) -> dict[str, Any]:
        allowed = {"pending", "approved", "edited", "rejected", "escalated", "expired", "all"}
        safe_status = status if status in allowed else "pending"
        safe_risk = risk_level if risk_level in {"L1", "L2"} else ""
        api_params: dict[str, object] = {"limit": 20}
        if safe_status == "all":
            api_params["status"] = ",".join(
                ["pending", "approved", "edited", "rejected", "escalated", "expired"]
            )
        else:
            api_params["status"] = safe_status
        if safe_risk:
            api_params["risk_level"] = safe_risk
        if cursor:
            api_params["cursor"] = cursor
        status_code, payload = await api_get(session, "/api/v1/approvals", api_params)
        base_query: dict[str, object] = {"status": safe_status}
        if safe_risk:
            base_query["risk_level"] = safe_risk
        live_query = dict(base_query)
        if cursor:
            live_query["cursor"] = cursor
        next_cursor = payload.get("next_cursor")
        return {
            "status_filter": safe_status,
            "risk_filter": safe_risk,
            "approvals": as_list(payload.get("items")),
            "total": payload.get("total"),
            "next_href": href_with("/approvals", {**base_query, "cursor": next_cursor})
            if isinstance(next_cursor, str) and next_cursor
            else "",
            "clear_href": "/approvals",
            "live_src": href_with("/partials/approvals", live_query),
            "api_error": status_code != 200,
        }

    @app.get("/approvals", response_class=HTMLResponse)
    async def approvals_page(
        request: Request,
        status: str = "pending",
        risk_level: str = "",
        cursor: str = "",
    ) -> Response:
        session = _required_session(request, ctx)
        context = await approvals_context(
            session, status=status, risk_level=risk_level, cursor=cursor
        )
        return await render(
            request,
            "approvals.html",
            session=session,
            active="approvals",
            **context,
        )

    @app.get("/partials/approvals", response_class=HTMLResponse)
    async def approvals_partial(
        request: Request,
        status: str = "pending",
        risk_level: str = "",
        cursor: str = "",
    ) -> HTMLResponse:
        session = _required_session(request, ctx)
        context = await approvals_context(
            session, status=status, risk_level=risk_level, cursor=cursor
        )
        return await render_partial(request, "partials/approvals_body.html", context)

    async def approval_detail_context(
        session: WebSession,
        approval_id: str,
    ) -> tuple[int, dict[str, Any] | None]:
        status_code, payload = await api_get(session, f"/api/v1/approvals/{approval_id}")
        if status_code != 200:
            return status_code, None
        approval = as_dict(payload.get("approval"))
        plan = as_dict(payload.get("plan")) or None
        root_cause = as_dict(payload.get("root_cause")) or None
        is_approver = bool(set(session.user.roles) & APPROVER_ROLES)
        remaining = payload.get("sla_remaining_seconds", 0)
        return status_code, {
            "approval_id": approval_id,
            "approval": approval,
            "incident": as_dict(payload.get("incident")),
            "root_cause": root_cause,
            "plan": plan,
            "plan_params": as_dict(plan.get("params")) if plan else {},
            "evidence": as_list(payload.get("evidence")),
            "dry_run": as_dict(payload.get("dry_run")),
            "sla_remaining_seconds": int(remaining) if isinstance(remaining, int) else 0,
            "can_decide": bool(payload.get("can_decide")),
            "requires_reauth": bool(payload.get("requires_reauth")),
            "user_is_approver": is_approver,
            "live_src": f"/partials/approval/{approval_id}",
        }

    @app.get("/approvals/{approval_id}", response_class=HTMLResponse)
    async def approval_detail_page(request: Request, approval_id: str) -> Response:
        session = _required_session(request, ctx)
        status_code, context = await approval_detail_context(session, approval_id)
        if context is None:
            if status_code == 404:
                return await render_error(
                    request,
                    session,
                    active="approvals",
                    status_code=404,
                    title="审批不存在",
                    message=f"未找到审批 {approval_id}。",
                )
            return await render_error(
                request,
                session,
                active="approvals",
                status_code=502,
                title="审批加载失败",
                message="上游服务暂时不可用。请稍后重试。",
            )
        return await render(
            request,
            "approval_detail.html",
            session=session,
            active="approvals",
            **context,
        )

    @app.get("/partials/approval/{approval_id}", response_class=HTMLResponse)
    async def approval_detail_partial(request: Request, approval_id: str) -> HTMLResponse:
        session = _required_session(request, ctx)
        status_code, context = await approval_detail_context(session, approval_id)
        if context is None:
            if status_code == 404:
                return HTMLResponse(
                    '<div class="empty-state"><p class="empty-title">审批已不可用</p></div>'
                )
            return HTMLResponse(
                '<div class="notice notice-warn">审批加载失败。请稍后重试。</div>',
                status_code=502,
            )
        return await render_partial(request, "partials/approval_detail_body.html", context)

    async def reports_context(
        session: WebSession,
        range_key: str,
        service: str,
    ) -> dict[str, Any]:
        safe_range, interval, params = window_params(range_key, service)
        stats_status, stats = await api_get(session, "/api/v1/stats", params)
        if stats_status != 200:
            stats = {}
        kpi = as_dict(stats.get("kpi"))
        severity_counts = as_dict(kpi.get("alerts_by_severity"))
        series = as_dict(stats.get("series"))
        cost = as_dict(kpi.get("cost"))
        quality = as_dict(stats.get("quality")) if stats.get("quality") else None
        trend = trend_chart(as_list(series.get("alerts")), interval=interval)
        live_params: dict[str, str] = {"range": safe_range}
        export_params: dict[str, str] = {
            "from": params["from"],
            "to": params["to"],
        }
        if service.strip():
            live_params["service"] = service.strip()
            export_params["service"] = service.strip()
        return {
            "range_key": safe_range,
            "service": service,
            "range_extra": f"&service={quote(service)}" if service else "",
            "live_src": f"/partials/reports?{urlencode(live_params)}",
            "kpi": kpi,
            "cost": cost,
            "severity_counts": severity_counts,
            "quality": quality,
            "window": as_dict(stats.get("window")),
            "trend": trend,
            "top_services": service_rows(as_list(series.get("top_services"))),
            "severity_rows": severity_rows(severity_counts),
            "execution_rows": execution_rows(as_dict(series.get("execution_results"))),
            "stats_error": stats_status != 200,
            "export_csv_href": "/api/v1/stats/export?"
            + urlencode({**export_params, "format": "csv"}),
        }

    @app.get("/reports", response_class=HTMLResponse)
    async def reports_page(
        request: Request,
        range_key: Annotated[str, Query(alias="range")] = "24h",
        service: str = "",
    ) -> Response:
        session = _required_session(request, ctx)
        context = await reports_context(session, range_key, service)
        return await render(
            request,
            "reports.html",
            session=session,
            active="reports",
            **context,
        )

    @app.get("/partials/reports", response_class=HTMLResponse)
    async def reports_partial(
        request: Request,
        range_key: Annotated[str, Query(alias="range")] = "24h",
        service: str = "",
    ) -> HTMLResponse:
        session = _required_session(request, ctx)
        context = await reports_context(session, range_key, service)
        return await render_partial(request, "partials/reports_body.html", context)

    async def audit_context(
        session: WebSession,
        *,
        incident_id: str,
        actor: str,
        action: str,
        order: str,
        cursor: str,
    ) -> dict[str, Any]:
        safe_order = "asc" if order == "asc" else "desc"
        filters = {
            "incident_id": incident_id.strip(),
            "actor": actor.strip(),
            "action": action.strip(),
        }
        api_params: dict[str, object] = {"limit": 20, "order": safe_order}
        for key, value in filters.items():
            if value:
                api_params[key] = value
        if cursor:
            api_params["cursor"] = cursor
        status_code, payload = await api_get(session, "/api/v1/audit", api_params)
        base_query: dict[str, object] = {
            **{key: value for key, value in filters.items() if value},
            "order": safe_order,
        }
        next_cursor = payload.get("next_cursor")
        return {
            "filters": filters,
            "order": safe_order,
            "events": as_list(payload.get("items")),
            "next_href": href_with("/audit", {**base_query, "cursor": next_cursor})
            if isinstance(next_cursor, str) and next_cursor
            else "",
            "clear_href": "/audit",
            "api_error": status_code != 200,
        }

    @app.get("/audit", response_class=HTMLResponse)
    async def audit_page(
        request: Request,
        incident_id: str = "",
        actor: str = "",
        action: str = "",
        order: str = "desc",
        cursor: str = "",
    ) -> Response:
        session = _required_session(request, ctx)
        context = await audit_context(
            session,
            incident_id=incident_id,
            actor=actor,
            action=action,
            order=order,
            cursor=cursor,
        )
        return await render(
            request,
            "audit.html",
            session=session,
            active="audit",
            **context,
        )

    async def overview_context(
        session: WebSession,
        range_key: str,
        service: str,
    ) -> dict[str, Any]:
        safe_range, interval, params = window_params(range_key, service)
        stats_status, stats = await api_get(session, "/api/v1/stats", params)
        _, incidents_payload = await api_get(
            session, "/api/v1/incidents", {"limit": 5, "order": "desc"}
        )
        _, approvals_payload = await api_get(
            session, "/api/v1/approvals", {"status": "pending", "limit": 5}
        )
        if stats_status != 200:
            stats = {}
        kpi = as_dict(stats.get("kpi"))
        severity_counts = as_dict(kpi.get("alerts_by_severity"))
        series = as_dict(stats.get("series"))
        cost = as_dict(kpi.get("cost"))
        trend = trend_chart(as_list(series.get("alerts")), interval=interval)
        live_params: dict[str, str] = {"range": safe_range}
        if service.strip():
            live_params["service"] = service.strip()
        return {
            "range_key": safe_range,
            "service": service,
            "range_extra": f"&service={quote(service)}" if service else "",
            "live_src": f"/partials/overview?{urlencode(live_params)}",
            "kpi": kpi,
            "cost": cost,
            "severity_counts": severity_counts,
            "window": as_dict(stats.get("window")),
            "trend": trend,
            "top_services": service_rows(as_list(series.get("top_services"))),
            "severity_rows": severity_rows(severity_counts),
            "execution_rows": execution_rows(as_dict(series.get("execution_results"))),
            "recent_incidents": as_list(incidents_payload.get("items")),
            "pending_approvals": as_list(approvals_payload.get("items")),
            "stats_error": stats_status != 200,
        }

    @app.get("/", response_class=HTMLResponse)
    async def overview_page(
        request: Request,
        range_key: Annotated[str, Query(alias="range")] = "24h",
        service: str = "",
    ) -> Response:
        session = _required_session(request, ctx)
        context = await overview_context(session, range_key, service)
        return await render(
            request,
            "overview.html",
            session=session,
            active="overview",
            **context,
        )

    @app.get("/partials/overview", response_class=HTMLResponse)
    async def overview_partial(
        request: Request,
        range_key: Annotated[str, Query(alias="range")] = "24h",
        service: str = "",
    ) -> HTMLResponse:
        session = _required_session(request, ctx)
        context = await overview_context(session, range_key, service)
        return await render_partial(request, "partials/overview_body.html", context)

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(
        request: Request,
        next_path: Annotated[str, Query(alias="next")] = "/",
    ) -> Response:
        target = _safe_next(next_path)
        if _possible_session(request, ctx) is not None:
            return RedirectResponse(target, status_code=303)
        return await render(
            request,
            "login.html",
            next_path=target,
            error=None,
            username="",
        )

    @app.post("/login", response_class=HTMLResponse)
    async def login_submit(
        request: Request,
        username: Annotated[str, Form()] = "",
        password: Annotated[str, Form()] = "",
        next_path: Annotated[str, Form(alias="next")] = "/",
    ) -> Response:
        target = _safe_next(next_path)
        try:
            token, expires_at, _user = ctx.auth.login(username, password)
        except AuthError:
            return await render(
                request,
                "login.html",
                status_code=401,
                next_path=target,
                error="用户名或密码错误",
                username=username,
            )
        response = RedirectResponse(target, status_code=303)
        max_age = max(0, int((expires_at - ctx.clock()).total_seconds()))
        forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        response.set_cookie(
            AUTH_COOKIE,
            token,
            max_age=max_age,
            path="/",
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https" or forwarded_proto == "https",
        )
        return response

    @app.post("/logout")
    async def logout() -> Response:
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(AUTH_COOKIE, path="/")
        return response


__all__ = ["register_web_routes"]
