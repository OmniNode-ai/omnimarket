# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read pr_state completely before resolving a short repository."""

from datetime import UTC, datetime

from omnimarket.models.pr_state.model_pr_state_page_fetch import (
    ModelPrStatePageRequest,
    ModelPrStatePageResult,
)
from omnimarket.models.pr_state.model_pr_state_projection_page import (
    ModelPrStateProjectionPage,
    ModelPrStateProjectionRefusal,
)
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_delivery_parts import (
    ModelProjectionPageRequest,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.protocols.protocol_delivery_ports import (
    ProtocolProjectionSource,
)


class ProjectionPageError(ValueError):
    """A named failure to establish a complete, unambiguous projection."""


class HandlerProjectionPage:
    """One complete walk of the projection."""

    def handle(self, request: ModelProjectionPageRequest) -> ModelPrStateProjectionPage:
        return self.read_projection_page(
            request.source,
            request.topic,
            request.repo,
            request.number,
            request.max_pages,
        )

    @staticmethod
    def _cursor(page: ModelPrStateProjectionPage) -> datetime:
        if not page.cursor:
            raise ProjectionPageError("projection_cursor_unread")
        try:
            stamp = datetime.fromisoformat(page.cursor)
            if stamp.tzinfo is not None and stamp == max(
                row.observed_at for row in page.rows
            ):
                return stamp.astimezone(UTC)
        except (ValueError, OverflowError) as exc:
            raise ProjectionPageError("projection_cursor_unread") from exc
        raise ProjectionPageError("projection_cursor_unread")

    @staticmethod
    def read_projection_page(
        source: ProtocolProjectionSource,
        topic: str,
        repo: str,
        number: int,
        max_pages: int,
    ) -> ModelPrStateProjectionPage:
        """Keep distinct repository spellings until the entire walk is known."""
        rows: dict[tuple[str, int], ModelPrStateRow] = {}
        slug = repo.rsplit("/", 1)[-1]
        since: datetime | None = None
        for _ in range(max_pages):
            response = source.handle(
                ModelPrStatePageRequest(
                    topic=topic, since=since.isoformat() if since else None
                )
            )
            if not isinstance(response, ModelPrStatePageResult):
                raise ProjectionPageError("projection_page_unread")
            page = response.result
            if isinstance(page, ModelPrStateProjectionRefusal):
                raise ProjectionPageError("projection_refused")
            if page.topic != topic:
                raise ProjectionPageError("projection_wrong_topic")
            if (
                not page.rows
                or page.latest_event_at is None
                or page.latest_event_at.utcoffset() is None
                or any(row.observed_at.utcoffset() is None for row in page.rows)
            ):
                raise ProjectionPageError("projection_time_unread")
            for row in page.rows:
                key = row.repo, row.pr_number
                prior = rows.get(key)
                if prior is None or row.observed_at > prior.observed_at:
                    rows[key] = row
                elif prior.observed_at == row.observed_at and prior != row:
                    raise ProjectionPageError("ambiguous_projection")
            if not page.truncated:
                names = {
                    name
                    for name, pr in rows
                    if pr == number and name.rsplit("/", 1)[-1] == slug
                }
                if slug in names and len(names) > 1:
                    raise ProjectionPageError("identity_unread")
                if slug in names and repo != slug:
                    rows[slug, number] = rows[slug, number].model_copy(
                        update={"repo": repo}
                    )
                return page.model_copy(update={"rows": tuple(rows.values())})
            cursor = HandlerProjectionPage._cursor(page)
            if since is None:
                # Without since the ranked first page holds the newest rows.
                # Its maximum would skip every older row. Restart in walk order.
                since = datetime.min.replace(tzinfo=UTC)
            else:
                # Strict > can split a timestamp tie. Re-read the boundary,
                # refusing a tie that fills the entire next page.
                if cursor <= since + datetime.resolution:
                    raise ProjectionPageError("projection_cursor_stalled")
                since = cursor - datetime.resolution
        raise ProjectionPageError("projection_page_limit")
