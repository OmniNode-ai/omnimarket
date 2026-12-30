# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The owner and the open age of an alarm episode, for the alarms raised in process (OMN-28302).

The owner is the alarm owner responder's answer for the alarm's cause, asked with the same FRICTION row shape the
host drift dispatch hands it. The row is stamped one owner bound before the episode's first raise and the question
is asked as of that raise, so the owner is due at once and the lane's stamp is the first raise's: every repeat of
one episode names the same owner. No live-lane read is made here, so no live lane covers a cause. The responder is
the caller's to construct and hand in.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from omnimarket.models.model_alarm_owner_responder import (
    ModelAlarmOwnerPolicy,
    ModelAlarmOwnerRequest,
    ModelAlarmOwnerResult,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"


class ProtocolAlarmOwnerResponder(Protocol):
    def handle(self, request: ModelAlarmOwnerRequest) -> ModelAlarmOwnerResult: ...


def _cell(value: str) -> str:
    return " ".join(value.replace("|", "/").split())


def open_for(age: timedelta) -> str:
    """``45m``, ``1h`` or ``26h 5m``: whole minutes, seconds dropped."""
    hours, minutes = divmod(int(age.total_seconds()) // 60, 60)
    parts = [f"{hours}h" if hours else "", f"{minutes}m" if minutes else ""]
    return " ".join(part for part in parts if part) or "0m"


def still_open(detail: str, *, since: datetime, now: datetime) -> str:
    """``detail`` with how long the episode has been open and since when."""
    stamped = since.astimezone(UTC).strftime(_STAMP)
    return f"{detail}; still open after {open_for(now - since)}, since {stamped}"


@dataclass(frozen=True)
class AlarmOwners:
    """The conditions whose owner the responder answers, and how it is asked."""

    responder: ProtocolAlarmOwnerResponder | None
    conditions: frozenset[str]
    owner_required_after_hours: float
    redispatch_after_hours: float
    once_per_window: frozenset[str] = frozenset()
    #: Conditions whose open episode is counted on each repeat and never posted or routed again (OMN-28112).
    counted: frozenset[str] = frozenset()

    def owner(
        self,
        *,
        condition: str,
        subject: str,
        opened_at: datetime,
        actor: str,
        ticket: str,
    ) -> str:
        """The lane the responder names for this cause, stamped at ``opened_at``."""
        if self.responder is None:
            raise ValueError(f"no alarm owner responder is bound for {condition}")
        raised = opened_at.astimezone(UTC)
        row = " | ".join(
            (
                (raised - timedelta(hours=self.owner_required_after_hours)).strftime(
                    _STAMP
                ),
                "FRICTION",
                f"actor={_cell(actor)}",
                f"condition={_cell(condition)}",
                f"subject={_cell(subject)}",
                f"existing={_cell(ticket)}",
                "alarm raised",
            )
        )
        answer = self.responder.handle(
            ModelAlarmOwnerRequest(
                rows=(row,),
                now=raised.strftime(_STAMP),
                policy=ModelAlarmOwnerPolicy(
                    alarm_actor=_cell(actor),
                    conditions=(_cell(condition),),
                    owner_required_after_hours=self.owner_required_after_hours,
                    redispatch_after_hours=self.redispatch_after_hours,
                ),
            )
        )
        if len(answer.dispatches) != 1:
            reasons = ", ".join(skip.reason for skip in answer.skipped) or "no row read"
            raise ValueError(f"no owner answered for {condition}:{subject}: {reasons}")
        return answer.dispatches[0].lane


#: No condition has a responder owner; the value of a caller that binds none.
NO_ALARM_OWNERS = AlarmOwners(
    responder=None,
    conditions=frozenset(),
    owner_required_after_hours=0.0,
    redispatch_after_hours=0.0,
)


__all__ = [
    "NO_ALARM_OWNERS",
    "AlarmOwners",
    "ProtocolAlarmOwnerResponder",
    "open_for",
    "still_open",
]
