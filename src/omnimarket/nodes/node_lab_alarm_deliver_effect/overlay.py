# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_lab_alarm_deliver_effect: every destination, window and cell of the delivery (OMN-23906).

Found at ``<root>/node_lab_alarm_deliver_effect/overlay.yaml`` under a root named in
``ONEX_SKILL_OVERLAY_ROOTS``. The package ships ``overlay.example.yaml`` (the in-memory backend,
synthetic values). Nothing here has a default: an absent key refuses the load and names it.
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import resources
from typing import Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from omnimarket.handlers.node_overlay_reader import (
    DECLARED_STORE,
    NodeOverlayNotFoundError,
    OverlayStoreChoice,
    load_structured_overlay,
)
from omnimarket.models.alarm_post_policy import ModelAlarmPostPolicy
from omnimarket.models.lab_alarm_delivery import PLACEMENT_OUTAGE_CONDITION

NODE_NAME = "node_lab_alarm_deliver_effect"
#: The settings store's record of the fallback route alone, so a set of it needs none of the node's other keys.
FALLBACK_RECORD = "node_lab_alarm_deliver_fallback"


class ModelChannelSettings(BaseModel):
    """The alert channel the alarm is posted to, through the alert-channel library's alarm function."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The shell library that defines ``alert_channel_alarm``; it resolves the channel and the credentials itself.
    library_path: str = Field(min_length=1)
    #: The category ``alert_channel_alarm`` is called with.
    category: str = Field(min_length=1)
    timeout_seconds: float = Field(gt=0)
    #: ``{condition}``, ``{subject}`` and ``{detail}`` are filled in.
    message_template: str = Field(min_length=1)

    @field_validator("message_template")
    @classmethod
    def _placeholders(cls, value: str) -> str:
        for name in ("{condition}", "{subject}", "{detail}"):
            if name not in value:
                raise ValueError(f"the message template names no {name}")
        return value


class ModelLedgerSettings(BaseModel):
    """The FRICTION row a raised alarm appends to the rolling ledger."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The bus lane the ledger host's append is reached over (the ledger write path, not a file).
    bus_lane: str = Field(min_length=1)
    #: The registry root the bus opener resolves the lane's stored login under.
    workspace_root: str = Field(min_length=1)
    lane: str = Field(min_length=1)
    actor: str = Field(min_length=1)
    friction_class: str = Field(min_length=1)
    #: The ticket the friction guard demands as ``existing=``.
    ticket: str = Field(pattern=r"^OMN-\d+$")
    #: The cost cell: a friction row must carry a figure.
    cost: str = Field(min_length=1)
    #: The uuid namespace the per-episode request id is derived in.
    request_namespace: str = Field(min_length=1)
    timeout_seconds: float = Field(gt=0)
    #: Longest evidence quoted in the row.
    evidence_limit: int = Field(ge=1)
    #: A subject that clears and re-raises inside this many minutes appends no second row.
    dedupe_window_minutes: int = Field(ge=1)
    #: The reader name the work ledger reader node's overlay lists in ``moved_readers``; the runtime backend reads
    #: the window's FRICTION rows under it before every append. Empty turns the ledger-side check off.
    dedupe_reader: str = "lab-alarm-deliver"


class ModelOwnerRoute(BaseModel):
    """The owner one alarm condition's episode is routed to: one push notice and one MSG row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The lane the MSG row is addressed to.
    lane: str = Field(min_length=1)
    #: The ticket the MSG row carries in its ``ticket=`` cell.
    ticket: str = Field(pattern=r"^OMN-\d+$")
    #: The category the push notice is posted under.
    push_category: str = Field(min_length=1)
    #: ``{condition}``, ``{subject}``, ``{detail}`` and ``{evidence}`` are filled in.
    push_template: str = Field(min_length=1)
    #: The MSG row's free text; the same placeholders are filled in.
    text_template: str = Field(min_length=1)

    @field_validator("push_template", "text_template")
    @classmethod
    def _placeholders(cls, value: str) -> str:
        for name in ("{condition}", "{subject}", "{detail}", "{evidence}"):
            if name not in value:
                raise ValueError(f"the template names no {name}")
        return value


class ModelFallbackRoute(BaseModel):
    """The second path of an alarm the channel did not take: one MSG row on the ledger, to a declared lane (OMN-28167)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The lane the MSG row is addressed to.
    lane: str = Field(min_length=1)
    #: The ticket the MSG row carries in its ``ticket=`` cell.
    ticket: str = Field(pattern=r"^OMN-\d+$")
    #: The MSG row's free text: ``{condition}``, ``{subject}``, ``{detail}`` and ``{failure}`` are filled in.
    text_template: str = Field(min_length=1)

    @field_validator("text_template")
    @classmethod
    def _placeholders(cls, value: str) -> str:
        for name in ("{condition}", "{subject}", "{detail}", "{failure}"):
            if name not in value:
                raise ValueError(f"the fallback template names no {name}")
        return value


class ModelDeliveryFallbackSettings(BaseModel):
    """The settings store's record ``node_lab_alarm_deliver_fallback``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fallback_route: ModelFallbackRoute | None = None


class ModelResponderOwners(BaseModel):
    """The contract's ``config.responder_owners``: conditions whose owner the alarm owner responder answers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    conditions: tuple[str, ...]
    #: The two bounds of the responder's policy.
    owner_required_after_hours: float = Field(gt=0)
    redispatch_after_hours: float = Field(gt=0)


