# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stability lane refresh's bus lane is a settable setting the overlay reader takes from the store (OMN-27327).

Exemplar followed: tests/nodes/node_branch_deploy_command_effect/test_overlay_read_from_store_omn24052.py (a fake
ProtocolOverlayStore holding a record) and test_overlay_setting_declared_omn24052.py (the set contract's row).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_stability_lane_refresh_effect.overlay import (
    NODE_NAME,
    load_overlay,
)
from tests.nodes.node_stability_lane_refresh_effect.stability_support import overlay

pytestmark = pytest.mark.unit

SET_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
)
SERVE = {
    "bus_lane": "example-bus-a",
    "workspace_root": "/example/ws",
    "consumer_group": "example-serve",
    "max_records": 1,
    "read_timeout_s": 1.0,
    "join_timeout_s": 1.0,
}


class FakeOverlayStore:
    def __init__(self, record: dict[str, Any] | None) -> None:
        self.record = record
        self.fail: Exception | None = None

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("the node never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if self.fail is not None:
            raise self.fail
        return self.record


def _file_env(tmp_path: Path) -> dict[str, str]:
    document = overlay().model_dump(mode="json", exclude_none=True)
    document["serve"] = dict(SERVE)
    folder = tmp_path / NODE_NAME
    folder.mkdir()
    (folder / "overlay.yaml").write_text(yaml.safe_dump(document))
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}


def _record(bus_lane: str) -> dict[str, Any]:
    return {"document": {"schema_version": 1, "serve": {"bus_lane": bus_lane}}}


def _rows() -> list[dict[str, Any]]:
    return [
        r
        for r in yaml.safe_load(SET_CONTRACT.read_text())["settable_settings"]
        if r["overlay_id"] == NODE_NAME
    ]


def test_settable_settings_declares_serve_bus_lane_and_nothing_undeclared() -> None:
    (row,) = _rows()
    assert row["key"] == "serve.bus_lane"
    assert row["path"] == "serve/bus_lane"
    assert row["loader_asserted"] is False
    module, _, name = row["document_model"].partition(":")
    model = getattr(__import__(module, fromlist=[name]), name)
    # The first record gives a first set a mapping parent, and validates through the row's own model.
    document = {**row["first_document"], "serve": {"bus_lane": "example-bus-b"}}
    model.model_validate(document)
    with pytest.raises(ValidationError):
        model.model_validate({**document, "serve": {"undeclared_key": "x"}})


def test_stability_lane_refresh_overlay_store_value_wins_over_the_file(
    tmp_path: Path,
) -> None:
    env = _file_env(tmp_path)
    from_file = load_overlay(env)
    assert from_file.serve is not None
    assert from_file.serve.bus_lane == "example-bus-a"
    held = load_overlay(env, store=FakeOverlayStore(_record("example-bus-b")))
    assert held.serve is not None
    assert held.serve.bus_lane == "example-bus-b"
    assert held.serve.consumer_group == "example-serve"  # the rest stays the file's
    assert held.lane == "example-lane"


def test_stability_lane_refresh_overlay_store_without_record_leaves_the_file(
    tmp_path: Path,
) -> None:
    held = load_overlay(_file_env(tmp_path), store=FakeOverlayStore(None))
    assert held.serve is not None
    assert held.serve.bus_lane == "example-bus-a"


def test_stability_lane_refresh_overlay_store_that_does_not_answer_refuses(
    tmp_path: Path,
) -> None:
    store = FakeOverlayStore(None)
    store.fail = ConnectionError("down")
    with pytest.raises(NodeOverlayError, match="did not answer"):
        load_overlay(_file_env(tmp_path), store=store)
