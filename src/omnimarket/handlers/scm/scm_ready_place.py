# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a new pull request opens ready or waits as a labelled draft (OMN-27100).

``onex scm pr-create`` asks here before it opens one. In a repository the settings record ``landing_priority`` limits, a
change opens ready only when its class ``opens_ready``; any other opens as a draft with the record's label, and the ready
limit brings it back when a place is free. A caller's own ``--draft`` is left alone and gets no label. A record that is
absent or does not act, or a ticket that is not read, changes nothing: the pull request opens as it was asked for.
"""

from __future__ import annotations

from collections.abc import Mapping

import click

from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.goal_scope_admission.declared_ticket import declared_ticket
from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.nodes.node_landing_ready_limit_effect.container.container_ready_limit import (
    LiveReadyLimitPorts,
)
from omnimarket.nodes.node_landing_ready_limit_effect.handlers.decide_ready_limit import (
    class_index,
)
from omnimarket.nodes.node_landing_ready_limit_effect.handlers.ticket_parents import (
    read_ticket_parents,
)
from omnimarket.nodes.node_landing_ready_limit_effect.protocols.protocol_ready_limit_ports import (
    ProtocolReadyLimitPorts,
    ProtocolReadyTickets,
    ReadyLimitReadError,
    ReadyLimitWriteError,
)


def opens_ready(
    ticket: str, settings: ModelLandingPriority, source: ProtocolReadyTickets
) -> bool:
    """Whether the ticket's class opens ready. A ticket that was not read raises."""
    index = class_index(
        ticket, read_ticket_parents({ticket}, settings, source), settings
    )
    if index is None:
        raise ReadyLimitReadError(f"tickets: the class of {ticket} was not read")
    return settings.classes[index].opens_ready


def waiting_label(
    repo: str,
    fields: Mapping[str, object],
    body: str | None,
    ports: ProtocolReadyLimitPorts | None = None,
) -> str:
    """The label the new pull request waits under, or '' when it opens as it was asked for."""
    if fields.get("draft") is True:
        return ""
    live = ports or LiveReadyLimitPorts(process_environment())
    try:
        settings = live.settings()
        if not settings.act or repo.rpartition("/")[2] not in settings.repositories:
            return ""
        ticket = declared_ticket(
            {"title": fields.get("title") or "", "body": body or ""}
        )
        ready = opens_ready(ticket, settings, live.tickets(settings))
    except ReadyLimitReadError as exc:
        click.echo(f"ready limit not applied, opened as asked: {exc}", err=True)
        return ""
    return "" if ready else settings.label


def label_waiting(
    repo: str,
    label: str,
    terminal: ModelScmTerminal,
    ports: ProtocolReadyLimitPorts | None = None,
) -> None:
    """Label the draft that was just opened. Without the label nothing brings it back, so a failure is said."""
    result = terminal.payload.get("result", terminal.payload)
    opened = result if isinstance(result, dict) else {}
    number, head = opened.get("pr_number"), opened.get("head_sha")
    live = ports or LiveReadyLimitPorts(process_environment())
    try:
        if not isinstance(number, int) or not isinstance(head, str):
            raise ReadyLimitWriteError("the answer names no number and head")
        live.writer(live.settings()).label(
            repo.rpartition("/")[2], number, head, add=label
        )
    except (ReadyLimitReadError, ReadyLimitWriteError) as exc:
        click.echo(
            f"opened as a draft WITHOUT the label {label!r}, so it does not come back by itself: {exc}. "
            f"Add it: onex scm pr-label {repo}#{number} --add {label}",
            err=True,
        )
        return
    click.echo(
        f"opened as a draft: its class waits for room and comes back by itself (label {label!r})",
        err=True,
    )


__all__ = ["label_waiting", "opens_ready", "waiting_label"]
