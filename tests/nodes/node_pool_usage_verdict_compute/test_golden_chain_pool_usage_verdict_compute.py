# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23607: pool readings -> HandlerPoolUsageVerdict -> one verdict per label."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest
import yaml
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka

import omnimarket.nodes.node_pool_usage_verdict_compute as node_package
from omnimarket.nodes.node_pool_usage_verdict_compute.handlers.handler_pool_usage_verdict import (
    HandlerPoolUsageVerdict,
)
from omnimarket.nodes.node_pool_usage_verdict_compute.models import (
    ModelPoolUsageRequest,
    ModelPoolUsageResult,
)
from tests.nodes.node_pool_usage_verdict_compute.bus_profiles import run_chain

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
NODE_DIR = Path(node_package.__file__).parent
TERMINAL_TOPIC = "onex.evt.omnimarket.pool-usage-verdict-evaluated.v1"

TOKEN_LIKE = "sk-ant-api03-tok-should-never-surface"

REQUEST_JSON = json.dumps(
    {
        "now": "2026-12-01T12:00:00Z",
        "correlation_id": "00000000-0000-4000-8000-000000000094",
        "policy": {
            "five_hour": {"drain_at": 0.9, "limited_at": 1.0},
            "weekly": {"drain_at": 0.85, "limited_at": 1.0},
            "max_reading_age_seconds": 900,
        },
        "readings": [
            {
                "label": "alpha-ok",
                "read_at": "2026-12-01T11:59:00Z",
                "five_hour_utilization": 0.4,
                "five_hour_resets_at": "2026-12-01T14:00:00Z",
                "seven_day_utilization": 0.3,
                "seven_day_resets_at": "2026-12-04T00:00:00Z",
            },
            {
                "label": "bravo-drain",
                "read_at": "2026-12-01T11:59:00Z",
                "five_hour_utilization": 0.93,
                "five_hour_resets_at": "2026-12-01T13:00:00Z",
                "seven_day_utilization": 0.5,
                "seven_day_resets_at": "2026-12-04T00:00:00Z",
            },
            {
                "label": "charlie-mark",
                "read_at": "2026-12-01T11:58:00Z",
                "five_hour_utilization": 0.2,
                "five_hour_resets_at": "2026-12-01T15:00:00Z",
                "seven_day_utilization": 0.1,
                "seven_day_resets_at": "2026-12-04T00:00:00Z",
                "limited_until": "2026-12-01T13:30:00Z",
            },
        ],
    }
)


def test_contract_binds_the_models_and_the_handler_and_the_entry_point() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    assert contract["node_type"] == "compute"
    assert contract["descriptor"]["purity"] == "pure"
    handler_binding = contract["handler"]
    handler_type = getattr(
        importlib.import_module(handler_binding["module"]), handler_binding["class"]
    )
    assert handler_type is HandlerPoolUsageVerdict
    assert issubclass(node_package.NodePoolUsageVerdictCompute, handler_type)
    input_model = getattr(
        importlib.import_module(contract["input_model"]["module"]),
        contract["input_model"]["name"],
    )
    assert input_model is ModelPoolUsageRequest
    assert contract["terminal_event"] == TERMINAL_TOPIC
    assert contract["event_bus"]["publish_topics"] == [TERMINAL_TOPIC]
    assert contract["externally_consumed_topics"] == [TERMINAL_TOPIC]
    assert (
        'node_pool_usage_verdict_compute = "omnimarket.nodes.'
        'node_pool_usage_verdict_compute"' in (ROOT / "pyproject.toml").read_text()
    )


def test_golden_chain_json_request_to_one_verdict_per_label() -> None:
    request = ModelPoolUsageRequest.model_validate_json(REQUEST_JSON)
    result = node_package.NodePoolUsageVerdictCompute().handle(request)

    verdicts = {u.label: u.verdict for u in result.labels}
    assert verdicts == {
        "alpha-ok": "ok",
        "bravo-drain": "drain",
        "charlie-mark": "limited",
    }
    assert result.drain_labels == ("bravo-drain",)
    assert (result.ok, result.drain, result.limited, result.unknown) == (1, 1, 1, 0)
    assert TOKEN_LIKE not in result.model_dump_json()

    wire = ModelPoolUsageResult.model_validate_json(result.model_dump_json())
    assert wire == result


async def test_golden_chain_over_the_inmemory_bus_and_real_broker(
    profile_bus: EventBusInmemory | EventBusKafka,
) -> None:
    """The contract's command topic carries the request; the terminal topic carries the verdicts."""
    results, refusals = await run_chain(profile_bus, [REQUEST_JSON])

    assert refusals == []
    direct = node_package.NodePoolUsageVerdictCompute().handle(
        ModelPoolUsageRequest.model_validate_json(REQUEST_JSON)
    )
    assert results == [direct]
    assert direct.drain_labels == ("bravo-drain",)


def test_hosted_ci_runs_both_chains_on_redpanda_and_refuses_skips() -> None:
    """The chains pass in memory without a broker; this fails if the real one is unused."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = [
        step
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if step.get("env", {}).get("ONEX_POOL_USAGE_VERDICT_TEST_PROFILE") == "redpanda"
    ]

    assert len(steps) == 1
    arguments = steps[0]["run"].split()
    chains = {
        f"tests/nodes/node_pool_usage_verdict_compute/test_{kind}_chain_pool_usage_verdict_compute.py"
        for kind in ("golden", "error")
    }
    assert chains <= set(arguments)
    assert "--refuse-skips" in arguments
