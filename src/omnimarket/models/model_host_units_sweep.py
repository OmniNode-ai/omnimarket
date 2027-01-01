# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed facts of the host reconcile's registry unit comparison (OMN-28581)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

HostUnitState = Literal[
    "in_sync", "differs", "not_installed", "not_applicable", "unread"
]


class ModelHostUnitsPolicy(BaseModel):
    """The ``host_units_reconcile`` block of the registry units contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sweeping_role: str
    report_to: str
    excluded_roles: tuple[str, ...]
    installable_kinds: tuple[str, ...]
    ssh_connect_timeout_s: int = Field(gt=0)
    read_timeout_s: int = Field(gt=0)
    install_timeout_s: int = Field(gt=0)
    remote_path_prefix: str
    carries_other_work: dict[str, tuple[str, ...]]
    external_installers: tuple[str, ...] = ()

    @property
    def protected(self) -> frozenset[str]:
        """Every unit the reconcile only ever reports."""
        named = [n for names in self.carries_other_work.values() for n in names]
        return frozenset([*named, *self.external_installers])


class ModelHostUnitsRow(BaseModel):
    """The cells of one host table row that an install reads."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    name: str
    target: str = ""
    clones: tuple[dict[str, str], ...] = ()
    ledger_path: str | None = None


class ModelHostUnitsRowTable(BaseModel):
    """The one-row host table an installer reads on the host the sweeper gave the row to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: tuple[ModelHostUnitsRow, ...]


class ModelHostUnitsTarget(BaseModel):
    """One host the sweep reads: its row name, the names it knows itself by, and its ssh argv routes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    names: tuple[str, ...]
    routes: tuple[tuple[str, ...], ...]
    # The row of the sweeper's one snapshot of the host table that the host is given, as JSON; '' gives none.
    declared_row: str = ""

    @field_validator("declared_row", mode="before")
    @classmethod
    def _only_what_an_install_reads(cls, value: object) -> object:
        """A table row is kept as the cells an install reads, so no other cell reaches a command line."""
        if isinstance(value, BaseModel):
            return value.model_dump_json(
                include={"name", "target", "clones", "ledger_path"}
            )
        return value


class ModelHostUnitRow(BaseModel):
    """One contract unit as read on one host; ``installable`` says a stale one may be installed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: str
    state: HostUnitState
    detail: str = ""
    installable: bool = False
    # Inputs the host table and the installed unit file both hold with different values; names only.
    input_differences: tuple[str, ...] = ()


class ModelHostUnitsRead(BaseModel):
    """What one host answered: the digest of its registry units contract and a row per unit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contract_digest: str
    rows: tuple[ModelHostUnitRow, ...]


class ModelHostUnitFailure(BaseModel):
    """One install that failed, with the revision that was being installed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: str
    revision: str = ""


class ModelHostUnitsReport(BaseModel):
    """One host's comparison after the pass. ``compared`` counts contract units the host answered for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str
    declared: int
    compared: int
    differs: tuple[str, ...] = ()
    installed: tuple[str, ...] = ()
    install_failed: tuple[str, ...] = ()
    reported_only: tuple[str, ...] = ()
    unread: tuple[str, ...] = ()
    unread_reason: str = ""
    missing: tuple[str, ...] = ()
    # ``in_reach``, ``not_in_reach`` or why the reach record could not be used.
    reach: str = "in_reach"
    # ``unit:input_missing: name`` for each unit left unread for want of an input.
    unread_details: tuple[str, ...] = ()
    # ``unit:field(lab_hosts_table!=installed_unit_file)``; never a value.
    input_differences: tuple[str, ...] = ()
    failures: tuple[ModelHostUnitFailure, ...] = ()

    @property
    def needs_report(self) -> bool:
        return bool(self.differs or self.unread or self.unread_reason)
