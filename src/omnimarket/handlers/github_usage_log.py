# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One usage row per GitHub call the runtime makes (OMN-26906).

The runtime's ``GITHUB_TOKEN`` is the operator's own token. The gateway
(``node_github_repo_gateway_effect``), the landing effects and every other node
that sends through ``omnimarket.github_api`` or the shared landing transport spend
the same 5,000-an-hour bucket as every lane's ``gh`` call, and until this module
they wrote no log, so the larger part of the bucket's burn had no named caller.

Each call appends one JSON line to the file the ``gh`` shim and the PR watcher
already write (``$XDG_CACHE_HOME/omni/gh-usage/<UTC date>.jsonl``), in the shape
the lane budget node and ``gh_usage_report.py`` already read, so one reader sees
every caller. The row names who called (the explicit attribution, else the
``ONEX_LANE`` lane, else the ``omnimarket.nodes.<node>`` frame on the stack), the
endpoint class (ids, shas and refs replaced by placeholders, query dropped), the
HTTP status, and the rate-limit headers the response carried (remaining, limit,
reset, resource). No token, header other than the four rate-limit ones, query
string, request body or response body is ever written.

A log that cannot be written never fails a call. The row goes where ``XDG_CACHE_HOME``
points (``~/.cache`` when unset), so a test that points it at a temporary directory
keeps fixture calls out of the real log.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import inspect
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any, Literal

__all__: list[str] = [
    "call_attribution",
    "caller_attribution",
    "endpoint_class",
    "graphql_label",
    "open_recorded",
    "record_github_call",
    "recorded",
]

