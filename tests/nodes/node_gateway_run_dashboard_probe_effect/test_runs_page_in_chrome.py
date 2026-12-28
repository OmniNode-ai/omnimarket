# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway run check end to end: real ``onex``, a replayed gateway, the real local dashboard and real Chrome.

Failure modes, each planted in the store the page reads and each required to turn exactly its own clause red: the row is
missing; the model, tokens in, tokens out or cost differs; a measured cost shows as not measured; another tenant's run
shows. A run with nothing planted passes, so a red result is never the check simply being broken.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.handlers.handler_gateway_run_dashboard_probe_scheduled import (
    verdict_of,
)
from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.models.model_gateway_run_dashboard_probe import (
    EnumProbeVerdict,
    ModelProbeReading,
)
from tests.nodes.node_gateway_run_dashboard_probe_effect.replay import (
    OTHER_TENANT_WORKFLOW,
    PlantedFault,
    chrome_binary,
    onex_bin_dir,
    probe,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        onex_bin_dir() is None or chrome_binary() is None,
        reason="needs an installed onex (WF_ONEX or PATH) and Chrome",
    ),
]

ON_PAGE = "the run is on the Runs page once"
COST = "cost equals the receipt"
STORED_OTHER = "another tenant's stored run is not on the Runs page"


def _red(reading: ModelProbeReading) -> list[str]:
    return [c.name for c in reading.clauses if not c.ok]


def test_a_gateway_run_agrees_with_its_receipt_on_the_runs_page(tmp_path: Path) -> None:
    reading, key, gateway = probe(tmp_path)
    assert verdict_of(reading) is EnumProbeVerdict.PASS, reading.clauses
    assert len(reading.clauses) == 9
    assert (
        gateway.requests.count(("POST", "/v1/workflows")) == 1
    )  # one paid request a run
    assert (
        "GET",
        f"/v1/workflows/{OTHER_TENANT_WORKFLOW}/receipt",
    ) in gateway.requests
    assert key not in reading.model_dump_json()
    assert (tmp_path / "runs-page.png").stat().st_size > 10_000


@pytest.mark.parametrize(
    ("fault", "clause"),
    [
        (PlantedFault.MISSING_ROW, ON_PAGE),
        (PlantedFault.WRONG_MODEL, "model equals the receipt"),
        (PlantedFault.WRONG_TOKENS_IN, "tokens in equal the receipt"),
        (PlantedFault.WRONG_TOKENS_OUT, "tokens out equal the receipt"),
        (PlantedFault.WRONG_COST, COST),
        (PlantedFault.UNKNOWN_COST, COST),
        (PlantedFault.OTHER_TENANT_SHOWN, STORED_OTHER),
    ],
    ids=lambda value: value.name.lower() if isinstance(value, PlantedFault) else "",
)
def test_each_planted_fault_turns_its_own_clause_red(
    tmp_path: Path, fault: PlantedFault, clause: str
) -> None:
    reading, _, _ = probe(tmp_path, fault=fault)
    assert verdict_of(reading) is EnumProbeVerdict.FAIL
    assert _red(reading) == [clause], reading.clauses


def test_a_cost_the_gateway_did_not_measure_reads_not_measured(tmp_path: Path) -> None:
    reading, _, _ = probe(tmp_path, receipt={"cost_usd": None})
    assert verdict_of(reading) is EnumProbeVerdict.PASS, reading.clauses
    cost = next(c for c in reading.clauses if c.name == COST)
    assert "Not measured" in cost.detail


def test_a_run_the_client_left_off_is_a_missing_row_not_a_broken_check(
    tmp_path: Path,
) -> None:
    """The client records no run whose receipt carries no token split."""
    reading, _, _ = probe(
        tmp_path, receipt={"prompt_tokens": None, "completion_tokens": None}
    )
    assert verdict_of(reading) is EnumProbeVerdict.FAIL
    assert _red(reading) == [ON_PAGE], reading.clauses
