# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Frozen transport records for a pool read, independent of probe implementation."""

from pydantic import BaseModel, ConfigDict


class ModelLandingPlacementRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    probe: bool = True


class ModelLandingPlacementHost(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    target: str | None
    engines: frozenset[str]
    cap: int | None
    gh: bool
    penalty: float = 0.0
    engines_live: bool = False
    ledger_bus_lane: str | None = None
    ledger_bus_python: str | None = None
    tenant_id: str | None = None
    parity_clones: tuple[str, ...] = ()
    reserve: int | None = None
    codex: bool = False
    unit_cores: float | None = None
    max_cpu_c: float | None = None
    parity_python: str | None = None
    gh_absent: bool = False


class ModelLandingPlacementReading(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    host: ModelLandingPlacementHost
    cap: int
    lane_cap: int
    slots: int
    lane_slots: int
    verdict: str
    error: str | None = None
    admission_refusal: str | None = None
    lane_admission_refusal: str | None = None


class ModelLandingPlacementResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: tuple[ModelLandingPlacementHost, ...]
    readings: tuple[ModelLandingPlacementReading, ...] = ()
    source: str
