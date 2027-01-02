# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of the rung eval verdict node (OMN-28910)."""

from __future__ import annotations

from datetime import date
from importlib import import_module
from importlib.metadata import entry_points
from pathlib import Path

import pytest
import yaml

import omnimarket.nodes.node_rung_eval_verdict_compute as node_package
from omnimarket.delegation.rung_eval.models import (
    EnumRungEvalStatus,
    ModelRungEvalRow,
)
from omnimarket.nodes.node_rung_eval_verdict_compute.models.model_rung_eval_verdict import (
    ModelRungEvalVerdictRequest,
)

pytestmark = pytest.mark.unit

NIGHT = date(2026, 10, 26)


@pytest.mark.parametrize(
    ("status", "exit_code"),
    [(EnumRungEvalStatus.ERROR, 1), (EnumRungEvalStatus.PASSED, 0)],
)
def test_golden_chain_contract_handler_judges_a_night(
    status: EnumRungEvalStatus, exit_code: int
) -> None:
    contract = yaml.safe_load(
        (Path(node_package.__file__).parent / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    handler_class = getattr(
        import_module(contract["handler"]["module"]), contract["handler"]["class"]
    )
    row = ModelRungEvalRow(
        night=NIGHT,
        rung_id="a",
        task_class="classification",
        case_id="case",
        status=status,
        score=0.0,
        passed=status is EnumRungEvalStatus.PASSED,
        detail="fixture",
    )

    result = handler_class().handle(
        ModelRungEvalVerdictRequest(rows=[row], through=NIGHT)
    )

    assert result.exit_code == exit_code
    assert result.report == ""
    assert bool(result.notice) == bool(exit_code)


def test_golden_chain_entry_point_loads_the_node() -> None:
    registered = {e.name: e for e in entry_points(group="onex.nodes")}
    name = "node_rung_eval_verdict_compute"
    if name in registered:
        assert registered[name].load() is node_package
    else:
        pyproject = Path(__file__).resolve().parents[3] / "pyproject.toml"
        assert f'{name} = "{node_package.__name__}"' in pyproject.read_text()
