# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pre-launch ticket read through the ticket read command (``onex ticket read``), the ticket node over the bus.

The host that runs the scheduled fill holds no tracker key; its step environment declares this command instead
(OMN-19998). The contract names the variable, the bound of one read and the state names that are closed: the command
answers a workflow state's name, not its type. The assignee is the name the command answers, so any assigned ticket is
another principal's.
"""

from __future__ import annotations

import json
import shlex
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass

from omnimarket.handlers.ticket_read_batch_bound import read_copy_reader_max_age_s
from omnimarket.models.ticket_query.model_ticket_facts import ModelTicketFactsOutput
from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_ticket_read_command import (
    load_ticket_read_command,
)

from .local_lab_fill_adapters import NodeTicketFactsReader
from .protocol_lab_fill_effect import LabFillPortError, ProtocolLabFillTicketFacts


@dataclass(frozen=True)
class CommandTicketFactsReader:
    """One ticket's state type and assignee, as the declared read command answers them."""

    argv: tuple[str, ...]
    timeout_seconds: int
    closed_state_types: Mapping[str, str]
    max_age_s: int = 0

    def read(self, ticket: str) -> ModelTicketFactsOutput:
        age = ["--max-age-s", str(self.max_age_s)] if self.max_age_s > 0 else []
        try:
            done = subprocess.run(
                [*self.argv, *age, ticket],
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
            if done.returncode != 0:
                raise LabFillPortError(
                    f"{ticket} ticket read command exited {done.returncode}"
                )
            result = json.loads(done.stdout.strip().splitlines()[-1])["payload"][
                "result"
            ]
            state = str(result["ticket_status"] or "")
            assignee = str(result.get("assignee") or "")
        except (
            OSError,
            subprocess.TimeoutExpired,
            ValueError,
            LookupError,
            TypeError,
            AttributeError,
        ) as exc:
            raise LabFillPortError(
                f"{ticket} ticket read command: {type(exc).__name__}"
            ) from exc
        if not state:
            raise LabFillPortError(f"{ticket} ticket read command answered no state")
        return ModelTicketFactsOutput(
            identifier=ticket,
            state_type=self.closed_state_types.get(state.lower(), "started"),
            assignee_id=assignee,
        )


def ticket_facts_reader(environ: Mapping[str, str]) -> ProtocolLabFillTicketFacts:
    """The declared ticket read command when the step environment holds one, else the in-process node read."""
    declared = load_ticket_read_command()
    command = environ.get(declared.command_env, "")
    if not command:
        return NodeTicketFactsReader()
    return CommandTicketFactsReader(
        argv=tuple(shlex.split(command)),
        timeout_seconds=declared.timeout_seconds,
        closed_state_types=declared.closed_state_types,
        # OMN-27938: the next fill pass reads the same tickets again.
        max_age_s=read_copy_reader_max_age_s(),
    )
