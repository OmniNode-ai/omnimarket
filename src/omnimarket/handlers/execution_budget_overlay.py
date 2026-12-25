# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A task class's delegation time limit, from the contract or a site overlay.

The task-class contract's ``execution_budgets`` entry is the base. A site may
override any field of a class's entry in ``<root>/delegation_budgets/overlay.yaml``
under the first root in ``ONEX_SKILL_OVERLAY_ROOTS`` that holds one. The merged
entry is validated as a whole, so the overlay is held to the contract's bounds.
The runtime port's wait and the handler's own bound follow the largest declared
class (:func:`largest_execution_budget`).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import yaml
from omnibase_core.enums.enum_delegation_ceiling_source import (
    EnumDelegationCeilingSource,
)
from omnibase_core.models.delegation.wire import ModelDelegationBudgetEvidence
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError, find_node_overlay
from omnimarket.handlers.routing.delegation_limits import (
    TIME_BUDGET_OVERLAY_ID,
    stored_delegate_skill_time_budget,
)
from omnimarket.inference.task_class_authority import (
    ModelTaskClassAuthority,
    ModelTaskClassExecutionBudget,
    load_task_class_authority,
)
from omnimarket.models.delegation.model_execution_budget_overlay import (
    ModelExecutionBudgetOverlay,
    ModelResolvedExecutionBudget,
)

#: The overlay id a site uses to set a task class's execution budget.
EXECUTION_BUDGET_OVERLAY_ID = "delegation_budgets"
_CONTRACT_SOURCE = "contract:task_class_contracts.v1.yaml"

_LoadedOverlay = tuple[Path, ModelExecutionBudgetOverlay]


def load_execution_budget_overlay(
    authority: ModelTaskClassAuthority,
    environ: Mapping[str, str] | None = None,
) -> _LoadedOverlay | None:
    """Read the site's budget overlay, or ``None`` when no root holds one.

    A present overlay that is unreadable, malformed, or names a class the
    contract declares no budget for is refused: a broken overlay must not read
    as an absent one, and a typo must not leave a class at its contract value
    while the site believes it raised it.
    """
    path = find_node_overlay(EXECUTION_BUDGET_OVERLAY_ID, environ)
    if path is None:
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise NodeOverlayError(
            f"execution budget overlay {path} is unreadable ({type(exc).__name__})"
        ) from None
    try:
        overlay = ModelExecutionBudgetOverlay.model_validate(raw)
    except ValidationError as exc:
        raise NodeOverlayError(
            f"execution budget overlay {path} is invalid: {exc}"
        ) from None
    unknown = sorted(set(overlay.execution_budgets) - set(authority.execution_budgets))
    if unknown:
        raise NodeOverlayError(
            f"execution budget overlay {path} names task classes with no "
            f"contract budget: {unknown}"
        )
    return path, overlay


def _resolve(
    authority: ModelTaskClassAuthority,
    task_class: str,
    loaded: _LoadedOverlay | None,
) -> ModelResolvedExecutionBudget:
    try:
        base = authority.execution_budgets[task_class]
    except KeyError as exc:
        raise ValueError(
            f"no declared execution budget for task class: {task_class}"
        ) from exc
    override = None if loaded is None else loaded[1].execution_budgets.get(task_class)
    merged = base.model_dump()
    source = f"{_CONTRACT_SOURCE}#execution_budgets.{task_class}"
    origin = "contract"
    if loaded is not None and override is not None:
        merged.update(override.model_dump(exclude_none=True))
        source = f"overlay:{loaded[0]}#execution_budgets.{task_class}"
        origin = f"execution budget overlay {loaded[0]}"
    # OMN-28167: a stored time budget sets the execution window, unless the
    # site overlay names this class's ceiling itself.
    stored = stored_delegate_skill_time_budget()
    if stored is not None and (
        override is None or override.task_class_timeout_ceiling_seconds is None
    ):
        merged["task_class_timeout_ceiling_seconds"] = (
            stored.time_budget_seconds - merged["terminal_delivery_margin_seconds"]
        )
        source = f"{source}+settings_store:{TIME_BUDGET_OVERLAY_ID}"
        origin = f"{origin} with settings store record {TIME_BUDGET_OVERLAY_ID}"
    elif override is None:
        return ModelResolvedExecutionBudget(budget=base, source=source)
    try:
        budget = ModelTaskClassExecutionBudget.model_validate(merged)
    except ValidationError as exc:
        raise NodeOverlayError(
            f"{origin} sets an invalid budget for {task_class}: {exc}"
        ) from None
    return ModelResolvedExecutionBudget(budget=budget, source=source)


