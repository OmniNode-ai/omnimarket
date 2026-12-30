# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The parts of scenario R1's contract its entry points read: the runtime block, the schedule and the terminal topic."""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.handlers.delegation_scenario_runtime import ModelScenarioSchedule
from omnimarket.nodes.node_delegation_scenario_r1_effect.models.model_scenario_r1_runtime import (
    ModelScenarioR1Runtime,
)

NODE_DIR = Path(__file__).resolve().parent
NODE_NAME = NODE_DIR.name
NODE_MODULE = f"omnimarket.nodes.{NODE_NAME}"


def _contract(path: Path) -> dict[str, object]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} is not a contract")
    return loaded


def load_runtime(directory: Path = NODE_DIR) -> ModelScenarioR1Runtime:
    return ModelScenarioR1Runtime.model_validate(
        _contract(directory / "contract.yaml")["runtime"]
    )


def load_schedule(directory: Path = NODE_DIR) -> ModelScenarioSchedule:
    return ModelScenarioSchedule.model_validate(
        _contract(directory / "contract.yaml")["schedule"]
    )


def load_terminal_topic(directory: Path = NODE_DIR) -> str:
    return str(_contract(directory / "contract.yaml")["terminal_event"])
