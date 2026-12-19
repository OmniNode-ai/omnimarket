# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket a job-exit lane claims: the table's entry, else one child ticket per episode (OMN-27880).

A job with no ``job_tickets`` entry used to get the row "no ticket owns this job" and no lane, and each such
refusal used one of the run's lane starts. Here the alarm asks lane intake's create (``HandlerLaneIntakeCreate.handle``,
injected as a callable) for one child of the job-exit parent, keyed by the episode id, and keeps the answer in a
state file so a later attempt on the episode reuses it. A refused create names the node's failure kind and takes
no slot. With no create injected the episode is refused with ``ticket_intake_unwired``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor

from omnimarket.models.model_lane_intake_create import (
    ModelLaneIntakeCreated,
    ModelLaneIntakeCreateRequest,
    ModelLaneIntakeCreateResult,
)
from omnimarket.models.silent_failure_alarm import ModelJobExitEpisode

from ..models import ModelSilentFailureAlarmOptions
from ..ticket_bus_create import create_over_bus

PARENT_TICKET = "OMN-27751"
# Umbrella tickets no row or lane may carry (OMN-27751).
UMBRELLA_TICKETS = frozenset({"OMN-17427", "OMN-19998", "OMN-20655"})
REQUESTED_BY = "silent-failure-alarm"
UNWIRED = "ticket create refused: ticket_intake_unwired (no lane intake create is wired into this alarm)"

#: ``HandlerLaneIntakeCreate.handle``'s shape.
CreateTicket = Callable[
    [ModelLaneIntakeCreateRequest], Awaitable[ModelLaneIntakeCreateResult]
]


def stored_tickets(options: ModelSilentFailureAlarmOptions) -> dict[str, str]:
    """The episode -> ticket map earlier attempts kept; empty when unreadable."""
    try:
        data = json.loads(options.job_ticket_state_file.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data["tickets"].items()}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}


def known_ticket(
    options: ModelSilentFailureAlarmOptions, episode: ModelJobExitEpisode
) -> str | None:
    """The table's ticket for the label, else the one created for this episode on an earlier attempt."""
    ticket = options.job_tickets.get(episode.label) or stored_tickets(options).get(
        episode.episode
    )
    return None if ticket in UMBRELLA_TICKETS else ticket


def _description(episode: ModelJobExitEpisode) -> str:
    """The child ticket's body: provenance, gate, the episode's facts and falsifiable criteria."""
    logs = (
        ", ".join(p for p in (episode.stdout_path, episode.stderr_path) if p)
        or "none named"
    )
    return (
        f"created-by-lane: {REQUESTED_BY}\n\n"
        "Gate: OmniNode-ai/omnimarket ci.yml\n\n"
        f"The silent-failure alarm opened episode {episode.episode} for {episode.label}: "
        f"cause {episode.cause}, streak {episode.streak}, last exit {episode.last_exit}. "
        f"Logs: {logs}.\n\n"
        "## Acceptance criteria\n\n"
        f"- [ ] AC1: {episode.label} exits 0 on its next scheduled run -- falsifier: "
        f"`launchctl print gui/<uid>/{episode.label}` reads last exit code = 0\n"
        f"- [ ] AC2: the alarm's next tick closes episode {episode.episode} -- falsifier: "
        "the episode reads resolved in job-exits.json\n"
    )


def create_episode_ticket(
    options: ModelSilentFailureAlarmOptions,
    episode: ModelJobExitEpisode,
    create: CreateTicket | None,
) -> tuple[str | None, str]:
    """Create the episode's child ticket: ``(ticket, "")``, or ``(None, why)`` naming the failure kind.

    A host's own configuration (``job_ticket_bus``) creates over the bus; otherwise the injected create runs.
    """
    create = create_over_bus(options) if options.job_ticket_bus else create
    if create is None:
        return None, UNWIRED
    request = ModelLaneIntakeCreateRequest(
        title=f"Job-exit episode {episode.episode}: {episode.label} {episode.cause}",
        description=_description(episode),
        requested_by_lane=REQUESTED_BY,
        parent=PARENT_TICKET,
        repo="omnimarket",
        idempotency_key=episode.episode,
    )
    try:

        async def run() -> ModelLaneIntakeCreateResult:
            return await create(request)

        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(asyncio.run, run()).result()
    except (
        Exception
    ) as exc:  # the create is a bus call: any failure refuses this episode only
        return None, f"ticket create failed: {type(exc).__name__}: {exc}"[:300]
    if not isinstance(result, ModelLaneIntakeCreated):
        codes = ",".join(result.finding_codes)
        return None, f"ticket create refused: {result.reason.value} {codes}".strip()
    if result.ticket_id in UMBRELLA_TICKETS:
        return None, f"ticket create refused: umbrella ticket {result.ticket_id}"
    path = options.job_ticket_state_file
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tickets = {**stored_tickets(options), episode.episode: result.ticket_id}
        path.write_text(json.dumps({"tickets": tickets}), encoding="utf-8")
    except OSError:
        pass  # the create's idempotency key replays the same ticket on the next attempt
    return result.ticket_id, ""