def resolve_for_authority(
    authority: ModelTaskClassAuthority,
    task_class: str,
    environ: Mapping[str, str] | None = None,
) -> ModelResolvedExecutionBudget:
    """Return ``task_class``'s budget in ``authority``, the overlay's when it sets one.

    ``ModelTaskClassAuthority.execution_budget`` answers through this, so every
    caller of the authority, the onex delegate CLI included, sees the overlay.
    Raises ``ValueError`` for a class with no contract budget, which refuses
    the dispatch, and :class:`NodeOverlayError` for a broken overlay.
    """
    loaded = load_execution_budget_overlay(authority, environ)
    return _resolve(authority, task_class, loaded)


def resolve_execution_budget(
    task_class: str,
    environ: Mapping[str, str] | None = None,
) -> ModelResolvedExecutionBudget:
    """Return ``task_class``'s budget from the shipped contract and overlay, with its source."""
    return resolve_for_authority(load_task_class_authority(), task_class, environ)


def execution_budget_source(
    task_class: str,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Name where ``task_class``'s budget came from, or None when it declares none.

    The delegate-skill terminal carries this as ``budget_source`` (OMN-21344
    AC2): the contract entry, or the overlay file that set the class. A broken
    overlay still raises :class:`NodeOverlayError`.
    """
    try:
        return resolve_execution_budget(task_class, environ).source
    except ValueError:
        return None


def budget_evidence_for(
    budget: ModelTaskClassExecutionBudget,
    source: str | None,
    requested_timeout_seconds: int | None,
) -> ModelDelegationBudgetEvidence:
    """The limit a run is held to, naming an overlay or stored ceiling as one.

    ``requested_timeout_seconds`` must not exceed the class ceiling: a caller
    refused for that has no execution limit to record.
    """
    overlaid = source is not None and (
        source.startswith("overlay:") or "+settings_store:" in source
    )
    ceiling = budget.task_class_timeout_ceiling_seconds
    return ModelDelegationBudgetEvidence(
        requested_timeout_seconds=requested_timeout_seconds,
        task_class_timeout_ceiling_seconds=ceiling,
        execution_timeout_seconds=(
            ceiling if requested_timeout_seconds is None else requested_timeout_seconds
        ),
        terminal_delivery_margin_seconds=budget.terminal_delivery_margin_seconds,
        ceiling_source=(
            EnumDelegationCeilingSource.OVERLAY
            if overlaid
            else EnumDelegationCeilingSource.PACKAGED
        ),
        ceiling_overlay_ref=source if overlaid else None,
    )


def largest_execution_budget(
    environ: Mapping[str, str] | None = None,
) -> ModelResolvedExecutionBudget | None:
    """The declared class whose ceiling plus delivery margin is largest.

    The runtime port's wait and the handler's own bound follow this class, so
    raising one class in the overlay raises both with it. ``None`` when no
    class declares a budget.
    """
    authority = load_task_class_authority()
    loaded = load_execution_budget_overlay(authority, environ)
    resolved = [
        _resolve(authority, task_class, loaded)
        for task_class in sorted(authority.execution_budgets)
    ]
    if not resolved:
        return None
    return max(
        resolved,
        key=lambda item: (
            item.budget.task_class_timeout_ceiling_seconds
            + item.budget.terminal_delivery_margin_seconds
        ),
    )


__all__ = [
    "EXECUTION_BUDGET_OVERLAY_ID",
    "budget_evidence_for",
    "execution_budget_source",
    "largest_execution_budget",
    "load_execution_budget_overlay",
    "resolve_execution_budget",
    "resolve_for_authority",
]
