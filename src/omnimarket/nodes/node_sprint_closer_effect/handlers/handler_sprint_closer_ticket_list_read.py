# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the newest hourly list of our open tickets, or say why it cannot be used (OMN-28333).

The greatest age comes from the settings store; the file's write time is its age. A list that is absent, unreadable,
older than the stored age or dated after now is not used, and neither is one that holds a ticket twice.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.model_linear_snapshot import ModelLinearSnapshot
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
    read_stored,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelSprintCloserTicketListSettings,
    ModelTicketListRead,
    ModelTicketListReadRequest,
)

SETTING_ID = "sprint_closer_ticket_list"
_SNAPSHOT_NAME = re.compile(r"linear-\d{4}-\d{2}-\d{2}\.json")


class HandlerSprintCloserTicketListRead:
    """One read of the list: the age from the store, then the newest ``linear-<date>.json`` of the folder."""

    def _now(self) -> datetime:
        return datetime.now(UTC)

    def handle(self, request: ModelTicketListReadRequest) -> ModelTicketListRead:
        settings = read_stored(
            SETTING_ID,
            ModelSprintCloserTicketListSettings,
            partial(
                load_store_setting, SETTING_ID, ModelSprintCloserTicketListSettings
            ),
            now=self._now(),
        )
        if settings is None:
            return ModelTicketListRead(
                unread=f"the stored ticket_list_max_age_s ({SETTING_ID}) was not read"
            )
        found = [
            path
            for path in Path(request.folder).glob("linear-*.json")
            if _SNAPSHOT_NAME.fullmatch(path.name)
        ]
        if not found:
            return ModelTicketListRead(
                unread="no linear-<date>.json in the snapshot directory"
            )
        newest = max(found, key=lambda path: path.name)
        try:
            written = newest.stat().st_mtime
            body = newest.read_bytes()
        except OSError as exc:
            return ModelTicketListRead(
                unread=f"{newest.name} not readable ({type(exc).__name__})"
            )
        # The clock is read after the file's time, so a list written during this read is not taken as dated ahead.
        age = self._now().timestamp() - written
        if age < 0:
            return ModelTicketListRead(unread=f"{newest.name} is dated in the future")
        if age > settings.ticket_list_max_age_s:
            return ModelTicketListRead(
                unread=f"stale: {newest.name} is {int(age // 3600)} hours old"
            )
        try:
            snapshot = ModelLinearSnapshot.model_validate_json(body)
        except ValueError as exc:
            return ModelTicketListRead(
                unread=f"{newest.name} unparseable ({type(exc).__name__})"
            )
        counts = Counter(issue.id for issue in snapshot.issues)
        twice = sorted(ticket_id for ticket_id, n in counts.items() if n > 1)
        if twice:
            return ModelTicketListRead(
                unread=f"{newest.name} holds {', '.join(twice)} more than once"
            )
        return ModelTicketListRead(
            snapshot=snapshot,
            written_at=datetime.fromtimestamp(written, UTC).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
        )
