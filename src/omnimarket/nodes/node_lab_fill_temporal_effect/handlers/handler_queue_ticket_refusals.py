# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a queue line's live ticket refuses at load: a doubled criterion label (OMN-28357), and another person's ticket
under a line that writes code (OMN-27663), whose writes the ticket write node would refuse.

A kept line is also told, before its writer starts, the target repository's commit checks (OMN-24650) and, where its
config runs a gate the architecture check's contract names, that contract's writer rules (OMN-22933)."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Mapping
from importlib.resources import files
from typing import Any

import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.ticket_write_admission import admitted_assignees
from omnimarket.models.overlay_documents.model_lab_fill_work_sources_settings_overlay import (
    ModelLabFillSettingsOverlay,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_criteria_lines import (
    TicketFacts,
    TicketReader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    SITE_BASE,
    ConfigReader,
    delivers_of,
    doubled_label_refusals,
    is_read_only,
    repo_checks_block,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_ticket_refusals import (
    ModelQueueTicketRefusal,
    ModelQueueTicketRefusals,
    ModelQueueTicketRefusalsRequest,
)

#: The settings store record that holds ``operator_id``, the operator the fill declares.
FILL_SETTINGS_RECORD = "node_lab_fill_effect"


class HandlerQueueTicketRefusals:
    """Reads each line's ticket once, through the reader given, and refuses the lines its ticket cannot carry."""

    def ticket_reader(self, command: str, *, timeout_seconds: int) -> TicketReader:
        """The ticket through the ticket read command (``onex ticket read``), which answers its terminal event as the
        last line of standard output. Any other answer is unread."""
        argv = shlex.split(command)

        def read(ticket: str) -> TicketFacts | None:
            if not argv:
                return None
            try:
                done = subprocess.run(
                    [*argv, ticket],
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    check=False,
                )
                result = json.loads(done.stdout.strip().splitlines()[-1])["payload"][
                    "result"
                ]
                state = result["ticket_status"]
                description = result.get("description_body") or ""
                assignee = result.get("assignee") or ""
                assignee_id = result.get("assignee_id") or ""
            except (
                OSError,
                subprocess.TimeoutExpired,
                ValueError,
                LookupError,
                TypeError,
                AttributeError,
            ):
                return None
            if done.returncode != 0 or not isinstance(state, str) or not state:
                return None
            return TicketFacts(state, str(description), str(assignee), str(assignee_id))

        return read

    def handle(
        self, request: ModelQueueTicketRefusalsRequest
    ) -> ModelQueueTicketRefusals:
        kept = dict(request.lines)
        refused: list[ModelQueueTicketRefusal] = []
        labels_unread: list[str] = []
        assignees_unread: list[str] = []
        admission = self._admission(request.env)
        for lane, raw in request.lines.items():
            cells = raw.split("\t")
            ticket, brief = cells[1], cells[5].replace("\\n", "\n")
            if is_read_only(brief):
                continue
            labels = bool(delivers_of(brief))
            # Nobody declared means nobody to judge by; only a ticket id names a ticket to read.
            owned = bool(re.fullmatch(r"OMN-\d+", ticket)) and (
                admission is None or any(admission)
            )
            if not labels and not owned:
                continue
            facts: TicketFacts | None = request.read_ticket(ticket)
            reasons: list[str] = []
            if facts is None:
                if labels:
                    labels_unread.append(lane)
            elif labels:
                reasons = doubled_label_refusals(ticket, brief, facts.description)
            if owned:
                if facts is None or admission is None:
                    assignees_unread.append(lane)
                else:
                    reasons += self._assignee_refusals(ticket, facts, *admission)
            if reasons:
                del kept[lane]
                refused.append(
                    ModelQueueTicketRefusal(
                        lane=lane, ticket=ticket, reason="; ".join(reasons)
                    )
                )
        return ModelQueueTicketRefusals(
            lines=self._told(kept, request.read_config),
            refused=tuple(refused),
            labels_unread=tuple(labels_unread),
            assignees_unread=tuple(assignees_unread),
        )

    def _told(
        self, lines: dict[str, str], read_config: ConfigReader | None
    ) -> dict[str, str]:
        """Each line with the commit checks and the writer rules appended to its brief cell."""
        if read_config is None:
            return lines
        declared = files(
            "omnimarket.nodes.node_canonical_architecture_check_compute"
        ).joinpath("contract.yaml")
        rules = yaml.safe_load(declared.read_text(encoding="utf-8"))["config"][
            "writer_rules"
        ]
        out: dict[str, str] = {}
        for lane, raw in lines.items():
            cells = raw.split("\t")
            brief = cells[5].replace("\\n", "\n")
            blocks = [
                repo_checks_block(brief, read_config, cells[1]),
                self._writer_rules(brief, cells[2], read_config, rules),
            ]
            for block in filter(None, blocks):
                cells[5] += "\\n" + block.replace("\t", " ").replace("\n", "\\n")
            out[lane] = "\t".join(cells)
        return out

    def _writer_rules(
        self,
        brief: str,
        repo: str,
        read_config: ConfigReader,
        rules: Mapping[str, Any],
    ) -> str:
        """The declared rules for a code order on a repository that runs one of the gates, else empty."""
        if is_read_only(brief) or rules["heading"] in brief:
            return ""
        try:
            config = yaml.safe_load(read_config(repo, SITE_BASE) or "")
            hooks = {hook["id"] for each in config["repos"] for hook in each["hooks"]}
        except (yaml.YAMLError, KeyError, TypeError):
            return ""
        if not hooks.intersection(rules["gate_hooks"]):
            return ""
        quoted = [f"  > {rule}" for rule in rules["rules"]]
        return "\n".join([rules["heading"], "```text", *quoted, "```"])

    def _admission(self, env: Mapping[str, str]) -> tuple[str, frozenset[str]] | None:
        """The operator the fill declares and the ticket write node's admitted set, casefolded; None when unreadable."""
        try:
            fill = load_store_setting(
                FILL_SETTINGS_RECORD,
                ModelLabFillSettingsOverlay,
                env,
                default=ModelLabFillSettingsOverlay(),
            )
            return (fill.operator_id or "").strip().casefold(), admitted_assignees(env)
        except (OSError, RuntimeError, ValueError):
            return None

    def _assignee_refusals(
        self,
        ticket: str,
        facts: TicketFacts,
        operator: str,
        admitted: frozenset[str],
    ) -> list[str]:
        """The refusal of a ticket assigned to a person who is neither the operator nor admitted. The person's name is
        never repeated: the refusal goes to a ledger row."""
        held_by = {facts.assignee.strip(), facts.assignee_id.strip()} - {""}
        names = {name.casefold() for name in held_by}
        if not names or names & {operator, *admitted}:
            return []
        return [
            f"FOREIGN-ASSIGNEE {ticket}: the ticket is assigned to another person, and the ticket write node refuses "
            "this lane's writes to it; fix: use a ticket of ours for the line, one assigned to the operator or an "
            "admitted assignee"
        ]
