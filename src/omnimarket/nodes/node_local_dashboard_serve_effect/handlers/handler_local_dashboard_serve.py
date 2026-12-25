# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Serve this install's projection exposures to the local dashboard (OMN-19976, plan T2.3).

It serves the contract-declared projection exposures from the developer's own
store on a loopback port, in the shape the OmniDash ``http`` data source reads
(``GET /projections`` and ``GET /projection/{topic}``).

**Every read goes through the read node.** Decision D1 (a), RULING
2026-09-30T16:45:51Z: the local dashboard reads the local database through the
runtime's canonical query node (OMN-20159), not a second query service. Each
``GET /projection/{topic}`` becomes a :class:`ModelProjectionReadRequest`
handed to :class:`HandlerProjectionRead`, the same handler the runtime runs for
``node_projection_read_effect``. That handler, and the SQLite row source it
reads through (OMN-20329), own every byte of SQL; this node holds none.

**The store is the one the local writers fill.** With a projection read
binding configured (the read overlay's, else the runtime's), the read goes to
the database it names (the same resolver the node uses). With none -- a
bus-less laptop install -- it reads
``default_evidence_db_path()``, the store ``onex delegate``'s in-process writers
fall back to, so the dashboard shows what the developer's runs wrote.

**The tenant is this install's identity.** A tenant-scoped exposure is read for
the identity ``onex local init`` minted. A request naming any other tenant is
refused with ``422 tenant_conflict``; an install with no identity refuses
scoped reads rather than serving them unscoped. ``GET /projections`` names that
tenant (``tenant``, ``null`` with no identity) so the served page, which is built
once for everyone and carries no tenant of its own, knows whom it reads as
(OMN-20728).

**The bind comes from ``dashboard.bind``.** The overlay key the plan names
(``beta/plans/2026-09-28-local-mvp-plan.md``, overlay keys) is read from an
overlay document, ``host:port``. Only a loopback interface is accepted, and the
standalone projection API's port is refused so the two can never collide. With
no key the process takes loopback and a free port, and prints the URL.

**The pages come from a pinned bundle, not a clone.** Decision D8 (a): the
command downloads OmniDash's prebuilt pages once, verifies them against the
sha256 this repository pins, and serves them from the same port as the data, so
``/`` returns the dashboard instead of 404 and a developer needs neither Node
nor a checkout. :mod:`omnimarket.nodes.node_local_dashboard_serve_effect.bundle`
owns the fetch and the verification; this module only mounts the result, and
only after the API routes, so a page can never shadow ``/projections``.

**Every request needs this start's token** (OMN-19916, plan T2.1, decision D2,
RULING 2026-10-02T01:10:19Z). A loopback bind alone lets any local process, or
a DNS-rebinding page in the developer's own browser, read their prompts and
answers. So each start mints a random token (the request model's
``access_token``), ``onex dashboard`` prints it once in the start URL, and
:func:`require_local_access` guards every route, the pages included:

* a ``Host`` that is not a loopback name or address is refused ``403
  host_not_allowed`` (DNS rebinding), whatever token it carries;
* an ``Origin`` other than the page's own is refused ``403 origin_not_allowed``;
* a request carrying neither this start's token (``?token=``, a bearer header,
  or the cookie) is refused ``401 token_required``. Opening the start URL
  trades the query token for an HttpOnly, SameSite=Strict cookie, so the
  page's own reads carry it without the token ever being written into a page.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import socket
