# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Read the declared delegation time settings from delegation_limits.v1.yaml."""

from __future__ import annotations

import math
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.models.delegation.model_delegate_skill_time_budget import (
    ModelDelegateSkillTimeBudget,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

#: The settings store record that replaces the measured default budget.
TIME_BUDGET_OVERLAY_ID = "delegate_skill_time_budget"

_CONFIG_PATH = (
    Path(__file__).resolve().parents[2] / "configs" / "delegation_limits.v1.yaml"
)


@cache
def _document() -> dict[str, Any]:
    document = yaml.safe_load(_CONFIG_PATH.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("delegation_limits.v1.yaml must be a mapping")
    return document


def output_timeout_ms(max_tokens: int) -> int:
    """The call timeout, in ms, that follows from the requested output budget."""
    if max_tokens < 1:
        raise ValueError(f"max_tokens must be >= 1, got {max_tokens}")
    scale = _document()["output_timeout"]
    seconds = float(scale["base_seconds"]) + (
        max_tokens / 1000.0 * float(scale["seconds_per_thousand_tokens"])
    )
    return int(seconds * 1000)


def default_delegate_skill_time_budget() -> ModelDelegateSkillTimeBudget:
    """The budget that follows from the declared measurement of run times."""
    measured = _document()["delegate_skill"]["measured_run_times"]
    step = int(measured["round_up_to_seconds"])
    slow = float(measured["p999_queue_plus_execution_seconds"])
    return ModelDelegateSkillTimeBudget(
        time_budget_seconds=math.ceil(slow / step) * step
    )


def load_stored_delegate_skill_time_budget(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelDelegateSkillTimeBudget | None:
    """The settings store's budget record, or ``None`` when it holds none.

    A declared store that does not answer, and an invalid record, are refused.
    """
    try:
        return load_store_setting(
            TIME_BUDGET_OVERLAY_ID,
            ModelDelegateSkillTimeBudget,
            environ,
            store=store,
        )
    except NodeOverlayNotFoundError:
        return None


@cache
def stored_delegate_skill_time_budget() -> ModelDelegateSkillTimeBudget | None:
    """One reading per process; a changed record takes effect at the next start."""
    return load_stored_delegate_skill_time_budget()


def delegate_skill_time_budget_ms(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> int:
    """The delegate skill's time budget, in ms: the stored record, else the default."""
    stored = (
        stored_delegate_skill_time_budget()
        if environ is None and store is None
        else load_stored_delegate_skill_time_budget(environ, store=store)
    )
    budget = stored or default_delegate_skill_time_budget()
    return budget.time_budget_seconds * 1000


__all__ = [
    "TIME_BUDGET_OVERLAY_ID",
    "ModelDelegateSkillTimeBudget",
    "default_delegate_skill_time_budget",
    "delegate_skill_time_budget_ms",
    "load_stored_delegate_skill_time_budget",
    "output_timeout_ms",
    "stored_delegate_skill_time_budget",
]
