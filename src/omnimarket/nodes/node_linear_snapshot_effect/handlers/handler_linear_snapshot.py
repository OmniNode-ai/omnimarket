# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Write ``linear-<UTC date>.json``: the signed-in subject's open Linear issues, typed once.

The lab fill generator reads the file for the operator's open tickets and plans-today reads it as the
identity sidecar. The compact ``linear-<date>.txt`` (read by plans-today and the factory floor) is written beside it from the same read;
the JSON was once a prose step an agent could skip, and with it absent the tick's ``lab-fill-generator`` line read ``linear_snapshot
unread`` and no ticket was generated. The read uses the ``LINEAR_API_KEY`` of the environment (never
printed) through Linear's GraphQL endpoint, pages with the cursor until ``hasNextPage`` is false and
refuses a page limit that would cut the list short. The result carries counts only.

Linear refuses reads with HTTP 429 when the account is over its rate limit. The read then waits the
``Retry-After`` the answer names (an exponential wait when it names none) up to a budget, reads only
what changed since the last good read (issues updated since then, by ``updatedAt``) and rebuilds the
whole list once a day. A read the budget cannot finish keeps the last good snapshot, copies it to
today's name when today has none, and records the snapshot's age in ``linear-snapshot-state.json``
beside it: ``stale`` (exit 0) while that age is under the limit, ``failed`` (exit 1) past it.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from omnimarket.config.service_endpoints import LINEAR_GRAPHQL_URL
from omnimarket.nodes.node_linear_snapshot_effect.models.model_linear_snapshot import (
    ModelLinearSnapshot,
    ModelLinearSnapshotRequest,
    ModelLinearSnapshotResult,
    ModelLinearSnapshotState,
    ModelSnapshotAncestor,
    ModelSnapshotAttachment,
    ModelSnapshotIssue,
)

KEY_ENV = "LINEAR_API_KEY"
HTTP_TIMEOUT_S = 60.0
STATE_FILE = "linear-snapshot-state.json"
SNAPSHOT_FILE = re.compile(r"^linear-(\d{4}-\d{2}-\d{2})\.json$")
CLOSED_STATE_TYPES = frozenset({"completed", "canceled"})
#: The wait after a 429 that names no Retry-After: 30 s, doubling per refusal of one call, capped at 5 minutes.
BACKOFF_BASE_S = 30.0
BACKOFF_CAP_S = 300.0

#: What the brief check's merged-implementation rule reads of an issue besides its state: its attachments (pull
#: requests, by source type, title and metadata) and its children. Both queries select the same parts, so a full and
#: an incremental read write the same record. A page that says it has more than the page asked for is not written
#: as read (see ``_parts``): a reader that finds a part absent from the record reads Linear for it.
PARTS_PAGE = 50
ISSUE_PARTS = f"""
      attachments(first: {PARTS_PAGE}) {{ pageInfo {{ hasNextPage }} nodes {{ sourceType title metadata }} }}
      children(first: {PARTS_PAGE}) {{ pageInfo {{ hasNextPage }} nodes {{ identifier }} }}"""

#: Levels of ancestors the query selects when the request names none; the request model's ``ancestor_depth`` is the bound.
DEFAULT_ANCESTOR_DEPTH = 6


def _parent_selection(depth: int) -> str:
    """The ``parent`` selection nested ``depth`` levels: each level names the ancestor's identifier and project, and the
    deepest names its own parent's identifier too, so every ancestor row carries its ``parentId``. Depth 0 asks the issue's
    own parent identifier only."""
    inner = "parent { identifier }"
    for _ in range(depth):
        inner = f"parent {{ identifier project {{ id name }} {inner} }}"
    return inner


_ISSUE_FIELDS = """
      identifier
      title
      description
      updatedAt{archived}
      priority
      priorityLabel
      state {{ name type }}
      assignee {{ id }}
      labels {{ nodes {{ name }} }}
      project {{ id name }}
      {parent}{parts}
"""


