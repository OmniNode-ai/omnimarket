# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports of the landing watcher facts node (OMN-23507)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel

from omnimarket.models.goal_scope_admission import (
    ModelGoalCandidate,
    ModelGoalScopeAdmissionRequest,
    ModelGoalScopeAdmissionResult,
)
from omnimarket.models.landing_decision import ModelLandingFacts
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts import (
    ModelGoalRuleNotLoaded,
)

type StaleSummaryClassifier = Callable[
    [Mapping[str, object], str], Literal["rerun", "refresh", "refresh_first"] | None
]


@runtime_checkable
class ProtocolWatcherStateSource(Protocol):
    """The PR watcher's state, read once per pass."""

    def read_state(self) -> object: ...


@runtime_checkable
class ProtocolLandingFactsSink(Protocol):
    """Where the facts go; returns where they were written."""

    def write(self, facts: ModelLandingFacts) -> str: ...

    def standing(self) -> tuple[str, datetime] | None:
        """Where the facts in force are and when they were written; None when unread."""
        ...


@runtime_checkable
class ProtocolWatcherFactsPublisher(Protocol):
    """Publishes the written or failed event on its topic."""

    def publish(self, topic: str, event: BaseModel) -> None: ...


@runtime_checkable
class ProtocolGoalAdmissionSource(Protocol):
    """What the goal-scope rule needs, read by the caller of the one rule (OMN-28008)."""

    def declared_write_logins(self) -> frozenset[str]:
        """The write logins the settings store declares; empty when none or unreadable."""
        ...

    def admission_request(
        self, candidates: dict[str, ModelGoalCandidate]
    ) -> ModelGoalScopeAdmissionRequest | ModelGoalRuleNotLoaded | None:
        """The rule, scope and ticket facts for these candidates.

        ModelGoalRuleNotLoaded when neither rule nor scope was found, which holds every
        candidate. None only when the rule is switched off on purpose, which only the
        in-memory default says.
        """
        ...

    def admit(
        self, request: ModelGoalScopeAdmissionRequest
    ) -> ModelGoalScopeAdmissionResult:
        """The one goal-scope admission rule's answer."""
        ...


__all__: list[str] = [
    "ProtocolGoalAdmissionSource",
    "ProtocolLandingFactsSink",
    "ProtocolWatcherFactsPublisher",
    "ProtocolWatcherStateSource",
]
