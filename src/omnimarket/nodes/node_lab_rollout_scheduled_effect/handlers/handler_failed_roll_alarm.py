# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm of a failed or rolled-back scheduled lab roll (OMN-27589).

The first such run of a namespace raises one alarm through the shared alert channel and its post policy. The causes
raised are kept beside the hold state, so a cause is raised once until a roll succeeds, across restarts and across the
newer builds that fail the same way. The next rolled run writes one resolved STATUS row. An alarm the channel did not
take is kept and sent again on the next due run.

With an owner row writer bound, the episode also has an owner (OMN-28302): the alarm owner responder's lane, named in
every post and addressed by one MSG row. An episode still open a repeat interval after its last post or row (no rolled
run since) is posted and addressed again, naming how long it has been open; with no interval it is not.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from omnimarket.handlers.alarm_owner_ask import (
    NO_ALARM_OWNERS,
    AlarmOwners,
    still_open,
)
from omnimarket.handlers.alarm_post_policy import fingerprint
from omnimarket.handlers.alarm_post_policy_source import (
    PostPolicySource,
    decide_with_state_file,
)
from omnimarket.models.alarm_post_policy import EnumPostAction
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
    ModelFailedRollAlarm,
    ModelFailedRollAlarmRequest,
    ModelFailedRollAlarmResult,
    ModelRolloutStatusRow,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    ProtocolFailedRollAlarmState,
    ProtocolStatusWriter,
)

_FAILED = (EnumRolloutVerdict.FAILED, EnumRolloutVerdict.ROLLED_BACK)
# What differs between two runs that failed the same way: build tags, ids, pod name suffixes and hashes.
_VARYING = (
    re.compile(r"\d{8}T\d{4}(?:\d{2})?Z-[0-9a-z-]+"),
    re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"),
    re.compile(r"(?<=-)[0-9a-f]{8,10}-[0-9a-z]{5}\b"),
    re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{7,}\b"),
)
_MAX_CAUSE_CHARS = 700

OWNER_CONDITION = "lab_roll_failed"
_LANE = "lab-rollout"
_ACTOR = "node:node_lab_rollout_scheduled_effect"
_TICKET = "OMN-27589"
_STAMP = "%Y-%m-%dT%H:%M:%SZ"


def cause_key(row: ModelRolloutStatusRow) -> str:
    """The recorded cause with its tags, ids and counts removed."""
    text = row.detail
    for tag in (row.to_tag, row.from_tag):
        text = text.replace(tag, "#")
    for pattern in _VARYING:
        text = pattern.sub("#", text)
    return fingerprint(f"{row.namespace} {text}")


def alarm_text(row: ModelRolloutStatusRow) -> str:
    running = row.from_tag
    if "the rollback failed" in row.detail:
        running = (
            f"{row.from_tag} (the rollback failed, so workloads may run either tag)"
        )
    return (
        f"Lab rollout {row.verdict.value} in namespace {row.namespace}: {row.to_tag} did not roll;"
        f" still running {running}; cause: {row.detail[:_MAX_CAUSE_CHARS]}"
    )


