# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse a worker spawn whose hook environment lacks its ledger and bus settings (OMN-26027).

The required variables are declared in ``required_environment.yaml``. The handler judges an
environment mapping and starts nothing; ``spawn_if_admitted`` is the gate a spawner calls, which
runs the spawn only for an admitted environment, so a refused worker starts no process.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from importlib import resources
from typing import Any

import yaml

from omnimarket.nodes.node_worker_spawn_preflight_compute.models.model_worker_spawn_preflight import (
    ModelWorkerSpawnPreflightRequest,
    ModelWorkerSpawnPreflightResult,
    ModelWorkerSpawnRefusal,
)


class WorkerSpawnRefusedError(RuntimeError):
    """The spawn was refused; ``result`` names each missing variable."""

    def __init__(self, result: ModelWorkerSpawnPreflightResult) -> None:
        self.result = result
        super().__init__(result.message)


def load_required_environment() -> dict[str, Any]:
    text = (
        resources.files("omnimarket.nodes.node_worker_spawn_preflight_compute")
        .joinpath("required_environment.yaml")
        .read_text(encoding="utf-8")
    )
    declared: dict[str, Any] = yaml.safe_load(text)
    census = yaml.safe_load(
        resources.files("omnimarket.nodes.node_work_ledger_file_census_effect")
        .joinpath("overlay.example.yaml")
        .read_text(encoding="utf-8")
    )
    declared["always"] = list(census[declared.pop("always_from_census_overlay")])
    return declared


class HandlerWorkerSpawnPreflight:
    """Stateless: judge one environment against the declared required variables."""

    def handle(
        self, request: ModelWorkerSpawnPreflightRequest
    ) -> ModelWorkerSpawnPreflightResult:
        declared = load_required_environment()
        env = request.environment
        refusals: list[ModelWorkerSpawnRefusal] = []

        def require(variable: str, because: str) -> None:
            if not env.get(variable, "").strip():
                refusals.append(
                    ModelWorkerSpawnRefusal(
                        variable=variable,
                        reason=f"{variable} is unset or empty{because}",
                    )
                )

        for variable in declared["always"]:
            require(variable, "")
        for rule in declared["when"]:
            if env.get(rule["variable"], "").strip().lower() == rule["equals"]:
                for variable in rule["requires"]:
                    require(variable, f" ({rule['variable']}={rule['equals']})")
        if refusals:
            names = ", ".join(r.variable for r in refusals)
            return ModelWorkerSpawnPreflightResult(
                admitted=False,
                refusals=tuple(refusals),
                message=f"worker spawn refused, no process started: {'; '.join(r.reason for r in refusals)} [{names}]",
            )
        return ModelWorkerSpawnPreflightResult(admitted=True)


def spawn_if_admitted[T](environment: Mapping[str, str], spawn: Callable[[], T]) -> T:
    """Run ``spawn`` only when the environment passes; raise WorkerSpawnRefusedError before it otherwise."""
    result = HandlerWorkerSpawnPreflight().handle(
        ModelWorkerSpawnPreflightRequest(environment=dict(environment))
    )
    if not result.admitted:
        raise WorkerSpawnRefusedError(result)
    return spawn()
