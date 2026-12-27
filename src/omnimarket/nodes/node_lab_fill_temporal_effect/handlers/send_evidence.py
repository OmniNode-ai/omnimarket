# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which ledger rows of a lane belong to one send of it (OMN-28592).

A row read by lane name is counted for a send only when it can be tied to it: a claim as it is, an end through the
claim of the run it names, an end that names no run only while no second claim of the lane lies between, and a STATUS
row only when it reports a start that failed. A row delivered twice is one row, and nothing depends on the order the
rows come in: the newest proofs and ends of one instant are all kept, so that differing ones are seen.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_send_reading import (
    ModelFailedProof,
    ModelSendReading,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    ModelStartEvidence,
)

__all__ = ["NO_EVIDENCE", "EndKind", "send_reading", "start_evidence"]

#: The kind of one TERMINAL row: empty for an ordinary end, else why it ended unfinished.
EndKind = Callable[[Mapping[str, Any]], str]

NO_EVIDENCE = ModelStartEvidence(claim_at=None, end_at=None, failed_at=None)


def _cells(raw: str) -> dict[str, str]:
    cells: dict[str, str] = {}
    for cell in raw.split(" | "):
        key, sep, value = cell.partition("=")
        if sep and key.strip() and key.strip() not in cells:
            cells[key.strip()] = value.strip()
    return cells


def _when(row: Mapping[str, Any]) -> datetime | None:
    stamp = str(
        row.get("row_timestamp") or str(row.get("raw_row", "")).split(" | ", 1)[0]
    ).strip()
    try:
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def _failed_start(cells: Mapping[str, str]) -> bool:
    code = cells.get("exit", "")
    if not cells.get("status") or not code.isdigit():
        return False
    # 75: a host refused the start. A runner's own refusal is any other code but 0.
    if code == "75":
        return True
    return cells.get("host") == "none" and code != "0"


def _proof(at: datetime, raw: str, cells: Mapping[str, str]) -> ModelFailedProof:
    """The failed start a STATUS row proves, with what the runner printed, one statement a line."""
    code = int(cells["exit"])
    said = [
        *raw.rsplit(" | ", 1)[-1].split("; "),
        f"status={cells['status']} exit={code}",
    ]
    return ModelFailedProof(
        at=at, code=code, said=cells["status"] if code == 75 else "\n".join(said)
    )


def start_evidence(
    sent_at: datetime, rows: Sequence[Mapping[str, Any]]
) -> ModelStartEvidence:
    """The evidence alone of one lane's rows; an ambiguous reading shows none."""
    reading = send_reading(sent_at, rows, end_kind=lambda _row: "")
    return NO_EVIDENCE if reading is None else reading.evidence


def send_reading(
    sent_at: datetime, rows: Sequence[Mapping[str, Any]], *, end_kind: EndKind
) -> ModelSendReading | None:
    """The newest claim, end and failed start of one lane's rows that can belong to the send of ``sent_at``.

    A row whose time cannot be read makes the whole reading ambiguous: None, so nothing is concluded from the rest.
    """
    read: list[tuple[str, datetime, dict[str, str], str]] = []
    for row in {str(row["raw_row"]): row for row in rows}.values():
        when = _when(row)
        if when is None:
            return None
        raw = str(row["raw_row"])
        read.append((str(row["row_type"]), when, _cells(raw), raw))
    claims = [
        (when, cells.get("run", "")) for kind, when, cells, _ in read if kind == "CLAIM"
    ]
    ends: list[tuple[datetime, str]] = []
    for kind, when, cells, raw in read:
        if kind != "TERMINAL":
            continue
        run = cells.get("run", "")
        if run:
            if any(named == run and sent_at < at <= when for at, named in claims):
                ends.append((when, end_kind({"raw_row": raw})))
        elif sum(1 for at, _ in claims if sent_at < at <= when) <= 1:
            ends.append((when, end_kind({"raw_row": raw})))
    failed = [
        _proof(when, raw, cells)
        for kind, when, cells, raw in read
        if kind == "STATUS" and _failed_start(cells)
    ]
    end_at = max((at for at, _ in ends), default=None)
    failed_at = max((each.at for each in failed), default=None)
    return ModelSendReading(
        evidence=ModelStartEvidence(
            claim_at=max((at for at, _ in claims), default=None),
            end_at=end_at,
            failed_at=failed_at,
        ),
        proofs=tuple(
            sorted(
                (each for each in failed if each.at == failed_at),
                key=lambda each: (each.code, each.said),
            )
        ),
        end_kinds=tuple(sorted({kind for at, kind in ends if at == end_at})),
    )
