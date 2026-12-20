# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The STATUS row of one lab rollout run, the command the status port runs (OMN-27589).

Reads one ``ModelRolloutStatusRow`` as JSON on standard input and appends one ledger STATUS row over the bus append
path the host's unit declares (``ONEX_LEDGER_BUS_APPEND_COMMAND``). Exits 0 when the row landed and 1 when it did not.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Callable, Mapping

from omnimarket.handlers.ledger_append_via_node import append_row_via_bus
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelRolloutStatusRow,
)

LANE = "lab-rollout"
TICKET = "OMN-27589"
ACTOR = "node:node_lab_rollout_scheduled_effect"
CELL_SEPARATOR = " | "
# A command of this node's own; unset, the append takes the host unit's declared bus append command
# (ONEX_LEDGER_BUS_APPEND_COMMAND), which already ends in ``append`` and gets the row's req= cell added.
COMMAND_ENV = "ONEX_LAB_ROLLOUT_LEDGER_COMMAND"


def _text(value: str) -> str:
    return " ".join(value.replace("|", ";").split())


def ledger_row(row: ModelRolloutStatusRow) -> str:
    cells = (
        row.at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "STATUS",
        f"lane={LANE}",
        f"actor={ACTOR}",
        "model=none",
        f"ticket={TICKET}",
        f"namespace={_text(row.namespace)}",
        f"from_tag={_text(row.from_tag)}",
        f"to_tag={_text(row.to_tag)}",
        f"verdict={row.verdict.value}",
        _text(row.detail) or "no detail",
    )
    return CELL_SEPARATOR.join(cells)


def main(
    stdin_text: str | None = None,
    append: Callable[[str], tuple[bool, str]] | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    row = ModelRolloutStatusRow.model_validate_json(
        sys.stdin.read() if stdin_text is None else stdin_text
    )
    text = ledger_row(row)
    send = append or (
        lambda line: append_row_via_bus(
            line,
            lane=LANE,
            request_id=uuid.uuid5(uuid.NAMESPACE_URL, f"onex:{LANE}:{line}"),
            command_env=COMMAND_ENV,
            environ=environ,
            refuse_default=True,
        )
    )
    ok, detail = send(text)
    if not ok:
        sys.stderr.write(detail + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
