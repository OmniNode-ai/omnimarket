# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The kept customer place on a shared model server is a settable setting (OMN-18925).

A delegation reads ``customer_reserved_slots`` from the store record of
node_llm_delegation_call_effect; 0 keeps no place. A store that holds no record
can only be given one by a set the command declares.

Exemplar followed: test_p0_checks_setting_omn28115.py (the handler over the loopback store).
"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.nodes.node_llm_delegation_call_effect.own_machine_settings import (
    NODE_NAME,
    ModelOwnMachineSettings,
    load_own_machine_settings,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, SetBus, build

pytestmark = pytest.mark.unit

KEY = "customer_reserved_slots"


def _request(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": NODE_NAME, "key": KEY, "value": value, "actor": ACTOR}
    )


def _stored(bus: SetBus, topic: str) -> dict[str, Any]:
    _key, raw = bus.on(topic)[-1]
    record: dict[str, Any] = json.loads(raw)
    return record


async def test_the_first_set_creates_the_record_a_delegation_reads() -> None:
    handler, bus, _ = build({})
    result = await handler.handle(_request(1))
    document = _stored(bus, result.loaded_topic)["document"]
    assert document == {KEY: 1}
    assert ModelOwnMachineSettings.model_validate(document).customer_reserved_slots == 1


async def test_a_delegation_reads_back_the_count_the_first_set_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, bus, _ = build({})
    result = await handler.handle(_request(1))
    record = _stored(bus, result.loaded_topic)

    class _Store:
        async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
            return record if overlay_id == record["overlay_id"] else None

    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda *_args, **_kwargs: _Store(),
    )
    package = "omnimarket.nodes.node_llm_delegation_call_effect"
    contract = Path(str(resources.files(package).joinpath("contract.yaml")))
    assert load_own_machine_settings(contract, {}).customer_reserved_slots == 1


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(-1, id="under zero"),
        pytest.param("one", id="a word"),
        pytest.param(1.5, id="not whole"),
    ],
)
async def test_a_count_the_reader_cannot_use_is_refused(value: object) -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(value))
    assert bus.published == []
