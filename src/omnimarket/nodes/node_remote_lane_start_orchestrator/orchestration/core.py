# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure builders of the lane start orchestrator: ledger rows, request ids, the placement request, the engine's result.

Nothing here reads a clock, a file or a host; the handler passes every fact in.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping, Sequence

from omnibase_spi.contracts.services import ModelLaneHostPoolSnapshot
from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_remote_lane_compute.models import (
    ModelRemoteLaneHostReading,
    ModelRemoteLanePlacementRequest,
)

_REQUEST_NAMESPACE = uuid.UUID("5c0f3c1e-6d3a-5b0e-9d1e-0f1a2b3c4d5e")


class ModelEngineResult(BaseModel):
    """The engine's result event: the lane's final message and whether the engine called it an error."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    final_message: str | None = None
    is_error: bool = False


def request_uuid(kind: str, lane: str, attempt: int, extra: str = "") -> uuid.UUID:
    """The ledger request id of one row: ``lane-claim:<lane>:<attempt>`` and its siblings, as a stable UUID."""
    name = f"{kind}:{lane}:{attempt}" + (f":{extra}" if extra else "")
    return uuid.uuid5(_REQUEST_NAMESPACE, name)


def _text(value: str) -> str:
    return value.replace("|", "/").replace("\n", " ")[:400]


def _cells(cells: Sequence[tuple[str, str | None]]) -> str:
    return " | ".join(f"{key}={value}" for key, value in cells if value)


def claim_row(
    *,
    stamp: str,
    request_id: uuid.UUID,
    lane: str,
    ticket: str,
    host: str,
    run_id: str,
    key: str,
    parent: str | None,
    actor: str,
    model: str,
    est_hours: int,
    displaces: str,
    text: str,
) -> str:
    cells = _cells(
        [
            ("lane", lane),
            ("req", str(request_id)),
            ("ticket", ticket),
            ("host", host),
            ("run", run_id),
            ("key", key),
            ("parent", parent),
            ("actor", actor),
            ("model", model),
        ]
    )
    return (
        f"{stamp} | CLAIM | {cells} | est ~{est_hours} lane-hours; "
        f"displaces {_text(displaces)}; ({ticket}) {_text(text)}"
    )


def closing_row(
    *,
    kind: str,
    stamp: str,
    request_id: uuid.UUID,
    lane: str,
    ticket: str,
    host: str,
    run_id: str,
    claim_stamp: str,
    outcome: str,
    actor: str,
    model: str,
    extra_cells: Mapping[str, str],
    text: str,
) -> str:
    """A TERMINAL (closing the CLAIM) or a STATUS (the lane wrote its own TERMINAL)."""
    cells = [
        ("lane", lane),
        ("req", str(request_id)),
        ("ticket", ticket),
        ("host", host),
        ("run", run_id),
        ("actor", actor),
        ("model", model),
    ]
    if kind == "TERMINAL":
        cells += [
            ("outcome", outcome),
            ("closes-CLAIM", claim_stamp),
            ("friction", "none"),
        ]
    cells += list(extra_cells.items())
    return f"{stamp} | {kind} | {_cells(cells)} | {_text(text)}"


def with_request_cell(row: str, request_id: uuid.UUID) -> str:
    """``row`` with the whole pipe cell ``req=<id>`` right after its type cell."""
    stamp, kind, rest = row.split(" | ", 2)
    return f"{stamp} | {kind} | req={request_id} | {rest}"


def row_cells(row: str) -> dict[str, str]:
    cells: dict[str, str] = {}
    for cell in row.split(" | ")[2:]:
        key, sep, value = cell.strip().partition("=")
        if sep:
            cells.setdefault(key, value)
    return cells


def own_closing_row(rows: Iterable[str], lane: str, claim_stamp: str) -> str | None:
    """The stamp of a TERMINAL the lane itself wrote for ``claim_stamp``, else None."""
    for row in reversed(list(rows)):
        parts = row.split(" | ")
        if len(parts) < 3 or parts[1].strip() != "TERMINAL":
            continue
        cells = row_cells(row)
        if cells.get("lane") == lane and cells.get("closes-CLAIM") == claim_stamp:
            return parts[0].strip()
    return None


def row_lane_is(row: str, lane: str) -> bool:
    return row_cells(row).get("lane") == lane


def engine_result(lines: Iterable[str]) -> ModelEngineResult:
    """The last ``result`` event of the engine's stream-json log, else an empty result."""
    found = ModelEngineResult()
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            message = event.get("result")
            found = ModelEngineResult(
                final_message=message if isinstance(message, str) else None,
                is_error=bool(event.get("is_error")),
            )
    return found


def placement_request(
    snapshot: ModelLaneHostPoolSnapshot,
    *,
    engine: str,
    pinned_host: str | None,
    lane: str,
) -> ModelRemoteLanePlacementRequest:
    return ModelRemoteLanePlacementRequest(
        engine=engine,
        pinned_host=pinned_host,
        limited_hosts=snapshot.limited_hosts,
        codex_limited_hosts=snapshot.codex_limited_hosts,
        auth_expired_hosts=snapshot.auth_expired_hosts,
        readings=tuple(
            ModelRemoteLaneHostReading.model_validate(
                reading.model_dump(exclude={"target"})
            )
            for reading in snapshot.readings
        ),
        launching_venv_hash=snapshot.launching_venv_hash,
        lane=lane,
    )
