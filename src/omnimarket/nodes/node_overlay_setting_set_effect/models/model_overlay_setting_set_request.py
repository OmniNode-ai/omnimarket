# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One command: set one declared key of one overlay in the store, and say who."""

from __future__ import annotations

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from omnimarket.models.overlay_store.model_overlay_store import OverlayId


class ModelOverlaySettingSetRequest(BaseModel):
    """The overlay, the declared key (a dotted key such as ``lanes.<lane>.lazy_start``), its new value and the actor who sets it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    overlay_id: OverlayId
    key: str = Field(min_length=1)
    value: JsonValue = None
    # True: delete the stored value instead of setting one; the request carries no value (OMN-26495).
    remove: bool = False
    actor: str = Field(min_length=1)
    # The revision the caller read its value from (``onex settings get --with-revision``). Set: the write is applied only on
    # that revision, and a store that has moved past it refuses the set instead of building it again on the newer record,
    # because the caller's value was computed from the older one (OMN-24028: a lane's set from a stale read dropped 82 roots).
    expected_revision: int | None = Field(default=None, ge=0)
    # The digest of the record the caller read, whole or its first eight or more characters. A revision number alone does not
    # say which store it was read from: two stores can both be at revision 2 with different documents (OMN-28013).
    expected_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{8,64}$")

    @model_validator(mode="after")
    def _a_value_or_a_removal(self) -> ModelOverlaySettingSetRequest:
        if self.remove is ("value" in self.model_fields_set):
            raise ValueError("a request names a value to set or removes it, not both")
        return self

    @field_validator("actor")
    @classmethod
    def _actor_is_named(cls, actor: str) -> str:
        if not actor.strip():
            raise ValueError("a set names its actor: the actor is blank")
        return actor.strip()


__all__ = ["ModelOverlaySettingSetRequest"]
