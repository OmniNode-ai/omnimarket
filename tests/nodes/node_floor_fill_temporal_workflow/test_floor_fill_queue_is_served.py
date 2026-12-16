# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill's task queue is one the host's worker unit serves, so the Schedule's runs have a poller on any host."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
NODES = ROOT / "src/omnimarket/nodes"


def test_the_floor_fill_queue_is_served_by_the_host_worker_unit() -> None:
    fill = yaml.safe_load(
        (NODES / "node_floor_fill_temporal_workflow/contract.yaml").read_text(
            encoding="utf-8"
        )
    )["floor_fill_schedule"]
    worker = yaml.safe_load(
        (NODES / "node_temporal_health_alarm_effect/contract.yaml").read_text(
            encoding="utf-8"
        )
    )["worker"]
    served = {w["task_queue"]: w for w in worker["also_serves"]}
    assert fill["task_queue"] in served
    entry = served[fill["task_queue"]]
    assert entry["module"] == "omnimarket.nodes.node_floor_fill_temporal_workflow"
    assert entry["args"][0] == "worker"
