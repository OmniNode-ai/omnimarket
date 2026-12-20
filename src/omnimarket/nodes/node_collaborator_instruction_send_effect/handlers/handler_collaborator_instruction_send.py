# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decision of one collaborator instruction send tick (OMN-27637, operator RULING 2026-12-04T20:58:35Z).

A MSG row of the declared instruction kind that the operator has not answered inside the declared window is to be sent to
its collaborator directly. This handler reads nothing and sends nothing: it takes the rows one tick read and answers which
to send and why each other row is not. The tick's I/O (read, send through the Slack publish node, append one STATUS row
naming the send) is in ``runtime_collaborator_instruction_send_tick``. Nothing here holds a deploy, pin or prod path.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from omnimarket.nodes.node_collaborator_instruction_send_effect.models.model_collaborator_instruction_send import (
    ModelCollaboratorInstructionSendRequest,
    ModelCollaboratorInstructionSendResult,
    ModelCollaboratorInstructionSendSettings,
    ModelInstructionDecision,
    ModelPlannedSend,
)

NODE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OVERLAY = NODE_DIR / "overlay.example.yaml"
STAMP = "%Y-%m-%dT%H:%M:%SZ"
_CELL = re.compile(r"^([a-z][a-z0-9_-]*)=(.*)$", re.DOTALL)


def load_settings(path: Path) -> ModelCollaboratorInstructionSendSettings:
    return ModelCollaboratorInstructionSendSettings.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )


class _Row:
    def __init__(self, line: str) -> None:
        cells = [c.strip() for c in line.split(" | ")]
        self.ts = cells[0]
        self.kind = cells[1] if len(cells) > 1 else ""
        self.fields: dict[str, str] = {}
        text: list[str] = []
        for cell in cells[2:]:
            found = _CELL.match(cell)
            if found:
                self.fields.setdefault(found.group(1), found.group(2))
            else:
                text.append(cell)
        self.text = " | ".join(text)

    def moment(self) -> datetime | None:
        try:
            return datetime.strptime(self.ts, STAMP).replace(tzinfo=UTC)
        except ValueError:
            return None

    def ident(self) -> str:
        return (
            self.fields.get("id") or f"{self.ts}-{self.fields.get('from', 'unknown')}"
        )


class HandlerCollaboratorInstructionSend:
    """Pure: the rows and the settings in, one verdict per instruction row out."""

    def handle(
        self, request: ModelCollaboratorInstructionSendRequest
    ) -> ModelCollaboratorInstructionSendResult:
        s = request.settings
        now = datetime.strptime(request.now, STAMP).replace(tzinfo=UTC)
        rows = [_Row(line) for line in request.lines if line.strip()]
        answered = {
            r.fields["re"]
            for r in rows
            if r.kind in ("ACK", "MSG")
            and "re" in r.fields
            and r.fields.get("principal") in s.operator_principals
        }
        done = {
            r.fields["sent"]
            for r in rows
            if r.kind == "STATUS"
            and r.fields.get("lane") == s.lane
            and "sent" in r.fields
        }
        cutoff = now - timedelta(hours=s.lookback_hours)
        window = timedelta(seconds=s.unanswered_window_seconds)
        decisions: list[ModelInstructionDecision] = []
        sends: list[ModelPlannedSend] = []
        for row in rows:
            if row.kind != "MSG" or row.fields.get("kind") != s.instruction_kind:
                continue
            ident = row.ident()
            moment = row.moment()
            who = row.fields.get("collaborator", "")
            if ident in done:
                reason = "already-sent"
            elif ident in answered:
                reason = "operator-answered"
            elif moment is None:
                reason = "unreadable-stamp"
            elif moment < cutoff:
                reason = "older-than-lookback"
            elif now - moment < window:
                reason = "inside-window"
            elif who not in s.collaborators:
                reason = "collaborator-not-declared"
            elif not row.text:
                reason = "no-text"
            else:
                decisions.append(
                    ModelInstructionDecision(
                        instruction_id=ident, action="sent", reason="unanswered"
                    )
                )
                sends.append(
                    ModelPlannedSend(
                        instruction_id=ident,
                        collaborator=who,
                        channel=s.collaborators[who],
                        text=row.text,
                        idempotency_key=f"collaborator-instruction|{ident}",
                    )
                )
                continue
            decisions.append(
                ModelInstructionDecision(
                    instruction_id=ident, action="skip", reason=reason
                )
            )
        return ModelCollaboratorInstructionSendResult(
            decisions=tuple(decisions), sends=tuple(sends)
        )
