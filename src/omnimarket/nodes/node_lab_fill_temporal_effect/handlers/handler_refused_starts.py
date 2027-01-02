# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which lanes a host refused to start, read from their STATUS rows (OMN-26673).

Two refusals leave a queue line that never ran: a start the lab's own hosts refused (``exit=75``), and one the host lane
cap refused after the lane's CLAIM was written. The cap's is the lane's last word only while its newest STATUS row says
so and no later CLAIM exists. It reads nothing and keeps nothing: the caller passes the rows in.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_refused_starts import (
    ModelRefusedStarts,
    ModelRefusedStartsRequest,
)

#: The typed code a refusal quoted in a row's text carries.
_CODE = re.compile(r'"code":\s*"([\w.-]+)"')


def _at(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


class HandlerRefusedStarts:
    """The newest refused start of each lane, from STATUS rows that carry a ``status`` cell."""

    def handle(self, request: ModelRefusedStartsRequest) -> ModelRefusedStarts:
        #: (stamp, has a code, status, exit, code) of each lane's newest row, and of its newest exit-75 row.
        newest: dict[str, tuple[str, bool, str, str, str]] = {}
        no_host: dict[str, tuple[str, bool, str, str, str]] = {}
        for lane, stamp, text in request.rows:
            cells: dict[str, str] = {}
            for cell in text.split(" | "):
                key, sep, value = cell.partition("=")
                if sep:
                    cells.setdefault(key.strip(), value.strip())
            status, code = cells.get("status", ""), _CODE.search(text)
            if not status:
                continue
            row = (
                stamp,
                bool(code),
                status,
                cells.get("exit", ""),
                code[1] if code else "",
            )
            newest[lane] = max(newest.get(lane, row), row)
            if row[3] == "75":
                no_host[lane] = max(no_host.get(lane, row), row)

        host_state = {lane: (_at(row[0]), row[2]) for lane, row in no_host.items()}
        unclaimed = set[str]()
        for lane, (stamp, _, _, exit_code, code_said) in newest.items():
            # The configured code also covers its ``_unread`` form: a cap that could not be read refuses the same way.
            if (
                not request.refusal_code
                or exit_code != request.refusal_exit
                or code_said.removesuffix("_unread") != request.refusal_code
            ):
                continue
            at = _at(stamp)
            if request.claim_at.get(lane, at) <= at:
                host_state[lane] = (at, request.refusal_code)
                unclaimed.add(lane)

        kept = {(lane, row) for rows in (newest, no_host) for lane, row in rows.items()}
        return ModelRefusedStarts(
            kept=tuple(
                (
                    lane,
                    stamp,
                    f"status={status} | exit={exit_code}"
                    + (f' | "code": "{code_said}"' if code_said else ""),
                )
                for lane, (stamp, _, status, exit_code, code_said) in sorted(kept)
            ),
            host_state=host_state,
            unclaimed=frozenset(unclaimed),
        )


__all__ = ["HandlerRefusedStarts"]