import time
import urllib.parse
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers.handler_local_environment_judgement import (
    load_local_alert_rules,
)
from omnimarket.handlers.handler_local_environment_store import (
    apply_local_environment_status,
)
from omnimarket.models.model_projection_read import (
    ModelProjectionReadRequest,
    ModelProjectionReadResult,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.bundle import (
    DashboardBundleError,
    ensure_bundle,
    load_pin,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_native_environment_report import (
    build_native_report,
    heartbeat_seconds,
    installed_versions,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.models import (
    ModelLocalDashboardServeRequest,
    ModelLocalDashboardServeResult,
    is_loopback_host,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.money import (
    WindowError,
    manifest_run_costs,
    parse_window,
    usage_aggregates,
    window_totals,
)
from omnimarket.nodes.node_projection_metering_summary.metering_whole_tenant_refresh import (
    refresh_metering_whole_tenant,
)
from omnimarket.nodes.node_projection_read_effect.handlers.handler_projection_read import (
    HandlerProjectionRead,
)
from omnimarket.nodes.node_projection_read_effect.ports.read_source_resolution import (
    resolve_projection_read_source,
)
from omnimarket.nodes.node_projection_read_effect.ports.sqlite_row_source import (
    SqliteTableRowSource,
)
from omnimarket.projection.discovery import build_projection_topic_map
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.runner import projection_read_binding_from_overlay_env
from omnimarket.projection.sqlite_database import (
    SqliteDatabaseAdapter,
    default_evidence_db_path,
    reconcile_existing_store,
)
from omnimarket.projection.table_reader import (
    ProtocolProjectionRowSource,
    TableRowSource,
)

logger = logging.getLogger(__name__)


class ProtocolProjectionReadNode(Protocol):
    """The read node's handler surface this process dispatches to."""

    async def handle(
        self, request: ModelProjectionReadRequest
    ) -> ModelProjectionReadResult: ...


class DashboardPortError(RuntimeError):
    """The loopback port could not be opened."""


class DashboardUpgradeError(RuntimeError):
    """The store written by an earlier build could not be upgraded."""


#: The log is started afresh past this size.
_LOG_CEILING = 1024 * 1024


def _log_home(onex_home: Path | None) -> Path:
    return onex_home or Path.home() / ".onex"


def open_dashboard_log(onex_home: Path | None = None) -> int:
    """The server's error log, for its owner alone, open to append (AC37)."""
    folder = _log_home(onex_home) / "logs"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
    fd = os.open(folder / "dashboard.log", flags, 0o600)
    os.fchmod(fd, 0o600)
    if os.fstat(fd).st_size > _LOG_CEILING:
        os.ftruncate(fd, 0)
    return fd


def resolve_local_row_source(
    on_updating: Callable[[], None] | None = None,
) -> TableRowSource | SqliteTableRowSource:
    """The store this install's writers fill: the read binding's, else the local default."""
    if projection_read_binding_from_overlay_env() is not None:
        return resolve_projection_read_source()
    db_path = default_evidence_db_path()
    # OMN-20226: the row source opens the store read-only, so the store's
    # one-time upgrades run here, before it is served.
    try:
        reconcile_existing_store(db_path, on_upgrade=on_updating)
    except Exception as exc:
        raise DashboardUpgradeError("the local store could not be upgraded") from exc
    return SqliteTableRowSource(db_path)


def _catalogue_row(
    cfg: ProjectionTableConfig, unservable: dict[str, str] | None = None
) -> dict[str, Any]:
    """One catalogue entry, as this server can actually serve it.

    ``unservable`` is the row source's own probe failure for this topic. An
    exposure the contract declares ``ok`` is still listed ``degraded`` when the
    local store cannot answer it (OMN-20709): advertising ``ok`` for a topic
    whose read then answers 503 sends the page to fetch a panel that can never
    load. The page reads ``backing`` as the authority, so a non-``bus`` value
    there is what makes it show the panel as not served instead of reading it.
    """
    status = cfg.status if cfg.bus_backed else "degraded"
    backing = "bus" if cfg.bus_backed else "not_yet_bus_backed"
    degraded_reason = cfg.degraded_reason or (
        None if cfg.bus_backed else "not_yet_bus_backed"
    )
    if cfg.bus_backed and unservable is not None:
        status = "degraded"
        backing = "not_in_local_store"
        degraded_reason = unservable.get("error") or "not_in_local_store"
    return {
        "topic": cfg.topic,
        "table": cfg.table,
        "status": getattr(status, "value", status),
        "columns": list(cfg.columns),
        "order_by": cfg.order_by,
        "cursor_column": cfg.cursor_column,
        "limit": cfg.limit,
        "key_columns": list(cfg.key_columns),
        "bus_backed": cfg.bus_backed,
        "backing": backing,
        "degraded_reason": degraded_reason,
        "served_from": "local_store",
        "tenant_column": cfg.tenant_column,
        "tenant_scoped": cfg.tenant_scoped,
    }


def _refusal(status_code: int, error: str, topic: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": error, "topic": topic, "detail": detail},
    )


def create_dashboard_app(
    *,
    handler: ProtocolProjectionReadNode,
    tenant: str | None,
    topic_map: dict[str, ProjectionTableConfig] | None = None,
    pages: Path | None = None,
    row_source: ProtocolProjectionRowSource | None = None,
    pages_version: str | None = None,
) -> FastAPI:
    """The loopback app: the catalogue, reads dispatched to the read node, and the pages.

    ``row_source``, when given, is probed on every catalogue read, and a topic
    it cannot serve is listed ``degraded`` rather than ``ok`` (OMN-20709). It is
    probed per request, not once at start, because the local writers create
    tables after the server is already up.

    ``pages``, when given, is a directory of verified static files (the OmniDash
    bundle). Its routes are registered last, after every API route, so the
    dashboard's own client-side paths resolve without any of them being able to
    shadow ``/projections`` or ``/projection/...``.
    """
    topics = topic_map if topic_map is not None else build_projection_topic_map()
    app = FastAPI(
        title="onex dashboard", docs_url=None, redoc_url=None, openapi_url=None
    )

    @app.get("/projections")
    async def projections() -> JSONResponse:
        failures: dict[str, dict[str, str]] = {}
        if row_source is not None:
            _ready, report = await row_source.readiness(topics)
            reported = report.get("failures")
            if isinstance(reported, dict):
                failures = reported
        # The tenant this process serves, so the page can name it on a scoped
        # read; null with no identity, and the page then refuses as before.
        return JSONResponse(
            {
                "tenant": tenant,
                "dashboard_protocol": DASHBOARD_PROTOCOL,
                # The dashboard pages this process serves (the pinned OmniDash
                # version), so onex replaces it after an upgrade brings newer pages.
                "dashboard_pages": pages_version,
                "topics": [
                    _catalogue_row(cfg, failures.get(cfg.topic))
                    for cfg in topics.values()
                ],
            }
        )

    @app.get("/projection/{topic:path}")
    async def projection(
        topic: str,
        requested_tenant: str | None = Query(default=None, alias="tenant"),
        correlation_id: str | None = Query(default=None),
        since: str | None = Query(default=None),
        limit: int | None = Query(default=None, ge=1),
        order: str | None = Query(default=None, pattern="^(?i:asc|desc)$"),
        order_by: str | None = Query(default=None),
    ) -> JSONResponse:
        cfg = topics.get(topic)
        if (
            cfg is not None
            and requested_tenant is not None
            and requested_tenant != tenant
        ):
            return _refusal(
                422,
                "tenant_conflict",
                topic,
                "this dashboard serves only this install's tenant",
            )
        scoped = cfg is not None and cfg.tenant_scoped
        if scoped and tenant is None:
            return _refusal(
                422,
                "tenant_not_configured",
                topic,
                "this install has no tenant identity; run `onex local init`",
            )
        result = await handler.handle(
            ModelProjectionReadRequest(
                topic=topic,
                tenant_id=tenant if scoped else None,
                limit=limit,
                since=since,
                order=order,
                order_by=order_by,
                row_correlation_id=correlation_id,
            )
        )
        body = dict(result.response or {})
        if result.ok:
            # The served page's freshness, under the name the local mode declares.
            body["as_of"] = body.get("latest_event_at")
            if cfg is not None and cfg.table == _RUN_TABLE:
                # Each run's manifest-priced cost, beside its recorded spend and
                # keyed by correlation_id: the rows keep their declared columns.
                body["run_manifest_costs"] = manifest_run_costs(body.get("rows") or [])
        return JSONResponse(status_code=result.http_status, content=body)

    _register_money(app, handler=handler, tenant=tenant, topics=topics)
    _register_model_keys(app)

    if pages is not None:
        _register_pages(app, pages)

    return app


#: The table every run row is served from.
_RUN_TABLE = "delegation_events"
#: The tables the money read sums: metering day rows and usage rows.
_METERING_TABLE = "metering_summary"
_USAGE_TABLE = "usage_by_model_day"
#: Pages the money read walks per source before it reports truncation.
_MONEY_MAX_PAGES = 20


def _scoped_topic(topics: dict[str, ProjectionTableConfig], table: str) -> str | None:
    """The tenant-scoped exposure that serves ``table``, from the contracts."""
    for cfg in topics.values():
        if cfg.table == table and cfg.tenant_scoped:
            return cfg.topic
    return None


async def _read_all(
    handler: ProtocolProjectionReadNode, topic: str, tenant: str
) -> tuple[list[dict[str, Any]], bool] | ModelProjectionReadResult:
    """Every row of one exposure for ``tenant``, walking its cursor pages."""
    rows: list[dict[str, Any]] = []
    since: str | None = None
    for _ in range(_MONEY_MAX_PAGES):
        result = await handler.handle(
            ModelProjectionReadRequest(topic=topic, tenant_id=tenant, since=since)
        )
        if not result.ok:
            return result
        rows.extend(result.rows)
        if not result.truncated or not result.next_cursor:
            return rows, False
        since = result.next_cursor
    return rows, True


def _register_money(
    app: FastAPI,
    *,
    handler: ProtocolProjectionReadNode,
    tenant: str | None,
    topics: dict[str, ProjectionTableConfig],
) -> None:
    """Serve the dashboard's money figures already computed.

    ``GET /money/window?start=YYYY-MM-DD&end=YYYY-MM-DD`` returns, for this
    install's tenant, the window's totals from the metering day rows (spend,
    savings, counterfactual, run and token counts) and, from the usage rows,
    measured spend per model, per route and per day plus cost per run. The page
    displays these fields and does no money arithmetic of its own. The tenant
    is held here, as on ``/projection``: another tenant answers 422.
    """

    @app.get("/money/window")
    async def money_window(
        start: str = Query(...),
        end: str = Query(...),
        requested_tenant: str | None = Query(default=None, alias="tenant"),
    ) -> JSONResponse:
        route = "money/window"
        if requested_tenant is not None and requested_tenant != tenant:
            return _refusal(
                422,
                "tenant_conflict",
                route,
                "this dashboard serves only this install's tenant",
            )
        if tenant is None:
            return _refusal(
                422,
                "tenant_not_configured",
                route,
                "this install has no tenant identity; run `onex local init`",
            )
        try:
            days = parse_window(start, end)
        except WindowError as exc:
            return _refusal(422, "invalid_window", route, str(exc))
        sources: dict[str, tuple[list[dict[str, Any]], bool]] = {}
        for table in (_METERING_TABLE, _USAGE_TABLE):
            topic = _scoped_topic(topics, table)
            if topic is None:
                sources[table] = ([], False)
                continue
            read = await _read_all(handler, topic, tenant)
            if isinstance(read, ModelProjectionReadResult):
                return JSONResponse(
                    status_code=read.http_status, content=dict(read.response or {})
                )
            sources[table] = read
        metering_rows, metering_truncated = sources[_METERING_TABLE]
        usage_rows, usage_truncated = sources[_USAGE_TABLE]
        totals = window_totals(metering_rows, days)
        return JSONResponse(
            {
                "tenant": tenant,
                "start": days[0],
                "end": days[-1],
                "window_totals": totals,
                "window_totals_reason": (
                    None if totals is not None else "no_metering_rows"
                ),
                "usage": usage_aggregates(usage_rows, days),
                "truncated": metering_truncated or usage_truncated,
            }
        )


def _register_model_keys(app: FastAPI) -> None:
    """List the model providers for the Credentials page, read-only (OMN-20816).

    ``GET /models`` serves the rows ``onex models list`` prints, from
    :mod:`omnimarket.handlers.handler_model_keys`, for the providers the page
    shows. Each row says whether the provider is set up, its models and its
    last test; no key or part of one is in it. Nothing on this server adds,
    replaces or removes a key: keys change only through ``onex models add`` and
    ``onex models remove``, so no key is ever sent to the dashboard.

    The read runs in a worker thread: it reads the local store and the model
    config files, blocking I/O that would otherwise hold the event loop.
    """

    @app.get("/models")
    async def model_keys_list() -> JSONResponse:
        rows = await asyncio.to_thread(model_keys.list_providers)
        return JSONResponse(
            {
                # OMN-24615 AC9: every provider onex models list prints, as it prints it.
                "providers": [row.model_dump(mode="json") for row in rows]
            }
        )


def _register_pages(app: FastAPI, pages: Path) -> None:
    """Serve the bundle, falling back to ``index.html`` for the app's own routes.

    The dashboard routes in the browser, so a request for ``/delegations`` is a
    page the server has no file for and must answer with ``index.html`` rather
    than 404; only a request that looks like a missing asset is a real 404, or a
    deep link would come back blank with no way to tell why.

    These routes are registered after the API routes, and the asset route's
    resolved path is checked to be inside ``pages``, so neither a page nor a
    crafted path can reach something that is not a bundle file.
    """
    root = pages.resolve()
    root_dir = os.path.realpath(root)
    root_prefix = root_dir + os.sep
    index = root / "index.html"

    def _index() -> FileResponse:
        return FileResponse(index, media_type="text/html")

    @app.get("/", include_in_schema=False)
    async def page_root() -> FileResponse:
        return _index()

    @app.get("/{asset:path}", include_in_schema=False, response_model=None)
    async def page_or_asset(asset: str) -> FileResponse | JSONResponse:
        # Amended 2026-12-07 (OMN-26620, CodeQL py/path-injection on #7450): the
        # containment check is the normalised-path prefix form CodeQL recognises;
        # the behaviour is the same, nothing outside the bundle is ever opened.
        candidate = os.path.realpath(os.path.join(root_dir, asset))
        if candidate.startswith(root_prefix) and os.path.isfile(candidate):
            return FileResponse(candidate)
        # A path that carries a file extension was asking for an asset, and a
        # missing asset served as HTML would fail in the browser with a MIME
        # error instead of a 404 anyone can read.
        if Path(asset).suffix:
            return _refusal(
                404, "asset_not_found", asset, "the bundle holds no such file"
            )
        return _index()


#: The start URL's query parameter that carries this start's token.
DASHBOARD_TOKEN_PARAM = "token"


def dashboard_cookie_name(port: int) -> str:
    """The cookie a start URL's token is traded for, one per port.

    Browsers do not separate cookies by port, so two dashboards on one machine
    would otherwise overwrite each other's token.
    """
    return f"onex_dashboard_{port}"


def _host_is_loopback(host_header: str | None) -> bool:
    if not host_header:
        return False
    try:
        host = urllib.parse.urlsplit(f"//{host_header}").hostname
    except ValueError:
        return False
    return host is not None and is_loopback_host(host)


def _presented_tokens(request: Request, cookie: str) -> list[str]:
    presented = [
        request.query_params.get(DASHBOARD_TOKEN_PARAM),
        request.cookies.get(cookie),
    ]
    scheme, _, credentials = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer":
        presented.append(credentials.strip())
    return [p for p in presented if p]


def _matches(presented: str, token: bytes) -> bool:
    return secrets.compare_digest(presented.encode("utf-8"), token)


def _forbidden(error: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=403, content={"error": error, "detail": detail})


def _token_required() -> JSONResponse:
    return JSONResponse(
        status_code=401,
        headers={"WWW-Authenticate": "Bearer"},
        content={
            "error": "token_required",
            "detail": (
                "this request carries no token for this start; run "
                "`onex dashboard open --local` to open the dashboard"
            ),
        },
    )


#: What this server serves, named on its catalogue answer. onex replaces a running
#: dashboard that names another, or none: that one was started by an older onex and
#: lacks what this one needs (the open code below, first of all). Raise it whenever
#: onex starts to depend on a route or field an earlier server does not have.
DASHBOARD_PROTOCOL = 3

#: Where ``onex dashboard open --local`` asks for a code to open the page with.
OPEN_CODE_PATH = "/local-open"
_OPEN_CODE_PARAM = "open"
_OPEN_CODE_SECONDS = 60.0
#: The run whose Workflow page the one-time open lands on (OMN-26620).
_OPEN_RUN_PARAM = "correlation_id"


def require_local_access(app: FastAPI, *, token: str, port: int) -> None:
    """Refuse every request that is not this start's, from a loopback page.

    Checked in order: the ``Host`` is a loopback name or address (a
    DNS-rebinding page names its own host), any ``Origin`` is the page's own,
    and the request carries ``token`` as the start URL's query, a bearer
    header or the cookie that query is traded for. A refusal never echoes a
    presented value.
    """
    expected = token.encode("utf-8")
    cookie = dashboard_cookie_name(port)
    # Codes not used yet, and when each stops working. The address the browser is
    # started with can be read by every user here, so it carries one of these:
    # it opens the page once, within a minute, and reads nothing by itself.
    codes: dict[str, float] = {}

    @app.middleware("http")
    async def local_access(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        host = request.headers.get("host")
        if not _host_is_loopback(host):
            return _forbidden(
                "host_not_allowed",
                "this dashboard answers only requests addressed to a loopback host",
            )
        origin = request.headers.get("origin")
        if origin is not None and origin != f"http://{host}":
            return _forbidden(
                "origin_not_allowed",
                "this dashboard answers only its own pages",
            )
        now = time.monotonic()
        for old in [code for code, until in codes.items() if until <= now]:
            del codes[old]
        if request.url.path == OPEN_CODE_PATH and request.method == "POST":
            # The header only: a token in an address is what this avoids.
            bearer = request.headers.get("authorization", "")
            if not _matches(bearer.removeprefix("Bearer "), expected):
                return _token_required()
            code = secrets.token_urlsafe(32)
            codes[code] = now + _OPEN_CODE_SECONDS
            return JSONResponse(
                content={"code": code}, headers={"Cache-Control": "no-store"}
            )
        presented = _presented_tokens(request, cookie)
        accept = request.headers.get("accept", "")
        given = request.query_params.get(_OPEN_CODE_PARAM, "")
        if request.url.path == "/" and codes.pop(given, None) is not None:
            # A fixed path of this origin: only the run id is taken from the
            # address, and it is encoded into the query.
            run = request.query_params.get(_OPEN_RUN_PARAM, "")
            location = "/"
            if run:
                location = "/workflow?" + urllib.parse.urlencode({_OPEN_RUN_PARAM: run})
            opened = RedirectResponse(url=location, status_code=303)
            opened.set_cookie(cookie, token, httponly=True, samesite="strict", path="/")
            return opened
        if not any(_matches(p, expected) for p in presented):
            if request.url.path == "/" and "text/html" in accept:
                return HTMLResponse(
                    status_code=200,
                    content=(
                        '<!doctype html><html><head><meta charset="utf-8">'
                        "<title>ONEX dashboard</title></head><body>"
                        "<h1>ONEX local dashboard</h1>"
                        "<p>This address needs this start's token. "
                        "Press Enter in the TUI, use the Open button, or run "
                        "<code>onex dashboard open --local</code> to open it.</p>"
                        "</body></html>"
                    ),
                )
            return _token_required()
        query_token = request.query_params.get(DASHBOARD_TOKEN_PARAM)
        if query_token and _matches(query_token, expected) and "text/html" in accept:
            remaining = [
                (key, value)
                for key, value in request.query_params.multi_items()
                if key != DASHBOARD_TOKEN_PARAM
            ]
            # One leading slash only: "//host" would redirect off this origin.
            location = "/" + request.url.path.lstrip("/")
            if remaining:
                location = location + "?" + urllib.parse.urlencode(remaining)
            redirect = RedirectResponse(url=location, status_code=303)
            redirect.set_cookie(
                cookie, token, httponly=True, samesite="strict", path="/"
            )
            return redirect
        response = await call_next(request)
        if query_token and _matches(query_token, expected):
            response.set_cookie(
                cookie, token, httponly=True, samesite="strict", path="/"
            )
        return response


def _listening_socket(host: str, port: int) -> socket.socket:
    """The port, taken here so a refusal is an error and not a server's exit."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        return socket.create_server((host, port), family=family)
    except OSError as exc:
        raise DashboardPortError(f"cannot listen on {host}:{port}") from exc


async def _serve_with_uvicorn(
    app: FastAPI,
    host: str,
    port: int,
    on_serving: Callable[[], None] | None = None,
) -> None:
    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(app, host=host, port=port, log_level="warning")
    )
    listening = _listening_socket(host, port)
    serving = asyncio.create_task(server.serve(sockets=[listening]))
    while not server.started and not serving.done():
        await asyncio.sleep(0.02)
    if server.started and on_serving is not None:
        on_serving()  # it answers from here on (OMN-26620 AC36)
    await serving


def _refresh_metering_at_start(store: Path | None, tenant_id: str | None) -> None:
    """OMN-27474: fold the install's metering summary with the current rule before it is served.

    Only the install's own store, only when it exists (no store is created, OMN-20226 C13), and only for the
    install's identity. A store the dashboard cannot write is served as it is (C12): the failure is said on the log
    and never stops the dashboard.
    """
    if store is None or tenant_id is None or not store.exists():
        return
    if not os.access(store, os.W_OK):
        logger.warning(
            "metering summary not refreshed at start: the store is not writable"
        )
        return
    try:
        refresh_metering_whole_tenant(store, tenant_id=tenant_id)
    except Exception as exc:  # the dashboard serves the stored summary instead
        logger.warning(
            "metering summary not refreshed at start: %s", type(exc).__name__
        )


class HandlerLocalDashboardServe:
    """Serve the declared exposures on a loopback port until the process stops.

    ``topic_map``, ``row_source``, ``serve``, ``pages``, ``heartbeat_seconds``,
    ``clock`` and ``on_environment_report`` are for tests;
    ``onex dashboard`` constructs the handler with none, so the exposures come
    from the installed contracts, the store from
    :func:`resolve_local_row_source`, the pages from the pinned bundle, and the
    server is uvicorn.
    """

    def __init__(
        self,
        *,
        topic_map: dict[str, ProjectionTableConfig] | None = None,
        row_source: ProtocolProjectionRowSource | None = None,
        serve: Callable[[FastAPI, str, int], Awaitable[None]] | None = None,
        pages: Path | None = None,
        resolve_pages: Callable[[], Path] | None = None,
        heartbeat_seconds: float | None = None,
        clock: Callable[[], datetime] | None = None,
        on_environment_report: Callable[[], None] | None = None,
        on_updating: Callable[[], None] | None = None,
        on_serving: Callable[[], None] | None = None,
    ) -> None:
        self._topic_map = topic_map
        self._row_source = row_source
        self._serve = serve
        self._on_updating = on_updating
        self._on_serving = on_serving
        self._pages = pages
        self._resolve_pages = resolve_pages or ensure_bundle
        self._heartbeat_seconds = heartbeat_seconds
        self._clock = clock or (lambda: datetime.now(UTC))
        self._on_environment_report = on_environment_report

    async def handle(
        self, request: ModelLocalDashboardServeRequest
    ) -> ModelLocalDashboardServeResult:
        topics = (
            self._topic_map
            if self._topic_map is not None
            else build_projection_topic_map()
        )
        if self._row_source is not None:
            source = self._row_source
        elif self._on_updating is None:
            source = resolve_local_row_source()
        else:
            source = resolve_local_row_source(self._on_updating)
        # OMN-19988 mode 1: only the install's own local store gets the native
        # report, never a store a caller handed in or a read binding names.
        report_store = (
            default_evidence_db_path()
            if self._row_source is None
            and projection_read_binding_from_overlay_env() is None
            else None
        )
        _refresh_metering_at_start(report_store, request.tenant_id)
        pages = self._pages if self._pages is not None else self._resolve_pages()
        try:
            pages_version: str | None = load_pin().version
        except DashboardBundleError:
            pages_version = None
        app = create_dashboard_app(
            handler=HandlerProjectionRead(topic_map=topics, row_source=source),
            tenant=request.tenant_id,
            topic_map=topics,
            pages=pages,
            row_source=source,
            pages_version=pages_version,
        )
        require_local_access(
            app, token=request.access_token.get_secret_value(), port=request.port
        )
        reporter = self._environment_reporter(request, report_store, len(topics))
        heartbeat: asyncio.Task[None] | None = None
        if reporter is not None:
            reporter()
            heartbeat = asyncio.create_task(self._heartbeat(reporter))
        try:
            if self._serve is None:
                await _serve_with_uvicorn(
                    app, request.host, request.port, self._on_serving
                )
            else:
                if self._on_serving is not None:
                    self._on_serving()
                await self._serve(app, request.host, request.port)
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat
        return ModelLocalDashboardServeResult(
            url=f"http://{request.host}:{request.port}",
            exposure_count=len(topics),
            tenant_id=request.tenant_id,
        )

    def _environment_reporter(
        self,
        request: ModelLocalDashboardServeRequest,
        store: Path | None,
        exposure_count: int,
    ) -> Callable[[], None] | None:
        """OMN-19988 mode 1: write the native report now and on each heartbeat.

        A failed write is said on stderr and never stops the dashboard: the
        environment panel is one panel, and serving the rest matters more.
        """
        # No store yet means no install has written here, so none is created
        # for the report (OMN-20226 C13). `onex local init` creates it when it
        # mints the tenant identity the report needs anyway.
        if store is None or not store.exists():
            return None
        if request.tenant_id is None:
            logger.warning(
                "onex dashboard: the environment panel stays empty until this "
                "install has a tenant identity; run `onex local init` once."
            )
            return None
        tenant_id = request.tenant_id
        rules = load_local_alert_rules()
        versions = installed_versions()

        def report() -> None:
            try:
                apply_local_environment_status(
                    build_native_report(
                        tenant_id=tenant_id,
                        store_location=store,
                        token_minted_at=request.token_minted_at,
                        observed_at=self._clock(),
                        exposure_count=exposure_count,
                        versions=versions,
                    ),
                    SqliteDatabaseAdapter(store),
                    rules,
                )
            except Exception as exc:  # the write must never stop serving
                logger.warning(
                    "onex dashboard: the environment report was not written: %s", exc
                )
            if self._on_environment_report is not None:
                self._on_environment_report()

        return report

    async def _heartbeat(self, report: Callable[[], None]) -> None:
        interval = (
            self._heartbeat_seconds
            if self._heartbeat_seconds is not None
            else heartbeat_seconds()
        )
        while True:
            await asyncio.sleep(interval)
            report()


__all__ = [
    "DASHBOARD_TOKEN_PARAM",
    "DashboardBundleError",
    "DashboardPortError",
    "DashboardUpgradeError",
    "HandlerLocalDashboardServe",
    "ProtocolProjectionReadNode",
    "create_dashboard_app",
    "dashboard_cookie_name",
    "open_dashboard_log",
    "require_local_access",
    "resolve_local_row_source",
]