class HandlerFailedRollAlarm:
    """Raise, keep and resolve the failed-roll alarm from one run's STATUS row."""

    def __init__(
        self,
        *,
        state: ProtocolFailedRollAlarmState,
        send: Callable[[str], str],
        status: ProtocolStatusWriter,
        gate_state_file: Path,
        policy_source: PostPolicySource | None = None,
        owner_row: Callable[[str, uuid.UUID], tuple[bool, str]] | None = None,
        owners: AlarmOwners = NO_ALARM_OWNERS,
        repeat_interval_minutes: int | None = None,
    ) -> None:
        self._state = state
        self._send = send
        self._status = status
        self._gate_state_file = gate_state_file
        self._policy_source = policy_source or PostPolicySource(None)
        self._owner_row = owner_row
        self._owners = owners
        self._repeat_minutes = repeat_interval_minutes

    def handle(
        self, request: ModelFailedRollAlarmRequest
    ) -> ModelFailedRollAlarmResult:
        result = self._handle_run(request)
        if request.row is not None and request.row.verdict is EnumRolloutVerdict.ROLLED:
            return result
        problems = (
            result.problem,
            self._repeat_post(request.at),
            self._route_owner(request.namespace, request.at),
        )
        return ModelFailedRollAlarmResult(problem="; ".join(p for p in problems if p))

    def _handle_run(
        self, request: ModelFailedRollAlarmRequest
    ) -> ModelFailedRollAlarmResult:
        row = request.row
        held = self._state.read()
        if row is not None and row.verdict is EnumRolloutVerdict.ROLLED:
            return self._resolve(row, held, request.at)
        if row is not None and row.verdict in _FAILED:
            cause = cause_key(row)
            if cause in held.raised:
                return ModelFailedRollAlarmResult()
            if held.opened_at is None:
                held = held.model_copy(
                    update={"opened_at": held.raised_at or request.at}
                )
            return self._raise(
                held, cause, alarm_text(row), request.at, namespace=row.namespace
            )
        if held.unsent_cause is not None:
            return self._raise(
                held,
                held.unsent_cause,
                held.unsent_text,
                request.at,
                namespace=request.namespace,
            )
        return ModelFailedRollAlarmResult()

    def _owner(self, namespace: str, opened_at: datetime) -> str:
        return self._owners.owner(
            condition=OWNER_CONDITION,
            subject=namespace,
            opened_at=opened_at,
            actor=_ACTOR,
            ticket=_TICKET,
        )

    def _owned_text(self, text: str, namespace: str, opened_at: datetime) -> str:
        if self._owner_row is None:
            return text
        return f"{text}; owner {self._owner(namespace, opened_at)}"

    def _due(self, last: datetime, now: datetime) -> bool:
        return self._repeat_minutes is not None and now - last >= timedelta(
            minutes=self._repeat_minutes
        )

    def _repeat_post(self, now: datetime) -> str:
        """Post an open episode again once the interval has passed since its last post."""
        held = self._state.read()
        if not held.raised or held.opened_at is None:
            return ""
        last = held.posted_at or held.raised_at
        if last is None or not self._due(last, now):
            return ""
        # Sent past the post policy: the interval is this message's own repeat rule.
        problem = self._send(still_open(held.text, since=held.opened_at, now=now))
        if problem:
            return f"the failed-roll repeat was not sent: {problem}"
        self._state.write(held.model_copy(update={"posted_at": now}))
        return ""

    def _route_owner(self, namespace: str, now: datetime) -> str:
        """Write the episode's owner row, and again once per interval; a refused row is kept for the next run."""
        held = self._state.read()
        if self._owner_row is None or held.opened_at is None:
            return ""
        first = held.routed_at is None
        if not held.pending_row and (
            first or (held.routed_at is not None and self._due(held.routed_at, now))
        ):
            owner = self._owner(namespace, held.opened_at)
            text = (
                held.text
                if first
                else still_open(held.text, since=held.opened_at, now=now)
            )
            stamped = now.strftime(_STAMP)
            request_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"onex:{_LANE}:owner:{namespace}:{held.opened_at.isoformat()}:{stamped}",
            )
            cells = (
                stamped,
                "MSG",
                f"from={_LANE}",
                f"to={owner}",
                f"id={stamped}-{_LANE}",
                f"ticket={_TICKET}",
                f"req={request_id}",
                " ".join(f"owner request: {text}".replace("|", "/").split()),
            )
            held = held.model_copy(
                update={
                    "pending_row": " | ".join(cells),
                    "pending_row_id": str(request_id),
                    "routed_at": now,
                }
            )
            self._state.write(held)
        if not held.pending_row:
            return ""
        landed, detail = self._owner_row(
            held.pending_row, uuid.UUID(held.pending_row_id)
        )
        if not landed:
            return f"the failed-roll owner row was not written: {detail}"
        self._state.write(
            held.model_copy(update={"pending_row": "", "pending_row_id": ""})
        )
        return ""

    def _deliver(self, text: str, now: datetime) -> str:
        """Send what the post policy says to post; a suppressed message is handled."""
        decision = decide_with_state_file(
            self._policy_source, self._gate_state_file, text, now=now
        )
        if decision is None:
            return self._send(text)
        if decision.action in (EnumPostAction.SUPPRESS, EnumPostAction.TICKET):
            return ""
        return self._send(decision.text)

    def _raise(
        self,
        held: ModelFailedRollAlarm,
        cause: str,
        text: str,
        now: datetime,
        *,
        namespace: str,
    ) -> ModelFailedRollAlarmResult:
        opened_at = held.opened_at or now
        held = held.model_copy(update={"opened_at": opened_at, "text": text})
        problem = self._deliver(self._owned_text(text, namespace, opened_at), now)
        if problem:
            # The gate recorded a post that never went out; forget it so the retry is not a duplicate.
            self._gate_state_file.unlink(missing_ok=True)
            self._state.write(
                held.model_copy(update={"unsent_cause": cause, "unsent_text": text})
            )
            return ModelFailedRollAlarmResult(
                problem=f"the failed-roll alarm was not sent: {problem}"
            )
        self._state.write(
            held.model_copy(
                update={
                    "raised": (*held.raised, cause),
                    "raised_at": held.raised_at or now,
                    "posted_at": now,
                    "unsent_cause": None,
                    "unsent_text": "",
                }
            )
        )
        return ModelFailedRollAlarmResult()

    def _resolve(
        self, row: ModelRolloutStatusRow, held: ModelFailedRollAlarm, now: datetime
    ) -> ModelFailedRollAlarmResult:
        if held.raised and held.raised_at is not None:
            since = held.raised_at.strftime("%Y-%m-%dT%H:%M:%SZ")
            # One message says the fault ended (OMN-26619); unsent, the state stays and the next rolled run says it.
            problem = self._deliver(
                f"Lab rollout recovered in namespace {row.namespace}: rolled {row.from_tag} -> {row.to_tag};"
                f" the failed-roll alarm raised since {since} has ended",
                now,
            )
            if problem:
                return ModelFailedRollAlarmResult(
                    problem=f"the failed-roll recovery message was not sent: {problem}"
                )
            try:
                self._status.write(
                    row.model_copy(
                        update={
                            "verdict": EnumRolloutVerdict.ALARM_RESOLVED,
                            "at": now,
                            "detail": (
                                f"failed-roll alarm resolved: rolled {row.from_tag} -> {row.to_tag};"
                                f" {len(held.raised)} cause(s) raised since {since}"
                            ),
                        }
                    )
                )
            except Exception as exc:
                return ModelFailedRollAlarmResult(
                    problem=f"the alarm resolved row was not written: {type(exc).__name__}"
                )
        self._state.write(None)
        self._gate_state_file.unlink(missing_ok=True)
        return ModelFailedRollAlarmResult()


__all__: list[str] = ["HandlerFailedRollAlarm", "alarm_text", "cause_key"]
