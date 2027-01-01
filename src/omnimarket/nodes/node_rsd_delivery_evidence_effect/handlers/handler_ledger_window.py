# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read one complete ledger window, page by page."""

from datetime import datetime
from uuid import UUID

from omnimarket.models.work_ledger_query import (
    DEFAULT_POINT_PAGE_SIZE,
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_delivery_parts import (
    ModelLedgerWindow,
    ModelLedgerWindowRequest,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_evidence_unavailable import (
    EvidenceUnavailableError,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.protocols.protocol_delivery_ports import (
    ProtocolDeliveryLedger,
)


class HandlerLedgerWindow:
    """A complete window or a named refusal."""

    def handle(self, request: ModelLedgerWindowRequest) -> ModelLedgerWindow:
        return ModelLedgerWindow(
            rows=self.read_rows(
                request.ledger,
                correlation_id=request.correlation_id,
                since=request.since,
                until=request.until,
                max_pages=request.max_pages,
                pr=request.pr,
                ticket=request.ticket,
                kinds=request.kinds,
            )
        )

    @staticmethod
    def _require_page(
        request: ModelWorkLedgerQueryRequest, page: ModelWorkLedgerQueryResult
    ) -> None:
        if (
            not isinstance(page, ModelWorkLedgerQueryResult)
            or page.correlation_id != request.correlation_id
            or page.query != request.query
            or page.window_since != request.since
            or page.window_until != request.until
        ):
            raise EvidenceUnavailableError("ledger_page_mismatch")
        if (
            page.status != "ok"
            or page.error is not None
            or page.refusal is not None
            or page.truncated
            or page.bounded
            or (page.lines and page.lines != tuple(row.text for row in page.rows))
            or (page.completeness and page.completeness.status != "complete")
        ):
            raise EvidenceUnavailableError("ledger_read_incomplete")
        if not page.rows and (page.matched or page.next_cursor is not None):
            raise EvidenceUnavailableError("ledger_page_missing")

    @staticmethod
    def read_rows(
        port: ProtocolDeliveryLedger,
        *,
        correlation_id: UUID,
        since: datetime,
        until: datetime,
        max_pages: int,
        pr: str | None = None,
        ticket: str | None = None,
        kinds: tuple[str, ...] = (),
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        """One logical point read per selector. Never return a partial window."""
        if (
            sum((pr is not None, ticket is not None, bool(kinds))) != 1
            or since.tzinfo is None
            or until.tzinfo is None
            or since >= until
        ):
            raise EvidenceUnavailableError("invalid_ledger_window_or_selector")
        total: int | None = None
        seen: set[str] = set()
        cursor: str | None = None
        rows: dict[str, ModelWorkLedgerRowRecord] = {}
        selector = "kinds" if kinds else "ticket" if ticket is not None else "pr"
        for page_number in range(1, max_pages + 1):
            request = ModelWorkLedgerQueryRequest(
                correlation_id=correlation_id,
                query=EnumWorkLedgerQueryKind.ROWS,
                since=since,
                until=until,
                pr=pr,
                ticket=ticket,
                kinds=kinds,
                cursor=cursor,
                page_size=DEFAULT_POINT_PAGE_SIZE,
                lines_only=False,
            )
            location = f"{selector}_page_{page_number}"
            try:
                page = port.handle(request)
                HandlerLedgerWindow._require_page(request, page)
            except EvidenceUnavailableError as exc:
                raise EvidenceUnavailableError(f"{exc}:{location}") from exc
            except TimeoutError as exc:
                raise EvidenceUnavailableError(f"TimeoutError:{location}") from exc
            except Exception as exc:
                raise EvidenceUnavailableError(
                    f"ledger_read_failed:{location}"
                ) from exc
            if total is None:
                total = page.matched
            if page.matched != total:
                raise EvidenceUnavailableError(f"ledger_window_changed:{location}")
            for row in page.rows:
                if not row.row_id or row.row_id in rows:
                    raise EvidenceUnavailableError(f"ledger_row_identity:{location}")
                rows[row.row_id] = row
            cursor = page.next_cursor
            if cursor is None:
                if len(rows) != total:
                    raise EvidenceUnavailableError(f"ledger_page_missing:{location}")
                return tuple(rows.values())
            if not cursor or cursor in seen:
                raise EvidenceUnavailableError(f"ledger_cursor_cycle:{location}")
            seen.add(cursor)
        raise EvidenceUnavailableError(
            f"ledger_page_limit:{selector}_page_{max_pages + 1}"
        )
