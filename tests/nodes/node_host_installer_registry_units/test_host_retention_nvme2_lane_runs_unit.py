# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the host retention class of a pool host's second data volume (nvme2)."""

from __future__ import annotations

from typing import cast

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
    ModelHostRetentionResult,
)
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention_nvme2_tick import (
    AGE_CLASS,
    BOUND_SECONDS,
    KEEP_DAYS,
    main,
    validate_retention_class,
)

pytestmark = pytest.mark.unit

UNIT = "host-retention-nvme2-lane-runs-systemd"


class FakeHandler:
    def __init__(self) -> None:
        self.requests: list[ModelHostRetentionRequest] = []

    def handle(self, request: ModelHostRetentionRequest) -> ModelHostRetentionResult:
        self.requests.append(request)
        return ModelHostRetentionResult(
            host=request.host_name, dry_run=False, status="ok"
        )


def test_host_retention_nvme2_class_is_declared_with_a_day_count_and_a_bound() -> None:
    unit = load_units()[UNIT]
    declared = unit["retention_class"]
    assert declared["age_class"] == AGE_CLASS == "lab-run-runs-nvme2"
    assert declared["keep_days"] == KEEP_DAYS
    assert declared["bound_seconds"] == BOUND_SECONDS
    validate_retention_class(declared)
    assert unit["platform"] == "systemd"
    assert unit["module"].endswith("runtime_host_retention_nvme2_tick")
    assert unit["schedule"]["run_timeout_s"] > declared["bound_seconds"]


def test_host_retention_nvme2_every_declared_retention_class_has_a_bound() -> None:
    declared = {
        name: unit["retention_class"]
        for name, unit in load_units().items()
        if "retention_class" in unit
    }
    assert UNIT in declared
    for name, retention_class in declared.items():
        validate_retention_class(retention_class)
        assert retention_class["bound_seconds"] > 0, name


@pytest.mark.parametrize("missing", ["age_class", "keep_days", "bound_seconds"])
def test_host_retention_nvme2_refuses_a_class_with_no_bound(missing: str) -> None:
    declared = dict(load_units()[UNIT]["retention_class"])
    del declared[missing]
    with pytest.raises(ValueError, match=missing):
        validate_retention_class(declared)


@pytest.mark.parametrize("bad", [0, -1, True, "3000"])
def test_host_retention_nvme2_refuses_a_bound_that_is_not_positive(bad: object) -> None:
    declared = dict(load_units()[UNIT]["retention_class"])
    declared["bound_seconds"] = bad
    with pytest.raises(ValueError, match="bound_seconds"):
        validate_retention_class(declared)


def test_host_retention_nvme2_tick_runs_the_one_age_class_with_its_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    handler = FakeHandler()
    assert main([], handler=cast(HandlerHostRetention, handler)) == 0
    assert [
        (r.host_name, r.classes, r.age_class_names, r.class_budget_seconds)
        for r in handler.requests
    ] == [("h-test", ("lane_results",), (AGE_CLASS,), float(BOUND_SECONDS))]