def build_query(depth: int = DEFAULT_ANCESTOR_DEPTH) -> str:
    """The open-issues query with each issue's ancestors selected ``depth`` levels up."""
    fields = _ISSUE_FIELDS.format(
        archived="", parent=_parent_selection(depth), parts=ISSUE_PARTS
    )
    return f"""
query SnapshotIssues($first: Int!, $after: String) {{
  viewer {{ id }}
  issues(
    first: $first
    after: $after
    filter: {{
      team: {{ key: {{ eq: "OMN" }} }}
      assignee: {{ isMe: {{ eq: true }} }}
      state: {{ type: {{ nin: ["completed", "canceled"] }} }}
    }}
  ) {{
    pageInfo {{ hasNextPage endCursor }}
    nodes {{{fields}    }}
  }}
}}
"""


def build_changes_query(depth: int = DEFAULT_ANCESTOR_DEPTH) -> str:
    """The issues of the team updated after ``$since``, archived ones included, that are the subject's own or in an
    open state: the read of what changed, which also names what left the subject's open list (closed, archived or
    handed on). Closed issues of others are left out, so a bulk update of them cannot make the read page without end."""
    fields = _ISSUE_FIELDS.format(
        archived="\n      archivedAt",
        parent=_parent_selection(depth),
        parts=ISSUE_PARTS,
    )
    return f"""
query SnapshotChanges($first: Int!, $after: String, $since: DateTimeOrDuration!) {{
  viewer {{ id }}
  issues(
    first: $first
    after: $after
    includeArchived: true
    filter: {{
      team: {{ key: {{ eq: "OMN" }} }}
      updatedAt: {{ gt: $since }}
      or: [
        {{ assignee: {{ isMe: {{ eq: true }} }} }}
        {{ state: {{ type: {{ nin: ["completed", "canceled"] }} }} }}
      ]
    }}
  ) {{
    pageInfo {{ hasNextPage endCursor }}
    nodes {{{fields}    }}
  }}
}}
"""


QUERY = build_query()
QUERY_CHANGES = build_changes_query()

#: ``post(query, variables)`` returns the GraphQL ``data`` object; it raises on any transport or GraphQL error.
Post = Callable[[str, dict[str, Any]], dict[str, Any]]


class SnapshotReadError(RuntimeError):
    """The Linear read could not produce a complete snapshot."""


class SnapshotPageLimitError(SnapshotReadError):
    """The incremental read still had a next page at its page limit; the handler reads in full instead."""


class SnapshotPageError(SnapshotReadError):
    """One page of the full read failed; ``page`` is its 1-based number, so the refusal names it."""

    def __init__(self, page: int, cause: Exception) -> None:
        detail = " ".join(f"{type(cause).__name__}: {cause}".split())
        super().__init__(f"page {page} failed: {detail}")
        self.page = page


