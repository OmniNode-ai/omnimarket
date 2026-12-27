# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""In-memory defaults of the landing watcher facts node's ports (OMN-23507)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from omnimarket.models.goal_scope_admission import (
    ModelGoalCandidate,
    ModelGoalScopeAdmissionRequest,
    ModelGoalScopeAdmissionResult,
)
from omnimarket.models.landing_decision import ModelLandingFacts


class InMemoryWatcherStateSource:
    """A watcher state, as given."""

    def __init__(self, state: object) -> None:
        self._state = state

    def read_state(self) -> object:
        return self._state


class InMemoryLandingFactsSink:
    """Keeps every facts it is given."""

    def __init__(self) -> None:
        self.written: list[ModelLandingFacts] = []

    def write(self, facts: ModelLandingFacts) -> str:
        self.written.append(facts)
        return "memory"

    def standing(self) -> tuple[str, datetime] | None:
        return ("memory", self.written[-1].observed_at) if self.written else None


class InMemoryWatcherFactsPublisher:
    """Records the events it is given, with their topic."""

    def __init__(self) -> None:
        self.published: list[tuple[str, BaseModel]] = []

    def publish(self, topic: str, event: BaseModel) -> None:
        self.published.append((topic, event))


class GoalRuleOff:
    """The in-memory default: the goal rule is switched off on purpose, so nothing is kept out.

    No program builds it. A live source that finds no rule answers ModelGoalRuleNotLoaded.
    """

    def declared_write_logins(self) -> frozenset[str]:
        return frozenset()

    def admission_request(
        self, candidates: dict[str, ModelGoalCandidate]
    ) -> ModelGoalScopeAdmissionRequest | None:
        return None

    def admit(
        self, request: ModelGoalScopeAdmissionRequest
    ) -> ModelGoalScopeAdmissionResult:
        return ModelGoalScopeAdmissionResult()


__all__: list[str] = [
    "GoalRuleOff",
    "InMemoryLandingFactsSink",
    "InMemoryWatcherFactsPublisher",
    "InMemoryWatcherStateSource",
]
