# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The file-entry budget of a lab test run is a settings store record the node contract names (OMN-28167).

Exemplar followed: test_lab_run_file_budget_omn28167.py (a real run of a pushed commit), and
test_customer_reserved_slots_setting_omn18925.py (the settings command over the loopback store).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.store_bus_snapshot import (
    BusSnapshotOverlayStore,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_lab_disk_hygiene_effect.test_lab_run_file_budget_omn28167 import (
    _COPIES,
    REASON,
    _run,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

RECORD = "node_lab_work_unit_effect"
KEY = "file_entry_budget"


class _Store:
    """A declared settings store holding at most the one record."""

    def __init__(self, document: Mapping[str, Any] | None) -> None:
        self.document = document
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.asked.append(overlay_id)
        if overlay_id != RECORD or self.document is None:
            return None
        return {"overlay_id": RECORD, "document": dict(self.document)}


def _names(monkeypatch: pytest.MonkeyPatch, store: object, *, lane: bool) -> None:
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_or_lane_store",
        lambda *_args, **_kwargs: (store, lane),
    )


def test_the_contract_names_the_record_and_no_secrets_folder() -> None:
    text = (
        resources.files(f"omnimarket.nodes.{RECORD}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    setting = yaml.safe_load(text)["test_run"]["file_entry_budget_setting"]
    assert setting == {"overlay_id": RECORD, "key": KEY}


def test_a_run_over_the_recorded_budget_is_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _Store({KEY: 50})
    _names(monkeypatch, store, lane=False)
    script = _COPIES.format(count=200) + "import time\ntime.sleep(50)\n"
    receipt = _run(tmp_path, script, budget=None, stored=False)
    assert receipt.status is EnumLabWorkUnitStatus.INFRA_ERROR, receipt
    assert receipt.detail.startswith(REASON), receipt.detail
    assert store.asked == [RECORD]


@pytest.mark.parametrize(
    ("store", "said"),
    [
        pytest.param(_Store(None), "not stored", id="no record"),
        pytest.param(_Store({}), "not stored", id="record without the key"),
        pytest.param(_Store({KEY: 0}), "not read", id="a count that cannot be used"),
        pytest.param(None, "not read", id="no store"),
    ],
)
def test_without_a_usable_budget_the_run_completes_and_says_which(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    store: _Store | None,
    said: str,
) -> None:
    _names(monkeypatch, store, lane=False)
    receipt = _run(tmp_path, _COPIES.format(count=200), budget=None, stored=False)
    assert receipt.exit_code == 0, receipt
    assert f"file-entry budget {said}" in receipt.detail, receipt.detail


def test_a_budget_set_after_the_first_unit_reaches_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A serve process is long lived: the lane's snapshot store is listened to again for each unit."""
    held: dict[str, dict[str, Any]] = {}

    class _Lane(BusSnapshotOverlayStore):
        async def _listen(self) -> dict[str, dict[str, Any]]:
            return dict(held)

    lane = _Lane(open_bus=lambda: None, topic="t", group_prefix="g", window_s=0.1)
    _names(monkeypatch, lane, lane=True)
    script = _COPIES.format(count=200)
    first = _run(tmp_path / "a", script, budget=None, stored=False)
    held[RECORD] = {"overlay_id": RECORD, "document": {KEY: 50}}
    second = _run(tmp_path / "b", script, budget=None, stored=False)
    assert "file-entry budget not stored" in first.detail, first
    assert second.detail.startswith(REASON), second.detail


async def test_the_settings_command_creates_the_record_the_run_reads() -> None:
    handler, bus, _ = build({})
    result = await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {"overlay_id": RECORD, "key": KEY, "value": 2000000, "actor": ACTOR}
        )
    )
    _key, raw = bus.on(result.loaded_topic)[-1]
    assert json.loads(raw)["document"] == {KEY: 2000000}


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(0, id="zero"),
        pytest.param("many", id="a word"),
        pytest.param(1.5, id="not whole"),
    ],
)
async def test_the_settings_command_refuses_a_budget_that_cannot_be_used(
    value: object,
) -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            ModelOverlaySettingSetRequest.model_validate(
                {"overlay_id": RECORD, "key": KEY, "value": value, "actor": ACTOR}
            )
        )
    assert bus.published == []
