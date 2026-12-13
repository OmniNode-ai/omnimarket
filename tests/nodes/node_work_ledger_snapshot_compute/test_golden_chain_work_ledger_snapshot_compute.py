# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The snapshot manifest node is registered, its contract binds its handler and typed
models, and the packaged node answers a request through the contract's handler (OMN-19609)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import get_type_hints

import pytest
import yaml
from pydantic import BaseModel

from omnimarket.nodes.node_work_ledger_snapshot_compute.models.model_snapshot_manifest import (
    ModelSnapshotManifest,
    ModelSnapshotRequest,
    ModelSnapshotRow,
)

pytestmark = pytest.mark.unit

NODE = "node_work_ledger_snapshot_compute"
PACKAGE = f"omnimarket.nodes.{NODE}"
MANIFESTED_TOPIC = "onex.evt.omnimarket.work-ledger-snapshot-manifested.v1"
COMMAND_TOPIC = "onex.cmd.omnimarket.work-ledger-snapshot-manifest.v1"


def _root() -> Path:
    package = importlib.import_module(PACKAGE)
    assert package.__file__ is not None
    return Path(package.__file__).parent


def test_contract_golden_chain() -> None:
    contract = yaml.safe_load((_root() / "contract.yaml").read_text())
    metadata = yaml.safe_load((_root() / "metadata.yaml").read_text())
    assert contract["name"] == metadata["name"] == NODE
    assert metadata["entry_points"]["onex.nodes"][NODE] == PACKAGE
    binding = contract["handler"]
    handler_class = getattr(
        importlib.import_module(binding["module"]), binding["class"]
    )
    assert (
        contract["handler_routing"]["default_handler"]
        == binding["module"] + ":" + binding["class"]
    )

    def model(ref: str) -> type[BaseModel]:
        module, _, name = ref.rpartition(".")
        result: object = getattr(importlib.import_module(module), name)
        assert isinstance(result, type)
        assert issubclass(result, BaseModel)
        return result

    hints = get_type_hints(handler_class.handle)
    assert hints["request"] is model(binding["input_model"])
    assert hints["return"] is model(binding["output_model"])
    assert contract["event_bus"]["publish_topics"] == [MANIFESTED_TOPIC]
    assert contract["event_bus"]["subscribe_topics"] == [COMMAND_TOPIC]
    assert contract["terminal_event"] == MANIFESTED_TOPIC


def test_packaged_node_answers_a_request() -> None:
    package = importlib.import_module(PACKAGE)
    request = ModelSnapshotRequest(
        snapshot_seq=1,
        rows=[ModelSnapshotRow(row_id="a", ledger_seq=1, raw_row="row a")],
    )
    result = package.NodeWorkLedgerSnapshotCompute().handle(request)
    assert isinstance(result, ModelSnapshotManifest)
    assert result.ordered_row_ids == ["a"]