class SnapshotRateLimitedError(SnapshotReadError):
    """Linear refused the read for rate (HTTP 429 or a RATELIMITED error); ``retry_after_s`` is its Retry-After."""

    def __init__(self, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


def retry_after_seconds(value: str | None, now: datetime) -> float | None:
    """A Retry-After header as seconds: delta-seconds or an HTTP date; ``None`` when absent or unreadable."""
    if value is None or not value.strip():
        return None
    text = value.strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        return max(0.0, (parsedate_to_datetime(text) - now).total_seconds())
    except (TypeError, ValueError):
        return None


def _ratelimited(errors: object) -> bool:
    return isinstance(errors, list) and any(
        isinstance(e, dict) and (e.get("extensions") or {}).get("code") == "RATELIMITED"
        for e in errors
    )


def http_post(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    """The production transport: one GraphQL POST with the environment's key."""
    import httpx

    key = os.environ.get(KEY_ENV, "").strip()
    if not key:
        raise SnapshotReadError(f"{KEY_ENV} is not set")
    response = httpx.post(
        LINEAR_GRAPHQL_URL,
        json={"query": query, "variables": variables},
        headers={"Authorization": key},
        timeout=HTTP_TIMEOUT_S,
    )
    retry_after = retry_after_seconds(
        response.headers.get("Retry-After"), datetime.now(UTC)
    )
    if response.status_code == 429:
        raise SnapshotRateLimitedError(
            "Linear answered 429 Too Many Requests", retry_after
        )
    try:
        body = response.json()
    except ValueError:
        body = {}
    if _ratelimited(body.get("errors")):
        raise SnapshotRateLimitedError(
            "Linear refused the read: RATELIMITED", retry_after
        )
    response.raise_for_status()
    if body.get("errors"):
        messages = "; ".join(str(e.get("message", e)) for e in body["errors"])
        raise SnapshotReadError(f"Linear refused the read: {messages[:200]}")
    data = body.get("data")
    if not isinstance(data, dict):
        raise SnapshotReadError("Linear answered with no data")
    return data


def _parts(
    node: dict[str, Any],
) -> tuple[tuple[ModelSnapshotAttachment, ...] | None, tuple[str, ...] | None]:
    """(attachments, child ids) of one node; a part is None (not read) when the answer lacks it or holds only its first page."""
    attachments: tuple[ModelSnapshotAttachment, ...] | None = None
    children: tuple[str, ...] | None = None
    raw_att = node.get("attachments")
    if isinstance(raw_att, dict) and not (raw_att.get("pageInfo") or {}).get(
        "hasNextPage"
    ):
        attachments = tuple(
            ModelSnapshotAttachment(
                source_type=a.get("sourceType") or "",
                title=a.get("title") or "",
                metadata=a.get("metadata") or {},
            )
            for a in raw_att.get("nodes") or []
        )
    raw_ch = node.get("children")
    if isinstance(raw_ch, dict) and not (raw_ch.get("pageInfo") or {}).get(
        "hasNextPage"
    ):
        children = tuple(
            str(c["identifier"])
            for c in raw_ch.get("nodes") or []
            if c.get("identifier")
        )
    return attachments, children


def _issue(node: dict[str, Any], viewer: str) -> ModelSnapshotIssue:
    state = node.get("state") or {}
    assignee = node.get("assignee") or {}
    labels = ((node.get("labels") or {}).get("nodes")) or []
    priority = node.get("priorityLabel") if node.get("priority") else None
    attachments, children = _parts(node)
    return ModelSnapshotIssue(
        id=node.get("identifier") or "",
        title=node.get("title") or "",
        status=state.get("name") or "",
        status_type=state.get("type") or "",
        assignee=assignee.get("id") or viewer,
        labels=tuple(str(label["name"]) for label in labels if label.get("name")),
        project=(node.get("project") or {}).get("name") or "",
        project_id=(node.get("project") or {}).get("id") or "",
        parent_id=(node.get("parent") or {}).get("identifier") or None,
        updated_at=node.get("updatedAt") or "",
        description=node.get("description") or "",
        priority=priority,
        attachments=attachments,
        children=children,
    )


def _ancestor_row(
    node: dict[str, Any], parent: dict[str, Any] | None
) -> ModelSnapshotAncestor:
    project = node.get("project") or {}
    return ModelSnapshotAncestor(
        id=node.get("identifier") or "",
        parent_id=(parent or {}).get("identifier") or None,
        project=project.get("name") or "",
        project_id=project.get("id") or "",
    )


def _ancestor_rows(node: dict[str, Any]) -> list[ModelSnapshotAncestor]:
    """The ancestors the node's nested ``parent`` selection names, nearest first. A level that was selected without its
    project (the one past the depth, which only names the level below it) is no row: its project is unknown."""
    rows: list[ModelSnapshotAncestor] = []
    current = node.get("parent")
    while isinstance(current, dict) and current.get("identifier"):
        above = current.get("parent")
        if "project" in current:
            rows.append(
                _ancestor_row(current, above if isinstance(above, dict) else None)
            )
        current = above
    return rows


def reachable_ancestors(
    issues: tuple[ModelSnapshotIssue, ...],
    known: dict[str, ModelSnapshotAncestor],
) -> tuple[ModelSnapshotAncestor, ...]:
    """The known ancestor rows that an issue's parent chain reaches and that are not issues themselves, once each, by id.

    An issue ends the walk: its own parent is already a start of the walk. A row no issue reaches is dropped, so an
    ancestor that a re-parenting or a close left behind does not linger.
    """
    open_ids = {issue.id for issue in issues}
    kept: dict[str, ModelSnapshotAncestor] = {}
    for issue in issues:
        ident = issue.parent_id
        while ident and ident not in open_ids and ident not in kept:
            row = known.get(ident)
            if row is None:
                break
            kept[ident] = row
            ident = row.parent_id
    return tuple(sorted(kept.values(), key=lambda a: a.id))


def read_snapshot_pages(
    post: Post,
    page_size: int,
    max_pages: int,
    ancestor_depth: int = DEFAULT_ANCESTOR_DEPTH,
) -> tuple[ModelLinearSnapshot, int, bool]:
    """The pages read of the subject's open issues and their ancestors: the snapshot, the page count and whether the
    list ended (False: the page limit stopped the read with a next page still open)."""
    viewer = ""
    issues: list[ModelSnapshotIssue] = []
    known: dict[str, ModelSnapshotAncestor] = {}
    cursor: str | None = None
    query = build_query(ancestor_depth)
    pages = 0
    complete = False
    while pages < max_pages:
        try:
            data = post(query, {"first": page_size, "after": cursor})
        except SnapshotRateLimitedError:
            raise
        except Exception as exc:  # the transport's own types (httpx)
            raise SnapshotPageError(pages + 1, exc) from exc
        pages += 1
        viewer = str((data.get("viewer") or {}).get("id") or "")
        if not viewer:
            raise SnapshotReadError("Linear named no signed-in user")
        page = data.get("issues") or {}
        for n in page.get("nodes") or []:
            issues.append(_issue(n, viewer))
            known.update({a.id: a for a in _ancestor_rows(n)})
        info = page.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            complete = True
            break
        cursor = info.get("endCursor")
    snapshot = ModelLinearSnapshot(
        operator=viewer,
        issues=tuple(issues),
        ancestors=reachable_ancestors(tuple(issues), known),
    )
    return snapshot, pages, complete


def read_snapshot(
    post: Post,
    page_size: int,
    max_pages: int,
    ancestor_depth: int = DEFAULT_ANCESTOR_DEPTH,
) -> ModelLinearSnapshot:
    """All pages of the subject's open issues and their ancestors; a list the page limit would cut short is an error."""
    snapshot, _, complete = read_snapshot_pages(
        post, page_size, max_pages, ancestor_depth
    )
    if not complete:
        raise SnapshotReadError(
            f"the read still had a next page after {max_pages} pages of {page_size}"
        )
    return snapshot


def with_backoff(post: Post, budget_s: float, sleep: Callable[[float], None]) -> Post:
    """``post`` that waits out Linear's rate limit: its Retry-After, else a doubling wait, within one shared budget.

    A wait the rest of the budget cannot cover is not slept: the refusal is raised at once, so a run does
    not hold the hour for a limit that outlasts it.
    """
    waited = 0.0

    def call(query: str, variables: dict[str, Any]) -> dict[str, Any]:
        nonlocal waited
        refusals = 0
        while True:
            try:
                return post(query, variables)
            except SnapshotRateLimitedError as refused:
                wait = (
                    refused.retry_after_s
                    if refused.retry_after_s is not None
                    else min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2**refusals)
                )
                wait = max(1.0, wait)
                if waited + wait > budget_s:
                    raise SnapshotRateLimitedError(
                        f"{refused} (a wait of {wait:.0f}s does not fit the {budget_s:.0f}s budget, {waited:.0f}s used)",
                        refused.retry_after_s,
                    ) from refused
                sleep(wait)
                waited += wait
                refusals += 1

    return call


def read_changes(
    post: Post,
    since: str,
    page_size: int,
    max_pages: int,
    ancestor_depth: int = DEFAULT_ANCESTOR_DEPTH,
) -> tuple[str, list[dict[str, Any]]]:
    """The signed-in user's id and every team issue updated after ``since``, all pages."""
    viewer = ""
    nodes: list[dict[str, Any]] = []
    cursor: str | None = None
    query = build_changes_query(ancestor_depth)
    for _ in range(max_pages):
        data = post(query, {"first": page_size, "after": cursor, "since": since})
        viewer = str((data.get("viewer") or {}).get("id") or "")
        if not viewer:
            raise SnapshotReadError("Linear named no signed-in user")
        page = data.get("issues") or {}
        nodes.extend(page.get("nodes") or [])
        info = page.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return viewer, nodes
        cursor = info.get("endCursor")
    raise SnapshotPageLimitError(
        f"the changes read still had a next page after {max_pages} pages of {page_size}"
    )


def _lacks_parts(snapshot: ModelLinearSnapshot) -> bool:
    """True when a base issue was written before the file held attachments and children (neither part read).

    An incremental read replaces only the issues that changed, so from such a base most issues would stay without
    the parts until the daily full read; the next read is a full one instead."""
    return any(i.attachments is None and i.children is None for i in snapshot.issues)


def _still_open_and_mine(node: dict[str, Any], viewer: str) -> bool:
    return (
        not node.get("archivedAt")
        and (node.get("assignee") or {}).get("id") == viewer
        and (node.get("state") or {}).get("type") not in CLOSED_STATE_TYPES
    )


def merge_changes(
    base: ModelLinearSnapshot, viewer: str, nodes: list[dict[str, Any]]
) -> ModelLinearSnapshot:
    """The base list with each changed issue replaced, or dropped when it left the subject's open list.

    The ancestors are the base's plus every ancestor the changed nodes name, and a changed node that left the list is an
    ancestor row of its own (its children still name it); a changed node's own row replaces the base's. The result keeps
    only the rows the merged issues reach and that are not issues, so the ancestors stay consistent with the list."""
    by_id = {issue.id: issue for issue in base.issues}
    known = {a.id: a for a in base.ancestors}
    for node in nodes:
        ident = node.get("identifier") or ""
        known.update({a.id: a for a in _ancestor_rows(node)})
        if _still_open_and_mine(node, viewer):
            by_id[ident] = _issue(node, viewer)
            known.pop(ident, None)
        else:
            by_id.pop(ident, None)
            parent = node.get("parent")
            known[ident] = _ancestor_row(
                node, parent if isinstance(parent, dict) else None
            )
    ordered = sorted(by_id.values(), key=lambda i: (i.updated_at, i.id), reverse=True)
    return ModelLinearSnapshot(
        operator=viewer,
        issues=tuple(ordered),
        ancestors=reachable_ancestors(tuple(ordered), known),
    )


def render(snapshot: ModelLinearSnapshot) -> str:
    """The file's text: the typed model with its camel-case keys."""
    return json.dumps(snapshot.model_dump(mode="json", by_alias=True), indent=1) + "\n"


def render_text(snapshot: ModelLinearSnapshot) -> str:
    """The compact form plans-today and the factory floor read: one line per issue,
    ``OMN-1234 In Progress 2026-09-29T16:43:51.000Z priority=High`` (no ``priority=`` when the issue has none)."""
    lines = []
    for issue in snapshot.issues:
        line = f"{issue.id} {' '.join(issue.status.split())} {issue.updated_at}"
        if issue.priority:
            line += f" priority={issue.priority}"
        lines.append(line)
    return "\n".join(lines) + ("\n" if lines else "")


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _load_state(out_dir: Path) -> ModelLinearSnapshotState | None:
    try:
        return ModelLinearSnapshotState.model_validate_json(
            (out_dir / STATE_FILE).read_text(encoding="utf-8")
        )
    except (OSError, ValidationError):
        return None


def _has_ancestors(path: Path) -> bool:
    """Whether the snapshot file carries the `ancestors` key (a file written before the key existed does not)."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and "ancestors" in doc


def _load_base(out_dir: Path, date: str) -> tuple[Path, ModelLinearSnapshot] | None:
    """The newest snapshot file dated ``date`` or earlier, when it reads back as the typed model."""
    try:
        names = sorted(
            (m.group(1), m.group(0))
            for m in (SNAPSHOT_FILE.match(n.name) for n in out_dir.iterdir())
            if m
        )
    except OSError:
        return None
    dated = [name for day, name in names if day <= date]
    if not dated:
        return None
    path = out_dir / dated[-1]
    try:
        return path, ModelLinearSnapshot.model_validate_json(
            path.read_text(encoding="utf-8")
        )
    except (OSError, ValidationError):
        return None


class HandlerLinearSnapshot:
    """Writes the snapshot; ``post`` is the injectable Linear transport, ``sleep`` and ``now`` the clock."""

    def __init__(
        self,
        post: Post | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._post = post or http_post
        self._sleep = sleep
        self._now = now

    def _record(
        self,
        out_dir: Path,
        state: ModelLinearSnapshotState | None,
        started: datetime,
        unrecorded: datetime,
        status: str,
        reason: str,
        *,
        good_at: datetime | None = None,
        full_at: datetime | None = None,
    ) -> int:
        """Write the sidecar; returns the snapshot's age in seconds. A sidecar that cannot be written is not the read's failure."""
        good = good_at or (_parse_iso(state.last_good_read_at) if state else unrecorded)
        full = full_at or (_parse_iso(state.last_full_read_at) if state else unrecorded)
        age = max(0, int((started - good).total_seconds()))
        sidecar = ModelLinearSnapshotState.model_validate(
            {
                "last_good_read_at": _iso(good),
                "last_full_read_at": _iso(full),
                "last_attempt_at": _iso(started),
                "last_attempt_status": status,
                "last_attempt_reason": reason,
                "age_s": age,
            }
        )
        with contextlib.suppress(OSError):
            _write_atomic(
                out_dir / STATE_FILE,
                json.dumps(sidecar.model_dump(mode="json", by_alias=True), indent=1)
                + "\n",
            )
        return age

    def handle(self, request: ModelLinearSnapshotRequest) -> ModelLinearSnapshotResult:
        started = self._now()
        date = request.date or started.strftime("%Y-%m-%d")
        out_dir = Path(request.out_dir)
        path = out_dir / f"linear-{date}.json"
        state = _load_state(out_dir)
        base = _load_base(out_dir, date)
        # With no sidecar the last good read is unrecorded: a snapshot file's own mtime is the best age there is.
        unrecorded = (
            datetime.fromtimestamp(base[0].stat().st_mtime, UTC)
            if base is not None
            else started
        )
        post = with_backoff(self._post, request.backoff_budget_s, self._sleep)
        mode = "full"
        pages_read = 0
        partial_reason = ""
        try:
            snapshot: ModelLinearSnapshot | None = None
            # A base file from before the `ancestors` key, or before attachments and children, lacks a part: it is read in full, once.
            if (
                base is not None
                and state is not None
                and _has_ancestors(base[0])
                and not _lacks_parts(base[1])
            ):
                full_age = (
                    started - _parse_iso(state.last_full_read_at)
                ).total_seconds()
                if 0 <= full_age < request.full_read_every_s:
                    since = _parse_iso(state.last_good_read_at) - timedelta(
                        seconds=request.overlap_s
                    )
                    try:
                        viewer, nodes = read_changes(
                            post,
                            _iso(since),
                            request.page_size,
                            request.max_pages,
                            request.ancestor_depth,
                        )
                    except SnapshotPageLimitError:
                        viewer, nodes = "", []  # too much changed: read in full
                    if viewer and viewer == base[1].operator:
                        snapshot = merge_changes(base[1], viewer, nodes)
                        mode = "incremental"
            if snapshot is None:
                snapshot, pages_read, complete = read_snapshot_pages(
                    post,
                    request.page_size,
                    request.max_pages,
                    request.ancestor_depth,
                )
                if not complete and base is not None:
                    # A partial page set never replaces an earlier file: keep it and name the page not read.
                    raise SnapshotPageError(
                        pages_read + 1,
                        SnapshotPageLimitError(
                            f"the read still had a next page after {request.max_pages} pages of {request.page_size}"
                        ),
                    )
                if not complete:
                    partial_reason = (
                        f"the read still had a next page after {request.max_pages} "
                        f"pages of {request.page_size}; the {len(snapshot.issues)} issues "
                        "read are written as a partial snapshot"
                    )
            # The text form is written from the same read, before the JSON that readers of the pair check last.
            _write_atomic(path.with_suffix(".txt"), render_text(snapshot))
            _write_atomic(path, render(snapshot))
        except (SnapshotRateLimitedError, SnapshotPageError) as refused:
            return self._keep_last_good(
                request, path, base, state, started, unrecorded, refused
            )
        except (
            Exception
        ) as exc:  # the transport's own types (httpx), the model's, the disk's
            reason = " ".join(f"{type(exc).__name__}: {exc}".split())[:300]
            self._record(out_dir, state, started, unrecorded, "failed", reason)
            return ModelLinearSnapshotResult(
                status="failed",
                path=str(path),
                issue_count=0,
                with_description=0,
                reason=reason,
            )
        if partial_reason:
            # A partial list is never the base of an incremental read: its full-read stamp is set back to the epoch.
            self._record(
                out_dir,
                state,
                started,
                unrecorded,
                "partial",
                partial_reason,
                good_at=started,
                full_at=datetime.fromtimestamp(0, UTC),
            )
            return ModelLinearSnapshotResult(
                status="partial",
                path=str(path),
                issue_count=len(snapshot.issues),
                with_description=sum(bool(i.description) for i in snapshot.issues),
                reason=partial_reason,
                mode=mode,
                age_s=0,
                pages_read=pages_read,
            )
        self._record(
            out_dir,
            state,
            started,
            unrecorded,
            "written",
            "",
            good_at=started,
            full_at=started if mode == "full" else None,
        )
        return ModelLinearSnapshotResult(
            status="written",
            path=str(path),
            issue_count=len(snapshot.issues),
            with_description=sum(bool(i.description) for i in snapshot.issues),
            mode=mode,
            age_s=0,
            pages_read=pages_read,
        )

    def _keep_last_good(
        self,
        request: ModelLinearSnapshotRequest,
        path: Path,
        base: tuple[Path, ModelLinearSnapshot] | None,
        state: ModelLinearSnapshotState | None,
        started: datetime,
        unrecorded: datetime,
        refused: SnapshotRateLimitedError | SnapshotPageError,
    ) -> ModelLinearSnapshotResult:
        """Linear's limit outlasted the budget: serve the last good snapshot, with its age, or fail when there is none or it is too old."""
        out_dir = Path(request.out_dir)
        reason = " ".join(f"{type(refused).__name__}: {refused}".split())[:300]
        if base is None:
            self._record(out_dir, state, started, unrecorded, "failed", reason)
            return ModelLinearSnapshotResult(
                status="failed",
                path=str(path),
                issue_count=0,
                with_description=0,
                reason=f"{reason}; no earlier snapshot to keep"[:300],
            )
        good = _parse_iso(state.last_good_read_at) if state else unrecorded
        age = max(0, int((started - good).total_seconds()))
        limit = (
            request.max_stale_page_s
            if isinstance(refused, SnapshotPageError)
            else request.max_stale_s
        )
        if age > limit:
            self._record(
                out_dir, state, started, unrecorded, "failed", reason, good_at=good
            )
            return ModelLinearSnapshotResult(
                status="failed",
                path=str(path),
                issue_count=len(base[1].issues),
                with_description=sum(bool(i.description) for i in base[1].issues),
                reason=f"{reason}; the kept snapshot is {age}s old, over the {limit}s limit"[
                    :300
                ],
                age_s=age,
            )
        if not path.exists():
            _write_atomic(path.with_suffix(".txt"), render_text(base[1]))
            _write_atomic(path, render(base[1]))
        self._record(out_dir, state, started, unrecorded, "stale", reason, good_at=good)
        return ModelLinearSnapshotResult(
            status="stale",
            path=str(path),
            issue_count=len(base[1].issues),
            with_description=sum(bool(i.description) for i in base[1].issues),
            reason=f"{reason}; serving the snapshot read {age}s ago"[:300],
            age_s=age,
        )
