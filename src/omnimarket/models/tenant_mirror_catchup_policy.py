# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""When the write-time tenant resolver stops waiting for the registry mirror (OMN-22478, OMN-22629).

A record whose tenant row is missing is waited for until the row is there or until a
limit after the event's own time (a mint in flight when the event was produced,
OMN-18198). The limit is a settings store record; no contract or code holds a value.
Because the end is tied to the event's age, a burst from one missing tenant waits
once: the events behind the first are already that old when they are processed.

The age limit overlay setting, when set, replaces the stored limit. It is read here
rather than in the shared Settings model, which the canonical-file-shape ratchet keeps
from growing.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class SettingsTenantMirrorCatchup(BaseSettings):
    """The overlay-supplied age limit; unset means the stored catch-up limit."""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore", frozen=True)

    tenant_mirror_catchup_event_age_limit_seconds: float | None = Field(
        default=None,
        ge=0,
        description=(
            "An event produced longer ago than this many seconds is refused by "
            "the write-time tenant resolver without waiting for the mirror, and "
            "still dead-lettered with its cause. None means the settings store's "
            "catch-up limit. Zero waits for no event."
        ),
    )


@lru_cache(maxsize=1)
def get_catchup_settings() -> SettingsTenantMirrorCatchup:
    return SettingsTenantMirrorCatchup()


def utc_now() -> datetime:
    return datetime.now(UTC)


class ModelTenantMirrorCatchupLimit(BaseModel):
    """The settings store record: how long after its event time a record is waited for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    limit_seconds: float = Field(ge=0, allow_inf_nan=False)


class ModelEventAge(BaseModel):
    """One event's age against the catch-up limit, read when it is processed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_timestamp: datetime
    age_seconds: float
    limit_seconds: float

    @property
    def remaining_seconds(self) -> float:
        """How much longer the mirror may be waited for; zero or less means none."""
        return self.limit_seconds - self.age_seconds


def assess_event_age(
    event_timestamp: datetime, stored_limit_seconds: Callable[[], float]
) -> ModelEventAge:
    """The event's age; the store is read only when no overlay age limit is set."""
    configured = get_catchup_settings().tenant_mirror_catchup_event_age_limit_seconds
    limit = stored_limit_seconds() if configured is None else configured
    return ModelEventAge(
        event_timestamp=event_timestamp,
        age_seconds=(utc_now() - event_timestamp).total_seconds(),
        limit_seconds=limit,
    )


def catchup_refusal_message(
    event_age: ModelEventAge,
    tenant_identity: str,
    mirror_table: str,
    projection_node: str,
) -> str:
    """The dead-letter cause for a record whose tenant row never arrived."""
    waited = (
        "was waited for until then"
        if event_age.remaining_seconds > 0
        else "was not waited for"
    )
    return (
        f"OMN-22629: {mirror_table} holds no row for {tenant_identity!r}. The event "
        f"was produced at {event_age.event_timestamp.isoformat()} and was "
        f"{event_age.age_seconds:.0f}s old when processed; the wait ends "
        f"{event_age.limit_seconds:.0f}s after the event time, so it {waited}. "
        "Either nobody minted this tenant or "
        f"{projection_node} is not consuming onex.tenant.events; the mirror cannot "
        "tell which. No identity will be invented or defaulted for it."
    )
