# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Requests and results of the lab-fill planner (OMN-20668).

Result keys keep the camelCase names the lab-fill workflow reads today, so the
workflow and this node answer the same shape until the workflow is retired.
Optional keys are set only when the decision has them.
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from omnimarket.handlers.rules_lab_fill_closer import CLOSER_EXEMPT_KINDS, CLOSER_NODE
from omnimarket.models.lab_fill.model_lab_fill_closer import (
    ModelLabFillBuiltReport,
    ModelLabFillCloserRoute,
)
from omnimarket.models.model_lab_fill_work_unit import ModelLabFillWorkUnit

from .model_lab_fill_machinery import ModelLabFillMachineryPolicy
from .model_lab_fill_plan_config import (
    ModelLabFillHeadroomPolicy,
    ModelLabFillPlanConfig,
)
from .model_lab_fill_routing import (
    ModelLabFillRoutingDecision,
    ModelLabFillRoutingEvent,
)

_CAMEL = ConfigDict(
    frozen=True, extra="forbid", alias_generator=to_camel, populate_by_name=True
)


class ModelLabFillHostCapacity(BaseModel):
    """One lab host's lanes for this run and why it has none."""

    model_config = _CAMEL

    name: str
    lanes: int
    idle_lanes: int
    runner_slots: int
    cap_bound: bool
    codex: bool
    claude: bool
    running: int
    load_per_core: float | None
    reason: str
    # The tools the host's capacity advertisement carries (OMN-20266); a repository whose lane needs a toolchain places only here.
    tools: tuple[str, ...] = ()


class ModelLabFillCapacityRequest(BaseModel):
    """Host readings from the runner's placement read, and the headroom policy."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    readings: tuple[object, ...]
    policy: ModelLabFillHeadroomPolicy
    max_lanes: int = 8


class ModelLabFillCapacityResult(BaseModel):
    """Lanes free on every lab host and the run's lane budget."""

    model_config = _CAMEL

    hosts: tuple[ModelLabFillHostCapacity, ...]
    free: int
    budget: int


class ModelLabFillFallback(BaseModel):
    """The engine a lane moved off, and why."""

    model_config = _CAMEL

    from_engine: str = Field(alias="from")
    reason: str


class ModelLabFillDispatchItem(BaseModel):
    """One lane to dispatch."""

    model_config = _CAMEL

    lane: str
    kind: str
    id: str | None = None
    ticket: str
    pr: str
    repo: str
    repo_source: str | None = None
    ref: str
    title: str
    updated_at: str
    host: str
    pinned: bool
    engine: str
    route: str
    fallback: ModelLabFillFallback | None = None
    routing: ModelLabFillRoutingDecision | None = None
    machinery_key: str | None = None
    priority_class: str | None = None
    # Set only when the candidate carried them: open-count gated work, the landing controller's
    # cause for a parked or escalated PR, and the evidence a source or fix named (OMN-20780).
    gated: bool | None = None
    cause: str | None = None
    escalated: bool | None = None
    evidence: str | None = None
    fix_evidence: str | None = None
    # OMN-28431: set when the candidate declares the command that stands in for a worker.
    work_unit: ModelLabFillWorkUnit | None = None


class ModelLabFillSkipEntry(BaseModel):
    """A candidate not dispatched, with the reason."""

    model_config = _CAMEL

    id: str
    kind: object | None = None
    reason: str
    host: str | None = None
    n: int | None = None


class ModelLabFillDispatchPlanRequest(BaseModel):
    """Candidates, the capacity plan, the run configuration and the fenced tickets."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidates: tuple[object, ...]
    capacity: ModelLabFillCapacityResult
    config: ModelLabFillPlanConfig
    fenced: tuple[str, ...] = ()
    # The machinery tier's ranking policy; left out, the node contract's.
    machinery: ModelLabFillMachineryPolicy | None = None
    # OMN-23376: what the caller read about work already built, before any lane is planned. The merged pull requests that name each
    # ticket (the PR watcher's and each canonical clone's, joined by the caller) and the lanes' own already-built reports. A ticket
    # either names goes to the closer and is not dispatched; a lane of an exempt kind is never stopped by a merge.
    merged_prs: Mapping[str, tuple[str, ...]] = Field(default_factory=dict)
    built_reports: tuple[ModelLabFillBuiltReport, ...] = ()
    closer_exempt_kinds: tuple[str, ...] = CLOSER_EXEMPT_KINDS
    closer: str = CLOSER_NODE
    # OMN-26214: whether the latest RULING lets a lane run on Codex. A lane takes Codex only when its brief also
    # carries ``codex_ok`` (candidate key); otherwise every lane is planned on sonnet. Read by the caller from the ledger.
    codex_ruling_allows: bool = False
    # OMN-20287: the engine order node_delegation_routing_order_compute answered for each task class, read by the
    # caller and injected here (rung names: ladder, codex, claude-glm, lab-agent, claude). A class with no order
    # keeps the fill's own engine choice.
    routing_orders: Mapping[str, tuple[str, ...]] = Field(default_factory=dict)
    # Hosts with measured free capacity for an engine the host readings carry no flag for (glm, code-edit).
    engine_capacity: Mapping[str, tuple[str, ...]] = Field(default_factory=dict)
    # OMN-20266: repository -> the tools a lane in it needs (the lab hosts table's ``repo_tools``, read by the caller). A candidate in such a
    # repository goes only to a host whose ``tools`` carry each of them, and is deferred by name when none does.
    repo_tools: Mapping[str, tuple[str, ...]] = Field(default_factory=dict)


class ModelLabFillDispatchPlanResult(BaseModel):
    """Lanes to dispatch, candidates skipped, candidates deferred."""

    model_config = _CAMEL

    dispatch: tuple[ModelLabFillDispatchItem, ...]
    skipped: tuple[ModelLabFillSkipEntry, ...]
    deferred: tuple[ModelLabFillSkipEntry, ...]
    budget: int
    # OMN-23376: the tickets handed to the closer instead of a lane, each with its evidence.
    closer: tuple[ModelLabFillCloserRoute, ...] = ()
    # OMN-20287: one delegation event per lane placed from a routing order; empty when no lane was routed.
    routing_events: tuple[ModelLabFillRoutingEvent, ...] = ()


class ModelLabFillCandidateChoiceRequest(BaseModel):
    """The live enumerate read and the cache-only read, either of which may be absent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enumerated: Mapping[str, object] | None = None
    cached: Mapping[str, object] | None = None
    config: ModelLabFillPlanConfig


class ModelLabFillCandidateChoiceResult(BaseModel):
    """Which read served the tick and what it carried."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    source: str
    candidates: tuple[object, ...]
    fenced: tuple[str, ...]
    detail: str
    filtered: object | None = None
    open_count_gate: object | None = None
    source_diagnostics: object | None = None
    prefiltered_skipped: tuple[object, ...] | None = Field(
        default=None, alias="prefilteredSkipped"
    )
    not_emitted: object | None = None
