# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the newest hourly list of our open tickets, or say why it cannot be used (OMN-28333).

The greatest age comes from the settings store. A list is as old as the older of two instants: the last good read in the
writer's state document beside it, and the list file's write time. The writer copies an old list to a new file when the
ticket system refuses, so the write time alone would make it fresh. It writes a marker holding the previous good read,
then the list, then the new state, so a state read before the list never says it is newer than it is. A list or a state
that is absent or unreadable, a list older than the stored age or dated after now, and one that holds a ticket twice are
not used. Neither is a list the state does not describe, by the writer's own proof, nor one with no whole reading
behind it: the writer keeps a first read that stopped at its page limit as a partial list with a fresh read time.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from pydantic import ValidationError

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.model_linear_snapshot import (
    STATE_FILE,
    ModelLinearSnapshot,
    ModelLinearSnapshotState,
)
from omnimarket.nodes.node_linear_snapshot_effect import snapshot_publication
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_live_approval import (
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
    """One read: the age from the store, the writer's state, then the newest ``linear-<date>.json`` of the folder."""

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
        # The state is read before the list: the writer replaces the list before it records the newer read.
        state_path = Path(request.folder) / STATE_FILE
        try:
            state_body: bytes | None = state_path.read_bytes()
            state_error = ""
        except FileNotFoundError:
            state_body, state_error = None, f"no {STATE_FILE} in the snapshot directory"
        except OSError as exc:
            state_body = None
            state_error = f"{STATE_FILE} not readable ({type(exc).__name__})"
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
        if state_body is None:
            return ModelTicketListRead(unread=state_error)
        try:
            state = ModelLinearSnapshotState.model_validate_json(state_body)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(part) for part in first["loc"]) or "document"
            return ModelTicketListRead(
                unread=f"{STATE_FILE} unparseable ({where}: {first['msg']})"
            )
        good = datetime.fromisoformat(state.last_good_read_at).timestamp()
        try:
            written = newest.stat().st_mtime
            body = newest.read_bytes()
        except OSError as exc:
            return ModelTicketListRead(
                unread=f"{newest.name} not readable ({type(exc).__name__})"
            )
        # The clock is read after both instants, so a list written during this read is not taken as dated ahead.
        now = self._now().timestamp()
        if written > now:
            return ModelTicketListRead(unread=f"{newest.name} is dated in the future")
        if good > now:
            return ModelTicketListRead(
                unread=f"{STATE_FILE} last_good_read_at is in the future"
            )
        read_at = min(good, written)
        age = now - read_at
        if age > settings.ticket_list_max_age_s:
            return ModelTicketListRead(
                unread=f"stale: {newest.name} was read {int(age // 3600)} hours ago"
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
        # The writer's own two facts about the pair read above: the state describes this list, and a whole reading of the
        # tickets stands behind it (a full read time of zero is its mark for none).
        try:
            described = snapshot_publication.matches_generation(
                newest, state_body, body
            )
        except (OSError, ValueError):
            described = False
        if not described:
            return ModelTicketListRead(
                unread=f"{STATE_FILE} does not describe {newest.name}"
            )
        if datetime.fromisoformat(state.last_full_read_at).timestamp() <= 0:
            return ModelTicketListRead(
                unread=f"{newest.name} has no whole reading behind it (state {state.last_attempt_status}"
                f": {state.last_attempt_reason})"
            )
        return ModelTicketListRead(
            snapshot=snapshot,
            written_at=datetime.fromtimestamp(read_at, UTC).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
        )
