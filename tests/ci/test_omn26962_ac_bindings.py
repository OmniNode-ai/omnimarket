# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26962: contracts/OMN-26962.yaml declares AC1 to AC8 and pins the added AC2 and AC3 by hash.

The ticket gained AC2 and AC3 after the contract bound AC1 only. Each added label needs its own acceptance
record under context.ac_binding_provenance, so these tests read the contract the way the acceptance gate does.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.occ_contract_pin import criterion_hash

pytestmark = pytest.mark.unit

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26962.yaml"
ACCEPTED_ITEM = "dod-omn26962-ac2-ac3-accepted-20261205t2200z"
ADDED_LABELS = ("AC2", "AC3")


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _statements(contract: dict[str, Any]) -> dict[str, str]:
    return {
        a["id"]: str(a["statement"])
        for requirement in contract["requirements"]
        for a in requirement["acceptance"]
    }


def test_contract_declares_every_live_label() -> None:
    assert set(_statements(_load())) == {
        "AC1",
        *ADDED_LABELS,
        "AC4",
        "AC5",
        "AC6",
        "AC7",
        "AC8",
    }


@pytest.mark.parametrize("label", ADDED_LABELS)
def test_each_added_label_has_one_record_pinned_to_its_statement(label: str) -> None:
    contract = _load()
    records = [
        r
        for r in contract["context"]["ac_binding_provenance"][ACCEPTED_ITEM]
        if r["label"] == label
    ]
    assert len(records) == 1
    assert records[0]["criterion_hash"] == criterion_hash(_statements(contract)[label])
    assert records[0]["accepted_by"] != records[0]["proposed_by"]


def test_the_accepted_item_binds_exactly_the_added_labels() -> None:
    item = next(i for i in _load()["dod_evidence"] if i["id"] == ACCEPTED_ITEM)
    assert item["binds_ac"] == list(ADDED_LABELS)


def test_the_lab_fill_queue_the_node_schedules_on_is_the_one_the_worker_unit_serves() -> (
    None
):
    """The registration surface AC2 reads live: the node's task queue is a queue the h051 worker unit declares.

    This proves nothing about the h051 poller list or a completed run (those are live reads after the merge). It
    fails where the node is absent, so the hosted control at the merge base sees this item fail.
    """
    from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lab_fill_temporal import (
        load_config,
    )

    alarm_contract = yaml.safe_load(
        (
            CONTRACT_PATH.parents[1]
            / "src/omnimarket/nodes/node_temporal_health_alarm_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    served = {w["task_queue"] for w in alarm_contract["worker"]["also_serves"]}
    assert load_config()["task_queue"] in served
