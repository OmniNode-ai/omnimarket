# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the ``config.lab_fill_orchestrator`` block of the node contract once (OMN-20867)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from ..models import ModelLabFillOrchestratorConfig

_CONTRACT = Path(__file__).parents[1] / "contract.yaml"


@lru_cache(maxsize=1)
def _contract() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    return data


def orchestrator_config() -> ModelLabFillOrchestratorConfig:
    return ModelLabFillOrchestratorConfig.model_validate(
        _contract()["config"]["lab_fill_orchestrator"]
    )


def work_unit_command_topic() -> str:
    """The lab work unit command node_lab_work_unit_effect's serve process runs."""
    return str(_contract()["lab_work_seam"]["command_topic"])


def dispatched_topic() -> str:
    """Where the node says which unit it sent."""
    return str(_contract()["lab_work_seam"]["dispatched_topic"])


def planned_topic() -> str:
    """Where the node hands a planned unit to node_lab_fill_unit_reducer."""
    return str(_contract()["lab_work_seam"]["planned_topic"])


def refused_topic() -> str:
    """Where the node says which item it did not start, and why."""
    return str(_contract()["lab_work_seam"]["refused_topic"])


def check_due_topic() -> str:
    """Where a tick asks node_lab_fill_unit_reducer about one waiting unit."""
    return str(_contract()["lab_work_seam"]["check_due_topic"])


def fire_plan_topic() -> str:
    """The publish topic that is node_lab_fill_plan_compute's fire-plan route."""
    seam = {
        work_unit_command_topic(),
        dispatched_topic(),
        planned_topic(),
        refused_topic(),
        check_due_topic(),
    }
    topics = [t for t in _contract()["event_bus"]["publish_topics"] if t not in seam]
    if len(topics) != 1:
        raise ValueError(
            f"expected one fire-plan topic, the contract declares {topics}"
        )
    return str(topics[0])


__all__: list[str] = [
    "check_due_topic",
    "dispatched_topic",
    "fire_plan_topic",
    "orchestrator_config",
    "planned_topic",
    "refused_topic",
    "work_unit_command_topic",
]