class ModelPlacementOutageSettings(BaseModel):
    """The bounds of the lab-wide placement outage and the lane start it triggers (OMN-27317)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: No successful placement inside this many seconds is one half of the outage.
    placement_outage_window_seconds: int = Field(ge=1)
    #: One error class refused at least this many times inside the window is the other half.
    placement_outage_min_refusals: int = Field(ge=1)
    #: The argv that starts the five whys lane, run without a shell; it returns once the lane is started.
    #: ``{lane}``, ``{ticket}`` and ``{brief_path}`` are filled in.
    five_whys_command: tuple[str, ...] = Field(min_length=1)
    five_whys_ticket: str = Field(pattern=r"^OMN-\d+$")
    five_whys_lane_prefix: str = Field(min_length=1)
    #: The lane's brief; ``{subject}`` and ``{detail}`` are filled in.
    five_whys_brief_template: str = Field(min_length=1)
    five_whys_timeout_seconds: float = Field(gt=0)

    @field_validator("five_whys_brief_template")
    @classmethod
    def _brief_placeholders(cls, value: str) -> str:
        for name in ("{subject}", "{detail}"):
            if name not in value:
                raise ValueError(f"the brief template names no {name}")
        return value


class ModelDeliveryProbeSettings(BaseModel):
    """Where the delivery probe reaches the running member (OMN-26619)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The bus lane the running delivery member reads its command topic on.
    bus_lane: str = Field(min_length=1)
    #: The time the completed event of the test alarm has to arrive in.
    timeout_seconds: float = Field(gt=0)


class ModelDeliveryOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``inmemory`` records instead of posting; ``runtime`` posts to the channel and appends over the bus.
    backend: Literal["inmemory", "runtime"]
    channel: ModelChannelSettings
    ledger: ModelLedgerSettings
    #: Per-condition routes to an owner: one push notice and one MSG row addressed to the owner lane.
    #: Absent means no condition is routed, so an overlay written before the key existed still loads.
    owner_routes: dict[str, ModelOwnerRoute] = Field(default_factory=dict)
    #: Where an alarm goes when the channel does not take its post (no destination, or a refusal): one MSG row per
    #: episode under the ledger's dedupe window. The run still fails. Absent, the failure says there is no fallback.
    #: A build older than the key refuses a document that carries it, as with ``repeat_interval_minutes``.
    fallback_route: ModelFallbackRoute | None = None
    #: An episode still in ALARM this many minutes after its last post is posted and routed to its owner again,
    #: naming how long it has been open. The value is the settings store's; absent means no episode repeats, so a
    #: document written before the key existed still loads. A build older than the key refuses a document that
    #: carries it, so it is written only after every reader of the document runs a build that knows it.
    repeat_interval_minutes: int | None = Field(default=None, ge=1)
    #: Where the episodes (active subjects, last ledger row, rows still to write) are kept between ticks.
    state_path: str = Field(min_length=1)
    #: The post policy (OMN-24562): which messages post, once per condition, reminded and resolved. Absent means
    #: the channel is ungated, so an overlay written before the key existed still loads.
    post_policy: ModelAlarmPostPolicy | None = None
    #: Where the gate keeps its open episodes between runs; naming it turns the gate on. The policy is read from the
    #: settings store; ``post_policy`` above is only the bootstrap default for a store that holds none.
    post_policy_state_path: str = ""
    #: The lab-wide placement outage. Absent means a request carrying placement attempts is a failed run.
    placement_outage: ModelPlacementOutageSettings | None = None

    #: The delivery probe's bus and time. Absent means the probe refuses, naming this block. A build older than the key
    #: refuses a document that carries it, so it is written only after every reader runs a build that knows it.
    delivery_probe: ModelDeliveryProbeSettings | None = None

    @model_validator(mode="after")
    def _one_push_per_outage(self) -> ModelDeliveryOverlay:
        if self.placement_outage and PLACEMENT_OUTAGE_CONDITION in self.owner_routes:
            raise ValueError(
                f"{PLACEMENT_OUTAGE_CONDITION} takes no owner route: an owner route is a second push"
            )
        return self


def load_responder_owners() -> ModelResponderOwners:
    """The node contract's ``config.responder_owners``."""
    text = (
        resources.files(f"omnimarket.nodes.{NODE_NAME}") / "contract.yaml"
    ).read_text(encoding="utf-8")
    return ModelResponderOwners.model_validate(
        yaml.safe_load(text)["config"]["responder_owners"]
    )


def load_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    store: OverlayStoreChoice = DECLARED_STORE,
) -> ModelDeliveryOverlay:
    """The node's settings, with the fallback route of its own store record laid over them.

    A store that does not answer for either record refuses; a route the record holds wins over the document's.
    """
    overlay = load_structured_overlay(
        NODE_NAME, ModelDeliveryOverlay, environ, store=store
    )
    try:
        fallback = load_structured_overlay(
            FALLBACK_RECORD, ModelDeliveryFallbackSettings, environ, store=store
        )
    except NodeOverlayNotFoundError:
        return overlay
    if fallback.fallback_route is None:
        return overlay
    return overlay.model_copy(update={"fallback_route": fallback.fallback_route})


__all__ = [
    "FALLBACK_RECORD",
    "NODE_NAME",
    "ModelChannelSettings",
    "ModelDeliveryFallbackSettings",
    "ModelDeliveryOverlay",
    "ModelDeliveryProbeSettings",
    "ModelFallbackRoute",
    "ModelLedgerSettings",
    "ModelOwnerRoute",
    "ModelPlacementOutageSettings",
    "ModelResponderOwners",
    "load_overlay",
    "load_responder_owners",
]
