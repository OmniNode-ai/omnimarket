# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A write to the settings store: the record a set sends, its audit row, the store's reply and the provenance it keeps.

A set is a whole record of the overlay built on one revision of the store (``based_on_revision``), carrying the path an
operator set (``operator_paths``) and the audit row of the set. The store applies it only when that revision is the
current one, in one transaction with its provenance and its audit row, and answers with the write id it was sent under.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from omnimarket.models.overlay_store.model_overlay_store import (
    ModelOverlayStoreRecord,
    OverlayId,
)

_LAB_HOSTS_OVERLAY_ID = "lab_hosts"
_LAB_HOST_REQUIRED_FIELDS = ("name", "target")


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EnumOverlayValueSource(StrEnum):
    """Where the value at a path came from. A path with no entry holds the default of the record's ``source_ref``."""

    OPERATOR = "operator"
    # An operator removed the value: the path holds the default of the next load again (OMN-26495).
    REMOVED = "removed"


class EnumOverlayWriteOutcome(StrEnum):
    COMMITTED = "committed"
    CONFLICT = "conflict"


class ModelOverlaySettingAudit(_Frozen):
    """Only declared settings are settable, and a declared setting holds no secret, so the values ride in the row:
    the previous value is what a restore sets back."""

    overlay_id: OverlayId
    key: str
    setting_path: str
    actor: str
    previous_present: bool
    previous_value: JsonValue
    new_value: JsonValue
    document_digest: str
    set_at: datetime
    # True: the set deleted the value. Left out of the row when false, so a set reads as it did before (OMN-26495).
    removed: bool = Field(default=False, exclude_if=lambda removed: not removed)


class ModelOverlayStoreWrite(ModelOverlayStoreRecord):
    """A load (no write id) or a set (a write id, the revision it was built on and its audit row)."""

    write_id: str | None = Field(default=None, min_length=1)
    based_on_revision: int | None = Field(default=None, ge=0)
    audit: ModelOverlaySettingAudit | None = None
    # The paths a removal deletes: the store drops their operator marks. Left out of the write when there are none, and
    # a store that does not know the field refuses a removal instead of keeping the mark (OMN-26495).
    removed_paths: tuple[str, ...] = Field(
        default=(), exclude_if=lambda paths: not paths
    )

    @model_validator(mode="after")
    def _a_removal_is_a_set(self) -> ModelOverlayStoreWrite:
        removed = self.audit is not None and self.audit.removed
        if bool(self.removed_paths) is not removed:
            raise ValueError(
                f"overlay {self.overlay_id}: removed paths and a removal audit row go together"
            )
        return self

    @model_validator(mode="after")
    def _a_lab_host_table_has_whole_rows(self) -> ModelOverlayStoreWrite:
        """The lab host table is refused, before the store holds it, when a row has no name or no target (OMN-27078).

        The 00:52Z projection of 2026-12-11 stored two retired hosts as rows of a name and a cap and every reader failed on
        the missing target. A removed host is dropped from the table, never written as a half row.
        """
        if self.overlay_id != _LAB_HOSTS_OVERLAY_ID:
            return self
        hosts = self.document.get("hosts")
        if hosts is None:
            return self
        if not isinstance(hosts, list):
            raise ValueError(f"overlay {self.overlay_id}: hosts is not a list")
        for position, row in enumerate(hosts):
            if not isinstance(row, dict):
                raise ValueError(
                    f"overlay {self.overlay_id}: hosts[{position}] is not a mapping"
                )
            name = row.get("name")
            label = name if isinstance(name, str) and name else f"[{position}]"
            for field in _LAB_HOST_REQUIRED_FIELDS:
                value = row.get(field)
                if not isinstance(value, str) or not value:
                    raise ValueError(
                        f"overlay {self.overlay_id}: host {label} has no {field}; "
                        "a removed host is dropped from the table, never written as a stub"
                    )
        return self

    @model_validator(mode="after")
    def _a_set_is_whole(self) -> ModelOverlayStoreWrite:
        # A load may name operator paths: the ones a loader's refresh kept (OMN-26495). A set names them with its audit row.
        if self.audit is None:
            return self
        if self.write_id is None:
            raise ValueError(
                f"overlay {self.overlay_id}: an audit row without a write id"
            )
        if self.based_on_revision is None:
            raise ValueError(
                f"overlay {self.overlay_id}: an audit row without the revision it was built on"
            )
        if self.audit.overlay_id != self.overlay_id:
            raise ValueError(
                f"overlay {self.overlay_id}: the audit row names overlay {self.audit.overlay_id}"
            )
        return self


class ModelOverlayWriteReply(_Frozen):
    """The store's answer to one write: committed at ``revision``, or a conflict with the revision the store holds.

    ``replayed`` is true when the write id had been applied before: the answer repeats the first one and nothing was
    written again."""

    write_id: str | None = None
    overlay_id: OverlayId
    outcome: EnumOverlayWriteOutcome
    revision: int = Field(ge=0)
    replayed: bool = False


class ModelOverlayPathProvenance(_Frozen):
    """Who set the value at one path, in which revision, under which write id."""

    source: EnumOverlayValueSource
    actor: str
    revision: int = Field(ge=1)
    write_id: str


__all__ = [
    "EnumOverlayValueSource",
    "EnumOverlayWriteOutcome",
    "ModelOverlayPathProvenance",
    "ModelOverlaySettingAudit",
    "ModelOverlayStoreWrite",
    "ModelOverlayWriteReply",
]
