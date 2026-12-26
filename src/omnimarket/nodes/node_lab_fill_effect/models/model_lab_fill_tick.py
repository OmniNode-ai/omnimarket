# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of one lab-fill tick (OMN-17427).

A tick is the whole fill with no model in the loop: the headroom slots it is given,
the approved-work list, the ownership read, the launch of each lane through the
remote-lane runner. The result is the tick's event: what it dispatched, and for each
row that did not go, why.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.models.model_priority_rules import ModelRedCheckReading

from .model_lab_fill_effect import LANE_PATTERN, RUN_KEY_PATTERN
from .model_lab_fill_send_gate import DEFAULT_FACT_HOSTS, DEFAULT_FROZEN_REPOS

_FROZEN = ConfigDict(frozen=True, extra="forbid")
PriorityClass = Literal["mvp-landing", "process-fix", "other"]


class ModelLabFillTickHost(BaseModel):
    """One pool host and the lanes it can take now, from the headroom plan."""

    model_config = _FROZEN

    host: str = Field(min_length=1)
    free: int = Field(ge=0)


class ModelLabFillTickCloud(BaseModel):
    """The overlay's cloud placement switch (OMN-21881), read by the caller from its overlay.

    ``enabled`` is the one flag: off, no lane carries ``--placement auto``. ``lane_kinds``
    are the repo-only lane kinds the overlay offers to a cloud session; a row is eligible
    when its ``lane_kind`` is one of them and node_cloud_session_placement_effect's route
    action does not refuse it. ``placement_dir`` and ``account`` name the account state the
    credit is read from; either empty, the credit reads ``unmeasured``.
    """

    model_config = _FROZEN

    enabled: bool = False
    lane_kinds: tuple[str, ...] = ()
    excluded_repos: tuple[str, ...] = ()
    placement_dir: str = ""
    account: str = ""


class ModelLabFillTickRequest(BaseModel):
    """Fill the free slots of one fire from the approved-work list."""

    model_config = _FROZEN

    run_key: str = Field(pattern=RUN_KEY_PATTERN)
    fire_id: str = ""
    apply: bool = True
    hosts: tuple[ModelLabFillTickHost, ...]
    ledger_path: str
    approved_work_path: str
    brief_dir: str
    operator_id: str = ""
    parent: str = Field(pattern=LANE_PATTERN)
    parent_ticket: str = Field(pattern=r"^OMN-[0-9]+$")
    authority_ruling: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$")
    authority_lane: str = Field(pattern=LANE_PATTERN)
    landing_lane: str = Field(default="landing-controller", pattern=LANE_PATTERN)
    engine: Literal["sonnet", "codex"] = "sonnet"
    timeout_min: int = Field(default=60, ge=1, le=180)
    max_lanes: int = Field(default=12, ge=1, le=12)
    max_per_host: int = Field(default=12, ge=1, le=12)
    mvp_repos: tuple[str, ...] = ()
    process_repos: tuple[str, ...] = ()
    window_end_epoch_s: int | None = None
    # When the step that runs this pass is ended by its scheduler: no candidate is started unless a whole launch slice still
    # fits before it, so the pass ends itself and prints its result instead of being killed with none (OMN-19998).
    pass_end_epoch_s: int | None = None
    # The tick's memory between fires: the idle streak, the diagnose lane's last dispatch
    # and the parked candidates. Empty keeps no memory, so there is no alarm and no parking.
    state_path: str = ""
    # Ticks with free slots and nothing placed before the diagnose lane goes out.
    alarm_after: int = Field(default=2, ge=1)
    # Minutes after a diagnose dispatch in which another is deduplicated.
    diagnose_cooldown_min: int = Field(default=180, ge=1)
    # Brief-check refusals of one ticket before it is parked, and for how many hours.
    park_after: int = Field(default=2, ge=1)
    park_hours: int = Field(default=24, ge=1)
    # OMN-21881: the overlay's cloud placement switch; the default is off.
    cloud: ModelLabFillTickCloud = Field(default_factory=ModelLabFillTickCloud)
    # OMN-23277, the send gate: each host's reach (host -> hosts it reaches) and the hosts whose facts a brief may cite.
    # A host absent from host_reach reaches no other host, so an h200-bound brief is sent only where it is declared.
    host_reach: Mapping[str, tuple[str, ...]] = Field(default_factory=dict)
    fact_hosts: tuple[str, ...] = DEFAULT_FACT_HOSTS
    # OMN-27371: repo -> destination for repositories ruled no-new-work, read from the settings store by the overlay.
    frozen_repos: Mapping[str, str] = Field(
        default_factory=lambda: dict(DEFAULT_FROZEN_REPOS)
    )
    # OMN-19998, the select step's held tickets (ticket -> skip reason, ModelLabFillSelectResult.holds()): a row whose ticket
    # is held there is skipped with reason "selection:<reason>" and never launched.
    selection_holds: Mapping[str, str] = Field(default_factory=dict)
    # OMN-26624: what the caller read of the delegation check results (``read_red_checks``). A row whose goal or
    # acceptance check names a red declared check is placed before every other row; None: the caller read none.
    red_check_reading: ModelRedCheckReading | None = None

    @field_validator("ledger_path", "approved_work_path", "brief_dir")
    @classmethod
    def _path_stays_put(cls, value: str) -> str:
        """A path is named, never walked up out of its directory, and holds no NUL."""
        if not value or "\x00" in value or ".." in value.replace("\\", "/").split("/"):
            raise ValueError("path must be non-empty, hold no NUL and no '..' segment")
        return value

    @field_validator("state_path")
    @classmethod
    def _state_path_stays_put(cls, value: str) -> str:
        """The memory path is empty (no memory) or a named path with no NUL and no '..' segment."""
        if value and ("\x00" in value or ".." in value.replace("\\", "/").split("/")):
            raise ValueError("state_path must hold no NUL and no '..' segment")
        return value


