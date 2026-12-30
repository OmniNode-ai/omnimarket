# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed inputs and outputs of the landing pass workflow.

The workflow carries these models as JSON strings so its history holds exactly what was sent. Every step is a plain
command of a node; the command reads one ``ModelLandingPassStepInput`` on stdin and answers with one JSON line.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.superseded_run.model_superseded_run_sweep_shadow import (
    ModelSupersededRunSweepShadowRecord,
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EnumLandingPassActOutcome(StrEnum):
    """What the act step did with one action.

    ``acted``: the declared act command ran once and finished. ``already_acted``: a finished act for the same action
    was recorded, so nothing ran. ``unknown_after_crash``: an act for the same action was started and never recorded
    as finished (the worker died inside it), so nothing ran a second time and the pass names it. ``refused``: no act
    command is declared.
    """

    ACTED = "acted"
    ALREADY_ACTED = "already_acted"
    UNKNOWN_AFTER_CRASH = "unknown_after_crash"
    REFUSED = "refused"


class ModelLandingPassSteps(_Frozen):
    """The argument vector of each step; every one names a node command, never inline logic."""

    decide: tuple[str, ...] = Field(min_length=1)
    act: tuple[str, ...] = Field(min_length=1)
    # Empty: the pass runs no sweep shadow.
    sweep_shadow: tuple[str, ...] = ()
    # Empty: the pass starts no contract heal.
    contract_heal: tuple[str, ...] = ()


class ModelLandingPassPlan(_Frozen):
    """One pass's input: the steps, whether the pass acts, which action kinds it acts on, and the retry limit."""

    steps: ModelLandingPassSteps
    act_enabled: bool = False
    act_kinds: tuple[str, ...] = ("merge",)
    step_timeout_seconds: int = Field(default=600, gt=0)
    step_max_attempts: int = Field(default=3, gt=0, le=20)
    # Set with steps.sweep_shadow; unset, the shadow step takes step_timeout_seconds.
    sweep_shadow_timeout_seconds: int | None = Field(default=None, gt=0)
    sweep_shadow_max_attempts: int | None = Field(default=None, gt=0)


class ModelLandingPassAction(_Frozen):
    """One action of the pass's decision, as the bus tick node publishes it."""

    kind: str = Field(min_length=1)
    subject: str = Field(min_length=1)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.subject}"


class ModelLandingPassDecision(_Frozen):
    """The decide step: the bus tick's status and the actions it decided (none unless it completed)."""

    status: str = Field(min_length=1)
    actions: tuple[ModelLandingPassAction, ...] = ()
    detail: str = ""
    correlation_id: str = ""
    decided_at: str = ""
    # The controller tick's number, when this decision is a controller tick's receipt.
    tick: int | None = None


class ModelLandingPassStepInput(_Frozen):
    """What one step command reads on stdin."""

    step: str = Field(min_length=1)
    step_key: str = Field(min_length=1)
    workflow_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    action: ModelLandingPassAction | None = None
    tick: int | None = None


class ModelLandingPassActAnswer(_Frozen):
    """The act step's answer for one action."""

    kind: str
    subject: str
    outcome: EnumLandingPassActOutcome
    detail: str = ""


class ModelLandingPassResult(_Frozen):
    """One finished pass: its ids, whether it could act, the decision and what each act step did."""

    workflow_id: str
    run_id: str
    act_enabled: bool
    decision: ModelLandingPassDecision
    acted: tuple[ModelLandingPassActAnswer, ...] = ()
    sweep_shadow: ModelSupersededRunSweepShadowRecord | None = None
    # The contract heal step's answer line, or why it failed.
    contract_heal: str = ""


class ModelLandingPassAfterRequest(_Frozen):
    """The plan's steps that follow the decided tick, and the pass's step runner to run them with."""

    plan: ModelLandingPassPlan
    tick: int | None = None
    step_key_prefix: str = Field(min_length=1)
    step: Callable[..., Awaitable[str]]


class ModelLandingPassAfterResult(_Frozen):
    """What the after-tick steps answered."""

    sweep_shadow: ModelSupersededRunSweepShadowRecord | None = None
    contract_heal: str = ""


class ModelLandingPassStart(_Frozen):
    """A start request's answer: started, or refused because a pass with the same workflow id is running."""

    started: bool
    workflow_id: str
    run_id: str = ""
    detail: str = ""


class ModelLandingPassActGuardRequest(_Frozen):
    """The act guard's input: the action key and what the act record holds for it."""

    action_key: str = Field(min_length=1)
    intent_recorded: bool
    done_recorded: bool
    act_declared: bool = True


class ModelLandingPassActGuardDecision(_Frozen):
    """Whether the act command runs for this action, and the outcome to answer when it does not."""

    run: bool
    outcome: EnumLandingPassActOutcome | None = None
    detail: str = ""
