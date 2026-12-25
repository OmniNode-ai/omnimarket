# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the onex TUI pages show as measured numbers (OMN-26620 AC26).

``None``, or an empty tuple, means not measured.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ModelTuiModelUse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    tasks: int
    measured_tasks: int | None = None
    tokens: int | None = None
    spent_usd: Decimal | None = None
    saved_usd: Decimal | None = None

    @property
    def partially_measured(self) -> bool:
        return self.measured_tasks is not None and self.measured_tasks < self.tasks


class ModelTuiDay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    day: date
    tasks: int
    tokens: int | None = None
    spent_usd: Decimal | None = None
    saved_usd: Decimal | None = None
    by_model: tuple[ModelTuiModelUse, ...] = ()
    #: Why a cost is unmeasured (OMN-26620): runs with no known price, runs with
    #: no token count, and runs no stored row has totalled.
    unknown_spend: int = 0
    unknown_tokens: int = 0
    untotalled: int = 0


class ModelTuiTask(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    at: datetime | None
    title: str
    model: str
    ok: bool
    cost_usd: Decimal | None = None
    returned_to_claude: bool = False
    saved_usd: Decimal | None = None


class ModelTuiModelTest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tested_at: datetime | None = None
    duration_ms: int | None = None
    #: The base URL of the server it ran on, when the record names one.
    server: str | None = None


class ModelTuiUsage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Model ids in the order delegation tries them; empty when not read.
    order: tuple[str, ...] = ()
    #: The same routes as (key provider or "", model id, endpoint), so two
    #: servers or providers with one model id stay apart (OMN-26620 AC73).
    routes: tuple[tuple[str, str, str], ...] = ()
    days: tuple[ModelTuiDay, ...] = ()
    recent: tuple[ModelTuiTask, ...] = ()
    handled_today: int | None = None
    kept_today: int | None = None
    #: OMN-26620 AC143: today's tasks that failed and did not go back to Claude.
    failed_today: int | None = None
    #: Of the kept ones, those that ended before any model was asked.
    unsent_today: int = 0
    #: OMN-26620 A23 item 33: a read that really failed (a broken store), told
    #: apart from nothing recorded yet, which is not an error.
    unreadable: bool = False
    dashboard_since: datetime | None = None
    tested_at: dict[str, datetime] = Field(default_factory=dict)
    tests: dict[str, ModelTuiModelTest] = Field(default_factory=dict)

    @property
    def tasks_today(self) -> int | None:
        """Today's tasks that a model was asked, failed ones too (OMN-26620 AC188)."""
        if self.handled_today is None or self.kept_today is None:
            return None
        failed = self.failed_today or 0
        return self.handled_today + self.kept_today + failed - self.unsent_today

    def test_of(
        self, provider: str, model: str, server: str | None
    ) -> ModelTuiModelTest | None:
        """A model's own last test. Two servers can run a model of the same name, so
        one that runs on a server is never given another's (OMN-26620 AC185)."""
        test = self.tests.get(f"{provider}\t{model}")
        if server is None:
            return test
        own = self.tests.get(f"{provider}\t{model}\t{server}")
        return own or (None if test and test.server else test)