_NODE_MODULE = re.compile(r"^omnimarket\.nodes\.(node_[a-z0-9_]+)(?:\.|$)")
_GATEWAY_NODE = "node_github_repo_gateway_effect"
_NUMBER = re.compile(r"^\d+$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_SAFE = re.compile(r"[^A-Za-z0-9._/:@+={},* -]")
_TOKEN_SHAPE = re.compile(r"gh[pousr]_|github_pat_")
_MAX_FIELD = 200
_MAX_FRAMES = 60
# Path words after which the rest of the path is a name (a ref, a tag, a file), and the word
# after which one segment is (a branch, whose own sub-path is a shape worth keeping).
_REST_IS_NAME = frozenset({"contents", "heads", "tags", "compare"})
_NEXT_IS_NAME = frozenset({"branches"})

Transport = Literal["rest", "graphql", "landing", "bytes", "asset"]


class _Attribution:
    """Who is calling and what for, set by an effect around its reads."""

    __slots__ = ("caller", "correlation_id", "node", "operation")

    def __init__(
        self,
        caller: str | None,
        node: str | None,
        operation: str | None,
        correlation_id: str | None,
    ) -> None:
        self.caller = caller
        self.node = node
        self.operation = operation
        self.correlation_id = correlation_id


_ATTRIBUTION: contextvars.ContextVar[_Attribution | None] = contextvars.ContextVar(
    "github_call_attribution", default=None
)


@contextmanager
def call_attribution(
    caller: str | None = None,
    *,
    node: str | None = None,
    operation: str | None = None,
    correlation_id: str | None = None,
) -> Iterator[None]:
    """Name the caller, the operation and a correlation id for every GitHub call made
    inside the block (threads included when the work is started with
    ``asyncio.to_thread``, which copies the context). With no ``caller`` the lane is
    still resolved from ``ONEX_LANE`` and then the node (``node``, else the one on the stack)."""
    token = _ATTRIBUTION.set(_Attribution(caller, node, operation, correlation_id))
    try:
        yield
    finally:
        _ATTRIBUTION.reset(token)


def caller_attribution(
    operation: str, correlation_id: str
) -> contextlib.AbstractContextManager[None]:
    """:func:`call_attribution` naming the node that is calling now (OMN-28211).

    Read here, before the send: at send time the nearest node on the stack is the
    one that owns the transport, not the one that asked.
    """
    node = _node_on_stack() or None
    return call_attribution(
        node=node, operation=operation, correlation_id=correlation_id
    )


def _clean(value: str) -> str:
    if _TOKEN_SHAPE.search(value):
        return "REDACTED"
    return _SAFE.sub("", value)[:_MAX_FIELD]


def endpoint_class(path: str) -> tuple[str, str]:
    """``(repo, endpoint)`` of a REST path: the query dropped, ids and shas replaced.

    ``/repos/Org/name/actions/runs/123/jobs?per_page=100`` is
    ``("Org/name", "/repos/{repo}/actions/runs/{n}/jobs")``.
    """
    bare = path.split("?", 1)[0].split("#", 1)[0]
    segments = [s for s in bare.split("/") if s]
    repo = ""
    out: list[str] = []
    index = 0
    while index < len(segments):
        seg = segments[index]
        if seg == "repos" and index == 0 and len(segments) >= 3:
            repo = f"{segments[1]}/{segments[2]}"
            out.extend(["repos", "{repo}"])
            index += 3
            continue
        if _NUMBER.match(seg):
            out.append("{n}")
        elif _SHA.match(seg):
            out.append("{sha}")
        else:
            out.append(seg)
            if seg in _REST_IS_NAME:
                if index + 1 < len(segments):
                    out.append("{name}")
                break
            if seg in _NEXT_IS_NAME and index + 1 < len(segments):
                out.append("{name}")
                index += 1
        index += 1
    return _clean(repo), _clean("/" + "/".join(out))


_GQL_NAME = re.compile(r"\b(?:query|mutation)\s+([A-Za-z_][A-Za-z0-9_]*)")


def graphql_label(query: str) -> str:
    """The query's own operation name, else a short hash of its text (never the text)."""
    named = _GQL_NAME.search(query)
    if named:
        return named.group(1)
    return hashlib.sha1(query.encode(), usedforsecurity=False).hexdigest()[:8]


def _node_on_stack() -> str:
    """The ``omnimarket.nodes.<node>`` module nearest the caller on the stack."""
    frame: FrameType | None = inspect.currentframe()
    depth = 0
    while frame is not None and depth < _MAX_FRAMES:
        match = _NODE_MODULE.match(str(frame.f_globals.get("__name__", "")))
        if match:
            return match.group(1)
        frame = frame.f_back
        depth += 1
    return ""


def _header(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if getter is not None:
        value = getter(name)
        if value is not None:
            return str(value)
    if isinstance(headers, Mapping):
        wanted = name.lower()
        for key, value in headers.items():
            if str(key).lower() == wanted:
                return str(value)
    return ""


def _int_or_none(text: str) -> int | None:
    return int(text) if text.isdigit() else None


def record_github_call(
    *,
    method: str,
    path: str,
    status: int,
    headers: Any,
    transport: Transport,
    graphql_label: str | None = None,
) -> None:
    """Append one usage row for one GitHub call; never raises.

    ``status`` is the HTTP status, 0 when no response arrived. ``headers`` is the
    response's header mapping (``None`` when there was none); only the four
    ``x-ratelimit-*`` values are read from it.
    """
    try:  # a log that cannot be written never fails a call
        _append_row(method, path, status, headers, transport, graphql_label)
    except Exception:
        return


def open_recorded(
    req: urllib.request.Request,
    *,
    opener: Callable[..., Any],
    timeout: float,
    method: str,
    path: str,
    transport: Transport,
    graphql_label: str | None = None,
) -> Any:
    """Open ``req`` with ``opener`` and append the usage row for its outcome; the response comes back open.

    ``opener`` is the caller's own transport (``urllib.request.urlopen`` from the
    allowlisted ``omnimarket.github_api``), so this module makes no raw HTTP call.

    A refusal writes the row with the HTTP status the server gave, a transport failure
    with status 0, and both are raised again unchanged.
    """
    try:
        resp = opener(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        status, headers = exc.code, exc.headers
        raise
    except (urllib.error.URLError, OSError):
        status, headers = 0, None
        raise
    else:
        status, headers = resp.status, resp.headers
        return resp
    finally:
        record_github_call(
            method=method,
            path=path,
            status=status,
            headers=headers,
            transport=transport,
            graphql_label=graphql_label,
        )


def recorded(opener: Callable[..., Any], transport: Transport) -> Callable[..., Any]:
    """Wrap a caller's own ``opener`` (``urlopen`` or ``OpenerDirector.open``) so each call writes its usage row.

    The method, path and GraphQL label come from the request itself, a path of
    ``/graphql`` is recorded as the ``graphql`` transport, and the wrapped call
    takes and returns what ``opener`` does (the response comes back open).
    """

    def _open(req: urllib.request.Request, timeout: float) -> Any:
        path = urllib.parse.urlsplit(req.full_url).path
        label = None
        if path == "/graphql":
            body = req.data if isinstance(req.data, bytes | str) else b"{}"
            try:
                query = json.loads(body).get("query")
            except (ValueError, AttributeError):
                query = None
            label = graphql_label(query) if isinstance(query, str) else "query"
        return open_recorded(
            req,
            opener=opener,
            timeout=timeout,
            method=req.get_method(),
            path=path,
            transport="graphql" if label else transport,
            graphql_label=label,
        )

    return _open


def _append_row(
    method: str,
    path: str,
    status: int,
    headers: Any,
    transport: Transport,
    graphql_label: str | None,
) -> None:
    attribution = _ATTRIBUTION.get()
    node = (attribution.node if attribution else None) or _node_on_stack()
    env_lane = os.environ.get("ONEX_LANE", "")
    if attribution is not None and attribution.caller:
        lane, lane_source = attribution.caller, "attribution"
    elif env_lane:
        lane, lane_source = env_lane, "env"
    elif node:
        lane, lane_source = f"node:{node}", "node"
    else:
        lane, lane_source = "runtime", "runtime"
    if transport == "graphql":
        repo, endpoint = "", f"graphql:{graphql_label or 'query'}"
    else:
        repo, endpoint = endpoint_class(path)
    now = datetime.now(UTC)
    row: dict[str, object] = {
        "ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "lane": _clean(lane),
        "lane_source": lane_source,
        "cls": "api",
        "method": _clean(method.upper()),
        "repo": repo,
        "endpoint": endpoint,
        "exit": 0 if 0 < status < 400 else 1,
        "status": status,
        "cache": "none",
        "pid": os.getpid(),
        "via": "gateway" if node == _GATEWAY_NODE else "runtime",
        "node": _clean(node),
        "operation": _clean(attribution.operation or "") if attribution else "",
        "transport": transport,
        "resource": _clean(_header(headers, "x-ratelimit-resource")),
        "remaining": _int_or_none(_header(headers, "x-ratelimit-remaining")),
        "limit": _int_or_none(_header(headers, "x-ratelimit-limit")),
        "reset": _int_or_none(_header(headers, "x-ratelimit-reset")),
    }
    if attribution is not None and attribution.correlation_id:
        row["correlation_id"] = _clean(attribution.correlation_id)
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    day_dir = Path(base) / "omni" / "gh-usage"
    day_dir.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(row, separators=(",", ":")) + "\n").encode()
    fd = os.open(
        day_dir / f"{now.strftime('%Y-%m-%d')}.jsonl",
        os.O_WRONLY | os.O_APPEND | os.O_CREAT,
        0o600,
    )
    try:
        os.write(fd, line)
    finally:
        os.close(fd)
