# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve the host-swapping exception class in code; emit only the case code cannot resolve (OMN-19998).

Operator process ruling 2026-10-18: a detector and an actor resolve their case in code, or emit one typed
exception row; the second occurrence of a class becomes code. The cause of the case seen on 2026-12-09 was a
placement that named a paging host directly and so skipped the lane cap. The actor reads the host's swap-in
through one port and then:

* under the swap bar: the host no longer pages; the open row is resolved.
* over the bar: the actor asks the lab admission whether a direct, required pin to the host is refused, and
  says so in what was tried; the row stays open, once (the queue suppresses repeats), since the memory the
  host holds is not something code can free.
* unread: the row stays open and says the host could not be read.

A row marked as a decision is never resolved here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.host_swapping.detector import CLASS, classify_block
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_emit,
    create_handler_exception_resolve,
)
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionEmitRequest,
    ModelExceptionResolveRequest,
    ModelExceptionRow,
)
from omnimarket.nodes.node_lab_placement_compute.handlers import (
    HandlerLabAdmission,
    load_admission_rules,
)
from omnimarket.nodes.node_lab_placement_compute.models import (
    ModelAdmissionHost,
    ModelAdmissionRequest,
)

SOURCE = "host-swapping exception actor"
_FIX = (
    "read the host's load, memory, swap and sshd; find what holds the memory and let it drain; "
    "the admission refuses a direct pin to it until the swap-in is back under the bar"
)


class ModelHostSwappingResolution(BaseModel):
    """What the actor did with one case."""

    model_config = ConfigDict(frozen=True)

    cls: str
    resolved: bool
    how: str
    emitted: str


@dataclass(frozen=True)
class ActorPorts:
    """``read_swap_in(host)``: the host's current swap-in in KB/s, or None when it could not be read."""

    read_swap_in: Callable[[str], float | None]


def _stamp(now: datetime) -> str:
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pin_is_refused(host: str, swap_in_kb_s: float, now: datetime) -> bool:
    result = HandlerLabAdmission().handle(
        ModelAdmissionRequest(
            lane="host-swapping-actor",
            pin=host,
            pin_required=True,
            hosts=(
                ModelAdmissionHost(
                    name=host,
                    parity="ok",
                    lock_probe_read=True,
                    swap_in_kb_s=swap_in_kb_s,
                ),
            ),
            now=now,
        )
    )
    return not result.admitted and any(r.check == "swap_bar" for r in result.refusals)


def settle_case(
    state_dir: Path,
    row: Mapping[str, object],
    ports: ActorPorts,
    *,
    now: datetime,
) -> ModelHostSwappingResolution:
    """Resolve one host-swapping case in code, or emit it once to the exception queue under ``state_dir``."""
    if classify_block(row) is None:
        return ModelHostSwappingResolution(
            cls="", resolved=False, how="not a host-swapping case", emitted=""
        )
    if row.get("decision"):
        return ModelHostSwappingResolution(
            cls=CLASS,
            resolved=False,
            how="decision row: left to the operator",
            emitted="",
        )
    host = str(row.get("key", ""))
    queue_dir = state_dir / "exception-queue"
    bar = load_admission_rules().max_swap_in_kb_s
    swap_in = ports.read_swap_in(host)
    if swap_in is not None and swap_in <= bar:
        how = f"{host} swap-in {swap_in:.0f} KB/s is under the {bar:.0f} KB/s bar"
        case_id = str(row.get("id", ""))
        if case_id:
            create_handler_exception_resolve().handle(
                ModelExceptionResolveRequest(
                    queue_dir, case_id, SOURCE, how, _stamp(now)
                )
            )
        return ModelHostSwappingResolution(
            cls=CLASS, resolved=True, how=how, emitted=""
        )
    if swap_in is None:
        how = f"read {host} swap-in; it could not be read, so the case stays open"
    elif _pin_is_refused(host, swap_in, now):
        how = (
            f"{host} swap-in {swap_in:.0f} KB/s is over the {bar:.0f} KB/s bar; "
            "the admission refuses a direct pin to it and holds its slots"
        )
    else:
        how = f"{host} swap-in {swap_in:.0f} KB/s is over the bar and the admission did not refuse a pin to it"
    emitted = create_handler_exception_emit().handle(
        ModelExceptionEmitRequest(
            state_dir=queue_dir,
            row=ModelExceptionRow(
                cls=CLASS,
                key=host,
                source=SOURCE,
                evidence=str(row.get("evidence", "")),
                tried=how,
                proposed_fix=str(row.get("proposed_fix", "")) or _FIX,
                decision=False,
            ),
            now=_stamp(now),
        )
    )
    return ModelHostSwappingResolution(
        cls=CLASS, resolved=False, how=how, emitted=f"{emitted.status}:{emitted.id}"
    )
