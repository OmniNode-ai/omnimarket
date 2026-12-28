# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a queue load owes the lane that asked: the check's answer, and later a refusal of a stored line (OMN-28304).

``queue-load --check`` answers each line's refusals and stores none. A line stored with a loader that the queue refuses
later sends that lane one ledger MSG. The refusals of a doubled label and of a saved patch are judged here too.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from omnimarket.handlers.ledger_row_grammar import CONSENT_MARKERS
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    NO_TICKET,
    REASON_CHARS,
    ModelLineRefusal,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_criteria_lines import (
    TicketReader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    ConfigReader,
    delivers_of,
    doubled_label_refusals,
    is_read_only,
    repo_checks_block,
    saved_patch_refusals,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_load_answers import (
    ModelLoaderNotice,
    ModelLoaderNoticeRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.protocols.protocol_queue_places import (
    ProtocolQueueRows,
)

#: The document holding the lane that loaded a line.
LOADER_PREFIX = "@loader/"


class HandlerLoadAnswers:
    """The answers of one load: per line now, and to its loader when a stored line ends refused."""

    def handle(self, request: ModelLoaderNoticeRequest) -> ModelLoaderNotice:
        """The MSG row. The refusal is quoted, so words it reports are not read as the row's own, and the markers a
        MSG may not carry are cut out. The ledger takes an id once and builds it from the second and the sender, so
        the sender names the refused line."""
        said = request.reason.replace("|", "/").replace('"', "'")
        for marker in CONSENT_MARKERS:
            said = said.replace(marker, "[marker]")
        said = " ".join(said.split())[:REASON_CHARS]
        stamp = request.at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        sender = f"{request.sender}.{request.lane}"
        named = "" if request.ticket == NO_TICKET else f" | ticket={request.ticket}"
        return ModelLoaderNotice(
            row=(
                f"{stamp} | MSG | from={sender} | to={request.loader} "
                f"| id={stamp}-{sender}{named} "
                f'| your stored line {request.lane} ended refused: "{said}"'
            )
        )

    def remember(
        self, queue: ProtocolQueueRows, loader: str, lanes: Mapping[str, str]
    ) -> None:
        """Keep ``loader`` with each line of this load; a load that names none keeps what a line already holds."""
        for lane in lanes if loader else ():
            queue.put_document(LOADER_PREFIX + lane, loader)

    def notice(
        self,
        queue: ProtocolQueueRows,
        sender: str,
        lane: str,
        at: datetime,
        *,
        refused: str,
    ) -> str | None:
        """The MSG owed for the stored line ``lane``: None unless it is refused and was loaded by a named lane."""
        row = queue.row(lane) or {}
        loader = queue.document(LOADER_PREFIX + lane)
        if not loader or row.get("state") != refused:
            return None
        cells = (queue.document(lane) or "").split("\t")
        return self.handle(
            ModelLoaderNoticeRequest(
                sender=sender,
                loader=loader,
                lane=lane,
                ticket=(cells[1] if len(cells) > 1 else "") or NO_TICKET,
                reason=str(row.get("reason", "")),
                at=at,
            )
        ).row

    def tell(
        self,
        queue: ProtocolQueueRows,
        write: Callable[[str, str], str],
        sender: str,
        lane: str,
        at: datetime,
        *,
        refused: str,
    ) -> str:
        """Append the MSG of a line refused outside a pass's batch; a row the ledger did not take, with why, else empty."""
        row = self.notice(queue, sender, lane, at, refused=refused)
        if row is None:
            return ""
        why = write(row, str(uuid5(NAMESPACE_URL, f"onex:loader:{row}")))
        return f"{row}: {why}" if why else ""

    def checked(
        self, lines: Mapping[str, str], refused: Sequence[ModelLineRefusal]
    ) -> tuple[dict[str, Any], tuple[ModelLineRefusal, ...]]:
        """The answer of a check: the load's refusals, and the lines it would have stored."""
        return {
            "check": True,
            "read": len(lines),
            "added": 0,
            "stored": 0,
            "stored_names": [],
            "passed_names": list(lines),
            "refused_names": [each.lane for each in refused],
            "refused": [each.model_dump() for each in refused],
        }, tuple(refused)

    def with_repo_checks(
        self, lines: Mapping[str, str], read_config: ConfigReader
    ) -> dict[str, str]:
        """Each line with the target repository's commit checks appended to its brief cell (OMN-24650)."""
        out: dict[str, str] = {}
        for lane, raw in lines.items():
            cells = raw.split("\t")
            if block := repo_checks_block(
                cells[5].replace("\\n", "\n"), read_config, cells[1]
            ):
                cells[5] += "\\n" + block.replace("\t", " ").replace("\n", "\\n")
            out[lane] = "\t".join(cells)
        return out

    def doubled_labels(
        self, read_ticket: TicketReader, lines: Mapping[str, str]
    ) -> tuple[dict[str, str], list[ModelLineRefusal], list[str]]:
        """The lines to keep, each line refused for a doubled label it proves (OMN-28357), and the lanes whose ticket
        was not read, which are kept."""
        kept = dict(lines)
        refused: list[ModelLineRefusal] = []
        unread: list[str] = []
        for lane, raw in lines.items():
            cells = raw.split("\t")
            ticket, brief = cells[1], cells[5].replace("\\n", "\n")
            if is_read_only(brief) or not delivers_of(brief):
                continue
            facts = read_ticket(ticket)
            if facts is None:
                unread.append(lane)
            elif reasons := doubled_label_refusals(ticket, brief, facts.description):
                del kept[lane]
                refused.append(
                    ModelLineRefusal(
                        lane=lane, ticket=ticket, reason="; ".join(reasons)
                    )
                )
        return kept, refused, unread

    def patch_delivers(
        self, registry_root: Path, lines: Mapping[str, str]
    ) -> tuple[dict[str, str], list[ModelLineRefusal]]:
        """The lines to keep, and each line refused for a saved patch that delivers other labels than it proves."""
        kept = dict(lines)
        refused: list[ModelLineRefusal] = []
        for lane, raw in lines.items():
            cells = raw.split("\t")
            ticket, brief = cells[1], cells[5].replace("\\n", "\n")
            if reasons := saved_patch_refusals(ticket, brief, registry_root):
                del kept[lane]
                refused.append(
                    ModelLineRefusal(
                        lane=lane, ticket=ticket, reason="; ".join(reasons)
                    )
                )
        return kept, refused


__all__ = ["LOADER_PREFIX", "HandlerLoadAnswers"]
