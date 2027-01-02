# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A command's ledger query over the query node's maximum window, answered in parts (OMN-26609).

``handle(ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult`` over an injected query client,
so a command that holds one prints the same answer shape for a long window as for a short one. A
``rows`` read longer than the maximum the query node declares is cut into parts of at most that
maximum that do not overlap, and each part is paged to its end, so every row is answered once. A part
that is not read, or that answers fewer rows than it matched, raises
:class:`WorkLedgerPartUnreadError`; no shorter answer is returned. Every other request is sent as it
is. The command binds its client, its clock and the contract's ``query_parts`` values in the
container as :class:`ModelQueryPartsBindings`.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.handlers.work_ledger_query_topics import work_ledger_query_max_window
from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerFreshness,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models.model_query_parts_bindings import (
    ModelQueryPartsBindings,
)

# The gap between one part's end and the next part's start: the query node's window is inclusive at
# both ends.
_STEP = timedelta(microseconds=1)


class WorkLedgerPartUnreadError(RuntimeError):
    """One part of the window was not read, so the window has no answer."""


class HandlerWorkLedgerQueryParts:
    """``handle(ModelWorkLedgerQueryRequest) -> ModelWorkLedgerQueryResult``."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    async def handle(
        self, request: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult:
        bindings = self._container.get_service(ModelQueryPartsBindings)
        longest = work_ledger_query_max_window()
        end = request.until or bindings.clock()
        since = request.since
        if (
            request.query is not EnumWorkLedgerQueryKind.ROWS
            or since is None
            or end - since <= longest
            or request.page_size is not None
            or request.cursor is not None
            or request.history is not None
        ):
            return await self._send(bindings, request)
        bounds: list[tuple[datetime, datetime]] = []
        lower = since
        while end - lower > longest:
            bounds.append((lower, lower + longest - _STEP))
            lower += longest
        bounds.append((lower, end))
        # Newest first, so a limit stops as soon as it holds enough rows.
        answers: list[ModelWorkLedgerQueryResult] = []
        held = 0
        unread_older = False
        for index, (lower, upper) in enumerate(reversed(bounds)):
            part = request.model_copy(update={"since": lower, "until": upper})
            answer = await self._read_part(bindings, part)
            answers.insert(0, answer)
            held += len(answer.rows)
            if request.limit is not None and held >= request.limit:
                unread_older = index + 1 < len(bounds)
                break
        return self._join(request, since, end, answers, unread_older)

    async def _read_part(
        self, bindings: ModelQueryPartsBindings, part: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult:
        """One part: its newest rows under a limit, else every page of it."""
        if part.limit is not None:
            return await self._read_one(bindings, part)
        first = await self._read_one(
            bindings, part.model_copy(update={"page_size": bindings.page_size})
        )
        pages = [first]
        while (cursor := pages[-1].next_cursor) is not None:
            if len(pages) >= bindings.max_pages:
                raise self._unread(part, f"longer than {bindings.max_pages} pages")
            pages.append(
                await self._read_one(
                    bindings,
                    part.model_copy(
                        update={"page_size": bindings.page_size, "cursor": cursor}
                    ),
                )
            )
        rows = tuple(row for page in pages for row in page.rows)
        if len(rows) != first.matched:
            raise self._unread(
                part, f"{len(rows)} rows answered of {first.matched} matched"
            )
        lines = tuple(line for page in pages for line in page.lines)
        return first.model_copy(
            update={"rows": rows, "lines": lines, "next_cursor": None}
        )

    async def _read_one(
        self, bindings: ModelQueryPartsBindings, part: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult:
        try:
            return await self._send(bindings, part)
        except Exception as exc:  # the client raises for a timeout and for a node error
            raise self._unread(part, type(exc).__name__) from exc

    async def _send(
        self, bindings: ModelQueryPartsBindings, request: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult:
        # The client stamps a fresh correlation id on each read, so a late reply to one part
        # cannot answer another.
        payload = request.model_dump(
            mode="json", exclude_unset=True, exclude={"correlation_id"}
        )
        answer = ModelWorkLedgerQueryResult.model_validate(
            await bindings.client.query(
                payload, timeout_s=bindings.read_timeout_seconds
            )
        )
        if answer.status != "ok" or answer.error:
            raise WorkLedgerPartUnreadError(
                f"unreadable: the query node answered {answer.status}"
            )
        return answer

    @staticmethod
    def _unread(
        part: ModelWorkLedgerQueryRequest, why: str
    ) -> WorkLedgerPartUnreadError:
        return WorkLedgerPartUnreadError(
            f"unreadable: the part {part.since} to {part.until} was not read ({why})"
        )

    @staticmethod
    def _join(
        request: ModelWorkLedgerQueryRequest,
        since: datetime,
        end: datetime,
        answers: list[ModelWorkLedgerQueryResult],
        unread_older: bool,
    ) -> ModelWorkLedgerQueryResult:
        """The parts, oldest first, as one answer."""
        rows = tuple(row for answer in answers for row in answer.rows)
        lines = tuple(line for answer in answers for line in answer.lines)
        matched = len(rows)
        cut = unread_older or any(answer.truncated for answer in answers)
        if request.limit is not None:
            cut = cut or matched > request.limit
            rows, lines = rows[-request.limit :], lines[-request.limit :]
            matched = min(matched, request.limit)
        seen = [a.freshness for a in answers if a.freshness is not None]
        freshness = None
        if seen:
            freshness = ModelWorkLedgerFreshness(
                newest_row_ts=max(
                    (f.newest_row_ts for f in seen if f.newest_row_ts), default=None
                ),
                newest_projected_at=max(
                    (f.newest_projected_at for f in seen if f.newest_projected_at),
                    default=None,
                ),
                rows_read=sum(f.rows_read for f in seen),
            )
        return answers[-1].model_copy(
            update={
                "correlation_id": request.correlation_id,
                "window_since": since,
                "window_until": end,
                "rows": rows,
                "lines": lines,
                "matched": matched,
                "truncated": cut,
                "freshness": freshness,
                "next_cursor": None,
                "page_size": None,
            }
        )


__all__ = ["HandlerWorkLedgerQueryParts", "WorkLedgerPartUnreadError"]