class ModelLabFillTickDispatch(BaseModel):
    """A lane the tick launched, or would launch when ``apply`` is false."""

    model_config = _FROZEN

    lane: str
    ticket: str
    row_id: str
    host: str
    # The fill's own class, or the contract's red-check class for a row naming a red delegation check (OMN-26624).
    priority: str
    receipt: str = ""
    # ``auto`` when the lane went with --placement auto (OMN-21881); empty otherwise.
    placement: str = ""
    # Seconds from the first check of this candidate to the runner's answer.
    elapsed_s: int = 0


class ModelLabFillTickSkip(BaseModel):
    """A row the tick tried or considered and did not dispatch, with the reason."""

    model_config = _FROZEN

    ticket: str
    row_id: str
    reason: str
    detail: str = ""


class ModelLabFillTickWaiting(BaseModel):
    """A ticket the tick skipped on a remembered typed refusal: its reason kind and the state it waits on (OMN-27768)."""

    model_config = _FROZEN

    ticket: str
    row_id: str
    kind: Literal["merged-implementation", "stale-ack", "held-by-live-lane"]
    awaits: str
    # The node that closes a merged implementation out (the proof-close path); empty for the other kinds.
    routed_to: str = ""


class ModelLabFillTickRefusal(BaseModel):
    """A lane the tick made for a candidate or would have made, and did not place, with the reason."""

    model_config = _FROZEN

    lane: str
    ticket: str
    row_id: str
    host: str
    reason: str
    detail: str = ""
    # Seconds the candidate's checks took before it was refused; 0 for one never tried.
    elapsed_s: int = 0


class ModelLabFillTickAlarm(BaseModel):
    """Free slots went unplaced: how many ticks running, and what the tick did about it."""

    model_config = _FROZEN

    streak: int
    free_slots: int
    diagnose: Literal["none", "dispatched", "deduplicated", "refused"] = "none"
    diagnose_lane: str = ""
    diagnose_receipt: str = ""
    diagnose_detail: str = ""


def render_refusals(refusals: tuple[ModelLabFillTickRefusal, ...]) -> str:
    """``lane@host:reason`` per refusal, comma-joined, ledger separators made harmless; ``none`` when empty."""
    return (
        ",".join(
            re.sub(r"[|\n\r]", "/", f"{r.lane}@{r.host}:{r.reason}").strip()
            for r in refusals
        )
        or "none"
    )


class ModelLabFillTickResult(BaseModel):
    """The tick's event: what went where, what did not and why, what was never tried."""

    model_config = _FROZEN

    run_key: str
    fire_id: str = ""
    outcome: Literal[
        "dispatched",
        "planned",
        "nothing-dispatched",
        "no-headroom",
        "approved-work-unreadable",
    ]
    free_slots: int
    dispatched: tuple[ModelLabFillTickDispatch, ...] = ()
    skipped: tuple[ModelLabFillTickSkip, ...] = ()
    # OMN-27768: each ticket skipped on a remembered typed refusal, once, with its reason kind and the state it waits on.
    waiting: tuple[ModelLabFillTickWaiting, ...] = ()
    untried: tuple[str, ...] = ()
    stopped: str = ""
    detail: str = ""
    # Every lane made and not placed, with its reason; ``untried:<why>`` for the rest of a stopped tick.
    refusals: tuple[ModelLabFillTickRefusal, ...] = ()
    # Tickets parked by this tick after their second brief-check refusal.
    parked: tuple[str, ...] = ()
    alarm: ModelLabFillTickAlarm | None = None
    # Lanes of approved work the runner detached; a plan-only tick places none.
    placed: int = 0
    # The STATUS row's ``refusals=`` value: ``none`` only when every lane made was placed.
    refusals_cell: str = "none"
    # OMN-21881: one line - the cloud placement verdict and why, the age of the newest
    # host=cloud CLAIM in the ledger, and the cloud credit left (``unmeasured`` when unread).
    cloud_line: str = ""
    # OMN-26624: red declared checks that no approved-work row names, so no lane is placed on them; the tick cannot
    # make a row for them, and they are never dropped from the result.
    red_checks_unplaced: tuple[str, ...] = ()
    # ``RED-CHECK-UNREADABLE: ...`` when the check results could not be read: the checks are not read as green.
    red_check_report: str | None = None


__all__: list[str] = [
    "ModelLabFillTickAlarm",
    "ModelLabFillTickCloud",
    "ModelLabFillTickDispatch",
    "ModelLabFillTickHost",
    "ModelLabFillTickRefusal",
    "ModelLabFillTickRequest",
    "ModelLabFillTickResult",
    "ModelLabFillTickSkip",
    "ModelLabFillTickWaiting",
    "PriorityClass",
    "render_refusals",
]
