# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex scm rerun-request``: ask the landing workflow to re-run one failed job (OMN-23830).

The command publishes a ``ModelLandingRerunRequest`` to the tick orchestrator's
contract-declared rerun topics and waits for the answer: completed for a re-run or a
duplicate, failed for limit_reached, pr_not_read, head_moved or job_not_failed. Any
principal may ask; the tick answers the request, never the requester's lane.

An inactive tick (NO_ACTING_TICK) or unread wait (LIMITS_UNREAD) refuses before publication.
Exit codes match SCM: 0 completed, 1 refused or failed terminal, 2 usage, 69 bus unavailable,
75 no terminal (unknown outcome; read before retrying).
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from uuid import uuid4

import click
from omnibase_infra.errors import InfraConnectionError
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.operating_limits import LimitsUnreadError, read_limits
from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller
from omnimarket.lab_work.cli import _with_bus_options
from omnimarket.models.model_operating_limits import ModelScmRerunRequestLimits
from omnimarket.models.pr_landing_rerun_request.model_landing_rerun_request import (
    ModelLandingRerunRequest,
)
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.nodes.node_pr_landing_tick_orchestrator import (
    NodePrLandingTickOrchestrator,
)

load_rerun_request_topics = NodePrLandingTickOrchestrator.load_rerun_request_topics

_TARGET = re.compile(
    r"^(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(?P<number>[1-9][0-9]*)$"
)


def rerun_request_command(
    open_bus: Callable[
        [dict[str, object]], AbstractAsyncContextManager[ProtocolLabRunBus]
    ],
    watcher_head: Callable[[str, int | None, str | None], str],
) -> click.Command:
    """The command, with the bus opener and the watcher-head read injected.

    scm_cli imports this module, so it hands over its own ``_open_bus`` and
    ``_watcher_head`` instead of this module importing them back.
    """

    def command(
        target: str,
        job: str,
        reason: str,
        head_sha: str | None,
        watcher_state: str | None,
        lane: str,
        timeout_s: float | None,
        **bus_opts: object,
    ) -> None:
        match = _TARGET.fullmatch(target)
        if match is None:
            raise click.UsageError(f"target {target!r} is not OWNER/REPO#NUMBER")
        correlation_id = uuid4()
        try:
            request = ModelLandingRerunRequest(
                correlation_id=correlation_id,
                pr=target,
                head_sha=head_sha
                if head_sha is not None
                else watcher_head(match["repo"], int(match["number"]), watcher_state),
                job=job,
                reason=reason,
                requester=lane,
            )
        except ValidationError as exc:
            raise click.UsageError(str(exc)) from exc
        topics = load_rerun_request_topics()
        refusal = NodePrLandingTickOrchestrator.rerun_request_refusal(
            match["repo"], topics.command
        )
        if refusal:
            raise click.ClickException(f"NO_ACTING_TICK: {refusal}")
        try:
            limits = read_limits(
                "scm_rerun_request_limits", ModelScmRerunRequestLimits, own_reader=True
            )
        except LimitsUnreadError as exc:
            raise click.ClickException(str(exc)) from exc

        async def call() -> ModelScmTerminal:
            async with open_bus(bus_opts) as opened:
                return await ScmBusCaller(opened).call_topics(
                    topics=topics,
                    request=request,
                    correlation_id=correlation_id,
                    timeout_s=limits.timeout_s if timeout_s is None else timeout_s,
                )

        try:
            terminal = asyncio.run(call())
        except TimeoutError:
            click.echo(
                json.dumps(
                    {"status": "no_terminal", "correlation_id": str(correlation_id)}
                )
            )
            sys.exit(75)
        except (LabRunBusError, InfraConnectionError) as exc:
            # imported here: ticket_cli imports scm_cli, which imports this module
            from omnimarket.handlers.ticket.ticket_cli import _bus_unavailable_answer

            click.echo(
                json.dumps(
                    _bus_unavailable_answer(correlation_id, exc), sort_keys=False
                )
            )
            sys.exit(69)
        click.echo(terminal.model_dump_json())
        sys.exit(1 if terminal.failed else 0)

    decorated = _with_bus_options(command)
    decorated = click.argument("target")(decorated)
    for option in (
        click.option("--job", required=True, help="The failed check or job name."),
        click.option(
            "--reason",
            required=True,
            help="Why a re-run is right, in the requester's words; recorded with the answer.",
        ),
        click.option(
            "--head-sha",
            default=None,
            help="The head to re-run (default: the pull request's head in the watcher state).",
        ),
        click.option("--watcher-state", type=click.Path(dir_okay=False), default=None),
        click.option(
            "--lane", required=True, envvar="ONEX_LANE", help="The asking lane."
        ),
        click.option(
            "--timeout-s",
            type=click.FloatRange(min=0.1),
            help="Override the wait in seconds from scm_rerun_request_limits.timeout_s.",
        ),
    ):
        decorated = option(decorated)
    return click.command(
        "rerun-request",
        help=(
            "Ask the landing workflow to re-run one failed job on a pull request's "
            "current head; any principal may ask."
        ),
    )(decorated)


__all__: list[str] = ["load_rerun_request_topics", "rerun_request_command"]
