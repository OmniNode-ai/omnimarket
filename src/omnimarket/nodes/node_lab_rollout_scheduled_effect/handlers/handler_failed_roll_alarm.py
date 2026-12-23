# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm of a failed or rolled-back scheduled lab roll (OMN-27589).

The first such run of a namespace raises one alarm through the shared alert channel and its post policy. The causes
raised are kept beside the hold state, so a cause is raised once until a roll succeeds, across restarts and across the
newer builds that fail the same way. The next rolled run writes one resolved STATUS row. An alarm the channel did not
take is kept and sent again on the next due run.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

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
    ) -> None:
        self._state = state
        self._send = send
        self._status = status
        self._gate_state_file = gate_state_file
        self._policy_source = policy_source or PostPolicySource(None)

    def handle(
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
            return self._raise(held, cause, alarm_text(row), request.at)
        if held.unsent_cause is not None:
            return self._raise(held, held.unsent_cause, held.unsent_text, request.at)
        return ModelFailedRollAlarmResult()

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
        self, held: ModelFailedRollAlarm, cause: str, text: str, now: datetime
    ) -> ModelFailedRollAlarmResult:
        problem = self._deliver(text, now)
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
            ModelFailedRollAlarm(
                raised=(*held.raised, cause), raised_at=held.raised_at or now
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
