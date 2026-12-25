# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the onex TUI pages show about the models, as last read (OMN-26620 AC26).

``None``, or an empty tuple, means not read.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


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
    dashboard_since: datetime | None = None
    tested_at: dict[str, datetime] = Field(default_factory=dict)
    tests: dict[str, ModelTuiModelTest] = Field(default_factory=dict)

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
