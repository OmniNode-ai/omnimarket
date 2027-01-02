# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's delivery (OMN-23906).

One request carries what one condition read in one run: its outcome and every subject that is alarming.
Delivery is edge-triggered: a subject is delivered when it ENTERS the alarm state, not again until its
condition reads OK (the alarm script's rule, read from scripts/lab_alarm.py ``select_new_alarms``).
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

#: The condition the delivery derives itself, from the placement attempts a request carries.
PLACEMENT_OUTAGE_CONDITION = "lab_wide_placement_outage"
#: The condition of the test alarm the delivery probe sends; its subject is the rolled image tag (OMN-26619).
PROBE_CONDITION = "lab_alarm_delivery_probe"


class EnumDeliveryCondition(StrEnum):
    """What the condition read. Only OK clears an episode; INDETERMINATE is not a recovery."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class EnumDeliveryStep(StrEnum):
    #: The channel or the ledger took it.
    DELIVERED = "delivered"
    #: The step was tried and failed; the ledger step is retried on the next request, the channel step is not.
    FAILED = "failed"
    #: Dedupe: the subject is already in an episode, or its ledger row was written inside the window.
    SUPPRESSED = "suppressed"
    #: The ledger already held the row (the ledger host deduplicates on the request id).
    DUPLICATE = "duplicate"
    #: The step was not run for this alarm (an episode that was already delivered).
    NOT_DUE = "not-due"


class EnumDeliveryOutcome(StrEnum):
    #: At least one step ran and none failed.
    DELIVERED = "delivered"
    #: Nothing new: every subject is in an episode already delivered, or the condition read OK/INDETERMINATE.
    NOTHING_NEW = "nothing-new"
    #: A channel or ledger step failed; the failure names which.
    FAILED = "failed"
    #: The request did not write (a probe): nothing was delivered and no state moved.
    SKIPPED = "skipped"


class ModelLabAlarm(BaseModel):
    """One subject that is in an alarm state."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The condition's name, as the run record carries it (``consumer_group_lag`` for the broker lag).
    condition: str = Field(min_length=1)
    subject: str = Field(min_length=1)
    #: What a reader can act on; a blank detail is a refused alarm.
    detail: str = Field(min_length=1)

    @property
    def key(self) -> str:
        """One alarm per subject per condition: the identity the edge-triggering keys on."""
        return f"{self.condition}:{self.subject}"


class ModelPlacementAttempt(BaseModel):
    """One attempt to place work on a lab host: placed, or refused under an error class."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    at: AwareDatetime
    host: str = Field(min_length=1)
    placed: bool
    #: The refusal or error class; required on a refusal.
    error_class: str = ""

    @model_validator(mode="after")
    def _refusal_names_its_class(self) -> ModelPlacementAttempt:
        if not self.placed and not self.error_class.strip():
            raise ValueError("a refused placement names its error class")
        return self


class ModelLabAlarmDeliveryRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    condition: str = Field(min_length=1)
    outcome: EnumDeliveryCondition
    #: Every subject alarming now; each must be of ``condition``.
    alarms: tuple[ModelLabAlarm, ...] = ()
    #: The condition's own reading, quoted in the ledger row.
    evidence: str = ""
    #: When set on an OK request, send this notice once before clearing the active episodes.
    recovery_detail: str = ""
    #: Subjects whose episodes this run ends, for a condition whose subjects clear one at a time (OMN-23242).
    cleared_subjects: tuple[str, ...] = ()
    #: Subject prefixes the run read in full: an open episode under one ends when its subject neither alarms nor is
    #: held, so a subject that no longer exists ends too (OMN-28033).
    cleared_scopes: tuple[str, ...] = ()
    #: Subjects under ``cleared_scopes`` the run could not judge; their episodes stay open.
    held_subjects: tuple[str, ...] = ()
    #: False delivers nothing and keeps nothing (a probe or a drill).
    write: bool = True
    #: The pool's recent placement attempts, for ``lab_wide_placement_outage`` only. The delivery derives the
    #: outcome and the one alarm from them, so such a request states INDETERMINATE and carries no alarms.
    placement_attempts: tuple[ModelPlacementAttempt, ...] = ()

    @model_validator(mode="after")
    def _shape(self) -> ModelLabAlarmDeliveryRequest:
        if any(a.condition != self.condition for a in self.alarms):
            raise ValueError(
                "an alarm belongs to a different condition than the request"
            )
        if self.recovery_detail and self.outcome is not EnumDeliveryCondition.OK:
            raise ValueError("a recovery notice requires an OK outcome")
        if self.alarms and self.outcome is not EnumDeliveryCondition.ALARM:
            raise ValueError("alarms are carried only by an ALARM outcome")
        if set(self.cleared_subjects) & {a.subject for a in self.alarms}:
            raise ValueError("a subject is both alarming and cleared")
        if self.placement_attempts and (
            self.condition != PLACEMENT_OUTAGE_CONDITION
            or self.outcome is not EnumDeliveryCondition.INDETERMINATE
        ):
            raise ValueError(
                "placement attempts are carried only by an INDETERMINATE "
                f"{PLACEMENT_OUTAGE_CONDITION} request"
            )
        return self


class ModelAlarmDelivery(BaseModel):
    """What happened to one subject."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    channel: EnumDeliveryStep
    #: The channel message reference (a Slack message timestamp) when the channel took it.
    channel_ref: str = ""
    ledger: EnumDeliveryStep
    #: The ledger request id the row was appended under.
    ledger_request_id: str = ""
    #: The owner route's step (one push notice and one MSG row) when the condition has one; NOT_DUE otherwise.
    owner: EnumDeliveryStep = EnumDeliveryStep.NOT_DUE
    #: The owner MSG row's request id when the condition has an owner route.
    owner_request_id: str = ""
    #: The fallback MSG row of a post the channel did not take: NOT_DUE when the post landed or no fallback is declared.
    fallback: EnumDeliveryStep = EnumDeliveryStep.NOT_DUE
    #: The fallback MSG row's request id.
    fallback_request_id: str = ""
    #: The five whys lane start of a placement outage episode; NOT_DUE for every other condition.
    five_whys: EnumDeliveryStep = EnumDeliveryStep.NOT_DUE
    #: How often a counted condition's open episode has been raised; zero for every other condition.
    occurrences: int = 0
    failure: str = ""

    def line(self) -> str:
        """The subject's line in a run log: both steps and, when one was refused, why, on one line."""
        steps = f"{self.key} channel={self.channel.value} ledger={self.ledger.value}"
        if self.fallback is not EnumDeliveryStep.NOT_DUE:
            steps = f"{steps} fallback={self.fallback.value}"
        refusal = " ".join(self.failure.split())
        return f"{steps} failure={refusal}" if refusal else steps


class ModelLabAlarmDeliveryResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    condition: str
    outcome: EnumDeliveryOutcome
    deliveries: tuple[ModelAlarmDelivery, ...]
    #: Episode keys the condition's OK ended.
    cleared: tuple[str, ...]
    #: Ledger rows an earlier request could not write that this one retried.
    retried: tuple[str, ...]
    state_kept: bool
    failure: str = ""


class EnumProbeStep(StrEnum):
    """The step a refused delivery probe failed at."""

    #: The probe's own bus or time is not declared, or its ports could not be built; nothing was sent.
    SETTINGS = "settings"
    #: The request could not be put on the command topic.
    REQUEST = "request"
    #: No completed event of this request came back inside the declared time.
    COMPLETED = "completed"
    CHANNEL = "channel"
    LEDGER = "ledger"


class ModelDeliveryProbeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: The image tag the roll just put on the member; the subject of the test alarm.
    image_tag: str = Field(min_length=1)


class ModelDeliveryProbeResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    image_tag: str
    refused: bool
    failed_step: EnumProbeStep | None = None
    reason: str = ""
    #: What the completed event read for the two steps; None when no event carried them.
    channel: EnumDeliveryStep | None = None
    ledger: EnumDeliveryStep | None = None
    channel_ref: str = ""
    #: A post or an episode the probe could not remove; it does not refuse a delivery that arrived.
    cleanup_failure: str = ""


__all__ = [
    "PLACEMENT_OUTAGE_CONDITION",
    "PROBE_CONDITION",
    "EnumDeliveryCondition",
    "EnumDeliveryOutcome",
    "EnumDeliveryStep",
    "EnumProbeStep",
    "ModelAlarmDelivery",
    "ModelDeliveryProbeRequest",
    "ModelDeliveryProbeResult",
    "ModelLabAlarm",
    "ModelLabAlarmDeliveryRequest",
    "ModelLabAlarmDeliveryResult",
    "ModelPlacementAttempt",
]
