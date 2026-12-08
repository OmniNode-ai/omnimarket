# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the fill finds its work: three declared live sources, in goal order.

The tick's overlay declares each source's location and age bound; no path is written in code. A source set to ``null``
is declared absent on this host (the declaration says so; the pass does not skip it silently). A source that is declared
and cannot be read refuses the pass. At least one source must be declared, so a pass never has nothing to read.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator


def _named_path(value: str) -> str:
    if not value or "\x00" in value or ".." in value.replace("\\", "/").split("/"):
        raise ValueError("path must be non-empty, hold no NUL and no '..' segment")
    return value


class ModelLabFillWorkSource(BaseModel):
    """A file source: where it is and how old (by its modification time) it may be."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    max_age_seconds: int = Field(ge=1)

    @model_validator(mode="after")
    def _path_stays_put(self) -> ModelLabFillWorkSource:
        _named_path(self.path)
        return self


class ModelLabFillWatcherSource(BaseModel):
    """The PR watcher's state file: where it is and the bounds of its two stamps (last tick and last full resync)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    max_tick_age_seconds: int = Field(ge=1)
    max_resync_age_seconds: int = Field(ge=1)

    @model_validator(mode="after")
    def _path_stays_put(self) -> ModelLabFillWatcherSource:
        _named_path(self.path)
        return self


class ModelLabFillIntegrationProjection(BaseModel):
    """The integration pass's published readings, read from the bus instead of the ledger file (a lab host holds no such file).

    ``overlay_id`` and ``file_env`` name the overlay that declares the projection's topic, bound and broker (the floor's own);
    ``projection_id`` names the projection in it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    overlay_id: str = Field(min_length=1)
    file_env: str = Field(min_length=1)
    projection_id: str = Field(min_length=1)
    group_prefix: str = Field(min_length=1)


class ModelLabFillPrStateProjection(BaseModel):
    """The PR state projection the watcher feeds, read over the projection API instead of the watcher's state file.

    The address is the node_pr_state_read_effect setting ``projection_api_url``; the topic is that node's contract.
    A row is written when a pull request changes, so a red row can be hours old and still current; the projection's freshness is
    its newest row: when even that was observed more than ``max_age_seconds`` ago, the watcher feeding it has stopped and the
    read is refused.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_age_seconds: int = Field(ge=1)


class ModelLabFillWorkSources(BaseModel):
    """The sources in goal order: NOT RUNNING lines, red goal pull requests, open goal tickets.

    The first two each come from a file of the operator's Mac (``integration_ledger``, ``pr_watcher``) or from the bus
    (``integration_projection``, ``pr_state_projection``); a kind declared both ways is refused.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    integration_ledger: ModelLabFillWorkSource | None
    pr_watcher: ModelLabFillWatcherSource | None
    goal_tickets: ModelLabFillWorkSource | None
    integration_projection: ModelLabFillIntegrationProjection | None = None
    pr_state_projection: ModelLabFillPrStateProjection | None = None

    @model_validator(mode="after")
    def _one_is_declared(self) -> ModelLabFillWorkSources:
        if not (
            self.integration_ledger
            or self.pr_watcher
            or self.goal_tickets
            or self.integration_projection
            or self.pr_state_projection
        ):
            raise ValueError("work_sources must declare at least one source")
        if self.integration_ledger and self.integration_projection:
            raise ValueError(
                "integration work is declared twice: integration_ledger and integration_projection"
            )
        if self.pr_watcher and self.pr_state_projection:
            raise ValueError(
                "red pull requests are declared twice: pr_watcher and pr_state_projection"
            )
        return self


__all__ = [
    "ModelLabFillIntegrationProjection",
    "ModelLabFillPrStateProjection",
    "ModelLabFillWatcherSource",
    "ModelLabFillWorkSource",
    "ModelLabFillWorkSources",
]
